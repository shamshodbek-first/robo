#include "navox_native.h"

#include <dirent.h>
#include <sys/statvfs.h>
#include <sys/sysinfo.h>
#include <unistd.h>

#include <algorithm>
#include <cctype>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <mutex>
#include <sstream>
#include <string>
#include <thread>
#include <vector>

namespace fs = std::filesystem;

namespace {

char *dup_cstr(const std::string &s) {
    char *p = static_cast<char *>(std::malloc(s.size() + 1));
    if (!p) return nullptr;
    if (!s.empty()) std::memcpy(p, s.data(), s.size());
    p[s.size()] = '\0';
    return p;
}

std::string json_escape(const std::string &s) {
    std::string out;
    out.reserve(s.size() + 8);
    for (unsigned char c : s) {
        switch (c) {
            case '"': out += "\\\""; break;
            case '\\': out += "\\\\"; break;
            case '\b': out += "\\b"; break;
            case '\f': out += "\\f"; break;
            case '\n': out += "\\n"; break;
            case '\r': out += "\\r"; break;
            case '\t': out += "\\t"; break;
            default:
                if (c < 0x20) {
                    char buf[8];
                    std::snprintf(buf, sizeof(buf), "\\u%04x", c);
                    out += buf;
                } else {
                    out.push_back(static_cast<char>(c));
                }
        }
    }
    return out;
}

std::string to_lower_ascii(std::string s) {
    for (char &c : s) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
    return s;
}

std::string trim_copy(const std::string &s) {
    size_t b = 0;
    while (b < s.size() && std::isspace(static_cast<unsigned char>(s[b]))) ++b;
    size_t e = s.size();
    while (e > b && std::isspace(static_cast<unsigned char>(s[e - 1]))) --e;
    return s.substr(b, e - b);
}

bool read_first_line(const std::string &path, std::string &out) {
    std::ifstream in(path);
    if (!in.is_open()) return false;
    std::getline(in, out);
    out = trim_copy(out);
    return !out.empty();
}

struct CpuTicks {
    uint64_t idle = 0;
    uint64_t total = 0;
};

bool read_cpu_ticks(CpuTicks &out) {
    std::string line;
    if (!read_first_line("/proc/stat", line)) return false;
    if (line.rfind("cpu ", 0) != 0) return false;
    std::istringstream iss(line);
    std::string label;
    iss >> label;
    uint64_t vals[10] = {0};
    int n = 0;
    while (n < 10 && (iss >> vals[n])) ++n;
    if (n < 4) return false;
    uint64_t idle = vals[3] + (n >= 5 ? vals[4] : 0);
    uint64_t total = 0;
    for (int i = 0; i < n; ++i) total += vals[i];
    out.idle = idle;
    out.total = total;
    return total > 0;
}

std::mutex g_cpu_mu;
CpuTicks g_prev_cpu{};
bool g_has_prev_cpu = false;

double compute_cpu_percent() {
    std::lock_guard<std::mutex> lock(g_cpu_mu);
    CpuTicks cur{};
    if (!read_cpu_ticks(cur)) return 0.0;
    if (!g_has_prev_cpu) {
        g_prev_cpu = cur;
        g_has_prev_cpu = true;
        std::this_thread::sleep_for(std::chrono::milliseconds(65));
        if (!read_cpu_ticks(cur)) return 0.0;
    }
    const uint64_t dt = (cur.total > g_prev_cpu.total) ? (cur.total - g_prev_cpu.total) : 0;
    const uint64_t di = (cur.idle > g_prev_cpu.idle) ? (cur.idle - g_prev_cpu.idle) : 0;
    g_prev_cpu = cur;
    if (dt == 0) return 0.0;
    double pct = 100.0 * (1.0 - (double(di) / double(dt)));
    return std::clamp(pct, 0.0, 100.0);
}

struct MemStats {
    double total_gb = 0.0;
    double used_gb = 0.0;
    double percent = 0.0;
    uint64_t total_kb = 1;
};

MemStats read_mem_stats() {
    MemStats m{};
    std::ifstream in("/proc/meminfo");
    if (!in.is_open()) return m;
    uint64_t total_kb = 0, avail_kb = 0;
    std::string key;
    uint64_t val = 0;
    std::string unit;
    while (in >> key >> val >> unit) {
        if (key == "MemTotal:") total_kb = val;
        else if (key == "MemAvailable:") avail_kb = val;
        if (total_kb && avail_kb) break;
    }
    if (total_kb > 0) {
        m.total_kb = total_kb;
        const uint64_t used_kb = (total_kb > avail_kb) ? (total_kb - avail_kb) : 0;
        m.total_gb = double(total_kb) / (1024.0 * 1024.0);
        m.used_gb = double(used_kb) / (1024.0 * 1024.0);
        m.percent = 100.0 * (double(used_kb) / double(total_kb));
    }
    return m;
}

double read_cpu_temp_c() {
    double best = -1.0;
    std::error_code ec;
    const fs::path hwmon("/sys/class/hwmon");
    if (fs::is_directory(hwmon, ec)) {
        for (const auto &dev : fs::directory_iterator(hwmon, ec)) {
            std::string name;
            read_first_line((dev.path() / "name").string(), name);
            std::string lname = to_lower_ascii(name);
            bool preferred = (lname.find("coretemp") != std::string::npos ||
                              lname.find("k10temp") != std::string::npos ||
                              lname.find("zenpower") != std::string::npos ||
                              lname.find("acpitz") != std::string::npos);
            for (const auto &f : fs::directory_iterator(dev.path(), ec)) {
                std::string fn = f.path().filename().string();
                if (fn.rfind("temp", 0) == 0 && fn.size() > 6 && fn.substr(fn.size() - 6) == "_input") {
                    std::string val_s;
                    if (read_first_line(f.path().string(), val_s)) {
                        try {
                            double c = std::stod(val_s) / 1000.0;
                            if (c > 5.0 && c < 130.0) {
                                if (preferred) return c;
                                if (best < 0.0) best = c;
                            }
                        } catch (...) {
                        }
                    }
                }
            }
        }
    }
    const fs::path tz("/sys/class/thermal");
    if (fs::is_directory(tz, ec)) {
        for (const auto &z : fs::directory_iterator(tz, ec)) {
            std::string tfile = (z.path() / "temp").string();
            std::string val_s;
            if (read_first_line(tfile, val_s)) {
                try {
                    double c = std::stod(val_s) / 1000.0;
                    if (c > 5.0 && c < 130.0) return c;
                } catch (...) {
                }
            }
        }
    }
    return best;
}

struct BatteryInfo {
    bool present = false;
    double percent = 0.0;
    bool plugged = false;
};

BatteryInfo read_battery() {
    BatteryInfo b{};
    std::error_code ec;
    const fs::path ps("/sys/class/power_supply");
    if (!fs::is_directory(ps, ec)) return b;
    bool any_ac_online = false;
    for (const auto &ent : fs::directory_iterator(ps, ec)) {
        std::string fn = ent.path().filename().string();
        if (fn.rfind("AC", 0) == 0 || fn.rfind("ACAD", 0) == 0 || fn.rfind("ADP", 0) == 0) {
            std::string onl;
            if (read_first_line((ent.path() / "online").string(), onl) && onl == "1") {
                any_ac_online = true;
            }
        }
        if (fn.rfind("BAT", 0) == 0) {
            std::string cap_s, st_s;
            if (read_first_line((ent.path() / "capacity").string(), cap_s)) {
                try {
                    b.percent = std::clamp(std::stod(cap_s), 0.0, 100.0);
                    b.present = true;
                } catch (...) {
                }
            }
            if (read_first_line((ent.path() / "status").string(), st_s)) {
                std::string ls = to_lower_ascii(st_s);
                if (ls == "charging" || ls == "full" || ls == "not charging") {
                    b.plugged = true;
                }
            }
        }
    }
    if (any_ac_online) b.plugged = true;
    return b;
}

}  // namespace

extern "C" {

int navox_get_telemetry_json(char **out_json) {
    if (!out_json) return -1;
    *out_json = nullptr;

    const double cpu_pct = compute_cpu_percent();
    const MemStats mem = read_mem_stats();
    const double temp_c = read_cpu_temp_c();
    const BatteryInfo bat = read_battery();

    const char *home = std::getenv("HOME");
    struct statvfs vfs{};
    double disk_free_gb = 0.0;
    double disk_total_gb = 0.0;
    if (statvfs(home ? home : "/", &vfs) == 0) {
        disk_free_gb = double(vfs.f_bavail) * double(vfs.f_frsize) / (1024.0 * 1024.0 * 1024.0);
        disk_total_gb = double(vfs.f_blocks) * double(vfs.f_frsize) / (1024.0 * 1024.0 * 1024.0);
    }

    struct sysinfo si{};
    uint64_t uptime_sec = 0;
    if (sysinfo(&si) == 0 && si.uptime > 0) {
        uptime_sec = static_cast<uint64_t>(si.uptime);
    }
    long ncores = sysconf(_SC_NPROCESSORS_ONLN);
    if (ncores < 1) ncores = 1;

    char buf[1024];
    std::string bat_pct_s = bat.present ? std::to_string(int(bat.percent * 10.0 + 0.5) / 10.0) : "null";
    if (bat.present) {
        char tb[32];
        std::snprintf(tb, sizeof(tb), "%.1f", bat.percent);
        bat_pct_s = tb;
    }
    std::string temp_s = "null";
    if (temp_c > 0.0) {
        char tb[32];
        std::snprintf(tb, sizeof(tb), "%.1f", temp_c);
        temp_s = tb;
    }

    std::snprintf(
        buf,
        sizeof(buf),
        "{\"cpu_cores\":%ld,\"cpu_percent\":%.1f,\"ram_total_gb\":%.2f,\"ram_used_gb\":%.2f,"
        "\"ram_percent\":%.1f,\"disk_free_gb\":%.1f,\"disk_total_gb\":%.1f,"
        "\"cpu_temp_c\":%s,\"battery_percent\":%s,\"battery_plugged\":%s,\"uptime_seconds\":%llu}",
        ncores,
        cpu_pct,
        mem.total_gb,
        mem.used_gb,
        mem.percent,
        disk_free_gb,
        disk_total_gb,
        temp_s.c_str(),
        bat_pct_s.c_str(),
        bat.present ? (bat.plugged ? "true" : "false") : "null",
        static_cast<unsigned long long>(uptime_sec)
    );
    *out_json = dup_cstr(buf);
    return *out_json ? 0 : -1;
}

int navox_list_processes_json(int limit, char **out_json) {
    if (!out_json) return -1;
    *out_json = nullptr;
    const int cap = std::clamp(limit > 0 ? limit : 30, 1, 120);
    const uid_t my_uid = getuid();
    const long page_kb = std::max(1L, sysconf(_SC_PAGESIZE) / 1024L);
    const MemStats mem = read_mem_stats();
    const double total_kb = double(std::max<uint64_t>(1, mem.total_kb));

    struct ProcRow {
        int pid;
        std::string name;
        std::string cmdline;
        double mem_pct;
        double mem_mb;
    };
    std::vector<ProcRow> rows;
    rows.reserve(256);

    DIR *dir = opendir("/proc");
    if (!dir) return -1;
    struct dirent *ent = nullptr;
    while ((ent = readdir(dir)) != nullptr) {
        const char *dn = ent->d_name;
        if (!std::isdigit(static_cast<unsigned char>(dn[0]))) continue;
        bool all_dig = true;
        for (int i = 0; dn[i]; ++i) {
            if (!std::isdigit(static_cast<unsigned char>(dn[i]))) {
                all_dig = false;
                break;
            }
        }
        if (!all_dig) continue;
        int pid = std::atoi(dn);
        if (pid <= 1) continue;

        std::string pbase = std::string("/proc/") + dn;
        std::ifstream status_in(pbase + "/status");
        if (!status_in.is_open()) continue;
        std::string line;
        uid_t puid = uid_t(-1);
        while (std::getline(status_in, line)) {
            if (line.rfind("Uid:", 0) == 0) {
                std::istringstream iss(line.substr(4));
                uint64_t ruid = 0;
                if (iss >> ruid) puid = static_cast<uid_t>(ruid);
                break;
            }
        }
        if (puid != my_uid) continue;

        std::string comm;
        if (!read_first_line(pbase + "/comm", comm)) continue;

        double mem_kb = 0.0;
        {
            std::ifstream sm(pbase + "/statm");
            uint64_t sz = 0, rss = 0;
            if (sm >> sz >> rss) {
                mem_kb = double(rss) * double(page_kb);
            }
        }
        std::string cmd;
        {
            std::ifstream cm(pbase + "/cmdline", std::ios::binary);
            if (cm.is_open()) {
                std::ostringstream ss;
                ss << cm.rdbuf();
                cmd = ss.str();
                for (char &ch : cmd) {
                    if (ch == '\0') ch = ' ';
                }
                cmd = trim_copy(cmd);
                if (cmd.size() > 220) cmd.resize(220);
            }
        }

        rows.push_back({
            pid,
            comm,
            cmd,
            (mem_kb / total_kb) * 100.0,
            mem_kb / 1024.0,
        });
    }
    closedir(dir);

    std::sort(rows.begin(), rows.end(), [](const ProcRow &a, const ProcRow &b) {
        return a.mem_pct > b.mem_pct;
    });
    if (int(rows.size()) > cap) rows.resize(size_t(cap));

    std::string out = "[";
    for (size_t i = 0; i < rows.size(); ++i) {
        if (i) out += ',';
        char nb[32];
        std::snprintf(nb, sizeof(nb), "%.1f", rows[i].mem_pct);
        char mb[32];
        std::snprintf(mb, sizeof(mb), "%.1f", rows[i].mem_mb);
        out += "{\"pid\":" + std::to_string(rows[i].pid) +
               ",\"name\":\"" + json_escape(rows[i].name) + "\"" +
               ",\"cmd\":\"" + json_escape(rows[i].cmdline) + "\"" +
               ",\"mem_pct\":" + nb +
               ",\"mem_mb\":" + mb + "}";
    }
    out += "]";
    *out_json = dup_cstr(out);
    return *out_json ? 0 : -1;
}

int navox_find_files_json(
    const char *root_dir,
    const char *query,
    int max_results,
    int max_depth,
    char **out_json
) {
    if (!out_json || !root_dir || !query) return -1;
    *out_json = nullptr;
    const std::string q_low = to_lower_ascii(trim_copy(query));
    if (q_low.empty()) {
        *out_json = dup_cstr("[]");
        return 0;
    }
    const int limit = std::clamp(max_results > 0 ? max_results : 25, 1, 100);
    const int depth_lim = std::clamp(max_depth > 0 ? max_depth : 6, 1, 16);
    const bool allow_hidden = (q_low[0] == '.');

    std::error_code ec;
    fs::path root(root_dir);
    if (!fs::is_directory(root, ec)) return -1;

    struct Hit {
        std::string path;
        bool is_dir;
        int depth;
    };
    std::vector<Hit> hits;
    hits.reserve(size_t(limit));

    auto should_skip_dir = [&](const std::string &fn) -> bool {
        if (fn.empty()) return true;
        if (!allow_hidden && fn[0] == '.') return true;
        return fn == "node_modules" || fn == "__pycache__" || fn == ".git" || fn == ".venv" || fn == "venv";
    };

    fs::recursive_directory_iterator it(root, fs::directory_options::skip_permission_denied, ec);
    fs::recursive_directory_iterator end;
    int visited = 0;
    while (it != end && visited < 80000) {
        ++visited;
        const int cur_depth = it.depth();
        const fs::path &p = it->path();
        const std::string fn = p.filename().string();
        bool is_dir = it->is_directory(ec);
        if (is_dir && (cur_depth >= depth_lim || should_skip_dir(fn))) {
            it.disable_recursion_pending();
            it.increment(ec);
            if (ec) break;
            continue;
        }
        if (allow_hidden || fn.empty() || fn[0] != '.') {
            if (to_lower_ascii(fn).find(q_low) != std::string::npos) {
                hits.push_back({p.string(), is_dir, cur_depth});
                if (int(hits.size()) >= limit * 2) break;
            }
        }
        it.increment(ec);
        if (ec) break;
    }

    std::sort(hits.begin(), hits.end(), [&](const Hit &a, const Hit &b) {
        if (a.depth != b.depth) return a.depth < b.depth;
        return a.path.size() < b.path.size();
    });
    if (int(hits.size()) > limit) hits.resize(size_t(limit));

    std::string out = "[";
    for (size_t i = 0; i < hits.size(); ++i) {
        if (i) out += ',';
        out += "{\"path\":\"" + json_escape(hits[i].path) +
               "\",\"type\":\"" + (hits[i].is_dir ? "dir" : "file") + "\"}";
    }
    out += "]";
    *out_json = dup_cstr(out);
    return *out_json ? 0 : -1;
}

}  // extern "C"
