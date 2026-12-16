"""ANIMA pipeline — code-drawn animated videos (Tier M motion blocks).

storyboard.yaml LLM likhta hai -> anima/scripts/anima.py build -> mp4.
Koi image/video generation API nahi — characters code se draw hote hain
(puppet walk/talk/wave, lip-sync, camera moves, karaoke captions).
Sirf deps: pyyaml, edge-tts, pillow, numpy, ffmpeg — sab free.

.env me: PIPELINE=anima
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import yaml

from . import config, dm_pipeline, research

ROOT = config.ROOT
PROJECTS = ROOT / "anima_projects"
READY = ROOT / "ready"
ANIMA = ROOT / "anima" / "scripts" / "anima.py"

STYLES = ["2d-flat-explainer", "2d-kids-cartoon", "2d-anime", "paper-cutout", "watercolor-storybook"]
PUPPETS = "kid toddler adult elder monkey cat bear bunny dog mouse fox panda pig lion elephant owl chick"
ACTIONS = "walk run enter exit wave jump hop celebrate point think nod shake cry clap shrug bow dance talk expression look turn"
CAMERAS = "static push-in pull-out pan-left pan-right crash-zoom tilt-up shake close-up medium follow"
SHOTS = "extreme-wide wide medium close-up extreme-close-up pov over-shoulder top-down low-angle dutch"
EXPRESSIONS = "happy neutral sad angry surprised scared worried thinking excited laugh"
PROPS = "tree pine bush flower house hut barn fence rock pot_plant crops table chalkboard window picture lamp sofa sun moon star_burst"

STORYBOARD_PROMPT = """Topic: {topic}
Research notes (may be empty): {notes}

Write a 40-55 second vertical animated short (YouTube Shorts + Instagram Reels)
in the ANIMA storyboard format. One clear story: hook, turn, payoff.

Output EXACTLY this JSON shape and nothing else:
{{
  "title": "video title under 60 chars",
  "hook": "one-sentence hook for the description",
  "tags": ["tag1", "tag2", "tag3", "tag4"],
  "style": "2d-flat-explainer",
  "tone": "hype",
  "characters": [
    {{"id": "bot", "name": "Bot", "descriptor": "one line character description",
      "puppet": {{"kind": "adult", "skin": "#d9d9e6", "hair": "none", "top": "#3a6ea5",
                  "bottom": "#2b3a55", "accessory": ["glasses"]}},
      "voice": "en-US-AndrewNeural"}}
  ],
  "scenes": [
    {{"narration": "one spoken sentence, 8-14 words",
      "shot": "wide", "camera": "push-in", "mood": "bright",
      "motion": {{
        "background": {{"preset": "indoor", "time": "day", "wall": "#f4e9d8", "floor": "#d9c9a8"}},
        "props": [{{"type": "tree", "x": 0.1}}, {{"type": "lamp", "x": 0.85}}],
        "cast": [{{"id": "bot", "x": 0.5, "expression": "happy"}}],
        "actions": [{{"who": "bot", "do": "wave", "at": 0.5, "dur": 1.2}}],
        "speaker": "bot"
      }},
      "pop": "optional big on-screen word",
      "broll": "optional 2-4 word stock footage search",
      "card": {{"term": "Key detail label", "query": "3-6 word image search", "url": ""}}}}
  ]
}}

Rules (craft data: shorts under ~45s perform best, ~2.6 words/sec, new shot every ~4s):
- 7 to 9 scenes. Scene 1 is the hook, last is the payoff + follow CTA.
- Narration: ONE idea per line, simple words, numbers as digits, 8-12 words per line.
- Scene 1 hook must start MID-THOUGHT — no greeting, no "in this video". Use a
  contradiction ("X should not be possible"), a shocking number, a question,
  or "you"-direct address. The first frame must already show the promise.
- Middle scenes escalate one step each; last scene pays off AND loops back
  toward the hook, then "Follow for more".
- 1-2 characters max. Reuse the SAME character id and SAME puppet colors in every scene.
- puppet.kind must be one of: {puppets}. puppet fields: skin/fur/top/bottom/shoes/eyes are hex colors;
  hair: short|bob|long|ponytail|pigtails|spiky|curly|bun|bald|none; dress: true/false; accessory: [glasses|mustache|cap|straw_hat|bow|scarf].
- motion.background.preset: outdoor|indoor|room|classroom|kitchen|bedroom. time: day|morning|sunset|evening|night.
  outdoor also takes ground_type: grass|field|sand|dirt|snow|road and village:true, path:true, clouds:N, weather: rain|storm|snow|leaves.
  indoor also takes wall/floor hex colors.
- props type must be one of: {props}. x is 0.0-1.0 left-to-right, y 0.0-1.0 top-down, layer:"front" optional.
- cast x: 0.0-1.0 position, facing: left|right optional, expression from: {expressions}.
- actions: at/dur in seconds within the scene. do must be one of: {actions}.
  expression/look/turn take "value"; walk/run/enter/exit take from/to; grow takes prop index.
- camera must be one of: {cameras}. shot must be one of: {shots}. Vary shot+camera every scene.
- One clear action per scene plus a gesture. speaker = the character who talks (drives lip-sync).
- style must be one of: {styles}. tone: funny|curious|dramatic|wholesome|spooky|hype.
- pop: at most 2 scenes, a 1-3 word punchy caption.
- broll: OPTIONAL per scene — a 2-4 word search for real stock footage
  (e.g. "person using laptop", "city night timelapse", "coffee shop").
  Use it for establishing/object/place shots; keep character/emotion scenes animated.
  Max 4 scenes with broll.
- card: REQUIRED on EVERY scene — a picture card that stays at the top of the
  frame for the whole scene while the detail is explained.
  term = 2-4 word label naming the key detail in this scene's narration
  (e.g. "Mine flooding", "65 miners trapped", "Rescue ropes").
  query = 3-6 word search for a real photo of that detail
  (e.g. "coal mine tunnel water", "mine rescue team").
  url = official https site ONLY when the detail is a real product/app/company
  the viewer might look up; otherwise use "". Pick the most visual detail
  of the narration, not a generic word.
- No emojis, no real people, no violence. Real product/tool names are allowed
  (they make good cards) but do not invent fake brand names."""


def _slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:48] or "film"
    return f"{slug}-{time.strftime('%Y%m%d-%H%M%S')}"


def _chat(prompt: str) -> dict:
    return dm_pipeline._dm_chat(prompt)


def _fallback_storyboard(topic: str) -> dict:
    return {
        "title": topic[:60], "hook": topic, "tags": ["shorts", "animation", "story"],
        "style": "2d-flat-explainer", "tone": "curious",
        "characters": [{
            "id": "hero", "name": "Hero",
            "descriptor": "a curious cartoon hero with a big round head",
            "puppet": {"kind": "kid", "skin": "#e8b48a", "hair": "spiky", "hair_color": "#2b1b12",
                       "top": "#ff6f91", "bottom": "#ffd54f"},
            "voice": "en-US-JennyNeural",
        }],
        "scenes": [
            {"id": "s01", "narration": f"This is the story of {topic}, and it starts right now.",
             "shot": "wide", "camera": "push-in", "mood": "curious",
             "card": {"term": "Story begins", "query": topic[:60], "url": ""},
             "motion": {"background": {"preset": "outdoor", "time": "day", "ground_type": "grass"},
                        "cast": [{"id": "hero", "x": 0.5, "expression": "surprised"}],
                        "actions": [{"who": "hero", "do": "jump", "at": 0.5, "dur": 1.0}],
                        "speaker": "hero"}},
            {"id": "s02", "narration": "But then something unexpected happened, and everything changed.",
             "shot": "medium", "camera": "pan-right", "mood": "tense",
             "card": {"term": "Unexpected turn", "query": "surprise twist dramatic", "url": ""},
             "motion": {"background": {"preset": "outdoor", "time": "sunset", "ground_type": "dirt"},
                        "cast": [{"id": "hero", "x": 0.4, "expression": "worried"}],
                        "actions": [{"who": "hero", "do": "think", "at": 0.3, "dur": 1.5}],
                        "speaker": "hero"}},
            {"id": "s03", "narration": "And that is how it ended, with a lesson worth remembering forever.",
             "shot": "wide", "camera": "pull-out", "mood": "warm",
             "card": {"term": "Lesson learned", "query": "wisdom lesson sunrise", "url": ""},
             "motion": {"background": {"preset": "outdoor", "time": "evening", "ground_type": "grass"},
                        "cast": [{"id": "hero", "x": 0.5, "expression": "happy"}],
                        "actions": [{"who": "hero", "do": "celebrate", "at": 0.5, "dur": 1.5}],
                        "speaker": "hero"}},
            {"id": "s04", "narration": "Follow for one new animated story every single day.",
             "shot": "medium", "camera": "push-in", "mood": "warm",
             "card": {"term": "New story daily", "query": "cartoon subscribe bell", "url": ""},
             "motion": {"background": {"preset": "outdoor", "time": "day", "ground_type": "grass"},
                        "cast": [{"id": "hero", "x": 0.5, "expression": "happy"}],
                        "actions": [{"who": "hero", "do": "wave", "at": 0.4, "dur": 1.2}],
                        "speaker": "hero"}},
        ],
    }


def _storyboard(topic: str, notes: str) -> dict:
    prompt = STORYBOARD_PROMPT.format(
        topic=topic, notes=notes or "(none)",
        puppets=PUPPETS, actions=ACTIONS, cameras=CAMERAS, shots=SHOTS,
        expressions=EXPRESSIONS, props=PROPS, styles=", ".join(STYLES))
    try:
        data = _chat(prompt)
    except Exception as exc:  # noqa: BLE001
        print(f"[anima] storyboard LLM failed ({exc}); using safe template")
        return _fallback_storyboard(topic)
    scenes = []
    for i, sc in enumerate((data.get("scenes") or [])[:8], 1):
        if not isinstance(sc, dict):
            continue
        narration = re.sub(r"\s+", " ", str(sc.get("narration") or "")).strip()
        motion = sc.get("motion") if isinstance(sc.get("motion"), dict) else {}
        if not narration or not motion.get("background"):
            continue
        scene = {
            "id": f"s{i:02d}",
            "narration": narration[:240],
            "shot": str(sc.get("shot") or "medium"),
            "camera": str(sc.get("camera") or "push-in"),
            "mood": str(sc.get("mood") or "curious"),
            "motion": motion,
        }
        if sc.get("pop"):
            scene["pop"] = str(sc["pop"])[:40]
        card = sc.get("card")
        if isinstance(card, dict) and card.get("term"):
            scene["card"] = {"term": str(card["term"])[:40],
                             "url": str(card.get("url") or "")[:200],
                             "query": str(card.get("query") or "")[:80]}
        broll = str(sc.get("broll") or "").strip()
        if broll:
            scene["broll"] = broll[:80]
        scenes.append(scene)
    chars = []
    for c in (data.get("characters") or [])[:2]:
        if isinstance(c, dict) and c.get("id") and isinstance(c.get("puppet"), dict):
            chars.append(c)
    if len(scenes) < 3 or not chars:
        return _fallback_storyboard(topic)
    return {
        "title": re.sub(r"\s+", " ", str(data.get("title") or topic)).strip()[:60] or topic,
        "hook": re.sub(r"\s+", " ", str(data.get("hook") or data.get("title") or topic)).strip()[:200],
        "tags": [re.sub(r"[^a-zA-Z0-9]", "", str(t))[:30] for t in (data.get("tags") or ["shorts", "story"])
                 if re.sub(r"[^a-zA-Z0-9]", "", str(t))][:6] or ["shorts"],
        "format": "reel-9x16",
        "style": data.get("style") if data.get("style") in STYLES else "2d-flat-explainer",
        "target_seconds": 40,
        "tone": str(data.get("tone") or "curious"),
        "language": "en",
        "voice": {"engine": "edge-tts", "voice": "en-US-AndrewNeural", "rate": "-4%"},
        "captions": "karaoke",
        "characters": chars,
        "scenes": scenes,
    }


def build(topic: str | None = None) -> dict:
    auto_picked = not topic
    if not topic:
        topic = research.pick_topic()
    print(f"[anima] topic: {topic}")
    notes = "; ".join(x for x in [
        research.research_topic(topic),
        *research.fetch_trends(limit=8)[:5],
    ] if x)
    sb = _storyboard(topic, notes)
    slug = _slug(sb["title"])
    project = PROJECTS / slug
    project.mkdir(parents=True, exist_ok=True)
    sb_path = project / "storyboard.yaml"
    sb_path.write_text(yaml.safe_dump(sb, sort_keys=False, allow_unicode=True), encoding="utf-8")
    print(f"[anima] storyboard -> {sb_path} ({len(sb['scenes'])} scenes)")

    # b-roll: jinh scenes pe "broll" query hai, unke liye Pexels/Pixabay clip
    # media/<sid>.mp4 me daalo — ANIMA media ko motion se prefer karta hai.
    broll_scenes = [(s["id"], s["broll"]) for s in sb["scenes"] if s.get("broll")][:4]
    if broll_scenes:
        from . import cards
        media_dir = project / "media"
        media_dir.mkdir(exist_ok=True)
        for sid, query in broll_scenes:
            dest = media_dir / f"{sid}.mp4"
            print(f"[anima] b-roll {sid}: {query}")
            if not cards._stock_clip(query, dest):
                dest.unlink(missing_ok=True)
                print(f"[anima] b-roll {sid}: na mila — animation fallback")

    env = {**os.environ, "PYTHONUTF8": "1"}
    r = subprocess.run([sys.executable, str(ANIMA), "build", str(sb_path)],
                       env=env, capture_output=True, text=True)
    print("\n".join((r.stdout or "").splitlines()[-20:]))
    if r.returncode != 0:
        raise RuntimeError(f"anima build failed ({r.returncode}): {(r.stderr or '')[-400:]}")

    outs = sorted((project / "out").glob("*.mp4"))
    if not outs:
        raise RuntimeError(f"anima output missing in {project / 'out'}")
    video = outs[0]

    # entity cards — tool/site mention hote hi upar screenshot/clip card
    from . import cards
    carded = cards.overlay_cards(video, sb, project, project / "out" / "carded.mp4")
    if carded:
        video = carded
        print("[anima] entity cards overlaid")

    READY.mkdir(parents=True, exist_ok=True)
    dest_dir = READY / slug
    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    dest_dir.mkdir(parents=True)
    final = dest_dir / f"{slug}.mp4"
    shutil.copyfile(video, final)
    lines = [s["narration"] for s in sb["scenes"]]
    (dest_dir / "script.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")

    caption = f"{sb['hook']}\n\n" + " ".join(f"#{t}" for t in sb["tags"])
    meta = {
        "topic": topic, "slug": slug, "title": sb["title"], "hook": sb["hook"],
        "tags": sb["tags"], "hashtags": [f"#{t}" for t in sb["tags"]],
        "caption": caption, "video": str(final), "style": "anima-" + sb["style"],
        "created": time.strftime("%Y-%m-%d %H:%M:%S"), "posted": {},
        "ready_dir": str(dest_dir),
    }
    (dest_dir / "meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    if auto_picked:
        research.mark_topic_used(topic)
    print(f"[anima] ready -> {dest_dir}")
    return meta


if __name__ == "__main__":
    # local demo: python -m autopost.anima_pipeline ["topic"]
    build(sys.argv[1] if len(sys.argv) > 1 else None)
