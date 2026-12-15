"""Screen capture tool for KDE Wayland / X11 so Navox can see the laptop screen."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps

from navox.core.native_bridge import (
    capture_jpeg_native,
    capture_luma_thumb_native,
    find_text_ocr_native,
)


def _overlay_coord_grid(
    img: Image.Image,
    last_click: tuple[int, int] | None = None,
    offset_xy: tuple[int, int] = (0, 0),
    full_wh: tuple[int, int] | None = None,
    region_bounds: tuple[int, int, int, int] = (0, 0, 1000, 1000),
) -> Image.Image:
    """Draw a high-precision global 0..1000 coordinate grid (matching region_bounds on zoom) + target crosshair."""
    base = img.convert("RGBA")
    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    w, h = base.size
    rx1, ry1, rx2, ry2 = region_bounds
    span_x = max(1, rx2 - rx1)
    span_y = max(1, ry2 - ry1)
    step_inc = 25 if span_x <= 400 or span_y <= 400 else 50

    for gx in range((rx1 // step_inc) * step_inc + step_inc, rx2, step_inc):
        x = int(((gx - rx1) / float(span_x)) * w)
        is_major = gx % 100 == 0 or (span_x <= 350 and gx % 50 == 0)
        alpha = 115 if gx % 200 == 0 else (85 if is_major else 36)
        draw.line([(x, 0), (x, h)], fill=(56, 189, 248, alpha), width=1)
        if is_major:
            draw.rectangle([x + 2, 2, x + 36, 18], fill=(9, 14, 28, 210))
            draw.text((x + 4, 4), str(gx), fill=(186, 230, 253, 255))

    for gy in range((ry1 // step_inc) * step_inc + step_inc, ry2, step_inc):
        y = int(((gy - ry1) / float(span_y)) * h)
        is_major = gy % 100 == 0 or (span_y <= 350 and gy % 50 == 0)
        alpha = 115 if gy % 200 == 0 else (85 if is_major else 36)
        draw.line([(0, y), (w, y)], fill=(56, 189, 248, alpha), width=1)
        if is_major:
            draw.rectangle([2, y + 2, 36, y + 18], fill=(9, 14, 28, 210))
            draw.text((4, y + 4), str(gy), fill=(186, 230, 253, 255))

    if last_click is not None and full_wh is not None and full_wh[0] > 0 and full_wh[1] > 0:
        lx, ly = last_click
        ox, oy = offset_xy
        rel_x = int(((lx - ox) / float(full_wh[0])) * w)
        rel_y = int(((ly - oy) / float(full_wh[1])) * h)
        if 0 <= rel_x < w and 0 <= rel_y < h:
            r = 12
            draw.ellipse([rel_x - r, rel_y - r, rel_x + r, rel_y + r], outline=(244, 114, 182, 245), width=2)
            draw.line([(rel_x - 18, rel_y), (rel_x + 18, rel_y)], fill=(244, 114, 182, 245), width=2)
            draw.line([(rel_x, rel_y - 18), (rel_x, rel_y + 18)], fill=(244, 114, 182, 245), width=2)
    return Image.alpha_composite(base, overlay).convert("RGB")


class VisionTools:
    """Captures laptop screenshots and runs native C++ Tesseract OCR UI targeting on KDE Wayland."""

    def _capture_raw_png(self) -> tuple[bool, Path, str, list[str]]:
        tmp_dir = Path(tempfile.gettempdir()) / "navox_captures"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        raw_png = tmp_dir / "screen.png"
        captured = False
        method = ""
        errors: list[str] = []

        if shutil.which("spectacle"):
            try:
                proc = subprocess.run(
                    ["spectacle", "-b", "-n", "-f", "-o", str(raw_png)],
                    capture_output=True,
                    text=True,
                    timeout=8,
                )
                if proc.returncode == 0 and raw_png.exists():
                    captured = True
                    method = "spectacle"
            except Exception as exc:
                errors.append(f"spectacle: {exc}")

        if not captured and shutil.which("grim"):
            try:
                proc = subprocess.run(["grim", str(raw_png)], capture_output=True, text=True, timeout=6)
                if proc.returncode == 0 and raw_png.exists():
                    captured = True
                    method = "grim"
            except Exception as exc:
                errors.append(f"grim: {exc}")

        if not captured:
            try:
                from PySide6.QtGui import QGuiApplication

                screen = QGuiApplication.primaryScreen()
                if screen is not None:
                    pixmap = screen.grabWindow(0)
                    if not pixmap.isNull() and pixmap.save(str(raw_png), "PNG"):
                        captured = True
                        method = "qt_grab"
            except Exception as exc:
                errors.append(f"qt_grab: {exc}")

        return captured and raw_png.exists(), raw_png, method, errors

    def screen_luma_thumb(self) -> list[int] | None:
        """Capture fast 32x18 grayscale thumb bytes via native KWin ScreenShot2 (or fallback PNG)."""
        native_thumb = capture_luma_thumb_native(32, 18)
        if native_thumb is not None:
            return native_thumb
        ok_cap, raw_png, _m, _e = self._capture_raw_png()
        if not ok_cap:
            return None
        try:
            with Image.open(raw_png) as img:
                small = img.convert("L").resize((32, 18), Image.Resampling.BILINEAR)
                return list(small.getdata())
        except Exception:
            return None

    def _run_tesseract_tsv(self, img_path: Path, lang: str, ox: int, oy: int, scale: int) -> dict[tuple[str, str, str, str], list[tuple[str, int, int, int, int, float]]]:
        proc = subprocess.run(
            ["tesseract", str(img_path), "stdout", "--psm", "11", "-l", lang, "tsv"],
            capture_output=True,
            text=True,
            timeout=12,
        )
        if proc.returncode != 0:
            proc = subprocess.run(
                ["tesseract", str(img_path), "stdout", "--psm", "11", "tsv"],
                capture_output=True,
                text=True,
                timeout=12,
            )
        lines_words: dict[tuple[str, str, str, str], list[tuple[str, int, int, int, int, float]]] = {}
        for line in (proc.stdout or "").splitlines()[1:]:
            cols = line.split("\t")
            if len(cols) < 12:
                continue
            txt = cols[11].strip()
            if not txt:
                continue
            try:
                conf = float(cols[10])
                lx = ox + int(int(cols[6]) / scale)
                ly = oy + int(int(cols[7]) / scale)
                lw = max(2, int(int(cols[8]) / scale))
                lh = max(2, int(int(cols[9]) / scale))
            except Exception:
                continue
            if conf < 18:
                continue
            key = (cols[1], cols[2], cols[3], cols[4])
            lines_words.setdefault(key, []).append((txt, lx, ly, lw, lh, conf))
        return lines_words

    def find_text_on_screen(self, query: str, region: list[int] | None = None) -> dict:
        """Use native C++ ScreenShot2 + LibTesseract OCR (normal + inverted dark-button pass) to locate exact UI pixels."""
        q = (query or "").strip()
        if not q:
            return {"ok": False, "error": "Empty text query."}
        native_res = find_text_ocr_native(q, region=region)
        if native_res is not None and native_res.get("ok"):
            return native_res
        if not shutil.which("tesseract"):
            return native_res or {"ok": False, "error": "tesseract binary not found."}

        ok_cap, raw_png, method, errors = self._capture_raw_png()
        if not ok_cap:
            return {"ok": False, "error": "Screen capture failed: " + "; ".join(errors)}

        try:
            with Image.open(raw_png) as img:
                orig_w, orig_h = img.size
                ox, oy = 0, 0
                target_img = img
                if region and len(region) == 4:
                    x1, y1, x2, y2 = [max(0, min(1000, int(v))) for v in region]
                    if x2 > x1 + 20 and y2 > y1 + 20:
                        ox = int((x1 / 1000.0) * orig_w)
                        oy = int((y1 / 1000.0) * orig_h)
                        rx2 = int((x2 / 1000.0) * orig_w)
                        ry2 = int((y2 / 1000.0) * orig_h)
                        target_img = img.crop((ox, oy, rx2, ry2))
                scale = 2 if (region and len(region) == 4) else 1
                ocr_png = raw_png.parent / "ocr_probe.png"
                if scale > 1:
                    up = target_img.resize((target_img.width * scale, target_img.height * scale), Image.Resampling.LANCZOS)
                    up.save(ocr_png, format="PNG")
                elif target_img is not img:
                    target_img.save(ocr_png, format="PNG")
                else:
                    ocr_png = raw_png

                inv_png = raw_png.parent / "ocr_inv.png"
                gray = ImageOps.autocontrast(ImageOps.invert(target_img.convert("L")))
                if scale > 1:
                    gray = gray.resize((gray.width * scale, gray.height * scale), Image.Resampling.LANCZOS)
                gray.save(inv_png, format="PNG")

            has_cyrillic = any(0x0400 <= ord(ch) <= 0x04FF for ch in q)
            lang = "rus+eng" if has_cyrillic else "eng"
            q_low = q.lower()
            q_tokens = [t for t in q_low.split() if len(t) >= 2] or [q_low]

            def _score_lines(lines_words: dict[tuple[str, str, str, str], list[tuple[str, int, int, int, int, float]]]) -> list[dict]:
                found_list: list[dict] = []
                all_words: list[tuple[str, int, int, int, int, float]] = []
                for wlist in lines_words.values():
                    all_words.extend(wlist)
                    full_line = " ".join(w[0] for w in wlist)
                    full_low = full_line.lower()
                    if q_low in full_low:
                        matched_boxes = [w for w in wlist if any(tok in w[0].lower() for tok in q_tokens)] or wlist
                        x0 = min(b[1] for b in matched_boxes)
                        y0 = min(b[2] for b in matched_boxes)
                        x1 = max(b[1] + b[3] for b in matched_boxes)
                        y1 = max(b[2] + b[4] for b in matched_boxes)
                        cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
                        avg_conf = sum(b[5] for b in matched_boxes) / max(1, len(matched_boxes))
                        score = 110.0 + avg_conf + (20.0 if full_low.strip() == q_low else 0.0)
                        found_list.append(
                            {
                                "text": full_line,
                                "x": cx,
                                "y": cy,
                                "nx": round((cx / max(1, orig_w - 1)) * 1000, 1),
                                "ny": round((cy / max(1, orig_h - 1)) * 1000, 1),
                                "score": round(score, 1),
                            }
                        )
                        continue
                    # Multi-token partial hit on same line (e.g. "Accept Cookies" on "Accept All Cookies")
                    hit_boxes = [w for w in wlist if any(tok in w[0].lower() for tok in q_tokens)]
                    if len(q_tokens) >= 2 and len({tok for tok in q_tokens if any(tok in w[0].lower() for w in hit_boxes)}) >= 2:
                        x0 = min(b[1] for b in hit_boxes)
                        y0 = min(b[2] for b in hit_boxes)
                        x1 = max(b[1] + b[3] for b in hit_boxes)
                        y1 = max(b[2] + b[4] for b in hit_boxes)
                        cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
                        avg_conf = sum(b[5] for b in hit_boxes) / max(1, len(hit_boxes))
                        found_list.append(
                            {
                                "text": full_line,
                                "x": cx,
                                "y": cy,
                                "nx": round((cx / max(1, orig_w - 1)) * 1000, 1),
                                "ny": round((cy / max(1, orig_h - 1)) * 1000, 1),
                                "score": round(88.0 + avg_conf, 1),
                            }
                        )
                        continue
                    for w_txt, wx, wy, ww, wh, conf in wlist:
                        w_low = w_txt.lower()
                        if q_low in w_low or (len(q_tokens) == 1 and q_tokens[0] in w_low):
                            cx, cy = wx + ww // 2, wy + wh // 2
                            score = 65.0 + conf + (25.0 if w_low == q_low else 0.0)
                            found_list.append(
                                {
                                    "text": w_txt,
                                    "x": cx,
                                    "y": cy,
                                    "nx": round((cx / max(1, orig_w - 1)) * 1000, 1),
                                    "ny": round((cy / max(1, orig_h - 1)) * 1000, 1),
                                    "score": round(score, 1),
                                }
                            )
                # Spatial multi-line cluster match if button wraps across 2 lines
                if not found_list and len(q_tokens) >= 2:
                    anchors = [w for w in all_words if q_tokens[0] in w[0].lower()]
                    for ax, ay, aw, ah, aconf in [(w[1], w[2], w[3], w[4], w[5]) for w in anchors]:
                        nearby = [
                            w
                            for w in all_words
                            if abs(w[1] - ax) <= 180 and abs(w[2] - ay) <= 55 and any(t in w[0].lower() for t in q_tokens)
                        ]
                        distinct = {t for t in q_tokens if any(t in w[0].lower() for w in nearby)}
                        if len(distinct) >= 2:
                            x0 = min(b[1] for b in nearby)
                            y0 = min(b[2] for b in nearby)
                            x1 = max(b[1] + b[3] for b in nearby)
                            y1 = max(b[2] + b[4] for b in nearby)
                            cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
                            found_list.append(
                                {
                                    "text": " ".join(w[0] for w in nearby),
                                    "x": cx,
                                    "y": cy,
                                    "nx": round((cx / max(1, orig_w - 1)) * 1000, 1),
                                    "ny": round((cy / max(1, orig_h - 1)) * 1000, 1),
                                    "score": round(82.0 + aconf, 1),
                                }
                            )
                found_list.sort(key=lambda m: m["score"], reverse=True)
                return found_list

            matches = _score_lines(self._run_tesseract_tsv(ocr_png, lang, ox, oy, scale))
            if not matches:
                matches = _score_lines(self._run_tesseract_tsv(inv_png, lang, ox, oy, scale))

            return {
                "ok": bool(matches),
                "query": q,
                "method": method,
                "native_width": orig_w,
                "native_height": orig_h,
                "matches": matches[:6],
                "error": None if matches else f"Text '{q}' not found on screen.",
            }
        except Exception as exc:
            return {"ok": False, "error": f"OCR screen search failed: {exc}"}

    def capture_screen(
        self,
        max_width: int = 1440,
        show_grid: bool = True,
        region: list[int] | None = None,
        last_click: tuple[int, int] | None = None,
    ) -> dict:
        tmp_dir = Path(tempfile.gettempdir()) / "navox_captures"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        out_jpg = tmp_dir / "screen.jpg"

        reg_applied = None
        if region and len(region) == 4:
            x1, y1, x2, y2 = [max(0, min(1000, int(v))) for v in region]
            if x2 > x1 + 20 and y2 > y1 + 20:
                reg_applied = [x1, y1, x2, y2]

        ok_native, jpeg_bytes, orig_w, orig_h = capture_jpeg_native(
            max_width=max_width,
            show_grid=show_grid,
            region=reg_applied,
            last_click=last_click,
        )
        if ok_native and jpeg_bytes:
            try:
                out_jpg.write_bytes(jpeg_bytes)
            except Exception:
                pass
            return {
                "ok": True,
                "method": "native_screenshot2",
                "path": str(out_jpg),
                "native_width": orig_w,
                "native_height": orig_h,
                "region": reg_applied,
                "grid_space": "0..1000" if show_grid else "raw_pixels",
                "size_bytes": len(jpeg_bytes),
                "_image_bytes": jpeg_bytes,
                "_mime_type": "image/jpeg",
            }

        ok_cap, raw_png, method, errors = self._capture_raw_png()
        if not ok_cap:
            return {"ok": False, "error": "Could not capture screen: " + "; ".join(errors)}

        out_jpg = raw_png.parent / "screen.jpg"
        try:
            with Image.open(raw_png) as img:
                orig_w, orig_h = img.size
                rgb = img.convert("RGB")
                ox, oy = 0, 0
                cw, ch = orig_w, orig_h
                reg_applied = None
                reg_bounds = (0, 0, 1000, 1000)
                if region and len(region) == 4:
                    x1, y1, x2, y2 = [max(0, min(1000, int(v))) for v in region]
                    if x2 > x1 + 20 and y2 > y1 + 20:
                        ox = int((x1 / 1000.0) * orig_w)
                        oy = int((y1 / 1000.0) * orig_h)
                        rx2 = int((x2 / 1000.0) * orig_w)
                        ry2 = int((y2 / 1000.0) * orig_h)
                        rgb = rgb.crop((ox, oy, rx2, ry2))
                        cw, ch = rgb.size
                        reg_applied = [x1, y1, x2, y2]
                        reg_bounds = (x1, y1, x2, y2)
                if rgb.width > max_width:
                    ratio = max_width / float(rgb.width)
                    rgb = rgb.resize((max_width, int(rgb.height * ratio)), Image.Resampling.LANCZOS)
                elif reg_applied is not None and rgb.width < 960:
                    scale_up = min(3.0, 960.0 / max(1, rgb.width))
                    rgb = rgb.resize((int(rgb.width * scale_up), int(rgb.height * scale_up)), Image.Resampling.LANCZOS)
                if show_grid:
                    rgb = _overlay_coord_grid(
                        rgb,
                        last_click=last_click,
                        offset_xy=(ox, oy),
                        full_wh=(cw, ch),
                        region_bounds=reg_bounds,
                    )
                rgb.save(out_jpg, format="JPEG", quality=85)
            jpeg_bytes = out_jpg.read_bytes()
            return {
                "ok": True,
                "method": method,
                "path": str(out_jpg),
                "native_width": orig_w,
                "native_height": orig_h,
                "region": reg_applied,
                "grid_space": "0..1000" if show_grid else "raw_pixels",
                "size_bytes": len(jpeg_bytes),
                "_image_bytes": jpeg_bytes,
                "_mime_type": "image/jpeg",
            }
        except Exception as exc:
            return {"ok": False, "error": f"Failed to encode screenshot: {exc}"}
