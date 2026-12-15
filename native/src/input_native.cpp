#include "navox_native.h"

#include <fcntl.h>
#include <linux/input.h>
#include <linux/uinput.h>
#include <sys/ioctl.h>
#include <unistd.h>

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstring>
#include <mutex>
#include <random>
#include <thread>
#include <vector>

namespace {

constexpr int kAbsMax = 65535;

void sleep_ms(int ms) {
    if (ms > 0) std::this_thread::sleep_for(std::chrono::milliseconds(ms));
}

void sleep_us(int us) {
    if (us > 0) std::this_thread::sleep_for(std::chrono::microseconds(us));
}

bool emit_event(int fd, uint16_t type, uint16_t code, int32_t value) {
    struct input_event ev {};
    ev.type = type;
    ev.code = code;
    ev.value = value;
    return ::write(fd, &ev, sizeof(ev)) == ssize_t(sizeof(ev));
}

void emit_syn(int fd) {
    emit_event(fd, EV_SYN, SYN_REPORT, 0);
}

int setup_mouse_uinput() {
    int fd = ::open("/dev/uinput", O_WRONLY | O_NONBLOCK);
    if (fd < 0) return -1;

    ::ioctl(fd, UI_SET_EVBIT, EV_KEY);
    ::ioctl(fd, UI_SET_KEYBIT, BTN_LEFT);
    ::ioctl(fd, UI_SET_KEYBIT, BTN_RIGHT);
    ::ioctl(fd, UI_SET_KEYBIT, BTN_MIDDLE);

    ::ioctl(fd, UI_SET_EVBIT, EV_ABS);
    ::ioctl(fd, UI_SET_ABSBIT, ABS_X);
    ::ioctl(fd, UI_SET_ABSBIT, ABS_Y);

    ::ioctl(fd, UI_SET_EVBIT, EV_REL);
    ::ioctl(fd, UI_SET_RELBIT, REL_WHEEL);
    ::ioctl(fd, UI_SET_RELBIT, REL_HWHEEL);

    struct uinput_abs_setup abs_x {};
    abs_x.code = ABS_X;
    abs_x.absinfo.minimum = 0;
    abs_x.absinfo.maximum = kAbsMax;
    ::ioctl(fd, UI_ABS_SETUP, &abs_x);

    struct uinput_abs_setup abs_y {};
    abs_y.code = ABS_Y;
    abs_y.absinfo.minimum = 0;
    abs_y.absinfo.maximum = kAbsMax;
    ::ioctl(fd, UI_ABS_SETUP, &abs_y);

    struct uinput_setup usetup {};
    usetup.id.bustype = BUS_USB;
    usetup.id.vendor = 0x1d6b;
    usetup.id.product = 0x0101;
    std::snprintf(usetup.name, UINPUT_MAX_NAME_SIZE, "navox-native-pointer");
    if (::ioctl(fd, UI_DEV_SETUP, &usetup) < 0 || ::ioctl(fd, UI_DEV_CREATE) < 0) {
        ::close(fd);
        return -1;
    }
    sleep_ms(220);
    return fd;
}

int setup_kbd_uinput() {
    int fd = ::open("/dev/uinput", O_WRONLY | O_NONBLOCK);
    if (fd < 0) return -1;

    ::ioctl(fd, UI_SET_EVBIT, EV_KEY);
    for (int kc = KEY_ESC; kc <= KEY_PLAYPAUSE; ++kc) {
        ::ioctl(fd, UI_SET_KEYBIT, kc);
    }

    struct uinput_setup usetup {};
    usetup.id.bustype = BUS_USB;
    usetup.id.vendor = 0x1d6b;
    usetup.id.product = 0x0102;
    std::snprintf(usetup.name, UINPUT_MAX_NAME_SIZE, "navox-native-keyboard");
    if (::ioctl(fd, UI_DEV_SETUP, &usetup) < 0 || ::ioctl(fd, UI_DEV_CREATE) < 0) {
        ::close(fd);
        return -1;
    }
    sleep_ms(220);
    return fd;
}

void destroy_uinput(int &fd) {
    if (fd >= 0) {
        ::ioctl(fd, UI_DEV_DESTROY);
        ::close(fd);
        fd = -1;
    }
}

std::vector<std::pair<int, int>> build_curve(int x0, int y0, int x1, int y1) {
    const double dist = std::hypot(double(x1 - x0), double(y1 - y0));
    if (dist < 4.0) return {{x1, y1}};
    const int steps = std::clamp(int(dist / 28.0) + 12, 10, 36);

    static thread_local std::mt19937 rng{std::random_device{}()};
    std::uniform_real_distribution<double> u_arc(0.35, 0.95);
    std::uniform_int_distribution<int> u_sign(0, 1);

    const double nx = -double(y1 - y0) / dist;
    const double ny = double(x1 - x0) / dist;
    const double arc = std::min(42.0, dist * 0.08) * (u_sign(rng) ? 1.0 : -1.0) * u_arc(rng);
    const double cx = (x0 + x1) * 0.5 + nx * arc;
    const double cy = (y0 + y1) * 0.5 + ny * arc;

    std::vector<std::pair<int, int>> pts;
    pts.reserve(size_t(steps));
    for (int i = 1; i <= steps; ++i) {
        const double u = double(i) / double(steps);
        const double t = (10.0 * u * u * u) - (15.0 * u * u * u * u) + (6.0 * u * u * u * u * u);
        const double px = (1.0 - t) * (1.0 - t) * x0 + 2.0 * (1.0 - t) * t * cx + t * t * x1;
        const double py = (1.0 - t) * (1.0 - t) * y0 + 2.0 * (1.0 - t) * t * cy + t * t * y1;
        pts.emplace_back(int(std::lrint(px)), int(std::lrint(py)));
    }
    pts.back() = {x1, y1};
    return pts;
}

bool char_to_key(char c, uint16_t &code, bool &shift) {
    shift = false;
    if (c >= 'a' && c <= 'z') {
        static constexpr uint16_t map[26] = {
            KEY_A, KEY_B, KEY_C, KEY_D, KEY_E, KEY_F, KEY_G, KEY_H, KEY_I,
            KEY_J, KEY_K, KEY_L, KEY_M, KEY_N, KEY_O, KEY_P, KEY_Q, KEY_R,
            KEY_S, KEY_T, KEY_U, KEY_V, KEY_W, KEY_X, KEY_Y, KEY_Z
        };
        code = map[c - 'a'];
        return true;
    }
    if (c >= 'A' && c <= 'Z') {
        static constexpr uint16_t map[26] = {
            KEY_A, KEY_B, KEY_C, KEY_D, KEY_E, KEY_F, KEY_G, KEY_H, KEY_I,
            KEY_J, KEY_K, KEY_L, KEY_M, KEY_N, KEY_O, KEY_P, KEY_Q, KEY_R,
            KEY_S, KEY_T, KEY_U, KEY_V, KEY_W, KEY_X, KEY_Y, KEY_Z
        };
        code = map[c - 'A'];
        shift = true;
        return true;
    }
    if (c >= '1' && c <= '9') {
        code = uint16_t(KEY_1 + (c - '1'));
        return true;
    }
    switch (c) {
        case '0': code = KEY_0; return true;
        case ' ': code = KEY_SPACE; return true;
        case '\n': code = KEY_ENTER; return true;
        case '\t': code = KEY_TAB; return true;
        case '-': code = KEY_MINUS; return true;
        case '_': code = KEY_MINUS; shift = true; return true;
        case '=': code = KEY_EQUAL; return true;
        case '+': code = KEY_EQUAL; shift = true; return true;
        case '[': code = KEY_LEFTBRACE; return true;
        case '{': code = KEY_LEFTBRACE; shift = true; return true;
        case ']': code = KEY_RIGHTBRACE; return true;
        case '}': code = KEY_RIGHTBRACE; shift = true; return true;
        case '\\': code = KEY_BACKSLASH; return true;
        case '|': code = KEY_BACKSLASH; shift = true; return true;
        case ';': code = KEY_SEMICOLON; return true;
        case ':': code = KEY_SEMICOLON; shift = true; return true;
        case '\'': code = KEY_APOSTROPHE; return true;
        case '"': code = KEY_APOSTROPHE; shift = true; return true;
        case ',': code = KEY_COMMA; return true;
        case '<': code = KEY_COMMA; shift = true; return true;
        case '.': code = KEY_DOT; return true;
        case '>': code = KEY_DOT; shift = true; return true;
        case '/': code = KEY_SLASH; return true;
        case '?': code = KEY_SLASH; shift = true; return true;
        case '`': code = KEY_GRAVE; return true;
        case '~': code = KEY_GRAVE; shift = true; return true;
        case '!': code = KEY_1; shift = true; return true;
        case '@': code = KEY_2; shift = true; return true;
        case '#': code = KEY_3; shift = true; return true;
        case '$': code = KEY_4; shift = true; return true;
        case '%': code = KEY_5; shift = true; return true;
        case '^': code = KEY_6; shift = true; return true;
        case '&': code = KEY_7; shift = true; return true;
        case '*': code = KEY_8; shift = true; return true;
        case '(': code = KEY_9; shift = true; return true;
        case ')': code = KEY_0; shift = true; return true;
        default: return false;
    }
}

}  // namespace

struct NavoxInputHandle {
    int mouse_fd = -1;
    int kbd_fd = -1;
    int screen_w = 1920;
    int screen_h = 1080;
    int cur_x = 960;
    int cur_y = 540;
    std::mutex mu;

    bool ensure_mouse() {
        if (mouse_fd < 0) mouse_fd = setup_mouse_uinput();
        return mouse_fd >= 0;
    }
    bool ensure_kbd() {
        if (kbd_fd < 0) kbd_fd = setup_kbd_uinput();
        return kbd_fd >= 0;
    }
    void write_abs(int px, int py) {
        const int tx = std::clamp(px, 0, screen_w - 1);
        const int ty = std::clamp(py, 0, screen_h - 1);
        const int ax = int((double(tx) / double(std::max(1, screen_w - 1))) * kAbsMax);
        const int ay = int((double(ty) / double(std::max(1, screen_h - 1))) * kAbsMax);
        emit_event(mouse_fd, EV_ABS, ABS_X, ax);
        emit_event(mouse_fd, EV_ABS, ABS_Y, ay);
        emit_syn(mouse_fd);
        cur_x = tx;
        cur_y = ty;
    }
};

extern "C" {

NavoxInputHandle *navox_input_create(int screen_w, int screen_h) {
    auto *h = new NavoxInputHandle();
    h->screen_w = std::max(640, screen_w);
    h->screen_h = std::max(480, screen_h);
    h->cur_x = h->screen_w / 2;
    h->cur_y = h->screen_h / 2;
    return h;
}

void navox_input_destroy(NavoxInputHandle *h) {
    if (!h) return;
    destroy_uinput(h->mouse_fd);
    destroy_uinput(h->kbd_fd);
    delete h;
}

void navox_input_set_screen_size(NavoxInputHandle *h, int screen_w, int screen_h) {
    if (!h) return;
    std::lock_guard<std::mutex> lock(h->mu);
    h->screen_w = std::max(640, screen_w);
    h->screen_h = std::max(480, screen_h);
}

int navox_input_move(NavoxInputHandle *h, int x, int y, int human_like) {
    if (!h) return -1;
    std::lock_guard<std::mutex> lock(h->mu);
    if (!h->ensure_mouse()) return -2;
    const int tx = std::clamp(x, 0, h->screen_w - 1);
    const int ty = std::clamp(y, 0, h->screen_h - 1);
    if (human_like) {
        const auto pts = build_curve(h->cur_x, h->cur_y, tx, ty);
        const int step_us = std::min(14000, 220000 / std::max(1, int(pts.size())));
        for (const auto &[px, py] : pts) {
            h->write_abs(px, py);
            sleep_us(step_us);
        }
    }
    h->write_abs(tx, ty);
    return 0;
}

int navox_input_click(NavoxInputHandle *h, int btn_code, int x, int y, int double_click, int move_first) {
    if (!h) return -1;
    if (move_first) {
        const int rc = navox_input_move(h, x, y, 1);
        if (rc != 0) return rc;
        sleep_ms(90);
    }
    std::lock_guard<std::mutex> lock(h->mu);
    if (!h->ensure_mouse()) return -2;
    const int clicks = double_click ? 2 : 1;
    for (int i = 0; i < clicks; ++i) {
        emit_event(h->mouse_fd, EV_KEY, uint16_t(btn_code), 1);
        emit_syn(h->mouse_fd);
        sleep_ms(45);
        emit_event(h->mouse_fd, EV_KEY, uint16_t(btn_code), 0);
        emit_syn(h->mouse_fd);
        if (clicks == 2 && i == 0) sleep_ms(70);
    }
    return 0;
}

int navox_input_drag(NavoxInputHandle *h, int sx, int sy, int ex, int ey) {
    if (!h) return -1;
    const int rc = navox_input_move(h, sx, sy, 1);
    if (rc != 0) return rc;
    sleep_ms(60);
    std::lock_guard<std::mutex> lock(h->mu);
    if (!h->ensure_mouse()) return -2;
    emit_event(h->mouse_fd, EV_KEY, BTN_LEFT, 1);
    emit_syn(h->mouse_fd);
    sleep_ms(60);
    const auto pts = build_curve(sx, sy, ex, ey);
    for (const auto &[px, py] : pts) {
        h->write_abs(px, py);
        sleep_ms(14);
    }
    sleep_ms(40);
    emit_event(h->mouse_fd, EV_KEY, BTN_LEFT, 0);
    emit_syn(h->mouse_fd);
    return 0;
}

int navox_input_scroll(NavoxInputHandle *h, int delta, int steps) {
    if (!h) return -1;
    std::lock_guard<std::mutex> lock(h->mu);
    if (!h->ensure_mouse()) return -2;
    const int count = std::clamp(steps, 1, 30);
    for (int i = 0; i < count; ++i) {
        emit_event(h->mouse_fd, EV_REL, REL_WHEEL, delta);
        emit_syn(h->mouse_fd);
        sleep_ms(35);
    }
    return 0;
}

int navox_input_key_combo(NavoxInputHandle *h, const int *codes, int count) {
    if (!h || !codes || count <= 0) return -1;
    std::lock_guard<std::mutex> lock(h->mu);
    if (!h->ensure_kbd()) return -2;
    for (int i = 0; i < count; ++i) emit_event(h->kbd_fd, EV_KEY, uint16_t(codes[i]), 1);
    emit_syn(h->kbd_fd);
    sleep_ms(45);
    for (int i = count - 1; i >= 0; --i) emit_event(h->kbd_fd, EV_KEY, uint16_t(codes[i]), 0);
    emit_syn(h->kbd_fd);
    return 0;
}

int navox_input_type_ascii(NavoxInputHandle *h, const char *text, int press_enter) {
    if (!h || !text) return -1;
    std::lock_guard<std::mutex> lock(h->mu);
    if (!h->ensure_kbd()) return -2;
    for (const char *p = text; *p; ++p) {
        uint16_t code = 0;
        bool shift = false;
        if (!char_to_key(*p, code, shift)) return -3;
        if (shift) emit_event(h->kbd_fd, EV_KEY, KEY_LEFTSHIFT, 1);
        emit_event(h->kbd_fd, EV_KEY, code, 1);
        emit_syn(h->kbd_fd);
        emit_event(h->kbd_fd, EV_KEY, code, 0);
        if (shift) emit_event(h->kbd_fd, EV_KEY, KEY_LEFTSHIFT, 0);
        emit_syn(h->kbd_fd);
        sleep_ms(14);
    }
    if (press_enter) {
        sleep_ms(35);
        emit_event(h->kbd_fd, EV_KEY, KEY_ENTER, 1);
        emit_syn(h->kbd_fd);
        sleep_ms(30);
        emit_event(h->kbd_fd, EV_KEY, KEY_ENTER, 0);
        emit_syn(h->kbd_fd);
    }
    return 0;
}

void navox_input_get_pos(NavoxInputHandle *h, int *out_x, int *out_y) {
    if (!h) return;
    std::lock_guard<std::mutex> lock(h->mu);
    if (out_x) *out_x = h->cur_x;
    if (out_y) *out_y = h->cur_y;
}

}  // extern "C"
