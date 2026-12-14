"""Entity clip-cards: jab narration me koi tool/site/company bole, upar card dikhta hai.

Card types (priority):
  1. card.url  -> official site ka screenshot (thum.io free, no key; mshots fallback)
  2. card.query + PEXELS_API_KEY/PIXABAY_API_KEY -> stock video clip
  3. fallback -> PIL text card (term + query)

Timing: build/timeline.json ke word timestamps se — card tab aata hai jab
term actually bola jata hai (~0.4s pehle se ~1.2s baad tak), poore scene nahi.
Close-up shots pe card skip (face cover na ho).

Overlay: final mp4 pe ffmpeg se top-third card with dark label bar.
"""
from __future__ import annotations

import json
import subprocess
import time
import urllib.parse
import urllib.request
from pathlib import Path

from . import config

CARD_W, CARD_H, LABEL_H = 960, 420, 72
CARD_Y = 0.07          # frame height fraction se top offset
SKIP_SHOTS = {"close-up", "extreme-close-up"}

COVERR_KEY = config.get("COVERR_API_KEY")
PEXELS_KEY = config.get("PEXELS_API_KEY")
PIXABAY_KEY = config.get("PIXABAY_API_KEY")


def _ff(args: list[str]) -> None:
    subprocess.run(["ffmpeg", "-y", *args], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _scene_rows(project: Path) -> dict[str, dict]:
    """scene id -> timeline row (start, duration, voice_start, words)."""
    tl_path = project / "build" / "timeline.json"
    if not tl_path.exists():
        return {}
    tl = json.loads(tl_path.read_text(encoding="utf-8"))
    return {r["id"]: r for r in tl.get("scenes", [])}


def card_specs(sb: dict) -> list[dict]:
    """Storyboard scenes se card specs nikaalo (har scene ka card, close-up skip)."""
    specs = []
    for sc in sb.get("scenes", []):
        if str(sc.get("shot") or "") in SKIP_SHOTS:
            continue
        card = sc.get("card")
        if isinstance(card, dict) and card.get("term"):
            specs.append({"scene": sc.get("id"), "term": str(card["term"])[:40],
                          "shot": str(sc.get("shot") or ""),
                          "url": str(card.get("url") or "").strip(),
                          "query": str(card.get("query") or card.get("term") or "").strip()})
    return specs


def _font(size: int):
    from PIL import ImageFont
    for name in ("arialbd.ttf", "DejaVuSans-Bold.ttf", "DejaVuSans-Bold",
                 "Arial Bold", "LiberationSans-Bold.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except Exception:  # noqa: BLE001
            continue
    return ImageFont.load_default()


def _label_png(term: str, dest: Path) -> bool:
    """Card ke bottom me dark label bar with term — PIL se PNG."""
    try:
        from PIL import Image, ImageDraw
    except Exception:  # noqa: BLE001
        return False
    im = Image.new("RGBA", (CARD_W, LABEL_H), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rectangle([0, 0, CARD_W, LABEL_H], fill=(13, 18, 38, 235))
    d.rectangle([0, 0, 14, LABEL_H], fill=(255, 176, 32, 255))
    f = _font(52)
    tw = d.textlength(term, font=f)
    d.text(((CARD_W - tw) / 2 + 7, (LABEL_H - 58) // 2), term, font=f, fill=(245, 245, 250, 255))
    im.save(dest, "PNG")
    return True


def _screenshot(url: str, dest: Path) -> bool:
    """thum.io se site screenshot; fail pe WordPress mshots try."""
    candidates = [
        "https://image.thum.io/get/width/800/crop/700/" + url,
        "https://s0.wp.com/mshots/v1/" + url + "?w=800",
    ]
    for u in candidates:
        try:
            req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"})
            data = urllib.request.urlopen(req, timeout=60).read()
            if len(data) > 8000 and data[:3] == b"\xff\xd8\xff":
                dest.write_bytes(data)
                return True
        except Exception as exc:  # noqa: BLE001
            print(f"[cards] screenshot {u[:50]} failed: {exc}")
    return False


def _pick_video_file(files: list[dict]) -> str | None:
    """Pexels video_files me se ~720p+ portrait/warning chhota wala."""
    best = None
    for f in files:
        w, h = f.get("width", 0), f.get("height", 0)
        if w and h and h > w and f.get("link"):
            score = abs(w - 720)
            if best is None or score < best[0]:
                best = (score, f["link"])
    return best[1] if best else None


def _download(url: str, dest: Path, min_bytes: int = 8000, timeout: int = 60,
              image: bool = False) -> bool:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        data = urllib.request.urlopen(req, timeout=timeout).read()
        if len(data) <= min_bytes:
            return False
        if image and not (data[:3] == b"\xff\xd8\xff"          # JPEG
                          or data[:8] == b"\x89PNG\r\n\x1a\n"   # PNG
                          or data[:4] == b"RIFF" and data[8:12] == b"WEBP"):
            return False
        dest.write_bytes(data)
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"[cards] download failed {url[:60]}: {exc}")
    return False


def _stock_image(query: str, dest: Path) -> bool:
    """Stock photo: Pexels/Pixabay (keys ho to) -> Openverse -> Wikimedia -> fail."""
    q = urllib.parse.quote(query)
    if PEXELS_KEY:
        try:
            url = (f"https://api.pexels.com/v1/search?query={q}"
                   "&orientation=landscape&per_page=5")
            req = urllib.request.Request(url, headers={"Authorization": PEXELS_KEY})
            hits = json.loads(urllib.request.urlopen(req, timeout=30).read()).get("photos", [])
            for p in hits[:3]:
                src = p.get("src", {})
                for key in ("large2x", "large", "original"):
                    if src.get(key) and _download(src[key], dest, image=True):
                        return True
        except Exception as exc:  # noqa: BLE001
            print(f"[cards] pexels photo failed: {exc}")
    if PIXABAY_KEY:
        try:
            url = (f"https://pixabay.com/api/?key={PIXABAY_KEY}&q={q}"
                   "&image_type=photo&orientation=horizontal&per_page=5&safesearch=true")
            hits = json.loads(urllib.request.urlopen(url, timeout=30).read()).get("hits", [])
            for h in hits[:3]:
                if h.get("webformatURL") and _download(h["webformatURL"], dest, image=True):
                    return True
        except Exception as exc:  # noqa: BLE001
            print(f"[cards] pixabay photo failed: {exc}")
    # Openverse — free CC0/PDM photos (no key, reliable)
    for vq in _query_variants(query):
        try:
            url = (f"https://api.openverse.org/v1/images/?q={urllib.parse.quote(vq)}"
                   "&license=pdm,cc0&page_size=5&size=large")
            hits = json.loads(urllib.request.urlopen(
                urllib.request.Request(url, headers={"User-Agent": "reco-ia/1.0"}),
                timeout=30).read()).get("results", [])
            for h in hits[:4]:
                src = h.get("url") or ""
                if src and _download(src, dest, timeout=60, image=True):
                    return True
        except Exception as exc:  # noqa: BLE001
            print(f"[cards] openverse '{vq}' failed: {exc}")
    # Coverr thumbnail — video poster image (key ho to)
    if COVERR_KEY:
        for h in _coverr_search(query):
            thumb = h.get("thumbnail") or ""
            if thumb and _download(thumb, dest, image=True):
                return True
    return False


def _query_variants(query: str) -> list[str]:
    """Query ko simplify karke variants (years/numbers hatao, words kam karo)."""
    variants = [query]
    no_nums = " ".join(w for w in query.split() if not any(c.isdigit() for c in w))
    if no_nums and no_nums != query:
        variants.append(no_nums)
    words = [w for w in (no_nums or query).split() if len(w) > 2]
    for n in (4, 3, 2):
        if len(words) > n:
            variants.append(" ".join(words[:n]))
    return list(dict.fromkeys(variants))


def _coverr_search(query: str) -> list[dict]:
    """Coverr se vertical stock videos (free key, 50 req/hour demo)."""
    if not COVERR_KEY:
        return []
    url = (f"https://api.coverr.co/videos?query={urllib.parse.quote(query)}"
           "&urls=true&page_size=8")
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={
                "x-api-key": COVERR_KEY, "User-Agent": "reco-ia/1.0"})
            return json.loads(urllib.request.urlopen(req, timeout=30).read()).get("hits", [])
        except Exception as exc:  # noqa: BLE001
            print(f"[cards] coverr '{query}' attempt {attempt + 1} failed: {exc}")
            time.sleep(5 * (attempt + 1))
    return []


def _coverr_media(query: str, work: Path, tag: str) -> tuple[Path | None, bool]:
    """Coverr hit -> (clip mp4) ya (thumbnail image). Dono me se jo mile."""
    hits = _coverr_search(query)
    clip = work / f"{tag}_coverr.mp4"
    for h in hits:
        mp4 = (h.get("urls") or {}).get("mp4") or ""
        if mp4 and _download(mp4, clip, min_bytes=200000, timeout=300):
            return clip, True
    img = work / f"{tag}_coverr.jpg"
    for h in hits:
        thumb = h.get("thumbnail") or ""
        if thumb and _download(thumb, img, image=True):
            return img, False
    return None, False


def _stock_clip(query: str, dest: Path) -> bool:
    """Pexels/Pixabay/Coverr se stock clip (free keys)."""
    q = urllib.parse.quote(query)
    if COVERR_KEY:
        media, is_video = _coverr_media(query, dest.parent, dest.stem)
        if is_video and media:
            media.replace(dest)
            return True
    sources = []
    sources = []
    if PEXELS_KEY:
        sources.append((
            f"https://api.pexels.com/videos/search?query={q}&orientation=portrait&per_page=10",
            {"Authorization": PEXELS_KEY},
            lambda v: _pick_video_file(v.get("video_files", []))))
    if PIXABAY_KEY:
        sources.append((
            f"https://pixabay.com/api/videos/?key={PIXABAY_KEY}&q={q}&per_page=10&safesearch=true",
            {},
            lambda v: (v.get("videos", {}).get("large") or {}).get("url")))
    for url, headers, pick in sources:
        try:
            req = urllib.request.Request(url, headers=headers)
            payload = json.loads(urllib.request.urlopen(req, timeout=30).read())
            hits = payload.get("videos", [])
            for v in hits[:5]:
                dl = pick(v)
                if not dl:
                    continue
                req2 = urllib.request.Request(dl, headers={"User-Agent": "Mozilla/5.0"})
                data = urllib.request.urlopen(req2, timeout=120).read()
                if len(data) > 100000:
                    dest.write_bytes(data)
                    return True
        except Exception as exc:  # noqa: BLE001
            print(f"[cards] stock search failed: {exc}")
    return False


def _text_card(term: str, query: str, dest: Path) -> bool:
    """Fallback: PIL se clean text card (dark bg + bada term + label jaisa look)."""
    try:
        from PIL import Image, ImageDraw
    except Exception:  # noqa: BLE001
        return False
    im = Image.new("RGB", (CARD_W, CARD_H), (18, 24, 44))
    d = ImageDraw.Draw(im)
    d.rectangle([0, 0, 18, CARD_H], fill=(255, 176, 32))
    f_big, f_small = _font(104), _font(42)
    tw = d.textlength(term, font=f_big)
    d.text(((CARD_W - tw) / 2, 110), term, font=f_big, fill=(245, 245, 250))
    if query and query != term:
        lw = d.textlength(query, font=f_small)
        d.text(((CARD_W - lw) / 2, 255), query, font=f_small, fill=(150, 165, 200))
    im.save(dest, "JPEG", quality=92)
    return True


def fetch_card_media(spec: dict, work: Path) -> tuple[Path | None, bool]:
    """spec -> (media_path, is_video)."""
    work.mkdir(parents=True, exist_ok=True)
    tag = spec["term"].lower().replace(" ", "_")[:24] or "card"
    if spec.get("url"):
        shot = work / f"{tag}_shot.jpg"
        if _screenshot(spec["url"], shot):
            return shot, False
    query = spec.get("query") or spec["term"]
    # Coverr — pehle try: motion clip, nahi to thumbnail image (1 API call)
    media, is_video = _coverr_media(query, work, tag)
    if media:
        return media, is_video
    img = work / f"{tag}_img.jpg"
    if _stock_image(query, img):
        return img, False
    clip = work / f"{tag}_clip.mp4"
    if (PEXELS_KEY or PIXABAY_KEY) and _stock_clip(query, clip):
        return clip, True
    text = work / f"{tag}_card.jpg"
    if _text_card(spec["term"], query, text):
        return text, False
    return None, False


def _norm_card(media: Path, is_video: bool, label: Path, dur: float, out: Path) -> None:
    """Card ko CARD_W x (CARD_H+LABEL_H) video banao: crop/scale + label strip.
    Time-shift yahan NAHI — final overlay filter me hota hai (mp4 pts reset ho jata hai)."""
    ins = (["-loop", "1", "-i", str(media)] if not is_video
           else ["-stream_loop", "-1", "-i", str(media)])
    ins += ["-i", str(label)]
    vf = (
        f"[0:v]scale={CARD_W}:{CARD_H + LABEL_H}:force_original_aspect_ratio=increase,"
        f"crop={CARD_W}:{CARD_H + LABEL_H},fps=30,format=yuv420p,setsar=1[b];"
        f"[1:v]format=rgb24[lab];"
        f"[b][lab]overlay=0:{CARD_H}[v]"
    )
    _ff([*ins, "-filter_complex", vf, "-map", "[v]", "-t", f"{dur:.2f}",
         "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
         "-pix_fmt", "yuv420p", "-r", "30", str(out)])


def overlay_cards(video: Path, sb: dict, project: Path, out: Path) -> Path | None:
    """Cards fetch + final mp4 pe word-timed overlay. Koi card nahi -> None."""
    specs = card_specs(sb)
    if not specs:
        return None
    rows = _scene_rows(project)
    work = project / "build" / "cards"
    items = []  # (norm_path, start, end)
    for spec in specs:
        row = rows.get(spec["scene"])
        if not row:
            continue
        # card poore scene duration tak upar rehta hai (details ka picture)
        start = float(row["start"]) + 0.3
        end = float(row["start"]) + float(row["duration"]) - 0.3
        dur = end - start
        media, is_video = fetch_card_media(spec, work)
        if not media:
            continue
        label = work / f"{media.stem}_label.png"
        if not _label_png(spec["term"], label):
            continue
        norm = work / f"{media.stem}_norm.mp4"
        try:
            _norm_card(media, is_video, label, dur, norm)
        except Exception as exc:  # noqa: BLE001
            print(f"[cards] normalize failed for {spec['term']}: {exc}")
            continue
        items.append((norm, start, end))
        print(f"[cards] {spec['term']}: {start:.1f}s-{end:.1f}s ({'clip' if is_video else 'still'})")
    if not items:
        return None

    args = ["ffmpeg", "-y", "-i", str(video)]
    for norm, _, _ in items:
        args += ["-i", str(norm)]
    fc, cur = [], "[0:v]"
    for i, (_, start, _) in enumerate(items, 1):
        # card stream ko window ke start pe shift karo; eof_action=pass se
        # window ke baad main video clean rehta hai
        fc.append(f"[{i}:v]setpts=PTS-STARTPTS+{start:.3f}/TB[cn{i}]")
        fc.append(f"{cur}[cn{i}]overlay=(W-w)/2:H*{CARD_Y}:eof_action=pass[v{i}]")
        cur = f"[v{i}]"
    args += ["-filter_complex", ";".join(fc), "-map", cur, "-map", "0:a?",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
             "-pix_fmt", "yuv420p", "-c:a", "copy", "-movflags", "+faststart", str(out)]
    try:
        subprocess.run(args, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except subprocess.CalledProcessError as exc:
        print(f"[cards] overlay ffmpeg failed: {exc}")
        return None
    return out
