"""Full-auto cartoon film pipeline (cartoon-film engine + free images).

Flow (Google) ki jagah Pollinations free image API se pictures banti hain —
no key, no account. Clips skip hain (free video gen API nahi hai), isliye
film stills + engine ke apne zoom/pan moves par chalti hai.

  topic -> LLM script (lines + image prompts) -> Pollinations pictures
  -> script.txt + film.json -> cartoon/scripts/make.py render
  -> export/<slug>.mp4 -> ready/<slug>/ + meta.json (scheduler upload karta hai)

Chalu karne ke liye .env me:  PIPELINE=film
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

import requests

from . import config, dm_pipeline, research

ROOT = config.ROOT
FILMS = ROOT / "films"
READY = ROOT / "ready"
ENGINE = ROOT / "cartoon" / "scripts" / "make.py"

MAX_IMAGES = 18
IMG_W, IMG_H = 1080, 1920

# Hand-inked storybook look — har image prompt ke end me yahi style suffix jata hai,
# taaki saari pictures ek hi cartoon world me lagein.
STYLE_SUFFIX = (
    ", hand-inked cartoon illustration, bold black ink outlines, flat colors, "
    "storybook style, textured paper, dramatic cinematic lighting, vertical 9:16"
)

FILM_PROMPT = """Topic: {topic}
Research notes (trending headlines, may be empty): {notes}

Write a 45-60 second vertical cartoon short (YouTube Shorts + Instagram Reels).
Hand-inked storybook cartoon style. One clear story: a hook, a turn, a payoff.

Output EXACTLY this JSON shape and nothing else:
{{
  "title": "video title under 60 chars",
  "hook": "one-sentence hook for the description",
  "tags": ["tag1", "tag2", "tag3", "tag4"],
  "mood": "tension",
  "scenes": [
    {{"say": "one narration sentence, 8-14 words", "img": "image prompt"}}
  ]
}}

Rules:
- 13 to 16 scenes. Scene 1 is the hook, last scene is the payoff + "Follow for more".
- Every "say" is ONE sentence the narrator speaks. Simple words. Numbers as digits.
- "img" describes ONE clear cartoon moment matching that line: who is in it,
  what they do, where, the mood. Describe the main character fully in scene 1's
  img (age, build, face, hair, clothes colours) and keep those traits in every
  later img so the same person appears throughout.
- Vary framing: wide, medium, close-up. A face close-up for emotional beats.
- img must NOT contain text, words, letters or logos.
- mood: "tension" for danger/cons/crime, "calm" for quiet stories, "uplifting" for kind wins.
- No emojis, no real people's faces, no blood or wounds."""


def _slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:48] or "film"
    return f"{slug}-{time.strftime('%Y%m%d-%H%M%S')}"


def _chat(prompt: str) -> dict:
    return dm_pipeline._dm_chat(prompt)


def _fallback_script(topic: str) -> dict:
    return {
        "title": topic[:60],
        "hook": topic,
        "tags": ["shorts", "cartoon", "story"],
        "mood": "tension",
        "scenes": [
            {"say": f"This is the story of {topic}.", "img": f"A mysterious scene about {topic}, wide shot, storybook cartoon"},
            {"say": "It began on an ordinary day, like so many others.", "img": "A quiet street at dawn, cartoon style"},
            {"say": "But then everything changed in a single moment.", "img": "A dramatic reveal moment, cartoon exaggeration"},
            {"say": "The turn nobody saw coming was about to happen.", "img": "A tense close-up of a surprised face"},
            {"say": "And that is how this story truly ended.", "img": "A calm wide shot of the resolution"},
            {"say": "Follow for one new cartoon story every single day.", "img": "A friendly cartoon character waving goodbye"},
        ],
    }


def _script(topic: str, notes: str) -> dict:
    try:
        data = _chat(FILM_PROMPT.format(topic=topic, notes=notes or "(none)"))
    except Exception as exc:  # noqa: BLE001
        print(f"[film] script LLM failed ({exc}); using safe template")
        return _fallback_script(topic)
    scenes = []
    for sc in (data.get("scenes") or [])[:MAX_IMAGES]:
        if not isinstance(sc, dict):
            continue
        say = re.sub(r"\s+", " ", str(sc.get("say") or "")).strip()
        img = str(sc.get("img") or "").strip()
        if say and img:
            scenes.append({"say": say[:220], "img": img[:400]})
    if len(scenes) < 4:
        return _fallback_script(topic)
    return {
        "title": re.sub(r"\s+", " ", str(data.get("title") or topic)).strip()[:60] or topic,
        "hook": str(data.get("hook") or topic)[:140],
        "tags": [str(t).strip().lstrip("#") for t in (data.get("tags") or []) if str(t).strip()][:8] or ["shorts", "cartoon"],
        "mood": str(data.get("mood") or "tension"),
        "scenes": scenes,
    }


def _image(prompt: str, dest: Path, seed: int) -> bool:
    """Pollinations free image (no key). True on success."""
    url = (
        "https://image.pollinations.ai/prompt/"
        + urllib.parse.quote(prompt + STYLE_SUFFIX)
        + f"?width={IMG_W}&height={IMG_H}&seed={seed}&nologo=true&model=flux"
    )
    for attempt in range(2):
        try:
            r = requests.get(url, timeout=180)
            if r.status_code == 200 and len(r.content) > 20000:
                dest.write_bytes(r.content)
                return True
            print(f"[film] image http {r.status_code} ({len(r.content)} bytes)")
        except Exception as exc:  # noqa: BLE001
            print(f"[film] image try {attempt + 1} failed: {exc}")
        time.sleep(3 * (attempt + 1))
    return False


def build(topic: str | None = None) -> dict:
    if not topic:
        topic = research.pick_topic()
    print(f"[film] topic: {topic}")
    notes = "; ".join(research.fetch_trends(limit=8)[:5])
    script = _script(topic, notes)
    slug = _slug(script["title"])
    project = FILMS / slug
    pics = project / "pictures"
    pics.mkdir(parents=True, exist_ok=True)
    (project / "voice").mkdir(exist_ok=True)
    (project / "clips").mkdir(exist_ok=True)

    # 1) script.txt — ek line = ek narration sentence
    lines = [sc["say"] for sc in script["scenes"]]
    (project / "script.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")

    # 2) pictures — Pollinations se, S01.. order me
    shots = []
    made = 0
    for i, sc in enumerate(script["scenes"], 1):
        name = f"S{i:02d}.jpg"
        dest = pics / name
        if not dest.exists():
            print(f"[film] image {i}/{len(lines)}: {sc['img'][:60]}...")
            if not _image(sc["img"], dest, seed=abs(hash(slug + name)) % 99999):
                # image fail -> pichhli successful image reuse (video kabhi nahi rukti)
                if made:
                    prev = sorted(pics.glob("*.jpg"))[-1]
                    shutil.copyfile(prev, dest)
                else:
                    raise RuntimeError("pehli image hi nahi bani — Pollinations check karo")
            else:
                made += 1
            time.sleep(1.2)
        shots.append({"line": i, "file": f"S{i:02d}"})
    print(f"[film] {made} images ready")

    # 3) film.json — engine seedha render kare, koi human review nahi
    film = {"mood": script["mood"] if script["mood"] in ("tension", "calm", "uplifting", "none") else "tension",
            "shots": shots}
    (project / "film.json").write_text(json.dumps(film, indent=2), encoding="utf-8")

    # 4) render — voice engine banayega (edge-tts), word times pause fallback
    env = {**os.environ, "PYTHONUTF8": "1"}
    for step in ("check", "render"):
        print(f"[film] make.py {step}...")
        r = subprocess.run([sys.executable, str(ENGINE), step, "--project", str(project)],
                           env=env, capture_output=True, text=True)
        tail = "\n".join((r.stdout or "").splitlines()[-15:])
        print(tail)
        if r.returncode != 0:
            raise RuntimeError(f"make.py {step} failed ({r.returncode}): {(r.stderr or '')[-400:]}")

    video = project / "export" / f"{slug}.mp4"
    if not video.exists():
        cands = sorted((project / "export").glob("*.mp4"))
        if not cands:
            raise RuntimeError(f"final video missing: {video}")
        video = cands[0]

    # 5) ready/<slug>/ + meta.json — scheduler/upload isi contract se chalta hai
    READY.mkdir(parents=True, exist_ok=True)
    dest_dir = READY / slug
    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    dest_dir.mkdir(parents=True)
    final = dest_dir / f"{slug}.mp4"
    shutil.copyfile(video, final)
    (dest_dir / "script.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")

    caption = f"{script['hook']}\n\n" + " ".join(f"#{t}" for t in script["tags"])
    meta = {
        "topic": topic,
        "slug": slug,
        "title": script["title"],
        "hook": script["hook"],
        "tags": script["tags"],
        "hashtags": [f"#{t}" for t in script["tags"]],
        "caption": caption,
        "video": str(final),
        "style": "cartoonfilm",
        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
        "posted": {},
        "ready_dir": str(dest_dir),
    }
    (dest_dir / "meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[film] ready -> {dest_dir}")
    return meta
