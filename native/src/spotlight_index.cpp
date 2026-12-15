#include "navox_native.h"

#include <sqlite3.h>

#include <algorithm>
#include <cctype>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <mutex>
#include <sstream>
#include <string>
#include <unordered_map>
#include <vector>

namespace fs = std::filesystem;

namespace {

std::string json_escape(const std::string &s) {
    std::string out;
    out.reserve(s.size() + 8);
    for (unsigned char c : s) {
        if (c == '"') out += "\\\"";
        else if (c == '\\') out += "\\\\";
        else if (c == '\n') out += "\\n";
        else if (c == '\r') out += "\\r";
        else if (c == '\t') out += "\\t";
        else if (c < 0x20) continue;
        else out.push_back(char(c));
    }
    return out;
}

char *alloc_cstr(const std::string &s) {
    char *p = static_cast<char *>(std::malloc(s.size() + 1));
    if (!p) return nullptr;
    if (!s.empty()) std::memcpy(p, s.data(), s.size());
    p[s.size()] = '\0';
    return p;
}

std::string trim_copy(const std::string &s) {
    size_t a = 0;
    while (a < s.size() && std::isspace(static_cast<unsigned char>(s[a]))) ++a;
    size_t b = s.size();
    while (b > a && std::isspace(static_cast<unsigned char>(s[b - 1]))) --b;
    return s.substr(a, b - a);
}

std::string lower_copy(std::string s) {
    for (char &ch : s) ch = char(std::tolower(static_cast<unsigned char>(ch)));
    return s;
}

std::string resolve_icon_path_native(const std::string &icon_key) {
    static std::mutex mu;
    static std::unordered_map<std::string, std::string> cache;
    std::string key = trim_copy(icon_key);
    if (key.empty()) return "";

    {
        std::lock_guard<std::mutex> lock(mu);
        auto it = cache.find(key);
        if (it != cache.end()) return it->second;
    }

    std::string resolved;
    std::error_code ec;
    if (key[0] == '/' && fs::is_regular_file(key, ec)) {
        resolved = key;
    } else {
        const char *home_env = std::getenv("HOME");
        std::string home = home_env ? home_env : "";
        std::vector<fs::path> roots;
        if (!home.empty()) roots.push_back(fs::path(home) / ".local/share/icons/hicolor");
        roots.emplace_back("/usr/share/icons/hicolor");
        roots.emplace_back("/usr/share/icons/breeze/apps");
        roots.emplace_back("/usr/share/icons/Adwaita");

        const char *sizes[] = {
            "scalable/apps", "256x256/apps", "256x256@2/apps",
            "128x128/apps", "64x64/apps", "48x48/apps", "48", "32", "64"
        };
        const char *exts[] = {".png", ".svg"};
        for (const auto &r : roots) {
            if (!fs::exists(r, ec)) continue;
            for (const char *sub : sizes) {
                fs::path base = r / sub;
                if (!fs::is_directory(base, ec)) continue;
                for (const char *ext : exts) {
                    fs::path cand = base / (key + ext);
                    if (fs::is_regular_file(cand, ec)) {
                        resolved = cand.string();
                        break;
                    }
                }
                if (!resolved.empty()) break;
            }
            if (!resolved.empty()) break;
        }
        if (resolved.empty()) {
            for (const char *ext : {".png", ".svg", ".xpm"}) {
                fs::path cand = fs::path("/usr/share/pixmaps") / (key + ext);
                if (fs::is_regular_file(cand, ec)) {
                    resolved = cand.string();
                    break;
                }
            }
        }
    }

    std::lock_guard<std::mutex> lock(mu);
    cache[key] = resolved;
    return resolved;
}

}  // namespace

extern "C" {

int navox_scan_desktop_apps_json(char **out_json) {
    if (!out_json) return -1;
    *out_json = nullptr;

    const char *home_env = std::getenv("HOME");
    std::string home = home_env ? home_env : "";
    std::vector<fs::path> dirs;
    if (!home.empty()) {
        dirs.push_back(fs::path(home) / ".local/share/applications");
        dirs.push_back(fs::path(home) / ".local/share/flatpak/exports/share/applications");
    }
    dirs.emplace_back("/var/lib/flatpak/exports/share/applications");
    dirs.emplace_back("/usr/local/share/applications");
    dirs.emplace_back("/usr/share/applications");

    std::unordered_map<std::string, bool> seen_ids;
    std::ostringstream ss;
    ss << "[";
    bool first_item = true;
    std::error_code ec;

    for (const auto &d : dirs) {
        if (!fs::is_directory(d, ec)) continue;
        std::vector<fs::path> files;
        for (const auto &ent : fs::directory_iterator(d, ec)) {
            if (ent.is_regular_file(ec) && ent.path().extension() == ".desktop") {
                files.push_back(ent.path());
            }
        }
        std::sort(files.begin(), files.end());

        for (const auto &fp : files) {
            std::string desktop_id = fp.stem().string();
            if (seen_ids.count(desktop_id)) continue;

            std::ifstream ifs(fp);
            if (!ifs) continue;

            bool in_entry = false;
            std::string type_val = "Application";
            bool hidden = false;
            bool no_display = false;
            bool terminal = false;
            std::string name, generic_name, exec_cmd, icon, categories, keywords;

            std::string line;
            while (std::getline(ifs, line)) {
                std::string t = trim_copy(line);
                if (t.empty() || t[0] == '#') continue;
                if (t[0] == '[') {
                    in_entry = (t == "[Desktop Entry]");
                    continue;
                }
                if (!in_entry) continue;
                size_t eq = t.find('=');
                if (eq == std::string::npos) continue;
                std::string k = trim_copy(t.substr(0, eq));
                std::string v = trim_copy(t.substr(eq + 1));

                if (k == "Type") type_val = v;
                else if (k == "Hidden") hidden = (lower_copy(v) == "true");
                else if (k == "NoDisplay") no_display = (lower_copy(v) == "true");
                else if (k == "Terminal") terminal = (lower_copy(v) == "true");
                else if (k == "Name" && name.empty()) name = v;
                else if (k == "GenericName" && generic_name.empty()) generic_name = v;
                else if (k == "Exec" && exec_cmd.empty()) exec_cmd = v;
                else if (k == "Icon" && icon.empty()) icon = v;
                else if (k == "Categories" && categories.empty()) categories = v;
                else if (k == "Keywords" && keywords.empty()) keywords = v;
            }

            if (type_val != "Application" || hidden || name.empty() || exec_cmd.empty()) continue;
            seen_ids[desktop_id] = true;
            std::string icon_path = resolve_icon_path_native(icon);

            if (!first_item) ss << ",";
            first_item = false;
            ss << "{"
               << "\"desktop_id\":\"" << json_escape(desktop_id) << "\","
               << "\"name\":\"" << json_escape(name) << "\","
               << "\"generic_name\":\"" << json_escape(generic_name) << "\","
               << "\"exec_cmd\":\"" << json_escape(exec_cmd) << "\","
               << "\"icon\":\"" << json_escape(icon) << "\","
               << "\"icon_path\":\"" << json_escape(icon_path) << "\","
               << "\"categories\":\"" << json_escape(categories) << "\","
               << "\"keywords\":\"" << json_escape(keywords) << "\","
               << "\"terminal\":" << (terminal ? "true" : "false") << ","
               << "\"no_display\":" << (no_display ? "true" : "false") << ","
               << "\"path\":\"" << json_escape(fp.string()) << "\""
               << "}";
        }
    }

    ss << "]";
    *out_json = alloc_cstr(ss.str());
    return *out_json ? 0 : -1;
}

int navox_search_docs_sqlite_json(const char *db_path, const char *query, int limit, char **out_json) {
    if (!db_path || !query || !out_json) return -1;
    *out_json = nullptr;
    std::string q = trim_copy(query);
    if (q.empty()) {
        *out_json = alloc_cstr("[]");
        return 0;
    }

    sqlite3 *db = nullptr;
    if (sqlite3_open_v2(db_path, &db, SQLITE_OPEN_READONLY, nullptr) != SQLITE_OK || !db) {
        if (db) sqlite3_close(db);
        return -1;
    }

    std::vector<std::string> tokens;
    std::string cur;
    for (char ch : q) {
        if (std::isalnum(static_cast<unsigned char>(ch)) || static_cast<unsigned char>(ch) >= 0x80) {
            cur.push_back(ch);
        } else {
            if (cur.size() >= 2) tokens.push_back(cur + "*");
            cur.clear();
        }
    }
    if (cur.size() >= 2) tokens.push_back(cur + "*");

    std::ostringstream fts_expr;
    for (size_t i = 0; i < tokens.size(); ++i) {
        if (i > 0) fts_expr << " OR ";
        fts_expr << tokens[i];
    }

    std::ostringstream ss;
    ss << "[";
    bool first = true;
    int lim = std::clamp(limit, 1, 20);

    if (!tokens.empty()) {
        const char *sql =
            "SELECT path, filename, substr(content, 1, 200) "
            "FROM docs_fts WHERE docs_fts MATCH ? LIMIT ?";
        sqlite3_stmt *stmt = nullptr;
        if (sqlite3_prepare_v2(db, sql, -1, &stmt, nullptr) == SQLITE_OK && stmt) {
            std::string match_q = fts_expr.str();
            sqlite3_bind_text(stmt, 1, match_q.c_str(), -1, SQLITE_TRANSIENT);
            sqlite3_bind_int(stmt, 2, lim);
            while (sqlite3_step(stmt) == SQLITE_ROW) {
                const unsigned char *p = sqlite3_column_text(stmt, 0);
                const unsigned char *fn = sqlite3_column_text(stmt, 1);
                const unsigned char *sn = sqlite3_column_text(stmt, 2);
                if (!first) ss << ",";
                first = false;
                ss << "{"
                   << "\"path\":\"" << json_escape(p ? reinterpret_cast<const char *>(p) : "") << "\","
                   << "\"filename\":\"" << json_escape(fn ? reinterpret_cast<const char *>(fn) : "") << "\","
                   << "\"snippet\":\"" << json_escape(sn ? reinterpret_cast<const char *>(sn) : "") << "\""
                   << "}";
            }
            sqlite3_finalize(stmt);
        }
    }

    sqlite3_close(db);
    ss << "]";
    *out_json = alloc_cstr(ss.str());
    return *out_json ? 0 : -1;
}

}  // extern "C"
