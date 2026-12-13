#!/usr/bin/env python3
"""ANIMA - one line in, animated video out.

Commands
  styles                         list style presets
  init <dir> [--style] [--format] create a new project with a storyboard
  prompts <storyboard.yaml>      compose per-scene image/video prompts
  voice <storyboard.yaml>        generate narration + word timestamps (edge-tts)
  build <storyboard.yaml>        render the final video (scenes, camera moves, audio, captions)
  check <storyboard.yaml>        validate the storyboard and make a contact sheet

Requires: Python 3.9+, ffmpeg/ffprobe on PATH, `pip install pyyaml edge-tts`
Optional: `pip install faster-whisper` (word timings for your own voice files)
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

try:
    import yaml
except ImportError:
    sys.exit("Missing dependency: pip install pyyaml edge-tts")

SKILL_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import motion as MOTION  # code-drawn 2D animation engine
except Exception as _e:  # numpy/Pillow missing -> motion scenes fall back to placeholders
    MOTION = None
    _MOTION_ERR = _e
PRESETS = SKILL_DIR / "presets"
MEDIA_EXT_VIDEO = (".mp4", ".mov", ".webm", ".mkv", ".gif")
MEDIA_EXT_IMAGE = (".png", ".jpg", ".jpeg", ".webp")
XFADE = {"fade": "fade", "dissolve": "dissolve", "dip-black": "fadeblack",
         "dip-white": "fadewhite", "whip": "smoothleft", "slide": "slideleft",
         "zoom": "zoomin", "wipe": "wipeleft", "circle": "circleopen"}
XFADE_DUR = {"whip": 0.25, "slide": 0.3, "zoom": 0.35}
SHOT_PHRASE = {
    "extreme-wide": "extreme wide establishing shot", "wide": "wide shot",
    "medium": "medium shot", "close-up": "close-up shot",
    "extreme-close-up": "extreme close-up", "pov": "first-person POV shot",
    "over-shoulder": "over-the-shoulder shot", "top-down": "overhead top-down shot",
    "low-angle": "low-angle shot", "dutch": "dutch-angle shot", "insert": "insert detail shot",
}


# ----------------------------------------------------------------- helpers
def log(msg: str) -> None:
    print(f"[anima] {msg}", flush=True)


def load_yaml(p: Path):
    with open(p, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def need_ffmpeg() -> None:
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            sys.exit(f"{tool} not found on PATH. Install ffmpeg: https://ffmpeg.org/download.html")


def ff(args: list, cwd: Path | None = None) -> None:
    cmd = ["ffmpeg", "-hide_banner", "-v", "error", "-y", *map(str, args)]
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise RuntimeError("ffmpeg failed:\n" + " ".join(cmd) + "\n" + r.stderr[-3000:])


def probe_duration(p: Path) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                        "-of", "default=nw=1:nk=1", str(p)], capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-") or "video"


def style_preset(sid: str) -> dict:
    p = PRESETS / "styles" / f"{sid}.yaml"
    if not p.exists():
        avail = ", ".join(sorted(x.stem for x in (PRESETS / "styles").glob("*.yaml")))
        sys.exit(f"Unknown style '{sid}'. Available: {avail}")
    return load_yaml(p)


class Project:
    def __init__(self, sb_path: str):
        self.sb_path = Path(sb_path).resolve()
        if not self.sb_path.exists():
            sys.exit(f"Storyboard not found: {self.sb_path}")
        self.dir = self.sb_path.parent
        self.sb = load_yaml(self.sb_path)
        self.series, self.series_path = {}, None
        if self.sb.get("series"):
            sp = Path(self.sb["series"])
            self.series_path = sp if sp.is_absolute() else self.dir / sp
            if not self.series_path.exists():
                sys.exit(f"series file not found: {self.series_path}")
            self.series = load_yaml(self.series_path)
            for k in SERIES_KEYS:  # episode inherits the series look, voice and format
                if k in self.series and k not in self.sb:
                    self.sb[k] = self.series[k]
            own = {c.get("id") for c in (self.sb.get("characters") or [])}
            self.sb["characters"] = list(self.sb.get("characters") or []) + [
                c for c in (self.series.get("characters") or []) if c.get("id") not in own]
        self.build = self.dir / "build"
        self.out = self.dir / "out"
        formats = load_yaml(PRESETS / "formats.yaml")
        fid = self.sb.get("format", "reel-9x16")
        if fid not in formats:
            sys.exit(f"Unknown format '{fid}'. Available: {', '.join(formats)}")
        self.fmt = formats[fid]
        self.style = style_preset(self.sb.get("style", "3d-stylized-explainer"))
        self.cameras = load_yaml(PRESETS / "cameras.yaml")
        self.captions = load_yaml(PRESETS / "captions.yaml")
        self.audio = load_yaml(PRESETS / "audio.yaml")
        self.scenes = self.sb.get("scenes") or []
        if not self.scenes:
            sys.exit("Storyboard has no scenes.")
        for i, s in enumerate(self.scenes):
            s.setdefault("id", f"s{i + 1:02d}")
            if s.get("lines") and not s.get("narration"):
                s["narration"] = " ".join(x["text"] for x in scene_lines(s))
        self.chars = {c["id"]: c for c in (self.sb.get("characters") or []) if c.get("id")}

    def path(self, p: str | None) -> Path | None:
        if not p:
            return None
        q = Path(p)
        return q if q.is_absolute() else (self.dir / q)

    def media_for(self, scene: dict) -> Path | None:
        explicit = self.path(scene.get("media"))
        if explicit:
            return explicit if explicit.exists() else None
        for ext in MEDIA_EXT_VIDEO + MEDIA_EXT_IMAGE:
            p = self.dir / "media" / f"{scene['id']}{ext}"
            if p.exists():
                return p
        return None

    # ------------------------------------------------------------- voices
    def lang_cast(self) -> dict:
        cast = self.audio.get("cast") or {}
        lang = str(self.sb.get("language", "en")).lower()
        return cast.get(lang) or cast.get(lang.split("-")[0]) or cast.get("en", {})

    def narrator_voice(self) -> str:
        v = self.sb.get("voice") or {}
        if v.get("voice"):
            return v["voice"]
        lang = str(self.sb.get("language", "en")).lower()
        if not lang.startswith("en"):
            return self.lang_cast().get("female") or self.style.get("voice")
        return self.style.get("voice") or "en-US-AndrewMultilingualNeural"

    def auto_cast(self) -> dict:
        """Give every character a distinct voice in the story's language (kids higher, elders slower)."""
        if hasattr(self, "_cast"):
            return self._cast
        lc, ages = self.lang_cast(), self.audio.get("cast_age") or {}
        seen, self._cast = {}, {}
        for cid, c in self.chars.items():
            pup = c.get("puppet") or {}
            kind = pup.get("kind", "kid")
            age = "elder" if kind == "elder" else "adult" if kind == "adult" else "child"
            g = c.get("gender")
            if not g:
                fem = pup.get("dress") or pup.get("hair") in ("bob", "ponytail", "pigtails", "bun", "long") \
                    or "bow" in (pup.get("accessory") or [])
                g = "female" if fem else "male"
            if c.get("voice"):
                self._cast[cid] = (c["voice"], c.get("rate"), c.get("pitch"))
                continue
            kidvoice = age == "child" and lc.get("child")
            voice = lc.get("child") if kidvoice else (lc.get(g) or lc.get("female"))
            adj = {} if kidvoice else ages.get(age, {})
            n = seen.get((voice, age), 0)
            seen[(voice, age)] = n + 1
            pitch = int(adj.get("pitch", 0)) + (7 * ((n + 1) // 2) * (-1 if n % 2 else 1) if n else 0)
            rate = int(adj.get("rate", 0))
            self._cast[cid] = (voice, f"{rate:+d}%", f"{pitch:+d}Hz")
        return self._cast

    def voice_for(self, scene: dict, who: str | None = None) -> tuple[str, str, str]:
        v = self.sb.get("voice") or {}
        tone = (self.audio.get("tones") or {}).get(self.sb.get("tone", ""), {})
        voice = self.narrator_voice()
        rate = v.get("rate", tone.get("rate", "+0%"))
        pitch = v.get("pitch", tone.get("pitch", "+0Hz"))
        spk = who or scene.get("speaker")
        if spk and spk in self.chars and spk != "narrator":
            cv, cr, cp = self.auto_cast()[spk]
            voice = cv
            rate = cr or rate
            pitch = cp or pitch
        if not who:
            voice = scene.get("voice", voice)
            rate, pitch = scene.get("rate", rate), scene.get("pitch", pitch)
        voice = (self.audio.get("voices") or {}).get(voice, voice)  # allow aliases
        return voice, rate, pitch


SERIES_KEYS = ("style", "format", "language", "tone", "voice", "music", "captions", "caption_font", "fps")


def scene_lines(s: dict) -> list[dict]:
    """Dialogue lines: [{who, text}]; plain `narration` becomes one line by the scene speaker/narrator."""
    if s.get("lines"):
        out = []
        for ln in s["lines"]:
            if isinstance(ln, dict):
                who, text = ln.get("who", "narrator"), ln.get("text", ln.get("say", ""))
            elif ":" in str(ln):  # "papa: text" shorthand
                who, _, text = str(ln).partition(":")
            else:
                who, text = "narrator", str(ln)
            out.append({"who": str(who).strip(), "text": str(text).strip()})
        return [x for x in out if x["text"]]
    t = (s.get("narration") or "").strip()
    return [{"who": s.get("speaker") or "narrator", "text": t}] if t else []


# ----------------------------------------------------------------- styles / init
def cmd_styles(_args) -> None:
    for p in sorted((PRESETS / "styles").glob("*.yaml")):
        s = load_yaml(p)
        print(f"{s['id']:<24} {s.get('kind', ''):<3} {s.get('label', '')} - {s.get('best_for', '')}")


def cmd_init(args) -> None:
    d = Path(args.dir).resolve()
    sb_path = d / "storyboard.yaml"
    if sb_path.exists():
        sys.exit(f"{sb_path} already exists")
    st = style_preset(args.style)
    (d / "media").mkdir(parents=True, exist_ok=True)
    (d / "assets").mkdir(exist_ok=True)
    text = (SKILL_DIR / "templates" / "storyboard.yaml").read_text(encoding="utf-8")
    text = re.sub(r"^style: .*$", f"style: {args.style}   # presets/styles/*.yaml", text, flags=re.M)
    text = re.sub(r"^format: .*$", f"format: {args.format}   # presets/formats.yaml", text, flags=re.M)
    text = re.sub(r"^captions: .*$", f"captions: {st.get('caption_preset', 'word-pop')}", text, flags=re.M)
    text = re.sub(r"^  voice: en-US-AndrewMultilingualNeural.*$", f"  voice: {st.get('voice')}", text, flags=re.M)
    if args.title:
        text = re.sub(r"^title: .*$", f"title: {args.title}", text, flags=re.M)
    sb_path.write_text(text, encoding="utf-8")
    log(f"created {sb_path}")
    log("next: edit the storyboard, then run `prompts`, add media/, `voice`, `build`")


# ----------------------------------------------------------------- series memory
def cmd_series_save(args) -> None:
    """Freeze characters (with their voices), look and recurring sets into a reusable series bible."""
    pj = Project(args.storyboard)
    out = Path(args.out).resolve() if args.out else (pj.series_path or pj.dir / "series.yaml")
    old = load_yaml(out) if out.exists() else {}
    cast = pj.auto_cast()
    chars = []
    for cid, c in pj.chars.items():
        c = dict(c)
        v, r, pt = cast[cid]
        c.setdefault("voice", v)
        if r and "rate" not in c:
            c["rate"] = r
        if pt and "pitch" not in c:
            c["pitch"] = pt
        chars.append(c)
    locs, seen = dict(old.get("locations") or {}), {}
    for sc in pj.scenes:
        m = sc.get("motion") or {}
        if not m.get("background"):
            continue
        setp = {"background": m["background"], "props": [p for p in (m.get("props") or [])
                                                         if p.get("type") not in ("star_burst",)]}
        key = json.dumps(setp, sort_keys=True)
        if key in seen:
            continue
        name = m.get("location") or slug(str(m["background"].get("preset", "set")) + "-" + str(m["background"].get("time", "")) + "-" + sc["id"])
        seen[key] = name
        locs.setdefault(name, setp)
    bible = {"series": old.get("series") or pj.sb.get("series_title") or pj.sb.get("title", "My Series")}
    for k in SERIES_KEYS:
        if k in pj.sb:
            bible[k] = pj.sb[k]
    bible["characters"] = chars
    bible["locations"] = locs
    eps = list(old.get("episodes") or [])
    rel = os.path.relpath(pj.sb_path, out.parent).replace("\\", "/")
    if not any(e.get("file") == rel for e in eps):
        eps.append({"n": len(eps) + 1, "title": pj.sb.get("title", ""), "file": rel})
    bible["episodes"] = eps
    out.write_text("# ANIMA series bible: characters, voices, look and sets shared by every episode.\n"
                   "# New episode: python anima.py series new <this file> <episode-folder> --title \"...\"\n"
                   + yaml.safe_dump(bible, allow_unicode=True, sort_keys=False, width=110), encoding="utf-8")
    log(f"series bible -> {out}  ({len(chars)} characters, {len(locs)} locations, {len(eps)} episodes)")


def cmd_series_new(args) -> None:
    """Start the next episode: same cast, voices, style and sets; you only write the new story."""
    sp = Path(args.series).resolve()
    bible = load_yaml(sp)
    d = Path(args.dir).resolve()
    sb_path = d / "storyboard.yaml"
    if sb_path.exists():
        sys.exit(f"{sb_path} already exists")
    (d / "media").mkdir(parents=True, exist_ok=True)
    (d / "assets").mkdir(exist_ok=True)
    n = len(bible.get("episodes") or []) + 1
    rel = os.path.relpath(sp, d).replace("\\", "/")
    cast = [c["id"] for c in bible.get("characters") or []]
    locs = list((bible.get("locations") or {}).keys())
    loc = locs[0] if locs else None
    hero = cast[0] if cast else "hero"
    scene = {"id": "s01", "lines": [{"who": "narrator", "text": "..."}, {"who": hero, "text": "..."}]}
    if loc:
        scene["motion"] = {"location": loc, "cast": [{"id": hero, "x": 0.5}],
                           "actions": [{"who": hero, "do": "wave", "at": 0.5, "dur": 1}], "camera": "push-in"}
    sb = {"title": args.title or f"{bible.get('series', 'Episode')} - Episode {n}", "series": rel,
          "episode": n, "target_seconds": 45, "scenes": [scene]}
    head = (f"# Episode {n} of '{bible.get('series')}'. Characters, voices, style, format and sets come from the series file.\n"
            f"# Cast ids: {', '.join(cast)}\n# Saved locations (use motion: {{location: <name>}}): {', '.join(locs) or '-'}\n")
    sb_path.write_text(head + yaml.safe_dump(sb, allow_unicode=True, sort_keys=False), encoding="utf-8")
    eps = list(bible.get("episodes") or [])
    eps.append({"n": n, "title": sb["title"], "file": os.path.relpath(sb_path, sp.parent).replace("\\", "/")})
    bible["episodes"] = eps
    sp.write_text(sp.read_text(encoding="utf-8").split("series:")[0] +
                  yaml.safe_dump(bible, allow_unicode=True, sort_keys=False, width=110), encoding="utf-8")
    log(f"episode {n} -> {sb_path}")


# ----------------------------------------------------------------- prompts
def compose_prompts(pj: Project) -> list[dict]:
    st, fmt = pj.style, pj.fmt
    aspect = fmt.get("aspect", "9:16")
    if aspect in ("9:16", "4:5"):
        framing = f"vertical {aspect} composition, main subject in the upper two-thirds of the frame"
    elif aspect == "1:1":
        framing = "square 1:1 composition, subject centered"
    else:
        framing = f"widescreen {aspect} cinematic composition"
    out = []
    timeline = _load_timeline(pj)
    for s in pj.scenes:
        chars = [pj.chars[c] for c in (s.get("characters") or []) if c in pj.chars]
        desc = "; ".join(c.get("descriptor", c.get("name", c["id"])).strip() for c in chars)
        shot = SHOT_PHRASE.get(s.get("shot", ""), s.get("shot", ""))
        parts = [shot, desc, s.get("action", ""), f"in {s['setting']}" if s.get("setting") else "",
                 s.get("mood", ""), st.get("look", "").strip(), st.get("lighting", ""), framing]
        image = ", ".join(p.strip().rstrip(",") for p in parts if p and p.strip())
        cam = (pj.cameras.get(s.get("camera", "")) or {}).get("prompt", s.get("camera", ""))
        dur = timeline.get(s["id"], {}).get("duration") or s.get("duration") or _estimate(s)
        video = "; ".join(x for x in [s.get("action", ""), cam, st.get("motion", "").strip(),
                                       f"{math.ceil(dur)} seconds"] if x)
        refs = [str(pj.path(c["reference"])) for c in chars if c.get("reference")]
        out.append({"id": s["id"], "image_prompt": image, "video_prompt": video,
                    "negative": st.get("negative", ""), "reference_images": refs,
                    "duration": round(float(dur), 2), "aspect": aspect,
                    "save_as": f"media/{s['id']}.mp4  (or .png for a still)"})
    return out


def cmd_prompts(args) -> None:
    pj = Project(args.storyboard)
    pj.build.mkdir(exist_ok=True)
    items = compose_prompts(pj)
    (pj.build / "prompts.json").write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")
    md = [f"# Prompts - {pj.sb.get('title', '')}\n",
          f"Style: **{pj.style['label']}** | Format: **{pj.fmt['label']} ({pj.fmt['width']}x{pj.fmt['height']})**\n",
          "Generate a keyframe with the image prompt (attach reference images), then animate it with the video prompt.\n"]
    for it in items:
        md += [f"\n## {it['id']}  ({it['duration']}s)\n",
               f"**Image prompt**\n```\n{it['image_prompt']}\n```",
               f"**Video prompt**\n```\n{it['video_prompt']}\n```",
               f"**Negative:** {it['negative']}  ",
               f"**References:** {', '.join(it['reference_images']) or '-'}  ",
               f"**Save as:** `{it['save_as']}`\n"]
    (pj.build / "prompts.md").write_text("\n".join(md), encoding="utf-8")
    log(f"wrote {pj.build / 'prompts.md'} and prompts.json ({len(items)} scenes)")


# ----------------------------------------------------------------- voice
def _estimate(s: dict) -> float:
    n = len((s.get("narration") or "").split())
    return max(2.0, n / 2.6 + 0.3) if n else 2.5


def _tts_with_retry(text, voice, rate, pitch, mp3: Path) -> list[dict]:
    """The free edge-tts service drops connections now and then: retry with backoff,
    falling back to sentence mode (fallback timings come from whisper / even split)."""
    import time
    last = None
    for attempt in range(6):
        try:
            return asyncio.run(_edge_tts(text, voice, rate, pitch, mp3, words=attempt < 4))
        except Exception as e:  # network / service hiccup
            last = e
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"edge-tts failed for voice {voice}: {last}\n"
                       "Try again, pick another voice, or set voice.engine: none and provide audio: files.")


async def _edge_tts(text, voice, rate, pitch, out_mp3: Path, words: bool = True) -> list[dict]:
    import edge_tts
    comm = None
    if words:
        try:
            comm = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch, boundary="WordBoundary")
        except TypeError:  # edge-tts < 7 always sends WordBoundary
            pass
    if comm is None:
        comm = edge_tts.Communicate(text, voice, rate=rate, pitch=pitch)
    found = []
    with open(out_mp3, "wb") as f:
        async for ch in comm.stream():
            if ch["type"] == "audio":
                f.write(ch["data"])
            elif ch["type"] == "WordBoundary":
                st = ch["offset"] / 1e7
                found.append({"word": ch["text"], "start": st, "end": st + ch["duration"] / 1e7})
    return found


def _whisper_words(audio: Path) -> list[dict] | None:
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        return None
    try:
        model = WhisperModel("base", compute_type="int8")
        segs, _ = model.transcribe(str(audio), word_timestamps=True)
        return [{"word": w.word.strip(), "start": w.start, "end": w.end}
                for seg in segs for w in (seg.words or [])] or None
    except Exception as e:  # broken/old install -> fall back to even timing
        log(f"faster-whisper unavailable ({type(e).__name__}); using estimated word timings")
        return None


def _even_words(text: str, dur: float) -> list[dict]:
    toks = text.split()
    if not toks:
        return []
    total = sum(len(t) + 2 for t in toks)
    t, out = 0.05, []
    span = max(0.1, dur - 0.1)
    for tok in toks:
        d = span * (len(tok) + 2) / total
        out.append({"word": tok, "start": t, "end": t + d})
        t += d
    return out


def _align_to_script(words: list[dict], text: str) -> list[dict]:
    """edge-tts drops punctuation; restore it from the script for nicer captions."""
    toks = text.split()
    if len(toks) != len(words):
        return words
    return [dict(w, word=t) for w, t in zip(words, toks)]


def _silences(path: Path) -> list[tuple[float, float]]:
    r = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(path), "-af", "silencedetect=noise=-32dB:d=0.2",
                        "-f", "null", "-"], capture_output=True, text=True, encoding="utf-8", errors="replace")
    st = [float(x) for x in re.findall(r"silence_start: (-?[\d.]+)", r.stderr)]
    en = [float(x) for x in re.findall(r"silence_end: ([\d.]+)", r.stderr)]
    return list(zip(st, en))


def align_voiceover(pj: Project, vo: Path) -> dict:
    """Split ONE uploaded voiceover (any language) into scene spans + caption word timings.
    Uses faster-whisper words when available, else pauses (silencedetect) + script length."""
    dur = probe_duration(vo)
    texts = [(s.get("narration") or "").strip() for s in pj.scenes]
    weights = [max(1, len(t)) for t in texts]
    sil = _silences(vo)
    sp_a = sil[0][1] if sil and sil[0][0] <= 0.05 else 0.0
    sp_b = sil[-1][0] if sil and sil[-1][1] >= dur - 0.08 else dur
    mids = [(a + b) / 2 for a, b in sil if a > sp_a + 0.1 and b < sp_b - 0.1]
    wwords = _whisper_words(vo)
    nscript = sum(len(t.split()) for t in texts)
    bounds = []
    if wwords and nscript and abs(len(wwords) - nscript) <= max(3, 0.15 * nscript):
        k = 0
        for t in texts[:-1]:
            k += len(t.split())
            k2 = min(k, len(wwords) - 1)
            bounds.append((wwords[k2 - 1]["end"] + wwords[k2]["start"]) / 2)
        src = "whisper"
    else:
        total, cum, targets = sum(weights), 0, []
        for w in weights[:-1]:
            cum += w
            targets.append(sp_a + (sp_b - sp_a) * cum / total)
        gaps = [((a + b) / 2, b - a) for a, b in sil if a > sp_a + 0.1 and b < sp_b - 0.1]
        k, m = len(targets), len(gaps)
        if k and m >= k:
            # pick k pauses in order: prefer LONG pauses (scene breaks) near the expected positions
            span = max(1.0, sp_b - sp_a)
            score = [[g[1] * 6 - abs(g[0] - tg) / span * 12 for g in gaps] for tg in targets]
            NEG = -1e9
            dp = [[NEG] * m for _ in range(k)]
            bk = [[-1] * m for _ in range(k)]
            for j in range(m):
                dp[0][j] = score[0][j]
            for i in range(1, k):
                best, bj = NEG, -1
                for j in range(m):
                    if j - 1 >= 0 and dp[i - 1][j - 1] > best:
                        best, bj = dp[i - 1][j - 1], j - 1
                    if bj >= 0:
                        dp[i][j], bk[i][j] = best + score[i][j], bj
            j = max(range(m), key=lambda x: dp[k - 1][x])
            picks = []
            for i in range(k - 1, -1, -1):
                picks.append(gaps[j][0])
                j = bk[i][j]
            bounds = picks[::-1]
        else:
            bounds = targets
        src = "pauses"
    edges = [0.0] + bounds + [dur]
    spans = []
    for i, s in enumerate(pj.scenes):
        a, b = edges[i], edges[i + 1]
        if wwords and src == "whisper":
            words = [dict(w, start=w["start"] - a, end=w["end"] - a) for w in wwords if a <= (w["start"] + w["end"]) / 2 < b]
            words = _align_to_script(words, texts[i])
        else:
            qa, qb = a, b
            for x, y in sil:
                if x <= qa <= y:
                    qa = y
                if x <= qb <= y:
                    qb = x
            words = [dict(w, start=w["start"] + (qa - a), end=w["end"] + (qa - a)) for w in _even_words(texts[i], max(0.3, qb - qa))]
        spans.append({"id": s["id"], "start": round(a, 3), "end": round(b, 3), "words": words})
    meta = {"file": str(vo), "duration": dur, "spans": spans, "source": src}
    (pj.build / "voice").mkdir(parents=True, exist_ok=True)
    (pj.build / "voice" / "voiceover.json").write_text(json.dumps(meta, indent=1, ensure_ascii=False), encoding="utf-8")
    log(f"voiceover aligned to {len(spans)} scenes ({src}), {dur:.1f}s")
    return meta


def cmd_voice(args, pj: Project | None = None) -> None:
    pj = pj or Project(args.storyboard)
    vdir = pj.build / "voice"
    vdir.mkdir(parents=True, exist_ok=True)
    vo = pj.path(pj.sb.get("voiceover"))
    if vo:
        if not vo.exists():
            sys.exit(f"voiceover file not found: {vo}")
        align_voiceover(pj, vo)
        return
    engine = (pj.sb.get("voice") or {}).get("engine", "edge-tts")
    for s in pj.scenes:
        text = (s.get("narration") or "").strip()
        meta_p = vdir / f"{s['id']}.json"
        own = pj.path(s.get("audio"))
        if own:
            if not own.exists():
                sys.exit(f"{s['id']}: audio file not found: {own}")
            dur = probe_duration(own)
            words = _whisper_words(own) or _even_words(text, dur)
            meta = {"file": str(own), "duration": dur, "words": words, "text": text, "source": "user"}
            meta_p.write_text(json.dumps(meta, indent=1, ensure_ascii=False), encoding="utf-8")
            continue
        if not text or engine == "none":
            meta_p.unlink(missing_ok=True)
            continue
        lines = scene_lines(s)
        multi = bool(s.get("lines"))
        casted = [dict(ln, voice=pj.voice_for(s, ln["who"] if multi else None)) for ln in lines]
        voice, rate, pitch = casted[0]["voice"]
        key = {"text": text, "voice": voice, "rate": rate, "pitch": pitch,
               "lines": [[c["who"], c["text"], list(c["voice"])] for c in casted]}
        mp3 = vdir / f"{s['id']}.mp3"
        if meta_p.exists() and mp3.exists():
            old = json.loads(meta_p.read_text(encoding="utf-8"))
            if all(old.get(k) == v for k, v in key.items()):
                continue
        try:
            import edge_tts  # noqa: F401
        except ImportError:
            sys.exit("edge-tts not installed: pip install edge-tts   (or set voice.engine: none and provide audio:)")
        gap = float(pj.sb.get("line_gap", 0.18))
        words, segs, parts, t0 = [], [], [], 0.0
        for k, c in enumerate(casted):
            v_, r_, p_ = c["voice"]
            part = mp3 if len(casted) == 1 else vdir / f"{s['id']}_{k}.mp3"
            tag = "" if len(casted) == 1 else f".{k}"
            log(f"voice {s['id']}{tag} {c['who']} ({v_} {r_} {p_}) ...")
            w = _tts_with_retry(c["text"], v_, r_, p_, part)
            d = probe_duration(part)
            if not w:
                w = _whisper_words(part) or _even_words(c["text"], d)
            w = _align_to_script(w, c["text"])
            words += [dict(x, start=x["start"] + t0, end=x["end"] + t0) for x in w]
            segs.append({"who": c["who"], "start": round(t0, 3), "end": round(t0 + d, 3)})
            parts.append(part)
            t0 += d + gap
        if len(parts) > 1:
            ins = []
            for part in parts:
                ins += ["-i", part]
            fc = "".join(f"[{i}:a]aresample=24000,aformat=channel_layouts=mono,apad=pad_dur={gap}[a{i}];"
                         for i in range(len(parts)))
            fc += "".join(f"[a{i}]" for i in range(len(parts))) + f"concat=n={len(parts)}:v=0:a=1[out]"
            ff([*ins, "-filter_complex", fc, "-map", "[out]", "-c:a", "libmp3lame", "-q:a", "3", mp3])
        dur = probe_duration(mp3)
        meta = dict(key, file=str(mp3), duration=dur, words=words, segments=segs, source="edge-tts")
        meta_p.write_text(json.dumps(meta, indent=1, ensure_ascii=False), encoding="utf-8")
    log("voice ready")


def _voice_meta(pj: Project, sid: str) -> dict | None:
    p = pj.build / "voice" / f"{sid}.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


# ----------------------------------------------------------------- timeline
def _load_timeline(pj: Project) -> dict:
    p = pj.build / "timeline.json"
    if not p.exists():
        return {}
    return {x["id"]: x for x in json.loads(p.read_text(encoding="utf-8"))["scenes"]}


def make_timeline(pj: Project) -> dict:
    vo_meta = pj.build / "voice" / "voiceover.json"
    if pj.sb.get("voiceover") and vo_meta.exists():
        meta = json.loads(vo_meta.read_text(encoding="utf-8"))
        rows = []
        for i, sp in enumerate(meta["spans"]):
            end = sp["end"] + (float(pj.sb.get("tail", 0.4)) if i == len(meta["spans"]) - 1 else 0)
            rows.append({"id": sp["id"], "start": sp["start"], "duration": round(end - sp["start"], 3), "overlap_in": 0.0,
                         "voice": None, "voice_start": sp["start"], "words": sp["words"]})
        tl = {"total": round(rows[-1]["start"] + rows[-1]["duration"], 3), "scenes": rows, "voiceover": meta["file"]}
        (pj.build / "timeline.json").write_text(json.dumps(tl, indent=1, ensure_ascii=False), encoding="utf-8")
        return tl
    pad = float(pj.sb.get("pad", 0.25))
    n = len(pj.scenes)
    ov = [0.0] * n
    for i in range(1, n):
        tr = pj.scenes[i].get("transition", "cut")
        if tr in XFADE:
            ov[i] = XFADE_DUR.get(tr, 0.4)
    rows, t = [], 0.0
    for i, s in enumerate(pj.scenes):
        vm = _voice_meta(pj, s["id"])
        vdur = vm["duration"] if vm else 0.0
        if s.get("duration"):
            dur = float(s["duration"])
        elif vm:
            dur = vdur + pad
        else:
            dur = _estimate(s)
        dur = max(dur, 1.2)
        nxt = ov[i + 1] if i + 1 < n else 0.0
        dur += nxt  # leave room for the next scene's transition overlap
        if i == n - 1:
            dur += float(pj.sb.get("tail", 0.4))
        start = 0.0 if i == 0 else t - ov[i]
        rows.append({"id": s["id"], "start": round(start, 3), "duration": round(dur, 3),
                     "overlap_in": ov[i], "voice": vm["file"] if vm else None,
                     "voice_start": round(start + (0.05 if vm else 0), 3),
                     "words": vm["words"] if vm else [],
                     "segments": vm.get("segments", []) if vm else []})
        t = start + dur
    tl = {"total": round(t, 3), "scenes": rows}
    pj.build.mkdir(exist_ok=True)
    (pj.build / "timeline.json").write_text(json.dumps(tl, indent=1, ensure_ascii=False), encoding="utf-8")
    return tl


# ----------------------------------------------------------------- scene render
def _ease(kind: str) -> str:
    p = "(on/N)"
    return {"linear": p, "in": f"{p}*{p}", "out": f"(1-(1-{p})*(1-{p}))"}.get(kind, f"{p}*{p}*(3-2*{p})")


def render_scene(pj: Project, s: dict, dur: float, out: Path, W: int, H: int, fps: int, fast: bool,
                 row: dict | None = None, voiceover: str | None = None) -> str:
    media = pj.media_for(s)
    if s.get("motion") and not media:
        if MOTION is None:
            log(f"warning: motion engine unavailable ({_MOTION_ERR}); pip install numpy pillow")
        else:
            puppets = {c["id"]: c.get("puppet") for c in pj.chars.values() if c.get("puppet")}
            for c in pj.chars.values():
                if c.get("sprite") and c["id"] not in puppets:
                    puppets[c["id"]] = {"sprite": str(pj.path(c["sprite"]))}
            spec = dict(s["motion"])
            loc = (pj.series.get("locations") or {}).get(spec.get("location")) if spec.get("location") else None
            if loc:  # reuse a saved set: same background + props in every episode
                spec = {**loc, **{k: v for k, v in spec.items() if k != "location"}}
                if isinstance(loc.get("background"), dict) and isinstance(s["motion"].get("background"), dict):
                    spec["background"] = {**loc["background"], **s["motion"]["background"]}
                if "props" in loc and "props" in s["motion"]:
                    spec["props"] = list(loc["props"]) + list(s["motion"]["props"])
            if s.get("speaker") and "speaker" not in spec:
                spec["speaker"] = s["speaker"]
            if "camera" not in spec and s.get("camera"):
                spec["camera"] = s["camera"]
            lead0 = max(0.0, row["voice_start"] - row["start"]) if row else 0.0
            segs = [g for g in (row or {}).get("segments", []) if g["who"] != "narrator"]
            if segs:  # lip-sync exactly the character who says each line
                spec["speaker"] = []
                spec["actions"] = list(spec.get("actions") or []) + [
                    {"who": g["who"], "do": "talk", "at": g["start"] + lead0, "dur": g["end"] - g["start"]}
                    for g in segs]
            audio, a_start, lead = None, 0.0, 0.0
            if voiceover and row:
                audio, a_start = voiceover, row["start"]
            elif row and row.get("voice"):
                audio, lead = row["voice"], max(0.0, row["voice_start"] - row["start"])
            MOTION.render_scene(spec, out, W, H, fps, dur, puppets, audio, a_start, fast,
                                log=lambda m: None, audio_lead=lead)
            return "motion"
    enc = ["-c:v", "libx264", "-preset", "ultrafast" if fast else "veryfast", "-crf", "23" if fast else "17",
           "-pix_fmt", "yuv420p", "-r", fps, "-an"]
    frames = max(2, round(dur * fps))
    if media and media.suffix.lower() in MEDIA_EXT_VIDEO:
        clip = probe_duration(media) - float(s.get("media_start", 0))
        speed = float(s.get("speed", 1.0))
        clip = clip / speed if clip > 0 else dur
        vf = [f"setpts=PTS/{speed}" if speed != 1.0 else None]
        ratio = dur / clip if clip > 0 else 1
        if 1 < ratio <= 1.35:
            vf.append(f"setpts=PTS*{ratio:.4f}")  # gentle slow-down to fit
        elif ratio > 1.35:
            vf.append(f"tpad=stop_mode=clone:stop_duration={dur - clip + 0.1:.3f}")
        vf += [f"scale={W}:{H}:force_original_aspect_ratio=increase", f"crop={W}:{H}", f"fps={fps}", "setsar=1"]
        ff(["-ss", s.get("media_start", 0), "-i", media, "-t", f"{dur:.3f}",
            "-vf", ",".join(x for x in vf if x), "-frames:v", frames, *enc, out])
        return "video"
    if media:  # still image -> eased camera move
        cam = (pj.cameras.get(s.get("camera", "push-in")) or pj.cameras["push-in"]).get("still", {})
        z0, z1 = cam.get("zoom", [1.0, 1.15])
        x0, x1 = cam.get("x", [0, 0])
        y0, y1 = cam.get("y", [0, 0])
        k = 1 if fast else 2
        e = _ease(cam.get("ease", "inout")).replace("N", str(frames - 1))
        sh = cam.get("shake", 0) * k
        shx = f"+{sh}*(sin(on*1.9)+0.5*sin(on*5.3))" if sh else ""
        shy = f"+{sh}*(cos(on*2.3)+0.5*sin(on*4.1))" if sh else ""
        z = f"{z0}+({z1}-{z0})*{e}"
        x = f"iw/2-(iw/zoom/2)+(iw-iw/zoom)/2*({x0}+({x1}-({x0}))*{e}){shx}"
        y = f"ih/2-(ih/zoom/2)+(ih-ih/zoom)/2*({y0}+({y1}-({y0}))*{e}){shy}"
        vf = (f"scale={W * k}:{H * k}:force_original_aspect_ratio=increase,crop={W * k}:{H * k},"
              f"zoompan=z='{z}':x='{x}':y='{y}':d={frames}:s={W}x{H}:fps={fps},setsar=1")
        ff(["-i", media, "-vf", vf, "-frames:v", frames, *enc, out])
        return "still"
    # placeholder card so timing can be previewed before media exists
    label = pj.build / "scenes" / f"{s['id']}.txt"
    txt = f"{s['id']}  |  {s.get('shot', '')} / {s.get('camera', '')}\n\n" + _wrap(
        s.get("action") or s.get("setting") or "", 28)
    label.write_text(txt.replace("%", "%%"), encoding="utf-8")
    fs = max(18, W // 26)
    draw = (f"drawtext=textfile={label.name}:fontcolor=white@0.85:fontsize={fs}:line_spacing={fs // 3}:"
            f"x=(w-text_w)/2:y=h*0.14")
    src = f"gradients=s={W}x{H}:c0=0x0f172a:c1=0x3b2f63:x0=0:y0=0:x1={W}:y1={H}:speed=0.02:r={fps}"
    for attempt in ([src, draw], [f"color=c=0x1e1b4b:s={W}x{H}:r={fps}", draw],
                    [f"color=c=0x1e1b4b:s={W}x{H}:r={fps}", None]):
        try:
            args = ["-f", "lavfi", "-i", attempt[0], "-t", f"{dur:.3f}"]
            if attempt[1]:
                args += ["-vf", attempt[1]]
            ff([*args, "-frames:v", frames, *enc, out.name], cwd=label.parent)
            return "placeholder"
        except RuntimeError:
            continue
    raise RuntimeError(f"could not render placeholder for {s['id']}")


def _wrap(text: str, width: int) -> str:
    words, lines, cur = text.split(), [], ""
    for w in words:
        if len(cur) + len(w) + 1 > width and cur:
            lines.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
    if cur:
        lines.append(cur)
    return "\n".join(lines[:6])


# ----------------------------------------------------------------- captions
def _ass_time(t: float) -> str:
    t = max(0.0, t)
    h, m = int(t // 3600), int(t % 3600 // 60)
    return f"{h}:{m:02d}:{t % 60:05.2f}"


def _srt_time(t: float) -> str:
    ms = int(round(max(0.0, t) * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def _bgr(hexrgb: str, alpha: str = "00") -> str:
    h = str(hexrgb).lstrip("#").zfill(6)
    return f"&H{alpha}{h[4:6]}{h[2:4]}{h[0:2]}".upper()


SCRIPT_FONTS = [  # (unicode ranges, windows, mac, linux/noto)
    ([(0x0900, 0x097F)], "Nirmala UI", "Kohinoor Devanagari", "Noto Sans Devanagari"),
    ([(0x0980, 0x09FF)], "Nirmala UI", "Kohinoor Bangla", "Noto Sans Bengali"),
    ([(0x0A00, 0x0A7F)], "Nirmala UI", "Gurmukhi MN", "Noto Sans Gurmukhi"),
    ([(0x0A80, 0x0AFF)], "Nirmala UI", "Kohinoor Gujarati", "Noto Sans Gujarati"),
    ([(0x0B80, 0x0BFF)], "Nirmala UI", "Tamil Sangam MN", "Noto Sans Tamil"),
    ([(0x0C00, 0x0C7F)], "Nirmala UI", "Kohinoor Telugu", "Noto Sans Telugu"),
    ([(0x0C80, 0x0CFF)], "Nirmala UI", "Kannada Sangam MN", "Noto Sans Kannada"),
    ([(0x0D00, 0x0D7F)], "Nirmala UI", "Malayalam Sangam MN", "Noto Sans Malayalam"),
    ([(0x0600, 0x06FF), (0x0750, 0x077F)], "Segoe UI", "Geeza Pro", "Noto Sans Arabic"),
    ([(0x0E00, 0x0E7F)], "Leelawadee UI", "Thonburi", "Noto Sans Thai"),
    ([(0xAC00, 0xD7AF), (0x1100, 0x11FF)], "Malgun Gothic", "Apple SD Gothic Neo", "Noto Sans CJK KR"),
    ([(0x3040, 0x30FF)], "Yu Gothic UI", "Hiragino Sans", "Noto Sans CJK JP"),
    ([(0x4E00, 0x9FFF)], "Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC"),
    ([(0x0590, 0x05FF)], "Segoe UI", "Arial Hebrew", "Noto Sans Hebrew"),
]


def font_for(text: str, default: str) -> str:
    """Pick a caption font that has the glyphs for the narration's writing system."""
    counts = {}
    for ch in text:
        o = ord(ch)
        for i, (ranges, *_f) in enumerate(SCRIPT_FONTS):
            if any(a <= o <= b for a, b in ranges):
                counts[i] = counts.get(i, 0) + 1
    if not counts:
        return default
    _r, win, mac, lin = SCRIPT_FONTS[max(counts, key=counts.get)]
    return win if sys.platform.startswith("win") else mac if sys.platform == "darwin" else lin


def make_captions(pj: Project, tl: dict, W: int, H: int) -> tuple[Path | None, Path]:
    cid = pj.sb.get("captions") or pj.style.get("caption_preset", "word-pop")
    cp = pj.captions.get(cid) if isinstance(cid, str) else cid
    if not cp:
        sys.exit(f"Unknown caption preset '{cid}'")
    groups = []  # (start, end, [ (word, ws, we) ])
    for sc in tl["scenes"]:
        ws = [dict(w, start=w["start"] + sc["voice_start"], end=w["end"] + sc["voice_start"]) for w in sc["words"]]
        n = int(cp.get("words", 1)) or 0
        if not n:
            break
        scene_end = sc["start"] + sc["duration"]
        for i in range(0, len(ws), n):
            g = ws[i:i + n]
            nxt = ws[i + n]["start"] if i + n < len(ws) else min(g[-1]["end"] + 0.3, scene_end)
            groups.append((g[0]["start"], max(nxt, g[0]["start"] + 0.12), g))
    srt = pj.build / "captions.srt"
    with open(srt, "w", encoding="utf-8") as f:
        for i, (a, b, g) in enumerate(groups, 1):
            f.write(f"{i}\n{_srt_time(a)} --> {_srt_time(b)}\n{' '.join(w['word'] for w in g)}\n\n")
    pops = [(row, sc) for row, sc in zip(tl["scenes"], pj.scenes) if sc.get("pop")]
    if not int(cp.get("words", 0) or 0) and not pops:
        return None, srt
    all_text = " ".join((sc.get("narration") or "") + " " + str(sc.get("pop") or "") for sc in pj.scenes)
    font = pj.sb.get("caption_font") or font_for(all_text, cp.get("font", "Arial Black"))
    fs = round(cp.get("size", 0.08) * W)
    outline = max(1, round(fs * cp.get("outline", 0.09)))
    shadow = round(fs * cp.get("shadow", 0.0))
    border = 3 if cp.get("box") else 1
    back = "&H80000000" if cp.get("box") else _bgr(cp.get("outline_color", "000000"), "60")
    margin_v = round(H * (1 - cp.get("position", 0.7)))
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Pop,{font},{round(W * .1)},&H0000D4FF,&H000000FF,&H00000000,&H64000000,-1,0,0,0,100,100,0,0,1,{max(2, round(W * .009))},{round(W * .004)},8,{W // 14},{W // 14},{round(H * .2)},1
Style: Cap,{font},{fs},{_bgr(cp.get('color', 'FFFFFF'))},&H000000FF,{_bgr(cp.get('outline_color', '000000'))},{back},-1,0,0,0,100,100,0,0,{border},{outline},{shadow},2,{W // 12},{W // 12},{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    up = cp.get("uppercase", False)
    hl = cp.get("highlight")
    pop = "{\\fscx78\\fscy78\\t(0,90,\\fscx108\\fscy108)\\t(90,160,\\fscx100\\fscy100)}"

    def clean(w: str) -> str:
        w = w.replace("{", "(").replace("}", ")").replace("\\", "/")
        return w.upper() if up else w

    lines = []
    for a, b, g in groups:
        if hl and len(g) > 1:  # karaoke: whole phrase, active word highlighted
            for j, w in enumerate(g):
                wa = w["start"] if j else a
                wb = g[j + 1]["start"] if j + 1 < len(g) else b
                parts = []
                for k, o in enumerate(g):
                    if k == j:
                        tag = "{\\c" + _bgr(hl) + "&" + ("\\fscx112\\fscy112\\t(0,120,\\fscx100\\fscy100)" if cp.get("pop") else "") + "}"
                        parts.append(f"{tag}{clean(o['word'])}{{\\r}}")
                    else:
                        parts.append(clean(o["word"]))
                lines.append(f"Dialogue: 0,{_ass_time(wa)},{_ass_time(wb)},Cap,,0,0,0,,{' '.join(parts)}")
        else:
            text = " ".join(clean(w["word"]) for w in g)
            lines.append(f"Dialogue: 0,{_ass_time(a)},{_ass_time(b)},Cap,,0,0,0,,{pop if cp.get('pop') else ''}{text}")
    for row, sc in pops:  # big bouncy motivational words ("NEVER GIVE UP!")
        at = row["start"] + float(sc.get("pop_at", row["duration"] * .35))
        txt = clean(str(sc["pop"])).upper()
        anim = r"{\fscx20\fscy20\t(0,180,\fscx118\fscy118)\t(180,320,\fscx100\fscy100)\fad(0,250)}"
        lines.append(f"Dialogue: 1,{_ass_time(at)},{_ass_time(at + float(sc.get('pop_dur', 1.6)))},Pop,,0,0,0,,{anim}{txt}")
    ass = pj.build / "captions.ass"
    ass.write_text(head + "\n".join(lines) + "\n", encoding="utf-8")
    return ass, srt


# ----------------------------------------------------------------- build
def cmd_build(args) -> None:
    need_ffmpeg()
    pj = Project(args.storyboard)
    (pj.build / "scenes").mkdir(parents=True, exist_ok=True)
    pj.out.mkdir(exist_ok=True)
    if not args.no_voice:
        cmd_voice(args, pj)
    tl = make_timeline(pj)
    scale = 0.5 if args.draft else 1.0
    W = int(pj.fmt["width"] * scale) // 2 * 2
    H = int(pj.fmt["height"] * scale) // 2 * 2
    fps = int(pj.sb.get("fps", pj.fmt.get("fps", 30)))

    # 1. scenes
    kinds = {}
    files = []
    for s, row in zip(pj.scenes, tl["scenes"]):
        out = pj.build / "scenes" / f"{s['id']}.mp4"
        kinds[s["id"]] = render_scene(pj, s, row["duration"], out, W, H, fps, args.draft, row, tl.get("voiceover"))
        files.append(out)
        log(f"scene {s['id']:<6} {row['duration']:5.2f}s  {kinds[s['id']]}")

    # 2. join with transitions
    video = pj.build / "video.mp4"
    inputs, fc, cur, length = [], [], "[p0]", tl["scenes"][0]["duration"]
    for i, f in enumerate(files):
        inputs += ["-i", f]
        fc.append(f"[{i}:v]fps={fps},format=yuv420p,setpts=PTS-STARTPTS,settb=AVTB[p{i}]")
    for i in range(1, len(files)):
        row = tl["scenes"][i]
        tr = pj.scenes[i].get("transition", "cut")
        lab = f"[j{i}]"
        if tr in XFADE:
            d = row["overlap_in"]
            fc.append(f"{cur}[p{i}]xfade=transition={XFADE[tr]}:duration={d}:offset={length - d:.3f}{lab}")
            length += row["duration"] - d
        else:
            fc.append(f"{cur}[p{i}]concat=n=2:v=1:a=0,settb=AVTB{lab}")
            length += row["duration"]
        cur = lab
    if len(files) > 1:
        ff([*inputs, "-filter_complex", ";".join(fc), "-map", cur, "-c:v", "libx264", "-preset",
            "ultrafast" if args.draft else "veryfast", "-crf", "23" if args.draft else "17",
            "-pix_fmt", "yuv420p", video])
    else:
        shutil.copy(files[0], video)
    total = tl["total"]

    # 3. audio
    audio = pj.build / "audio.m4a"
    ain, filt, voices, sfx = [], [], [], []
    if tl.get("voiceover"):
        ain += ["-i", tl["voiceover"]]
        filt.append("[0:a]aresample=48000,aformat=channel_layouts=stereo[v0]")
        voices.append("[v0]")
    for row in tl["scenes"]:
        if row["voice"]:
            ain += ["-i", row["voice"]]
            k = len(ain) // 2 - 1
            ms = int(row["voice_start"] * 1000)
            filt.append(f"[{k}:a]aresample=48000,aformat=channel_layouts=stereo,adelay={ms}|{ms}[v{k}]")
            voices.append(f"[v{k}]")
    for s, row in zip(pj.scenes, tl["scenes"]):
        for fx in s.get("sfx") or []:
            p = pj.path(fx.get("file"))
            if not p or not p.exists():
                log(f"warning: sfx not found {fx.get('file')}")
                continue
            ain += ["-i", p]
            k = len(ain) // 2 - 1
            ms = int((row["start"] + float(fx.get("at", 0))) * 1000)
            filt.append(f"[{k}:a]aresample=48000,aformat=channel_layouts=stereo,volume={fx.get('volume', 0.9)},"
                        f"adelay={ms}|{ms}[x{k}]")
            sfx.append(f"[x{k}]")
    music = pj.sb.get("music") or {}
    mpath = pj.path(music.get("file")) if music.get("file") else None
    if mpath and not mpath.exists():
        log(f"warning: music not found {mpath}")
        mpath = None
    mix = pj.audio.get("mix", {})
    bus = []
    if voices:
        filt.append(f"{''.join(voices)}amix=inputs={len(voices)}:normalize=0[vox]")
    if mpath:
        ain += ["-stream_loop", "-1", "-i", mpath]
        k = len([a for a in ain if a == "-i"]) - 1
        fo = float(mix.get("fade_out", 1.5))
        filt.append(f"[{k}:a]aresample=48000,aformat=channel_layouts=stereo,"
                    f"volume={music.get('volume', mix.get('music_volume', 0.18))},atrim=0:{total:.3f},"
                    f"afade=t=in:d=0.5,afade=t=out:st={max(0, total - fo):.3f}:d={fo}[mus]")
        if voices and music.get("duck", mix.get("duck", True)):
            filt.append("[vox]asplit=2[vox][vsc]")
            filt.append("[mus][vsc]sidechaincompress=threshold=0.03:ratio=6:attack=15:release=350[mus]")
        bus.append("[mus]")
    if voices:
        bus.insert(0, "[vox]")
    bus += sfx
    if bus:
        filt.append(f"{''.join(bus)}amix=inputs={len(bus)}:normalize=0,apad,atrim=0:{total:.3f},"
                    f"loudnorm=I={mix.get('loudness_lufs', -14)}:TP=-1.5:LRA=11[aout]")
        ff([*ain, "-filter_complex", ";".join(filt), "-map", "[aout]", "-ar", "48000",
            "-c:a", "aac", "-b:a", "192k", audio])
    else:
        ff(["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", f"{total:.3f}", "-c:a", "aac", audio])

    # 4. captions + mux
    ass, srt = make_captions(pj, tl, W, H)
    final = pj.out / f"{slug(pj.sb.get('title', 'video'))}{'-draft' if args.draft else ''}.mp4"
    vargs = ["-vf", f"ass={ass.name}"] if ass else []
    venc = ["-c:v", "libx264", "-preset", "ultrafast" if args.draft else "medium", "-crf",
            "23" if args.draft else "18", "-pix_fmt", "yuv420p"] if ass else ["-c:v", "copy"]
    ff(["-i", video, "-i", audio, *vargs, "-map", "0:v", "-map", "1:a", *venc, "-c:a", "copy",
        "-t", f"{total:.3f}", "-movflags", "+faststart", final], cwd=pj.build)
    shutil.copy(srt, final.with_suffix(".srt"))
    missing = [k for k, v in kinds.items() if v == "placeholder"]
    log(f"done -> {final}  ({total:.1f}s, {W}x{H}@{fps})")
    if missing:
        log(f"{len(missing)} scene(s) used placeholders (no media yet): {', '.join(missing)}")
        log("generate them with build/prompts.md (run `prompts`) and save to media/<id>.mp4|png")


# ----------------------------------------------------------------- check
def cmd_check(args) -> None:
    pj = Project(args.storyboard)
    warn, ok = [], []
    ids = [s["id"] for s in pj.scenes]
    if len(set(ids)) != len(ids):
        warn.append("duplicate scene ids")
    words = sum(len((s.get("narration") or "").split()) for s in pj.scenes)
    tl = _load_timeline(pj)
    est = sum((tl.get(s["id"], {}).get("duration") or s.get("duration") or _estimate(s)) for s in pj.scenes)
    tgt = pj.sb.get("target_seconds")
    ok.append(f"{len(pj.scenes)} scenes, {words} words, ~{est:.1f}s" + (f" (target {tgt}s)" if tgt else ""))
    if tgt and abs(est - tgt) > max(5, 0.2 * tgt):
        warn.append(f"duration {est:.0f}s is far from target {tgt}s - adjust narration (~2.6 words/s)")
    vertical = pj.fmt["height"] > pj.fmt["width"]
    for i, s in enumerate(pj.scenes):
        d = tl.get(s["id"], {}).get("duration") or s.get("duration") or _estimate(s)
        if vertical and d > 6:
            warn.append(f"{s['id']}: {d:.1f}s is long for a reel shot - split it (2-4s per shot)")
        if i and (s.get("shot"), s.get("camera")) == (pj.scenes[i - 1].get("shot"), pj.scenes[i - 1].get("camera")):
            warn.append(f"{s['id']}: same shot+camera as previous scene - vary it")
        for c in s.get("characters") or []:
            if c not in pj.chars:
                warn.append(f"{s['id']}: unknown character '{c}'")
        if s.get("camera") and s["camera"] not in pj.cameras:
            warn.append(f"{s['id']}: unknown camera '{s['camera']}' (see presets/cameras.yaml)")
    for c in pj.chars.values():
        if len((c.get("descriptor") or "").split()) < 12:
            warn.append(f"character '{c['id']}': descriptor too short for consistency (aim 25-45 words)")
        if c.get("reference") and not pj.path(c["reference"]).exists():
            warn.append(f"character '{c['id']}': reference image not found")
    first = (pj.scenes[0].get("narration") or "").split()
    if len(first) > 16:
        warn.append("hook line is long - first line should land in ~2 seconds")
    missing = [s["id"] for s in pj.scenes if not pj.media_for(s)]
    if missing:
        warn.append(f"no media yet for: {', '.join(missing)} (placeholders will render)")
    for o in ok:
        print("  ok   " + o)
    for w in warn:
        print("  warn " + w)
    finals = sorted(pj.out.glob("*.mp4"), key=lambda p: p.stat().st_mtime) if pj.out.exists() else []
    if finals:
        need_ffmpeg()
        v = finals[-1]
        dur = probe_duration(v)
        n = 12 if len(pj.scenes) >= 12 else max(4, len(pj.scenes))
        cols = 4 if n > 6 else n
        rows = math.ceil(n / cols)
        tmp = pj.build / "sheet"
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True)
        for i in range(n):
            t = dur * (i + 0.5) / n
            ff(["-ss", f"{t:.2f}", "-i", v, "-frames:v", 1, "-vf", "scale=360:-2", tmp / f"f{i:02d}.jpg"])
        sheet = pj.build / "contact-sheet.jpg"
        ff(["-i", tmp / "f%02d.jpg", "-vf", f"tile={cols}x{rows}:padding=6:color=white", "-frames:v", 1, sheet])
        print(f"  ok   contact sheet -> {sheet}  (from {v.name}, {dur:.1f}s) - LOOK at it before delivering")


# ----------------------------------------------------------------- main
def main() -> None:
    ap = argparse.ArgumentParser(prog="anima", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("styles").set_defaults(fn=cmd_styles)
    p = sub.add_parser("init")
    p.add_argument("dir")
    p.add_argument("--style", default="3d-stylized-explainer")
    p.add_argument("--format", default="reel-9x16")
    p.add_argument("--title")
    p.set_defaults(fn=cmd_init)
    for name, fn in (("prompts", cmd_prompts), ("voice", cmd_voice), ("check", cmd_check)):
        q = sub.add_parser(name)
        q.add_argument("storyboard")
        q.set_defaults(fn=fn)
    se = sub.add_parser("series", help="series memory: save a bible / start the next episode")
    ss = se.add_subparsers(dest="sub", required=True)
    q = ss.add_parser("save")
    q.add_argument("storyboard")
    q.add_argument("--out")
    q.set_defaults(fn=cmd_series_save)
    q = ss.add_parser("new")
    q.add_argument("series")
    q.add_argument("dir")
    q.add_argument("--title")
    q.set_defaults(fn=cmd_series_new)
    b = sub.add_parser("build")
    b.add_argument("storyboard")
    b.add_argument("--draft", action="store_true", help="half resolution, fast encode")
    b.add_argument("--no-voice", action="store_true", help="skip TTS (use cached/own audio only)")
    b.set_defaults(fn=cmd_build)
    args = ap.parse_args()
    try:
        args.fn(args)
    except RuntimeError as e:
        sys.exit(str(e))


if __name__ == "__main__":
    main()
