#include "navox_native.h"

#include <KWindowEffects>
#include <LayerShellQt/Window>
#include <QMargins>
#include <QRect>
#include <QRegion>
#include <QWindow>

#include <algorithm>
#include <cmath>
#include <cstdlib>

namespace {

QRegion build_rounded_region(int rx, int ry, int rw, int rh, int radius) {
    // Inset by 1px so KWin blur stays cleanly inside the translucent glass hairline rim
    const int x = rx + 1;
    const int y = ry + 1;
    const int w = rw - 2;
    const int h = rh - 2;
    if (w <= 4 || h <= 4) {
        return QRegion();
    }
    const int r = std::clamp(radius - 1, 0, std::min(w, h) / 2);
    if (r <= 1) {
        return QRegion(x, y, w, h);
    }
    QRegion reg(x, y + r, w, h - 2 * r);
    for (int row = 0; row < r; ++row) {
        const double dy = double(r) - (double(row) + 0.5);
        const double chord = std::sqrt(std::max(0.0, double(r * r) - dy * dy));
        const int inset = std::max(0, int(std::ceil(double(r) - chord)));
        const int span_w = w - 2 * inset;
        if (span_w > 0) {
            reg += QRect(x + inset, y + row, span_w, 1);
            reg += QRect(x + inset, y + h - 1 - row, span_w, 1);
        }
    }
    return reg;
}

}  // namespace

extern "C" {

void navox_free_buf(void *ptr) {
    if (ptr) {
        std::free(ptr);
    }
}

int navox_ls_configure(
    void *qwindow_ptr,
    int layer,
    int anchors,
    int left_margin,
    int top_margin,
    int right_margin,
    int bottom_margin,
    int kb_interactivity,
    int exclusive_zone,
    const char *scope
) {
    auto *win = reinterpret_cast<QWindow *>(qwindow_ptr);
    if (!win) return -1;
    auto *lw = LayerShellQt::Window::get(win);
    if (!lw) return -2;

    lw->setScope(QString::fromUtf8(scope ? scope : "navox"));
    lw->setLayer(static_cast<LayerShellQt::Window::Layer>(layer));
    lw->setAnchors(static_cast<LayerShellQt::Window::Anchors>(anchors));
    lw->setMargins(QMargins(left_margin, top_margin, right_margin, bottom_margin));
    lw->setKeyboardInteractivity(static_cast<LayerShellQt::Window::KeyboardInteractivity>(kb_interactivity));
    lw->setExclusiveZone(exclusive_zone);
    return 0;
}

int navox_ls_set_margins(void *qwindow_ptr, int left, int top, int right, int bottom) {
    auto *win = reinterpret_cast<QWindow *>(qwindow_ptr);
    if (!win) return -1;
    auto *lw = LayerShellQt::Window::get(win);
    if (!lw) return -2;
    lw->setMargins(QMargins(left, top, right, bottom));
    return 0;
}

int navox_ls_set_keyboard(void *qwindow_ptr, int kb_interactivity) {
    auto *win = reinterpret_cast<QWindow *>(qwindow_ptr);
    if (!win) return -1;
    auto *lw = LayerShellQt::Window::get(win);
    if (!lw) return -2;
    lw->setKeyboardInteractivity(static_cast<LayerShellQt::Window::KeyboardInteractivity>(kb_interactivity));
    return 0;
}

int navox_ls_set_layer(void *qwindow_ptr, int layer) {
    auto *win = reinterpret_cast<QWindow *>(qwindow_ptr);
    if (!win) return -1;
    auto *lw = LayerShellQt::Window::get(win);
    if (!lw) return -2;
    lw->setLayer(static_cast<LayerShellQt::Window::Layer>(layer));
    return 0;
}

int navox_ls_set_mask_frame(void *qwindow_ptr, int width, int height, int thickness) {
    auto *win = reinterpret_cast<QWindow *>(qwindow_ptr);
    if (!win) return -1;
    if (width <= thickness * 2 || height <= thickness * 2 || thickness <= 0) {
        win->setMask(QRegion());
        return 0;
    }
    QRegion outer(0, 0, width, height);
    QRegion inner(thickness, thickness, width - thickness * 2, height - thickness * 2);
    win->setMask(outer.subtracted(inner));
    return 0;
}

int navox_ls_set_blur(void *qwindow_ptr, int enable) {
    auto *win = reinterpret_cast<QWindow *>(qwindow_ptr);
    if (!win) return -1;
    const bool en = (enable != 0);
    KWindowEffects::enableBlurBehind(win, en);
    KWindowEffects::enableBackgroundContrast(win, en);
    return 0;
}

int navox_ls_set_rounded_blur(void *qwindow_ptr, int enable, int x, int y, int width, int height, int radius) {
    auto *win = reinterpret_cast<QWindow *>(qwindow_ptr);
    if (!win) return -1;
    const bool en = (enable != 0);
    if (!en || width <= 8 || height <= 8) {
        KWindowEffects::enableBlurBehind(win, false);
        KWindowEffects::enableBackgroundContrast(win, false);
        return 0;
    }
    const QRegion region = build_rounded_region(x, y, width, height, radius);
    KWindowEffects::enableBlurBehind(win, true, region);
    // macOS vibrancy-style subtle contrast & saturation boost behind frosted glass
    KWindowEffects::enableBackgroundContrast(win, true, 1.08, 0.88, 1.38, region);
    return 0;
}

}  // extern "C"
