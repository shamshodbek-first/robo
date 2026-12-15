#include "navox_native.h"

#include <atspi/atspi.h>
#include <dirent.h>
#include <fcntl.h>
#include <libevdev/libevdev.h>
#include <linux/input-event-codes.h>
#include <poll.h>
#include <unistd.h>

#include <QClipboard>
#include <QCoreApplication>
#include <QGuiApplication>
#include <QMetaObject>
#include <QString>
#include <QThread>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cctype>
#include <cstring>
#include <deque>
#include <string>
#include <thread>
#include <unordered_set>
#include <vector>

namespace {

double monotonic_sec() {
    using namespace std::chrono;
    return duration<double>(steady_clock::now().time_since_epoch()).count();
}

std::string to_lower_ascii(std::string s) {
    for (char &ch : s) {
        ch = char(std::tolower(static_cast<unsigned char>(ch)));
    }
    return s;
}

bool contains_ci(const std::string &haystack, const std::string &needle) {
    return haystack.find(needle) != std::string::npos;
}

}  // namespace

struct NavoxEvdevHandle {
    NavoxEvdevCallback cb = nullptr;
    void *user_data = nullptr;
    double debounce_sec = 0.45;
    std::atomic<bool> running{false};
    std::thread worker;
};

namespace {

void evdev_worker_loop(NavoxEvdevHandle *h) {
    struct DevSlot {
        int fd = -1;
        struct libevdev *dev = nullptr;
    };
    std::vector<DevSlot> dev_slots;

    DIR *dir = opendir("/dev/input");
    if (!dir) return;
    while (struct dirent *ent = readdir(dir)) {
        if (std::strncmp(ent->d_name, "event", 5) != 0) continue;
        std::string path = std::string("/dev/input/") + ent->d_name;
        int fd = ::open(path.c_str(), O_RDONLY | O_NONBLOCK);
        if (fd < 0) continue;
        struct libevdev *dev = nullptr;
        if (libevdev_new_from_fd(fd, &dev) < 0 || !dev) {
            ::close(fd);
            continue;
        }
        bool is_kbd = libevdev_has_event_code(dev, EV_KEY, KEY_SPACE) &&
                      (libevdev_has_event_code(dev, EV_KEY, KEY_LEFTALT) ||
                       libevdev_has_event_code(dev, EV_KEY, KEY_LEFTMETA));
        bool is_ptr = libevdev_has_event_code(dev, EV_KEY, BTN_LEFT);
        if (is_kbd || is_ptr) {
            dev_slots.push_back(DevSlot{fd, dev});
        } else {
            libevdev_free(dev);
            ::close(fd);
        }
    }
    closedir(dir);

    if (dev_slots.empty()) return;

    const std::unordered_set<int> alt_codes{KEY_LEFTALT, KEY_RIGHTALT};
    const std::unordered_set<int> meta_codes{KEY_LEFTMETA, KEY_RIGHTMETA};
    const std::unordered_set<int> ctrl_codes{KEY_LEFTCTRL, KEY_RIGHTCTRL};
    const std::unordered_set<int> shift_codes{KEY_LEFTSHIFT, KEY_RIGHTSHIFT};
    const std::unordered_set<int> nav_codes{
        KEY_LEFT, KEY_RIGHT, KEY_UP, KEY_DOWN,
        KEY_HOME, KEY_END, KEY_PAGEUP, KEY_PAGEDOWN, KEY_CAPSLOCK
    };
    std::unordered_set<int> mod_codes;
    mod_codes.insert(alt_codes.begin(), alt_codes.end());
    mod_codes.insert(meta_codes.begin(), meta_codes.end());
    mod_codes.insert(ctrl_codes.begin(), ctrl_codes.end());
    mod_codes.insert(shift_codes.begin(), shift_codes.end());

    const std::unordered_set<int> prose_codes{
        KEY_Q, KEY_W, KEY_E, KEY_R, KEY_T, KEY_Y, KEY_U, KEY_I, KEY_O, KEY_P,
        KEY_A, KEY_S, KEY_D, KEY_F, KEY_G, KEY_H, KEY_J, KEY_K, KEY_L,
        KEY_Z, KEY_X, KEY_C, KEY_V, KEY_B, KEY_N, KEY_M,
        KEY_1, KEY_2, KEY_3, KEY_4, KEY_5, KEY_6, KEY_7, KEY_8, KEY_9, KEY_0,
        KEY_MINUS, KEY_EQUAL, KEY_SEMICOLON, KEY_APOSTROPHE, KEY_COMMA, KEY_DOT, KEY_SLASH
    };

    std::unordered_set<int> dismiss_skip = mod_codes;
    dismiss_skip.insert(nav_codes.begin(), nav_codes.end());
    for (int c : {KEY_F1, KEY_F2, KEY_F3, KEY_F4, KEY_F5, KEY_F6, KEY_F7, KEY_F8, KEY_F9, KEY_F10, KEY_F11, KEY_F12,
                  KEY_NUMLOCK, KEY_SCROLLLOCK, KEY_MUTE, KEY_VOLUMEDOWN, KEY_VOLUMEUP,
                  KEY_BRIGHTNESSDOWN, KEY_BRIGHTNESSUP}) {
        dismiss_skip.insert(c);
    }

    auto has_any = [](const std::unordered_set<int> &pressed, const std::unordered_set<int> &group) {
        for (int c : pressed) {
            if (group.count(c)) return true;
        }
        return false;
    };

    std::unordered_set<int> pressed;
    bool ctrl_solo_active = false;
    bool select_all_armed = false;
    double last_trigger = 0.0;
    double last_esc = 0.0;
    double last_ctrl_tap = 0.0;

    std::vector<struct pollfd> pfds(dev_slots.size());
    for (size_t i = 0; i < dev_slots.size(); ++i) {
        pfds[i].fd = dev_slots[i].fd;
        pfds[i].events = POLLIN;
        pfds[i].revents = 0;
    }

    while (h->running.load(std::memory_order_relaxed)) {
        int rc = ::poll(pfds.data(), nfds_t(pfds.size()), 250);
        if (rc <= 0) continue;

        for (size_t i = 0; i < dev_slots.size(); ++i) {
            if ((pfds[i].revents & POLLIN) == 0) continue;
            struct input_event ev{};
            int read_rc = 0;
            while ((read_rc = libevdev_next_event(dev_slots[i].dev, LIBEVDEV_READ_FLAG_NORMAL, &ev)) == LIBEVDEV_READ_STATUS_SUCCESS ||
                   read_rc == LIBEVDEV_READ_STATUS_SYNC) {
                if (read_rc == LIBEVDEV_READ_STATUS_SYNC) {
                    while (libevdev_next_event(dev_slots[i].dev, LIBEVDEV_READ_FLAG_SYNC, &ev) == LIBEVDEV_READ_STATUS_SYNC) {}
                    continue;
                }
                if (ev.type != EV_KEY) continue;
                const int code = int(ev.code);
                const int val = int(ev.value);

                if (code == BTN_LEFT) {
                    if (val == 1) h->cb(NAVOX_EV_MOUSE_PRESS, code, h->user_data);
                    else if (val == 0) h->cb(NAVOX_EV_MOUSE_RELEASE, code, h->user_data);
                    continue;
                }

                if (val == 1) {
                    pressed.insert(code);
                    bool only_ctrl = ctrl_codes.count(code) > 0;
                    if (only_ctrl) {
                        for (int p : pressed) {
                            if (!ctrl_codes.count(p)) { only_ctrl = false; break; }
                        }
                    }
                    ctrl_solo_active = only_ctrl;

                    const bool alt_held = has_any(pressed, alt_codes);
                    const bool meta_held = has_any(pressed, meta_codes);
                    const bool ctrl_held = has_any(pressed, ctrl_codes);
                    const double now = monotonic_sec();

                    if (code == KEY_W && alt_held && !meta_held) {
                        if (now - last_trigger >= h->debounce_sec) {
                            last_trigger = now;
                            h->cb(NAVOX_EV_COMPOSE_HOTKEY, code, h->user_data);
                        }
                    } else if ((code == KEY_SPACE && alt_held) || (code == KEY_A && meta_held)) {
                        if (now - last_trigger >= h->debounce_sec) {
                            last_trigger = now;
                            h->cb(NAVOX_EV_TRIGGER, code, h->user_data);
                        }
                    } else if (code == KEY_ESC) {
                        if (now - last_esc >= 0.25) {
                            last_esc = now;
                            h->cb(NAVOX_EV_ESCAPE, code, h->user_data);
                        }
                    } else if (code == KEY_A && ctrl_held && !alt_held && !meta_held) {
                        select_all_armed = true;
                    } else if (!mod_codes.count(code)) {
                        if (!(alt_held || meta_held || ctrl_held) && !dismiss_skip.count(code)) {
                            h->cb(NAVOX_EV_ANY_KEY, code, h->user_data);
                            if (prose_codes.count(code)) {
                                h->cb(NAVOX_EV_TYPING_KEY, code, h->user_data);
                            }
                        }
                    }
                } else if (val == 0) {
                    const bool had_shift = has_any(pressed, shift_codes);
                    pressed.erase(code);
                    if ((shift_codes.count(code) && select_all_armed) ||
                        (nav_codes.count(code) && had_shift) ||
                        (code == KEY_A && select_all_armed)) {
                        select_all_armed = false;
                        h->cb(NAVOX_EV_SELECTION_KEY, code, h->user_data);
                    }
                    if (ctrl_codes.count(code) && ctrl_solo_active) {
                        const double now = monotonic_sec();
                        const double dt = now - last_ctrl_tap;
                        if (dt > 0.05 && dt <= 0.38 && (now - last_trigger) >= h->debounce_sec) {
                            last_ctrl_tap = 0.0;
                            last_trigger = now;
                            h->cb(NAVOX_EV_TYPE_TO_SIRI, code, h->user_data);
                        } else {
                            last_ctrl_tap = now;
                        }
                        ctrl_solo_active = false;
                    }
                }
            }
        }
    }

    for (auto &s : dev_slots) {
        if (s.dev) libevdev_free(s.dev);
        if (s.fd >= 0) ::close(s.fd);
    }
}

}  // namespace

extern "C" {

NavoxEvdevHandle *navox_evdev_create(NavoxEvdevCallback cb, void *user_data, float debounce_sec) {
    if (!cb) return nullptr;
    auto *h = new NavoxEvdevHandle();
    h->cb = cb;
    h->user_data = user_data;
    h->debounce_sec = (debounce_sec > 0.05f) ? double(debounce_sec) : 0.45;
    h->running.store(true);
    h->worker = std::thread(evdev_worker_loop, h);
    return h;
}

void navox_evdev_destroy(NavoxEvdevHandle *h) {
    if (!h) return;
    h->running.store(false);
    if (h->worker.joinable()) h->worker.join();
    delete h;
}

int navox_atspi_find_caret(const char *active_win_cls, int *out_x, int *out_y) {
    if (!out_x || !out_y) return -1;
    *out_x = 0;
    *out_y = 0;

    AtspiAccessible *desktop = atspi_get_desktop(0);
    if (!desktop) return -1;

    std::string raw_cls = to_lower_ascii(active_win_cls ? active_win_cls : "");
    std::vector<std::string> raw_tokens;
    {
        std::string cur;
        for (char c : raw_cls) {
            if (std::isalnum(static_cast<unsigned char>(c))) {
                cur.push_back(c);
            } else {
                if (cur.size() >= 3) raw_tokens.push_back(cur);
                cur.clear();
            }
        }
        if (cur.size() >= 3) raw_tokens.push_back(cur);
    }
    const std::unordered_set<std::string> generic_prefixes{"org", "com", "net", "io", "desktop", "kde", "app", "gnu", "gtk"};
    std::vector<std::string> cls_tokens;
    for (const auto &t : raw_tokens) {
        if (!generic_prefixes.count(t)) cls_tokens.push_back(t);
    }
    if (cls_tokens.empty()) cls_tokens = raw_tokens;

    const std::unordered_set<std::string> skip_apps{
        "navox", "plasmashell", "kwin", "gmenudbusmenuproxy", "xembedsniproxy", "kaccess"
    };

    std::vector<AtspiAccessible *> matched_apps;
    std::vector<AtspiAccessible *> other_apps;
    const gint n_apps = atspi_accessible_get_child_count(desktop, nullptr);
    for (gint i = 0; i < n_apps; ++i) {
        AtspiAccessible *app = atspi_accessible_get_child_at_index(desktop, i, nullptr);
        if (!app) continue;
        gchar *raw_name = atspi_accessible_get_name(app, nullptr);
        std::string aname = to_lower_ascii(raw_name ? raw_name : "");
        if (raw_name) g_free(raw_name);
        if (contains_ci(aname, "navox")) {
            g_object_unref(app);
            continue;
        }
        bool matched = false;
        for (const auto &tok : cls_tokens) {
            if (contains_ci(aname, tok)) { matched = true; break; }
        }
        if (matched) {
            matched_apps.push_back(app);
        } else if (!skip_apps.count(aname)) {
            other_apps.push_back(app);
        } else {
            g_object_unref(app);
        }
    }

    std::deque<AtspiAccessible *> queue;
    std::unordered_set<AtspiAccessible *> roots;
    if (!matched_apps.empty()) {
        for (auto *p : other_apps) g_object_unref(p);
        for (auto *p : matched_apps) { queue.push_back(p); roots.insert(p); }
    } else {
        for (auto *p : other_apps) { queue.push_back(p); roots.insert(p); }
    }

    auto is_caret_role = [](AtspiRole r) {
        return r == ATSPI_ROLE_TEXT || r == ATSPI_ROLE_ENTRY || r == ATSPI_ROLE_DOCUMENT_TEXT ||
               r == ATSPI_ROLE_DOCUMENT_WEB || r == ATSPI_ROLE_PARAGRAPH || r == ATSPI_ROLE_TERMINAL;
    };

    bool found = false;
    bool has_fallback = false;
    int fb_x = 0, fb_y = 0;
    int visited = 0;

    while (!queue.empty() && visited < 520) {
        AtspiAccessible *node = queue.front();
        queue.pop_front();
        ++visited;
        if (!node) continue;

        bool is_root = (roots.count(node) > 0);
        AtspiStateSet *st = atspi_accessible_get_state_set(node);
        bool showing = st ? (atspi_state_set_contains(st, ATSPI_STATE_SHOWING) != 0) : true;
        bool focused = st ? (atspi_state_set_contains(st, ATSPI_STATE_FOCUSED) != 0) : false;
        bool editable = st ? (atspi_state_set_contains(st, ATSPI_STATE_EDITABLE) != 0) : false;
        if (st) g_object_unref(st);

        if (!is_root && !showing) {
            g_object_unref(node);
            continue;
        }

        AtspiRole role = atspi_accessible_get_role(node, nullptr);
        if (focused && (editable || is_caret_role(role))) {
            AtspiText *ti = atspi_accessible_get_text_iface(node);
            if (ti) {
                gint off = atspi_text_get_caret_offset(ti, nullptr);
                if (off < 0) off = 0;
                // When caret is after typed chars (off > 0), char (off - 1)'s right edge is the exact '|' position
                AtspiRect *ext = nullptr;
                bool use_right_edge = false;
                if (off > 0) {
                    ext = atspi_text_get_character_extents(ti, off - 1, ATSPI_COORD_TYPE_SCREEN, nullptr);
                    if (ext && ext->height > 0 && (ext->x > 0 || ext->y > 0)) {
                        use_right_edge = true;
                    } else if (ext) {
                        g_free(ext);
                        ext = nullptr;
                    }
                }
                if (!ext) {
                    ext = atspi_text_get_character_extents(ti, off, ATSPI_COORD_TYPE_SCREEN, nullptr);
                }
                g_object_unref(ti);
                if (ext) {
                    if (ext->height > 0 && (ext->x > 0 || ext->y > 0)) {
                        *out_x = int(ext->x + (use_right_edge ? std::max(0, int(ext->width)) : 0));
                        *out_y = int(ext->y + ext->height / 2);
                        g_free(ext);
                        found = true;
                        g_object_unref(node);
                        break;
                    }
                    g_free(ext);
                }
            }
            AtspiComponent *ci = atspi_accessible_get_component_iface(node);
            if (ci) {
                AtspiRect *box = atspi_component_get_extents(ci, ATSPI_COORD_TYPE_SCREEN, nullptr);
                g_object_unref(ci);
                if (box) {
                    if (box->width > 10 && box->height > 8 && (box->x > 0 || box->y > 0)) {
                        int y_mid = int(box->y + (box->height > 60 ? std::max(14, int(box->height) - 18) : int(box->height) / 2));
                        *out_x = int(box->x + std::min(16, std::max(8, int(box->width) / 10)));
                        *out_y = y_mid;
                        g_free(box);
                        found = true;
                        g_object_unref(node);
                        break;
                    }
                    g_free(box);
                }
            }
        } else if (!has_fallback && editable && is_caret_role(role)) {
            AtspiComponent *ci = atspi_accessible_get_component_iface(node);
            if (ci) {
                AtspiRect *box = atspi_component_get_extents(ci, ATSPI_COORD_TYPE_SCREEN, nullptr);
                g_object_unref(ci);
                if (box) {
                    if (box->height >= 16 && box->height <= 260 && box->width >= 120 && (box->x > 0 || box->y > 0)) {
                        int y_row = int(box->y + (box->height > 60 ? box->height - 18 : box->height / 2));
                        fb_x = int(box->x + std::min(16, std::max(8, int(box->width) / 10)));
                        fb_y = y_row;
                        has_fallback = true;
                    }
                    g_free(box);
                }
            }
        }

        const gint n_ch = std::min<gint>(48, atspi_accessible_get_child_count(node, nullptr));
        for (gint idx = 0; idx < n_ch; ++idx) {
            AtspiAccessible *ch = atspi_accessible_get_child_at_index(node, idx, nullptr);
            if (ch) queue.push_back(ch);
        }
        g_object_unref(node);
    }

    while (!queue.empty()) {
        AtspiAccessible *rem = queue.front();
        queue.pop_front();
        if (rem) g_object_unref(rem);
    }
    g_object_unref(desktop);

    if (found) return 0;
    if (has_fallback) {
        *out_x = fb_x;
        *out_y = fb_y;
        return 0;
    }
    return -1;
}

int navox_clipboard_set(const char *text) {
    if (!text) return -1;
    auto *gui_app = qobject_cast<QGuiApplication *>(QCoreApplication::instance());
    if (!gui_app) return -1;

    QString qtxt = QString::fromUtf8(text);
    int rc = -1;
    auto do_set = [&]() {
        if (QClipboard *cb = QGuiApplication::clipboard()) {
            cb->setText(qtxt, QClipboard::Clipboard);
            rc = 0;
        }
    };
    if (QThread::currentThread() == gui_app->thread()) {
        do_set();
    } else {
        QMetaObject::invokeMethod(gui_app, do_set, Qt::BlockingQueuedConnection);
    }
    return rc;
}

int navox_clipboard_get(int primary_mode, char **out_text) {
    if (!out_text) return -1;
    *out_text = nullptr;
    auto *gui_app = qobject_cast<QGuiApplication *>(QCoreApplication::instance());
    if (!gui_app) return -1;

    QString qtxt;
    int rc = -1;
    auto do_get = [&]() {
        if (QClipboard *cb = QGuiApplication::clipboard()) {
            qtxt = cb->text(primary_mode ? QClipboard::Selection : QClipboard::Clipboard);
            rc = 0;
        }
    };
    if (QThread::currentThread() == gui_app->thread()) {
        do_get();
    } else {
        QMetaObject::invokeMethod(gui_app, do_get, Qt::BlockingQueuedConnection);
    }
    if (rc != 0) return -1;

    QByteArray utf8 = qtxt.toUtf8();
    char *buf = static_cast<char *>(std::malloc(size_t(utf8.size()) + 1));
    if (!buf) return -1;
    if (utf8.size() > 0) std::memcpy(buf, utf8.constData(), size_t(utf8.size()));
    buf[utf8.size()] = '\0';
    *out_text = buf;
    return 0;
}

}  // extern "C"
