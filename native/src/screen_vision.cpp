#include "navox_native.h"

#include <leptonica/allheaders.h>
#include <tesseract/baseapi.h>

#include <QBuffer>
#include <QByteArray>
#include <QColor>
#include <QDBusConnection>
#include <QDBusInterface>
#include <QDBusReply>
#include <QDBusUnixFileDescriptor>
#include <QElapsedTimer>
#include <QFont>
#include <QGuiApplication>
#include <QImage>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QPainter>
#include <QPen>

#include <algorithm>
#include <atomic>
#include <cmath>
#include <cstdlib>
#include <cstring>
#include <map>
#include <memory>
#include <mutex>
#include <set>
#include <string>
#include <tuple>
#include <unistd.h>
#include <vector>

namespace {

std::atomic<uint64_t> g_dbus_seq{0};

bool capture_workspace_raw(QImage &out_img, QString &err_msg) {
    int fds[2];
    if (::pipe(fds) != 0) {
        err_msg = "pipe() failed";
        return false;
    }

    const QString conn_name = QStringLiteral("navox_ss2_%1").arg(++g_dbus_seq);
    QDBusReply<QVariantMap> reply;
    {
        QDBusConnection bus = QDBusConnection::connectToBus(QDBusConnection::SessionBus, conn_name);
        if (!bus.isConnected()) {
            ::close(fds[0]);
            ::close(fds[1]);
            QDBusConnection::disconnectFromBus(conn_name);
            err_msg = "Session D-Bus unavailable";
            return false;
        }
        QDBusInterface iface(
            QStringLiteral("org.kde.KWin"),
            QStringLiteral("/org/kde/KWin/ScreenShot2"),
            QStringLiteral("org.kde.KWin.ScreenShot2"),
            bus
        );
        QVariantMap opts;
        opts.insert(QStringLiteral("include-cursor"), false);
        opts.insert(QStringLiteral("native-resolution"), true);
        {
            QDBusUnixFileDescriptor wfd(fds[1]);
            ::close(fds[1]);
            reply = iface.call(QStringLiteral("CaptureWorkspace"), opts, QVariant::fromValue(wfd));
        }
    }
    QDBusConnection::disconnectFromBus(conn_name);

    if (!reply.isValid()) {
        ::close(fds[0]);
        err_msg = reply.error().message();
        return false;
    }

    const QVariantMap meta = reply.value();
    const int width = meta.value(QStringLiteral("width")).toInt();
    const int height = meta.value(QStringLiteral("height")).toInt();
    const int stride = meta.value(QStringLiteral("stride")).toInt();
    const auto fmt = static_cast<QImage::Format>(meta.value(QStringLiteral("format")).toUInt());

    QByteArray raw;
    if (stride > 0 && height > 0) {
        raw.reserve(stride * height);
    }
    char buf[65536];
    ssize_t n = 0;
    while ((n = ::read(fds[0], buf, sizeof(buf))) > 0) {
        raw.append(buf, static_cast<qsizetype>(n));
    }
    ::close(fds[0]);

    if (width <= 0 || height <= 0 || stride <= 0 || raw.size() < qsizetype(stride) * height) {
        err_msg = QStringLiteral("Incomplete frame from ScreenShot2 (%1 bytes)").arg(raw.size());
        return false;
    }

    QImage view(
        reinterpret_cast<const uchar *>(raw.constData()),
        width,
        height,
        stride,
        fmt
    );
    if (view.isNull()) {
        err_msg = QStringLiteral("Unsupported QImage format %1").arg(int(fmt));
        return false;
    }
    out_img = view.convertToFormat(QImage::Format_RGB888);
    return !out_img.isNull();
}

void paint_coord_grid(
    QImage &img,
    const int *last_click2,
    int ox,
    int oy,
    int crop_w,
    int crop_h,
    int rx1,
    int ry1,
    int rx2,
    int ry2
) {
    QPainter p(&img);
    p.setRenderHint(QPainter::Antialiasing, true);
    const int w = img.width();
    const int h = img.height();
    const int span_x = std::max(1, rx2 - rx1);
    const int span_y = std::max(1, ry2 - ry1);
    const int step_inc = (span_x <= 400 || span_y <= 400) ? 25 : 50;

    const bool can_draw_text = (QGuiApplication::instance() != nullptr);
    if (can_draw_text) {
        QFont f = p.font();
        f.setPixelSize(11);
        f.setBold(true);
        p.setFont(f);
    }

    for (int gx = (rx1 / step_inc) * step_inc + step_inc; gx < rx2; gx += step_inc) {
        const int x = int((double(gx - rx1) / double(span_x)) * w);
        const bool is_major = (gx % 100 == 0) || (span_x <= 350 && gx % 50 == 0);
        const int alpha = (gx % 200 == 0) ? 120 : (is_major ? 88 : 36);
        p.setPen(QPen(QColor(56, 189, 248, alpha), 1));
        p.drawLine(x, 0, x, h);
        if (is_major && can_draw_text) {
            p.fillRect(x + 2, 2, 34, 15, QColor(9, 14, 28, 210));
            p.setPen(QColor(186, 230, 253, 255));
            p.drawText(x + 5, 13, QString::number(gx));
        }
    }

    for (int gy = (ry1 / step_inc) * step_inc + step_inc; gy < ry2; gy += step_inc) {
        const int y = int((double(gy - ry1) / double(span_y)) * h);
        const bool is_major = (gy % 100 == 0) || (span_y <= 350 && gy % 50 == 0);
        const int alpha = (gy % 200 == 0) ? 120 : (is_major ? 88 : 36);
        p.setPen(QPen(QColor(56, 189, 248, alpha), 1));
        p.drawLine(0, y, w, y);
        if (is_major && can_draw_text) {
            p.fillRect(2, y + 2, 34, 15, QColor(9, 14, 28, 210));
            p.setPen(QColor(186, 230, 253, 255));
            p.drawText(5, y + 13, QString::number(gy));
        }
    }

    if (last_click2 && crop_w > 0 && crop_h > 0) {
        const int lx = last_click2[0];
        const int ly = last_click2[1];
        if (lx >= 0 && ly >= 0) {
            const int rel_x = int((double(lx - ox) / double(crop_w)) * w);
            const int rel_y = int((double(ly - oy) / double(crop_h)) * h);
            if (rel_x >= 0 && rel_x < w && rel_y >= 0 && rel_y < h) {
                p.setPen(QPen(QColor(244, 114, 182, 245), 2));
                p.setBrush(Qt::NoBrush);
                p.drawEllipse(QPoint(rel_x, rel_y), 12, 12);
                p.drawLine(rel_x - 18, rel_y, rel_x + 18, rel_y);
                p.drawLine(rel_x, rel_y - 18, rel_x, rel_y + 18);
            }
        }
    }
}

struct OcrWord {
    QString text;
    int x = 0;
    int y = 0;
    int w = 0;
    int h = 0;
    double conf = 0.0;
};

struct OcrMatch {
    QString text;
    int x = 0;
    int y = 0;
    double nx = 0.0;
    double ny = 0.0;
    double score = 0.0;
};

Pix *qimage_gray_to_pix(const QImage &gray, bool invert_autocontrast) {
    const int w = gray.width();
    const int h = gray.height();
    Pix *pix = pixCreate(w, h, 8);
    if (!pix) return nullptr;
    l_uint32 *data = pixGetData(pix);
    const int wpl = pixGetWpl(pix);

    int min_v = 255;
    int max_v = 0;
    if (invert_autocontrast) {
        for (int y = 0; y < h; ++y) {
            const uchar *line = gray.constScanLine(y);
            for (int x = 0; x < w; ++x) {
                const int inv = 255 - int(line[x]);
                if (inv < min_v) min_v = inv;
                if (inv > max_v) max_v = inv;
            }
        }
    }
    const int span = std::max(1, max_v - min_v);

    for (int y = 0; y < h; ++y) {
        const uchar *src = gray.constScanLine(y);
        l_uint32 *dst = data + y * wpl;
        for (int x = 0; x < w; ++x) {
            int val = src[x];
            if (invert_autocontrast) {
                val = ((255 - val) - min_v) * 255 / span;
                val = std::clamp(val, 0, 255);
            }
            SET_DATA_BYTE(dst, x, val);
        }
    }
    return pix;
}

std::mutex g_ocr_mutex;
std::unique_ptr<tesseract::TessBaseAPI> g_tess_eng;
std::unique_ptr<tesseract::TessBaseAPI> g_tess_rus_eng;

tesseract::TessBaseAPI *get_tess(bool cyrillic) {
    auto &ptr = cyrillic ? g_tess_rus_eng : g_tess_eng;
    if (!ptr) {
        ptr = std::make_unique<tesseract::TessBaseAPI>();
        ptr->SetVariable("load_system_dawg", "0");
        ptr->SetVariable("load_freq_dawg", "0");
        ptr->SetVariable("tessedit_do_invert", "0");
        const char *lang = cyrillic ? "rus+eng" : "eng";
        if (ptr->Init(nullptr, lang) != 0) {
            if (!cyrillic || ptr->Init(nullptr, "eng") != 0) {
                ptr.reset();
                return nullptr;
            }
        }
        ptr->SetPageSegMode(tesseract::PSM_SPARSE_TEXT);
    }
    return ptr.get();
}

std::vector<OcrMatch> run_ocr_pass(
    tesseract::TessBaseAPI *api,
    const QImage &gray,
    bool invert,
    int ox,
    int oy,
    int scale,
    int orig_w,
    int orig_h,
    const QString &q_low,
    const QStringList &q_tokens
) {
    std::vector<OcrMatch> matches;
    Pix *pix = qimage_gray_to_pix(gray, invert);
    if (!pix) return matches;

    api->SetImage(pix);
    char *tsv_raw = api->GetTSVText(0);
    pixDestroy(&pix);
    if (!tsv_raw) {
        api->Clear();
        return matches;
    }

    const QString tsv = QString::fromUtf8(tsv_raw);
    delete[] tsv_raw;
    api->Clear();

    using LineKey = std::tuple<QString, QString, QString, QString>;
    std::map<LineKey, std::vector<OcrWord>> lines_words;

    const QStringList rows = tsv.split('\n', Qt::SkipEmptyParts);
    for (int i = 1; i < rows.size(); ++i) {
        const QStringList cols = rows[i].split('\t');
        if (cols.size() < 12) continue;
        const QString txt = cols[11].trimmed();
        if (txt.isEmpty()) continue;
        bool ok_c = false, ok_x = false, ok_y = false, ok_w = false, ok_h = false;
        const double conf = cols[10].toDouble(&ok_c);
        if (!ok_c || conf < 18.0) continue;
        const int lx = ox + cols[6].toInt(&ok_x) / scale;
        const int ly = oy + cols[7].toInt(&ok_y) / scale;
        const int lw = std::max(2, cols[8].toInt(&ok_w) / scale);
        const int lh = std::max(2, cols[9].toInt(&ok_h) / scale);
        if (!ok_x || !ok_y || !ok_w || !ok_h) continue;

        lines_words[{cols[1], cols[2], cols[3], cols[4]}].push_back({txt, lx, ly, lw, lh, conf});
    }

    auto make_match = [&](const QString &label, const std::vector<OcrWord> &boxes, double score) {
        int x0 = boxes[0].x, y0 = boxes[0].y;
        int x1 = boxes[0].x + boxes[0].w, y1 = boxes[0].y + boxes[0].h;
        for (size_t k = 1; k < boxes.size(); ++k) {
            x0 = std::min(x0, boxes[k].x);
            y0 = std::min(y0, boxes[k].y);
            x1 = std::max(x1, boxes[k].x + boxes[k].w);
            y1 = std::max(y1, boxes[k].y + boxes[k].h);
        }
        const int cx = (x0 + x1) / 2;
        const int cy = (y0 + y1) / 2;
        matches.push_back({
            label,
            cx,
            cy,
            std::round((double(cx) / std::max(1, orig_w - 1)) * 10000.0) / 10.0,
            std::round((double(cy) / std::max(1, orig_h - 1)) * 10000.0) / 10.0,
            std::round(score * 10.0) / 10.0,
        });
    };

    std::vector<OcrWord> all_words;
    for (const auto &[k, wlist] : lines_words) {
        all_words.insert(all_words.end(), wlist.begin(), wlist.end());
        QStringList parts;
        for (const auto &w : wlist) parts << w.text;
        const QString full_line = parts.join(' ');
        const QString full_low = full_line.toLower();

        if (full_low.contains(q_low)) {
            std::vector<OcrWord> mboxes;
            for (const auto &w : wlist) {
                const QString wl = w.text.toLower();
                for (const QString &tok : q_tokens) {
                    if (wl.contains(tok)) {
                        mboxes.push_back(w);
                        break;
                    }
                }
            }
            if (mboxes.empty()) mboxes = wlist;
            double avg = 0.0;
            for (const auto &b : mboxes) avg += b.conf;
            avg /= std::max<size_t>(1, mboxes.size());
            const double score = 110.0 + avg + (full_low.trimmed() == q_low ? 20.0 : 0.0);
            make_match(full_line, mboxes, score);
            continue;
        }

        std::vector<OcrWord> hit_boxes;
        std::set<QString> distinct_hits;
        for (const auto &w : wlist) {
            const QString wl = w.text.toLower();
            bool matched = false;
            for (const QString &tok : q_tokens) {
                if (wl.contains(tok)) {
                    distinct_hits.insert(tok);
                    matched = true;
                }
            }
            if (matched) hit_boxes.push_back(w);
        }
        if (q_tokens.size() >= 2 && distinct_hits.size() >= 2) {
            double avg = 0.0;
            for (const auto &b : hit_boxes) avg += b.conf;
            avg /= std::max<size_t>(1, hit_boxes.size());
            make_match(full_line, hit_boxes, 88.0 + avg);
            continue;
        }

        for (const auto &w : wlist) {
            const QString wl = w.text.toLower();
            if (wl.contains(q_low) || (q_tokens.size() == 1 && wl.contains(q_tokens[0]))) {
                const int cx = w.x + w.w / 2;
                const int cy = w.y + w.h / 2;
                const double score = 65.0 + w.conf + (wl == q_low ? 25.0 : 0.0);
                matches.push_back({
                    w.text,
                    cx,
                    cy,
                    std::round((double(cx) / std::max(1, orig_w - 1)) * 10000.0) / 10.0,
                    std::round((double(cy) / std::max(1, orig_h - 1)) * 10000.0) / 10.0,
                    std::round(score * 10.0) / 10.0,
                });
            }
        }
    }

    if (matches.empty() && q_tokens.size() >= 2) {
        for (const auto &a : all_words) {
            if (!a.text.toLower().contains(q_tokens[0])) continue;
            std::vector<OcrWord> nearby;
            std::set<QString> distinct;
            for (const auto &w : all_words) {
                if (std::abs(w.x - a.x) <= 180 && std::abs(w.y - a.y) <= 55) {
                    const QString wl = w.text.toLower();
                    bool ok = false;
                    for (const QString &tok : q_tokens) {
                        if (wl.contains(tok)) {
                            distinct.insert(tok);
                            ok = true;
                        }
                    }
                    if (ok) nearby.push_back(w);
                }
            }
            if (distinct.size() >= 2) {
                QStringList lbls;
                for (const auto &n : nearby) lbls << n.text;
                make_match(lbls.join(' '), nearby, 82.0 + a.conf);
            }
        }
    }

    std::sort(matches.begin(), matches.end(), [](const OcrMatch &a, const OcrMatch &b) {
        return a.score > b.score;
    });
    return matches;
}

}  // namespace

extern "C" {

int navox_capture_jpeg(
    int max_width,
    int show_grid,
    const int *region4,
    const int *last_click2,
    uint8_t **out_buf,
    int *out_len,
    int *out_native_w,
    int *out_native_h
) {
    if (!out_buf || !out_len || !out_native_w || !out_native_h) return -1;
    *out_buf = nullptr;
    *out_len = 0;

    QImage img;
    QString err;
    if (!capture_workspace_raw(img, err)) {
        return -2;
    }

    const int orig_w = img.width();
    const int orig_h = img.height();
    *out_native_w = orig_w;
    *out_native_h = orig_h;

    int ox = 0, oy = 0;
    int cw = orig_w, ch = orig_h;
    int rx1 = 0, ry1 = 0, rx2 = 1000, ry2 = 1000;
    bool has_region = false;

    if (region4) {
        const int x1 = std::clamp(region4[0], 0, 1000);
        const int y1 = std::clamp(region4[1], 0, 1000);
        const int x2 = std::clamp(region4[2], 0, 1000);
        const int y2 = std::clamp(region4[3], 0, 1000);
        if (x2 > x1 + 20 && y2 > y1 + 20) {
            ox = int((double(x1) / 1000.0) * orig_w);
            oy = int((double(y1) / 1000.0) * orig_h);
            const int px2 = int((double(x2) / 1000.0) * orig_w);
            const int py2 = int((double(y2) / 1000.0) * orig_h);
            img = img.copy(ox, oy, std::max(1, px2 - ox), std::max(1, py2 - oy));
            cw = img.width();
            ch = img.height();
            rx1 = x1; ry1 = y1; rx2 = x2; ry2 = y2;
            has_region = true;
        }
    }

    if (max_width > 0 && img.width() > max_width) {
        img = img.scaledToWidth(max_width, Qt::SmoothTransformation);
    } else if (has_region && img.width() < 960) {
        const double scale_up = std::min(3.0, 960.0 / std::max(1, img.width()));
        img = img.scaled(int(img.width() * scale_up), int(img.height() * scale_up), Qt::IgnoreAspectRatio, Qt::SmoothTransformation);
    }

    if (show_grid) {
        paint_coord_grid(img, last_click2, ox, oy, cw, ch, rx1, ry1, rx2, ry2);
    }

    QByteArray jpeg;
    QBuffer buffer(&jpeg);
    buffer.open(QIODevice::WriteOnly);
    if (!img.save(&buffer, "JPEG", 85)) {
        return -3;
    }

    auto *copy = static_cast<uint8_t *>(std::malloc(size_t(jpeg.size())));
    if (!copy) return -4;
    std::memcpy(copy, jpeg.constData(), size_t(jpeg.size()));
    *out_buf = copy;
    *out_len = int(jpeg.size());
    return 0;
}

int navox_capture_luma_thumb(int thumb_w, int thumb_h, uint8_t *out_bytes) {
    if (!out_bytes || thumb_w <= 0 || thumb_h <= 0) return -1;
    QImage img;
    QString err;
    if (!capture_workspace_raw(img, err)) return -2;

    QImage small = img.convertToFormat(QImage::Format_Grayscale8)
                      .scaled(thumb_w, thumb_h, Qt::IgnoreAspectRatio, Qt::FastTransformation);
    for (int y = 0; y < thumb_h; ++y) {
        std::memcpy(out_bytes + y * thumb_w, small.constScanLine(y), size_t(thumb_w));
    }
    return 0;
}

int navox_find_text_ocr_json(
    const char *query,
    const int *region4,
    char **out_json
) {
    if (!query || !out_json) return -1;
    *out_json = nullptr;
    QElapsedTimer timer;
    timer.start();

    const QString q = QString::fromUtf8(query).trimmed();
    QJsonObject res;
    if (q.isEmpty()) {
        res[QStringLiteral("ok")] = false;
        res[QStringLiteral("error")] = QStringLiteral("Empty text query.");
        const QByteArray jb = QJsonDocument(res).toJson(QJsonDocument::Compact);
        *out_json = static_cast<char *>(std::malloc(size_t(jb.size()) + 1));
        std::memcpy(*out_json, jb.constData(), size_t(jb.size()) + 1);
        return 0;
    }

    QImage img;
    QString err;
    if (!capture_workspace_raw(img, err)) {
        res[QStringLiteral("ok")] = false;
        res[QStringLiteral("error")] = QStringLiteral("ScreenShot2 failed: ") + err;
        const QByteArray jb = QJsonDocument(res).toJson(QJsonDocument::Compact);
        *out_json = static_cast<char *>(std::malloc(size_t(jb.size()) + 1));
        std::memcpy(*out_json, jb.constData(), size_t(jb.size()) + 1);
        return 0;
    }

    const int orig_w = img.width();
    const int orig_h = img.height();
    int ox = 0, oy = 0, scale = 1;
    QImage target = img;

    if (region4) {
        const int x1 = std::clamp(region4[0], 0, 1000);
        const int y1 = std::clamp(region4[1], 0, 1000);
        const int x2 = std::clamp(region4[2], 0, 1000);
        const int y2 = std::clamp(region4[3], 0, 1000);
        if (x2 > x1 + 20 && y2 > y1 + 20) {
            ox = int((double(x1) / 1000.0) * orig_w);
            oy = int((double(y1) / 1000.0) * orig_h);
            const int rx2 = int((double(x2) / 1000.0) * orig_w);
            const int ry2 = int((double(y2) / 1000.0) * orig_h);
            target = img.copy(ox, oy, std::max(1, rx2 - ox), std::max(1, ry2 - oy));
            scale = 2;
        }
    }

    QImage gray = target.convertToFormat(QImage::Format_Grayscale8);
    if (scale > 1) {
        gray = gray.scaled(gray.width() * scale, gray.height() * scale, Qt::IgnoreAspectRatio, Qt::SmoothTransformation);
    }

    bool has_cyr = false;
    for (QChar ch : q) {
        if (ch.unicode() >= 0x0400 && ch.unicode() <= 0x04FF) {
            has_cyr = true;
            break;
        }
    }

    const QString q_low = q.toLower();
    QStringList q_tokens;
    for (const QString &tok : q_low.split(' ', Qt::SkipEmptyParts)) {
        if (tok.size() >= 2) q_tokens << tok;
    }
    if (q_tokens.isEmpty()) q_tokens << q_low;

    std::vector<OcrMatch> matches;
    {
        std::lock_guard<std::mutex> lock(g_ocr_mutex);
        tesseract::TessBaseAPI *api = get_tess(has_cyr);
        if (!api) {
            res[QStringLiteral("ok")] = false;
            res[QStringLiteral("error")] = QStringLiteral("TessBaseAPI init failed.");
            const QByteArray jb = QJsonDocument(res).toJson(QJsonDocument::Compact);
            *out_json = static_cast<char *>(std::malloc(size_t(jb.size()) + 1));
            std::memcpy(*out_json, jb.constData(), size_t(jb.size()) + 1);
            return 0;
        }
        matches = run_ocr_pass(api, gray, false, ox, oy, scale, orig_w, orig_h, q_low, q_tokens);
        if (matches.empty()) {
            matches = run_ocr_pass(api, gray, true, ox, oy, scale, orig_w, orig_h, q_low, q_tokens);
        }
    }

    QJsonArray arr;
    const size_t lim = std::min<size_t>(matches.size(), 6);
    for (size_t i = 0; i < lim; ++i) {
        QJsonObject m;
        m[QStringLiteral("text")] = matches[i].text;
        m[QStringLiteral("x")] = matches[i].x;
        m[QStringLiteral("y")] = matches[i].y;
        m[QStringLiteral("nx")] = matches[i].nx;
        m[QStringLiteral("ny")] = matches[i].ny;
        m[QStringLiteral("score")] = matches[i].score;
        arr.append(m);
    }

    res[QStringLiteral("ok")] = !matches.empty();
    res[QStringLiteral("query")] = q;
    res[QStringLiteral("method")] = QStringLiteral("native_screenshot2_libtesseract");
    res[QStringLiteral("native_width")] = orig_w;
    res[QStringLiteral("native_height")] = orig_h;
    res[QStringLiteral("elapsed_ms")] = int(timer.elapsed());
    res[QStringLiteral("matches")] = arr;
    res[QStringLiteral("error")] = matches.empty() ? QJsonValue(QStringLiteral("Text '%1' not found on screen.").arg(q)) : QJsonValue(QJsonValue::Null);

    const QByteArray jb = QJsonDocument(res).toJson(QJsonDocument::Compact);
    *out_json = static_cast<char *>(std::malloc(size_t(jb.size()) + 1));
    if (!*out_json) return -3;
    std::memcpy(*out_json, jb.constData(), size_t(jb.size()) + 1);
    return 0;
}

void navox_shutdown_native(void) {
    std::lock_guard<std::mutex> lock(g_ocr_mutex);
    if (g_tess_eng) {
        g_tess_eng->End();
        g_tess_eng.reset();
    }
    if (g_tess_rus_eng) {
        g_tess_rus_eng->End();
        g_tess_rus_eng.reset();
    }
}

}  // extern "C"
