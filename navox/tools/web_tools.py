"""Web search, image search with local thumbnail download, webpage fetching, and live weather."""

from __future__ import annotations

import hashlib
import tempfile
import urllib.parse
from pathlib import Path

import requests
from bs4 import BeautifulSoup

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
    )
}


class WebTools:
    """Internet search, image search, page reader, and weather information."""

    def web_search(self, query: str, max_results: int = 5) -> dict:
        q = query.strip()
        if not q:
            return {"ok": False, "error": "Empty query"}

        for mod_name in ("ddgs", "duckduckgo_search"):
            try:
                mod = __import__(mod_name)
                DDGS = getattr(mod, "DDGS")
                with DDGS() as ddgs:
                    results = list(ddgs.text(q, max_results=max_results))
                if results:
                    return {
                        "ok": True,
                        "source": mod_name,
                        "query": q,
                        "results": [
                            {
                                "title": r.get("title", ""),
                                "url": r.get("href", r.get("url", "")),
                                "snippet": r.get("body", r.get("snippet", "")),
                            }
                            for r in results
                        ],
                    }
            except Exception:
                pass

        try:
            url = f"https://html.duckduckgo.com/html/?q={urllib.parse.quote_plus(q)}"
            resp = requests.get(url, headers=_HEADERS, timeout=10)
            resp.raise_for_status()
            soup = BeautifulSoup(resp.text, "html.parser")
            items = []
            for res in soup.select(".result")[:max_results]:
                title_el = res.select_one(".result__title a")
                snip_el = res.select_one(".result__snippet")
                if not title_el:
                    continue
                href = str(title_el.get("href", "") or "")
                if href.startswith("//"):
                    href = "https:" + href
                if "duckduckgo.com/l/?" in href:
                    parsed_qs = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
                    if parsed_qs.get("uddg"):
                        href = parsed_qs["uddg"][0]
                items.append(
                    {
                        "title": title_el.get_text(strip=True),
                        "url": href,
                        "snippet": snip_el.get_text(" ", strip=True) if snip_el else "",
                    }
                )
            return {"ok": True, "source": "ddg_html", "query": q, "results": items}
        except Exception as exc:
            return {"ok": False, "error": f"Web search failed: {exc}"}

    def image_search(self, query: str, max_results: int = 4) -> dict:
        """Search web images and cache local thumbnails so the Siri HUD can display them inline."""
        q = query.strip()
        if not q:
            return {"ok": False, "error": "Empty image query"}

        raw_images: list[dict] = []
        for mod_name in ("ddgs", "duckduckgo_search"):
            try:
                mod = __import__(mod_name)
                DDGS = getattr(mod, "DDGS")
                with DDGS() as ddgs:
                    raw_images = list(ddgs.images(q, max_results=max_results * 2))
                if raw_images:
                    break
            except Exception:
                pass

        if not raw_images:
            return {"ok": False, "error": "No image results found."}

        cache_dir = Path(tempfile.gettempdir()) / "navox_web_images"
        cache_dir.mkdir(parents=True, exist_ok=True)
        saved_items: list[dict] = []

        for item in raw_images:
            if len(saved_items) >= max_results:
                break
            img_url = str(item.get("thumbnail") or item.get("image") or "").strip()
            full_url = str(item.get("image") or img_url).strip()
            if img_url.startswith("//"):
                img_url = "https:" + img_url
            if full_url.startswith("//"):
                full_url = "https:" + full_url
            if not img_url.startswith("http"):
                continue
            try:
                r = requests.get(img_url, headers=_HEADERS, timeout=5)
                if r.status_code != 200 or len(r.content) < 400:
                    continue
                ctype = (r.headers.get("Content-Type") or "").lower()
                if "html" in ctype or "text" in ctype:
                    continue
                digest = hashlib.md5(img_url.encode("utf-8")).hexdigest()[:12]
                local_path = cache_dir / f"img_{digest}.jpg"
                local_path.write_bytes(r.content)
                saved_items.append(
                    {
                        "title": item.get("title", q),
                        "url": item.get("url", full_url),
                        "image_url": full_url,
                        "local_path": str(local_path),
                    }
                )
            except Exception:
                continue

        if not saved_items:
            return {"ok": False, "error": "Found image URLs but could not download thumbnails."}
        return {"ok": True, "query": q, "images": saved_items}

    def fetch_webpage(self, url: str, max_chars: int = 4000) -> dict:
        target = url.strip()
        if not target.startswith(("http://", "https://")):
            target = "https://" + target
        try:
            resp = requests.get(target, headers=_HEADERS, timeout=10)
            resp.raise_for_status()
            soup = BeautifulSoup(resp.text, "html.parser")
            for tag in soup(["script", "style", "noscript"]):
                tag.decompose()
            text = " ".join(soup.get_text(" ", strip=True).split())
            return {
                "ok": True,
                "url": target,
                "title": soup.title.get_text(strip=True) if soup.title else "",
                "content": text[:max_chars],
            }
        except Exception as exc:
            return {"ok": False, "error": f"Failed to fetch webpage: {exc}"}

    def get_weather(self, city: str = "Tashkent") -> dict:
        target = city.strip() or "Tashkent"
        wttr_err = ""
        try:
            url = f"https://wttr.in/{urllib.parse.quote(target)}?format=j1"
            resp = requests.get(url, headers=_HEADERS, timeout=6)
            resp.raise_for_status()
            data = resp.json()
            current = data.get("current_condition", [{}])[0]
            area = data.get("nearest_area", [{}])[0]
            area_name = (area.get("areaName") or [{}])[0].get("value", target)
            desc = (current.get("weatherDesc") or [{}])[0].get("value", "")
            return {
                "ok": True,
                "city": area_name,
                "temp_c": current.get("temp_C"),
                "feels_like_c": current.get("FeelsLikeC"),
                "humidity_pct": current.get("humidity"),
                "wind_kmph": current.get("windspeedKmph"),
                "condition": desc,
            }
        except Exception as exc:
            wttr_err = str(exc)

        # Reliable Open-Meteo fallback if wttr.in rate-limits or times out
        try:
            geo = requests.get(
                "https://geocoding-api.open-meteo.com/v1/search",
                params={"name": target, "count": 1, "format": "json"},
                headers=_HEADERS,
                timeout=6,
            )
            geo.raise_for_status()
            place = (geo.json().get("results") or [{}])[0]
            lat, lon = place.get("latitude"), place.get("longitude")
            if lat is not None and lon is not None:
                fc = requests.get(
                    "https://api.open-meteo.com/v1/forecast",
                    params={
                        "latitude": lat,
                        "longitude": lon,
                        "current": "temperature_2m,apparent_temperature,relative_humidity_2m,wind_speed_10m,weather_code",
                    },
                    headers=_HEADERS,
                    timeout=6,
                )
                fc.raise_for_status()
                cur = fc.json().get("current") or {}
                wcode = int(cur.get("weather_code") or 0)
                desc = {0: "Clear", 1: "Mainly clear", 2: "Partly cloudy", 3: "Overcast", 45: "Fog", 61: "Light rain", 63: "Rain", 71: "Snow"}.get(wcode, "Clear" if wcode < 3 else "Cloudy")
                return {
                    "ok": True,
                    "city": place.get("name") or target,
                    "temp_c": round(float(cur.get("temperature_2m") or 0)),
                    "feels_like_c": round(float(cur.get("apparent_temperature") or 0)),
                    "humidity_pct": round(float(cur.get("relative_humidity_2m") or 0)),
                    "wind_kmph": round(float(cur.get("wind_speed_10m") or 0)),
                    "condition": desc,
                }
        except Exception as exc2:
            return {"ok": False, "error": f"Weather fetch failed: {wttr_err}; fallback: {exc2}"}
        return {"ok": False, "error": f"Weather fetch failed: {wttr_err}"}
