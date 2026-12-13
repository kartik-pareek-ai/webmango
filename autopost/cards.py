"""Entity clip-cards: jab narration me koi tool/site/company bole, upar card dikhta hai.

Card types (priority):
  1. card.url  -> official site ka screenshot (thum.io free, no key; mshots fallback)
  2. card.query + PEXELS_API_KEY/PIXABAY_API_KEY -> stock video clip
  3. fallback -> PIL text card (term + query)

Timing: storyboard project ke build/timeline.json se scene start/duration.
Overlay: final mp4 pe ffmpeg se top-third card, scene window me.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path

CARD_W, CARD_H = 960, 440
MAX_CARDS = 4

PEXELS_KEY = os.environ.get("PEXELS_API_KEY", "").strip()
PIXABAY_KEY = os.environ.get("PIXABAY_API_KEY", "").strip()


def _ff(args: list[str]) -> None:
    subprocess.run(["ffmpeg", "-y", *args], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _scene_times(project: Path) -> dict[str, tuple[float, float]]:
    """scene id -> (start, end) seconds, timeline.json se."""
    tl_path = project / "build" / "timeline.json"
    if not tl_path.exists():
        return {}
    tl = json.loads(tl_path.read_text(encoding="utf-8"))
    out = {}
    for row in tl.get("scenes", []):
        out[row["id"]] = (float(row["start"]), float(row["start"]) + float(row["duration"]))
    return out


def card_specs(sb: dict) -> list[dict]:
    """Storyboard scenes se card specs nikaalo (max MAX_CARDS)."""
    specs = []
    for sc in sb.get("scenes", []):
        card = sc.get("card")
        if isinstance(card, dict) and card.get("term"):
            specs.append({"scene": sc.get("id"), "term": str(card["term"])[:40],
                          "url": str(card.get("url") or "").strip(),
                          "query": str(card.get("query") or card.get("term") or "").strip()})
        if len(specs) >= MAX_CARDS:
            break
    return specs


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


def _stock_clip(query: str, dest: Path) -> bool:
    """Pexels/Pixabay se stock clip (free keys). Portrait crop ke liye best file."""
    q = urllib.parse.quote(query)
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
            hits = payload.get("videos", []) if PIXABAY_KEY and "pixabay" in url else payload.get("videos", [])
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


def _text_card(term: str, query: str, dest: Path) -> bool:
    """Fallback: PIL se clean text card (dark bg + bada term)."""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except Exception:  # noqa: BLE001
        return False
    im = Image.new("RGB", (CARD_W, CARD_H), (18, 24, 44))
    d = ImageDraw.Draw(im)
    try:
        f_big = ImageFont.truetype("arialbd.ttf", 110)
        f_small = ImageFont.truetype("arial.ttf", 44)
    except Exception:  # noqa: BLE001
        f_big = f_small = ImageFont.load_default()
    # accent bar + term
    d.rectangle([0, 0, 18, CARD_H], fill=(255, 176, 32))
    tw = d.textlength(term, font=f_big)
    d.text(((CARD_W - tw) / 2, 120), term, font=f_big, fill=(245, 245, 250))
    label = f"{query}" if query and query != term else ""
    if label:
        lw = d.textlength(label, font=f_small)
        d.text(((CARD_W - lw) / 2, 270), label, font=f_small, fill=(150, 165, 200))
    d.rectangle([60, CARD_H - 90, CARD_W - 60, CARD_H - 60], outline=(255, 176, 32), width=3)
    im.save(dest, "JPEG", quality=92)
    return True


def fetch_card_media(spec: dict, work: Path) -> tuple[Path | None, bool]:
    """spec -> (media_path, is_video). media_path None = text card bana ke path milega."""
    work.mkdir(parents=True, exist_ok=True)
    tag = spec["term"].lower().replace(" ", "_")[:24] or "card"
    if spec.get("url"):
        shot = work / f"{tag}_shot.jpg"
        if _screenshot(spec["url"], shot):
            return shot, False
    clip = work / f"{tag}_clip.mp4"
    if spec.get("query") and (PEXELS_KEY or PIXABAY_KEY) and _stock_clip(spec["query"], clip):
        return clip, True
    text = work / f"{tag}_card.jpg"
    if _text_card(spec["term"], spec.get("query", ""), text):
        return text, False
    return None, False


def _norm_still(img: Path, out: Path) -> None:
    _ff(["-i", str(img), "-vf",
         f"scale={CARD_W}:{CARD_H}:force_original_aspect_ratio=increase,crop={CARD_W}:{CARD_H},"
         "format=yuv420p", "-frames:v", "1", str(out)])


def _norm_clip(vid: Path, out: Path, dur: float) -> None:
    _ff(["-stream_loop", "-1", "-i", str(vid), "-t", f"{dur:.2f}", "-vf",
         f"scale={CARD_W}:{CARD_H}:force_original_aspect_ratio=increase,crop={CARD_W}:{CARD_H},"
         "format=yuv420p", "-an", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23", str(out)])


def overlay_cards(video: Path, sb: dict, project: Path, out: Path) -> Path | None:
    """Cards fetch + final mp4 pe overlay. Koi card nahi -> None (video waise hi use karo)."""
    specs = card_specs(sb)
    if not specs:
        return None
    times = _scene_times(project)
    work = project / "build" / "cards"
    items = []  # (norm_path, start, end)
    for spec in specs:
        if spec["scene"] not in times:
            continue
        start, end = times[spec["scene"]]
        media, is_video = fetch_card_media(spec, work)
        if not media:
            continue
        dur = max(1.5, end - start - 0.4)
        norm = work / f"{media.stem}_norm.mp4"
        try:
            if is_video:
                _norm_clip(media, norm, dur)
            else:
                _norm_still(media, norm)
        except Exception as exc:  # noqa: BLE001
            print(f"[cards] normalize failed for {spec['term']}: {exc}")
            continue
        items.append((norm, is_video, start + 0.3, end - 0.3))
        print(f"[cards] {spec['term']}: {start:.1f}s-{end:.1f}s ({'clip' if is_video else 'still'})")
    if not items:
        return None

    args = ["ffmpeg", "-y", "-i", str(video)]
    for norm, _, _, _ in items:
        args += ["-i", str(norm)]
    fc, cur = [], "[0:v]"
    total_frames = None
    for i, (_, is_video, start, end) in enumerate(items, 1):
        if is_video:
            pre = f"trim=duration={end - start:.2f},setpts=PTS-STARTPTS"
        else:
            pre = "trim=end_frame=1,setpts=PTS-STARTPTS"
        fc.append(f"[{i}:v]{pre}[cn{i}]")
        fc.append(f"{cur}[cn{i}]overlay=(W-w)/2:{int(1920 * 0.09)}:enable='between(t,{start:.2f},{end:.2f})'[v{i}]")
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
