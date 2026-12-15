#include "navox_native.h"

#include <QColor>
#include <QConicalGradient>
#include <QImage>
#include <QLinearGradient>
#include <QPainter>
#include <QPainterPath>
#include <QPen>
#include <QPointF>
#include <QRadialGradient>
#include <QRectF>

#include <algorithm>
#include <cmath>
#include <cstdint>

namespace {

constexpr double kPi = 3.14159265358979323846;

QColor color_from_rgb(uint32_t rgb, int alpha = 255) {
    return QColor(int((rgb >> 16) & 0xFF), int((rgb >> 8) & 0xFF), int(rgb & 0xFF), std::clamp(alpha, 0, 255));
}

}  // namespace

extern "C" {

int navox_render_aura_argb32(
    int width,
    int height,
    int thickness,
    float phase,
    float amp,
    float vis,
    int state_code,
    uint32_t c1_rgb,
    uint32_t c2_rgb,
    uint32_t c3_rgb,
    uint8_t *out_argb32,
    int out_stride
) {
    if (!out_argb32 || width < 64 || height < 64 || out_stride < width * 4) return -1;

    QImage img(out_argb32, width, height, out_stride, QImage::Format_ARGB32_Premultiplied);
    img.fill(Qt::transparent);
    if (vis <= 0.01f) return 0;

    QPainter p(&img);
    p.setRenderHint(QPainter::Antialiasing, true);

    const float clamped_amp = std::clamp(amp, 0.0f, 1.0f);
    const double breathe = 0.88 + 0.12 * std::sin((double(phase) * 1.4) * kPi / 180.0);
    double intensity = 0.64 + clamped_amp * 0.32;
    if (state_code == 2) {  // speaking
        intensity = 0.82 + clamped_amp * 0.25;
    } else if (state_code == 1) {  // listening
        intensity = 0.72 + clamped_amp * 0.30;
    } else if (state_code == 3) {  // thinking/connecting
        intensity = 0.78;
    }
    intensity = std::min(1.0, intensity * breathe) * double(vis);

    const double w = double(width);
    const double h = double(height);
    const double wash = std::min(double(std::max(32, thickness)), 36.0 + clamped_amp * 12.0);
    const QPointF center(w * 0.5, h * 0.5);

    const QColor c1 = color_from_rgb(c1_rgb);
    const QColor c2 = color_from_rgb(c2_rgb);
    const QColor c3 = color_from_rgb(c3_rgb);

    // Clip inward washes cleanly around the perimeter bezel so center pixels stay untouched
    if (thickness > 0 && width > thickness * 2 && height > thickness * 2) {
        QPainterPath frame_clip;
        frame_clip.setFillRule(Qt::OddEvenFill);
        frame_clip.addRect(0, 0, w, h);
        frame_clip.addRect(thickness, thickness, w - 2.0 * thickness, h - 2.0 * thickness);
        p.setClipPath(frame_clip);
    }

    p.setPen(Qt::NoPen);
    struct EdgeSpec {
        QRectF rect;
        QPointF p0;
        QPointF p1;
        QColor col;
    };
    const EdgeSpec edges[4] = {
        {QRectF(0, 0, w, wash), QPointF(0, 0), QPointF(0, wash), c1},
        {QRectF(0, h - wash, w, wash), QPointF(0, h), QPointF(0, h - wash), c2},
        {QRectF(0, 0, wash, h), QPointF(0, 0), QPointF(wash, 0), c3},
        {QRectF(w - wash, 0, wash, h), QPointF(w, 0), QPointF(w - wash, 0), c1},
    };
    const int a_hi = std::clamp(int(115.0 * intensity), 12, 165);
    const int a_mid = std::clamp(int(48.0 * intensity), 4, 95);
    for (const auto &es : edges) {
        QLinearGradient lg(es.p0, es.p1);
        QColor hi = es.col; hi.setAlpha(a_hi);
        QColor mid = c2; mid.setAlpha(a_mid);
        QColor zero = es.col; zero.setAlpha(0);
        lg.setColorAt(0.0, hi);
        lg.setColorAt(0.42, mid);
        lg.setColorAt(1.0, zero);
        p.setBrush(lg);
        p.drawRect(es.rect);
    }

    p.setBrush(Qt::NoBrush);
    struct RingLayer {
        double inset;
        double lw;
        int alpha_base;
        double angle;
        double radius;
    };
    const RingLayer rings[4] = {
        {1.0, 30.0 + clamped_amp * 12.0, 68, double(phase), 8.0},
        {1.0, 17.0 + clamped_amp * 7.0, 128, double(phase) * 1.04, 10.0},
        {0.8, 8.0 + clamped_amp * 3.0, 195, -double(phase) * 0.72, 12.0},
        {0.5, 3.0, 250, double(phase), 8.0},
    };
    const QRectF full_rect(0, 0, w, h);
    for (const auto &rl : rings) {
        int a = std::clamp(int(double(rl.alpha_base) * intensity), 8, 255);
        QConicalGradient cg(center, rl.angle);
        QColor k1 = c1; k1.setAlpha(a);
        QColor k2 = c2; k2.setAlpha(a);
        QColor k3 = c3; k3.setAlpha(a);
        cg.setColorAt(0.0, k1);
        cg.setColorAt(0.33, k2);
        cg.setColorAt(0.67, k3);
        cg.setColorAt(1.0, k1);
        p.setPen(QPen(cg, rl.lw));
        p.drawRoundedRect(full_rect.adjusted(rl.inset, rl.inset, -rl.inset, -rl.inset), rl.radius, rl.radius);
    }

    p.end();
    return 0;
}

int navox_render_orb_argb32(
    int width,
    int height,
    float phase,
    float amp,
    int thinking,
    uint32_t c1_rgb,
    uint32_t c2_rgb,
    uint32_t c3_rgb,
    uint8_t *out_argb32,
    int out_stride
) {
    if (!out_argb32 || width < 12 || height < 12 || out_stride < width * 4) return -1;

    QImage img(out_argb32, width, height, out_stride, QImage::Format_ARGB32_Premultiplied);
    img.fill(Qt::transparent);

    QPainter p(&img);
    p.setRenderHint(QPainter::Antialiasing, true);

    const double w = double(width);
    const double h = double(height);
    const double cx = w * 0.5;
    const double cy = h * 0.5;
    const double d_amp = std::clamp(double(amp), 0.0, 1.0);
    const double breath = 0.5 + 0.5 * std::sin(double(phase) * 1.1);
    const double core_r = std::min(w, h) * (0.31 + 0.022 * breath + 0.055 * d_amp);

    const QColor c1 = color_from_rgb(c1_rgb);
    const QColor c2 = color_from_rgb(c2_rgb);
    const QColor c3 = color_from_rgb(c3_rgb);

    // Outer ambient glow
    const double halo_r = core_r * (1.58 + 0.24 * d_amp);
    QRadialGradient halo(QPointF(cx, cy), halo_r);
    QColor g1 = c1; g1.setAlpha(int(85 + 95 * d_amp));
    QColor g2 = c2; g2.setAlpha(int(35 + 40 * breath));
    QColor g0 = c2; g0.setAlpha(0);
    halo.setColorAt(0.0, g1);
    halo.setColorAt(0.55, g2);
    halo.setColorAt(1.0, g0);
    p.setPen(Qt::NoPen);
    p.setBrush(halo);
    p.drawEllipse(QPointF(cx, cy), halo_r, halo_r);

    // Dark obsidian glass sphere
    QRadialGradient bg(QPointF(cx - core_r * 0.28, cy - core_r * 0.28), core_r * 1.35);
    bg.setColorAt(0.0, QColor(36, 46, 82, 240));
    bg.setColorAt(0.65, QColor(14, 18, 34, 246));
    bg.setColorAt(1.0, QColor(7, 9, 18, 252));
    p.setBrush(bg);
    p.drawEllipse(QPointF(cx, cy), core_r, core_r);

    // Additive rotating plasma lobes
    p.save();
    QPainterPath clip;
    clip.addEllipse(QPointF(cx, cy), core_r * 0.96, core_r * 0.96);
    p.setClipPath(clip);
    p.setCompositionMode(QPainter::CompositionMode_Plus);
    p.setPen(Qt::NoPen);

    const QColor cols[4] = {c1, c2, c3, c1};
    for (int idx = 0; idx < 4; ++idx) {
        double ang = double(phase) * (1.2 + idx * 0.35) + idx * (kPi * 0.5);
        double dist = core_r * (0.28 + 0.14 * d_amp);
        double ox = cx + std::cos(ang) * dist;
        double oy = cy + std::sin(ang) * dist;
        double rad = core_r * (0.68 + 0.18 * d_amp);
        QRadialGradient blob(QPointF(ox, oy), rad);
        QColor hi = cols[idx]; hi.setAlpha(int(175 + 75 * d_amp));
        QColor z = cols[idx]; z.setAlpha(0);
        blob.setColorAt(0.0, hi);
        blob.setColorAt(1.0, z);
        p.setBrush(blob);
        p.drawEllipse(QPointF(ox, oy), rad, rad);
    }

    // Specular highlight
    QRadialGradient spec(QPointF(cx - core_r * 0.32, cy - core_r * 0.34), core_r * 0.55);
    spec.setColorAt(0.0, QColor(255, 255, 255, 125));
    spec.setColorAt(1.0, QColor(255, 255, 255, 0));
    p.setBrush(spec);
    p.drawEllipse(QPointF(cx - core_r * 0.22, cy - core_r * 0.22), core_r * 0.45, core_r * 0.34);
    p.restore();

    // Rim ring
    QLinearGradient rim(QPointF(cx - core_r, cy - core_r), QPointF(cx + core_r, cy + core_r));
    QColor rc1 = c1; rc1.setAlpha(190);
    QColor rc2 = c2; rc2.setAlpha(190);
    rim.setColorAt(0.0, rc1);
    rim.setColorAt(1.0, rc2);
    p.setPen(QPen(rim, std::max(1.2, core_r * 0.055 + d_amp * 1.0)));
    p.setBrush(Qt::NoBrush);
    p.drawEllipse(QPointF(cx, cy), core_r, core_r);

    if (thinking) {
        double orbit_r = core_r * 1.18;
        p.setPen(QPen(QColor(251, 191, 36, 195), 2.0, Qt::SolidLine, Qt::RoundCap));
        int start_deg = int(std::fmod(double(phase) * 150.0, 360.0));
        p.drawArc(QRectF(cx - orbit_r, cy - orbit_r, orbit_r * 2.0, orbit_r * 2.0), start_deg * 16, 115 * 16);
    }

    p.end();
    return 0;
}

int navox_render_gate_card_argb32(
    int width,
    int height,
    float phase,
    uint32_t flash_rgb,
    float flash_alpha,
    uint8_t *out_argb32,
    int out_stride
) {
    if (!out_argb32 || width < 64 || height < 64 || out_stride < width * 4) return -1;

    QImage img(out_argb32, width, height, out_stride, QImage::Format_ARGB32_Premultiplied);
    img.fill(Qt::transparent);

    QPainter p(&img);
    p.setRenderHint(QPainter::Antialiasing, true);

    const QRectF outer(6.0, 6.0, double(width) - 12.0, double(height) - 12.0);

    // Lightweight multi-ring shadow (avoids slow Qt QGraphicsDropShadowEffect)
    p.setPen(Qt::NoPen);
    const struct ShadowRing {
        double pad;
        int alpha;
    } shadows[3] = {{5.0, 26}, {3.0, 50}, {1.5, 84}};
    for (const auto &s : shadows) {
        p.setBrush(QColor(3, 6, 16, s.alpha));
        p.drawRoundedRect(outer.adjusted(-s.pad, -s.pad + 2.0, s.pad, s.pad + 3.0), 25.0, 25.0);
    }

    // Translucent sapphire-indigo glass surface (lets KWin rounded vibrancy shine cleanly)
    QLinearGradient bg(outer.topLeft(), outer.bottomRight());
    bg.setColorAt(0.0, QColor(20, 30, 58, 232));
    bg.setColorAt(0.55, QColor(16, 24, 48, 236));
    bg.setColorAt(1.0, QColor(28, 22, 56, 232));
    p.setBrush(bg);
    p.drawRoundedRect(outer, 22.0, 22.0);

    // Top specular glass highlight
    QLinearGradient hl(outer.topLeft(), QPointF(outer.left(), outer.top() + 74.0));
    hl.setColorAt(0.0, QColor(255, 255, 255, 26));
    hl.setColorAt(1.0, QColor(255, 255, 255, 0));
    p.setBrush(hl);
    p.drawRoundedRect(outer, 22.0, 22.0);

    // Iridescent Aurora rim border or answer feedback flash
    p.setBrush(Qt::NoBrush);
    if (flash_alpha > 0.01f && flash_rgb != 0) {
        QColor fc = color_from_rgb(flash_rgb, int(std::clamp(flash_alpha, 0.0f, 1.0f) * 245.0f));
        p.setPen(QPen(fc, 2.6));
    } else {
        const double ox = 0.5 * outer.width() * std::cos(double(phase));
        const QPointF p0(outer.center().x() - ox, outer.top());
        const QPointF p1(outer.center().x() + ox, outer.bottom());
        QLinearGradient border_grad(p0, p1);
        border_grad.setColorAt(0.0, QColor(56, 189, 248, 225));
        border_grad.setColorAt(0.5, QColor(192, 132, 252, 225));
        border_grad.setColorAt(1.0, QColor(52, 211, 153, 225));
        p.setPen(QPen(border_grad, 2.0));
    }
    p.drawRoundedRect(outer, 22.0, 22.0);

    p.end();
    return 0;
}

}  // extern "C"
