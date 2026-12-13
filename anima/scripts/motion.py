#!/usr/bin/env python3
"""ANIMA Motion: a code-drawn 2D cartoon animation engine (no video model needed).

Renders real animation frame by frame: puppet characters (kids, adults, elders, animals)
that walk, run, wave, jump, celebrate, point, think, nod, cry and talk with lip-sync
from the voice track, blink and breathe, on layered parallax backgrounds (outdoor/indoor,
day/sunset/night) with props, drifting clouds and camera moves.

Needs only Python 3.9+, Pillow, numpy and ffmpeg (or `pip install imageio-ffmpeg`), so it
runs in Claude Code, Gemini Task mode, ChatGPT code interpreter, Colab or locally.

  python motion.py demo out.mp4 [--format reel-9x16|landscape-16x9|square-1x1] [--seconds 6]
  python motion.py render scene.json out.mp4 --seconds 5 [--audio voice.mp3 --audio-start 0]

Used by anima.py automatically for any storyboard scene that has a `motion:` block.
"""
from __future__ import annotations

import argparse
import json
import math
import random
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

FORMATS = {"reel-9x16": (1080, 1920), "landscape-16x9": (1920, 1080), "square-1x1": (1080, 1080),
           "portrait-4x5": (1080, 1350), "landscape-4k": (3840, 2160), "cinema-21x9": (2560, 1080)}
INK = (38, 30, 46, 255)


# ------------------------------------------------------------------ utils
def ffmpeg_exe() -> str:
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError:
        sys.exit("ffmpeg not found. Install ffmpeg or `pip install imageio-ffmpeg`.")


def rgb(c, a=255):
    if isinstance(c, (tuple, list)):
        return tuple(c[:3]) + (a,)
    c = str(c).lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16), a)


def shade(c, f):
    r, g, b, a = rgb(c)
    if f < 1:
        return (int(r * f), int(g * f), int(b * f), a)
    return (int(r + (255 - r) * (f - 1)), int(g + (255 - g) * (f - 1)), int(b + (255 - b) * (f - 1)), a)


def ease(p, kind="inout"):
    p = max(0.0, min(1.0, p))
    if kind == "linear":
        return p
    if kind == "out":
        return 1 - (1 - p) ** 3
    return p * p * (3 - 2 * p)


def lerp(a, b, p):
    return a + (b - a) * p


def capsule(d: ImageDraw.ImageDraw, p1, p2, w, fill, ow):
    """Outlined rounded limb from p1 to p2."""
    for col, ww in ((INK, w + 2 * ow), (fill, w)):
        d.line([p1, p2], fill=col, width=int(ww))
        r = ww / 2
        for (x, y) in (p1, p2):
            d.ellipse([x - r, y - r, x + r, y + r], fill=col)


def oval(d, cx, cy, rx, ry, fill, ow=0):
    if ow:
        d.ellipse([cx - rx - ow, cy - ry - ow, cx + rx + ow, cy + ry + ow], fill=INK)
    d.ellipse([cx - rx, cy - ry, cx + rx, cy + ry], fill=fill)


def polar(px, py, length, deg):
    a = math.radians(deg)
    return (px + length * math.sin(a), py + length * math.cos(a))


# ------------------------------------------------------------------ audio -> mouth
def audio_envelope(path, start, seconds, fps):
    """Per-frame loudness 0..1 of an audio segment (used for lip-sync)."""
    if not path:
        return None
    cmd = [ffmpeg_exe(), "-v", "error", "-ss", f"{start:.3f}", "-t", f"{seconds:.3f}", "-i", str(path),
           "-ac", "1", "-ar", "16000", "-f", "f32le", "-"]
    try:
        raw = subprocess.run(cmd, capture_output=True, check=True).stdout
    except Exception:
        return None
    x = np.frombuffer(raw, dtype=np.float32)
    n = max(1, int(round(seconds * fps)))
    if x.size == 0:
        return np.zeros(n)
    hop = 16000 / fps
    env = np.zeros(n)
    for i in range(n):
        seg = x[int(i * hop):int((i + 1) * hop)]
        env[i] = math.sqrt(float(np.mean(seg ** 2))) if seg.size else 0.0
    ref = np.percentile(env, 95) or 1.0
    env = np.clip(env / ref, 0, 1)
    sm = np.convolve(env, [0.25, 0.5, 0.25], mode="same")
    return np.nan_to_num(np.where(sm < 0.12, 0.0, sm))


# ------------------------------------------------------------------ characters
KIND = {  # proportions as fractions of character height
    "kid": dict(leg=.24, torso=.27, tw=.29, R=.21, arm=.25, limb=.075),
    "adult": dict(leg=.34, torso=.31, tw=.30, R=.16, arm=.31, limb=.075),
    "elder": dict(leg=.31, torso=.31, tw=.31, R=.165, arm=.29, limb=.075),
    "toddler": dict(leg=.20, torso=.25, tw=.30, R=.24, arm=.21, limb=.08),
}
ANIMALS = {"monkey", "cat", "bear", "bunny", "dog", "mouse", "fox", "panda", "pig", "lion", "elephant", "owl", "chick"}
SKIN = ["#f6d1b1", "#e8b48a", "#c98d5f", "#a5683f", "#7a4a2b", "#f2c9a0"]
HEIGHT = {"kid": .62, "toddler": .48, "adult": .80, "elder": .76}


class Puppet:
    def __init__(self, cid, spec, unit):
        self.id = cid
        s = dict(spec or {})
        self.sprite = None
        if s.get("sprite"):
            img = Image.open(s["sprite"]).convert("RGBA")
            bb = img.getbbox()
            self.sprite = img.crop(bb) if bb else img
        k = s.get("kind", "kid")
        self.animal = k if k in ANIMALS else None
        self.kind = "kid" if self.animal else (k if k in KIND else "kid")
        if self.animal in ("elephant", "bear", "panda", "lion") and "height" not in s:
            s["height"] = .70
        self.P = dict(KIND[self.kind])
        self.h = unit * float(s.get("height", HEIGHT[self.kind]))
        rnd = random.Random(cid)
        self.skin = rgb(s.get("skin", rnd.choice(SKIN)))
        fur = {"monkey": "#7b5236", "cat": "#f2a541", "bear": "#8d5a3b", "bunny": "#f4f1f4", "dog": "#d9a066",
               "mouse": "#b8b8c8", "fox": "#ee7b30", "panda": "#ffffff", "pig": "#f7b2c4", "lion": "#e8a33d",
               "elephant": "#a9b4c8", "owl": "#9b7653", "chick": "#ffd84d"}
        if self.animal:
            self.skin = rgb(s.get("fur", s.get("skin", fur[self.animal])))
        self.hair = s.get("hair", "none" if self.animal else rnd.choice(["short", "bob", "ponytail", "spiky", "curly"]))
        self.hair_color = rgb(s.get("hair_color", "#bfbfbf" if self.kind == "elder" else "#2b1b12"))
        self.top = rgb(s.get("top", rnd.choice(["#ff6f91", "#4fc3f7", "#ffd54f", "#81c784", "#ba68c8", "#ff8a65"])))
        self.bottom = rgb(s.get("bottom", "#3f51b5"))
        self.shoes = rgb(s.get("shoes", "#3b2f2f"))
        self.dress = bool(s.get("dress", False))
        self.eye = rgb(s.get("eyes", "#3a2416"))
        self.acc = s.get("accessory", s.get("accessories", []))
        if isinstance(self.acc, str):
            self.acc = [self.acc]
        self.clothes = bool(s.get("clothes", not self.animal))
        rng = random.Random(hash(cid) & 0xFFFF)
        self.blinks, t = [], rng.uniform(.5, 2)
        while t < 3600:
            self.blinks.append(t)
            t += rng.uniform(2.2, 4.8)

    # -------------------------------------------------------------- draw one frame
    def render(self, pose, ss):
        if self.sprite is not None:
            return self._render_sprite(pose)
        h = self.h * ss
        P = self.P
        W, H = int(h * 1.35), int(h * 1.30)
        img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        d = ImageDraw.Draw(img, "RGBA")
        ow = max(2, h * .012)
        fx, fy = W / 2, H - h * .04
        leg, torso, tw, R, arm, limb = (P[k] * h for k in ("leg", "torso", "tw", "R", "arm", "limb"))
        breath = 1 + .012 * math.sin(pose["t"] * 2.4)
        hip_y = fy - leg - pose["crouch"] * h
        sh_y = hip_y - torso * .86 * breath
        lean = pose["lean"]
        cxb = fx + lean * h * .1
        # legs
        hipL, hipR = (fx - tw * .22, hip_y), (fx + tw * .22, hip_y)
        legc = self.bottom if self.clothes else self.skin
        footL = polar(*hipL, leg - limb * .3, pose["legL"])
        footR = polar(*hipR, leg - limb * .3, pose["legR"])
        shoe = self.shoes if self.clothes else shade(self.skin, .85)
        # tail (behind)
        if self.animal in ("monkey", "cat", "fox", "lion", "dog", "mouse", "pig"):
            tail = [(cxb - tw * .3, hip_y - torso * .1)]
            for i in range(1, 7):
                a = i / 6
                tail.append((cxb - tw * .3 - a * h * .22, hip_y - torso * .1 - math.sin(a * 3 + pose["t"] * 3) * h * .06 - a * h * .1))
            d.line(tail, fill=INK, width=int(limb * .7 + 2 * ow), joint="curve")
            d.line(tail, fill=self.skin if self.animal != "fox" else rgb("#ee7b30"), width=int(limb * .7), joint="curve")
        arm_c = self.top if (self.clothes and not self.animal) else self.skin
        shL, shR = (cxb - tw * .46, sh_y + limb * .4), (cxb + tw * .46, sh_y + limb * .4)
        # back arm (left) first
        handL = polar(*shL, arm, -pose["armL"])
        capsule(d, shL, handL, limb, shade(arm_c, .9), ow)
        oval(d, *handL, limb * .62, limb * .62, self.skin, ow)
        for hip, foot in ((hipL, footL), (hipR, footR)):
            capsule(d, hip, foot, limb * 1.1, legc, ow)
            oval(d, foot[0] + limb * .25, foot[1] + limb * .2, limb * .85, limb * .5, shoe, ow)
        # torso
        body = self.top if self.clothes else self.skin
        x0, x1 = cxb - tw / 2, cxb + tw / 2
        if self.dress:
            pts = [(x0 + tw * .08, sh_y), (x1 - tw * .08, sh_y), (x1 + tw * .12, hip_y + leg * .35), (x0 - tw * .12, hip_y + leg * .35)]
            d.polygon(pts, fill=body, outline=INK, width=int(ow))
        else:
            d.rounded_rectangle([x0, sh_y - limb * .2, x1, hip_y + limb * .4], radius=tw * .35, fill=body, outline=INK, width=int(ow))
        if self.animal:
            oval(d, cxb, (sh_y + hip_y) / 2 + limb * .3, tw * .3, torso * .33, shade(self.skin, 1.35))
        elif self.clothes:  # collar detail
            d.arc([cxb - tw * .18, sh_y - limb * .5, cxb + tw * .18, sh_y + limb * .6], 20, 160, fill=shade(body, .7), width=int(ow))
        # head
        hx = cxb + pose["head_dx"] * R + lean * h * .05
        hy = sh_y - R * .82 + pose["head_dy"] * R
        self._head(d, img, hx, hy, R, ow, pose)
        # front arm (right)
        handR = polar(*shR, arm, pose["armR"])
        capsule(d, shR, handR, limb, arm_c, ow)
        oval(d, *handR, limb * .62, limb * .62, self.skin, ow)
        if pose["tears"]:
            for k in (-1, 1):
                ty = hy + R * .15 + ((pose["t"] * 2.5 + (k > 0) * .5) % 1) * R * .9
                oval(d, hx + k * R * .45, ty, R * .07, R * .11, rgb("#6ec6ff"))
        if pose["facing"] < 0:
            img = img.transpose(Image.FLIP_LEFT_RIGHT)
        if ss > 1:
            img = img.reduce(ss)
        return img, (W / ss / 2, (H - h * .04) / ss)

    def _head(self, d, img, hx, hy, R, ow, pose):
        hc, sk = self.hair_color, self.skin
        st = self.hair
        # back hair / ears
        if st in ("bob", "long", "ponytail", "pigtails"):
            ln = 1.05 if st != "long" else 1.6
            d.rounded_rectangle([hx - R * 1.12, hy - R * 1.0, hx + R * 1.12, hy + R * ln], radius=R * .9, fill=hc, outline=INK, width=int(ow))
        if st == "ponytail":
            oval(d, hx - R * 1.15, hy - R * .25, R * .38, R * .7, hc, ow)
        if st == "pigtails":
            for k in (-1, 1):
                oval(d, hx + k * R * 1.2, hy + R * .1, R * .35, R * .55, hc, ow)
        a = self.animal
        if a in ("bear", "panda", "monkey", "mouse", "lion"):
            er = R * (.42 if a != "mouse" else .55)
            ec = rgb("#222222") if a == "panda" else sk
            if a == "lion":
                for i in range(14):
                    ang = i / 14 * math.tau
                    oval(d, hx + math.cos(ang) * R * 1.05, hy + math.sin(ang) * R * 1.0, R * .38, R * .38, rgb("#b5651d"), ow)
            for k in (-1, 1):
                ex = hx + k * R * (.95 if a == "monkey" else .72)
                ey = hy - R * (.0 if a == "monkey" else .72)
                oval(d, ex, ey, er, er, ec, ow)
                oval(d, ex, ey, er * .55, er * .55, shade(ec, 1.3) if a != "panda" else rgb("#444444"))
        if a in ("cat", "fox"):
            for k in (-1, 1):
                pts = [(hx + k * R * .35, hy - R * .75), (hx + k * R * .95, hy - R * 1.35), (hx + k * R * .95, hy - R * .3)]
                d.polygon(pts, fill=sk, outline=INK, width=int(ow))
        if a == "bunny":
            for k in (-1, 1):
                oval(d, hx + k * R * .4, hy - R * 1.35, R * .25, R * .7, sk, ow)
                oval(d, hx + k * R * .4, hy - R * 1.3, R * .12, R * .5, rgb("#f7a8c4"))
        if a == "dog":
            for k in (-1, 1):
                oval(d, hx + k * R * .95, hy - R * .05, R * .3, R * .62, shade(sk, .7), ow)
        if a == "elephant":
            for k in (-1, 1):
                oval(d, hx + k * R * 1.05, hy, R * .65, R * .8, sk, ow)
        if a == "pig":
            for k in (-1, 1):
                d.polygon([(hx + k * R * .4, hy - R * .8), (hx + k * R * .85, hy - R * 1.1), (hx + k * R * .85, hy - R * .5)], fill=sk, outline=INK, width=int(ow))
        if not a:
            for k in (-1, 1):
                oval(d, hx + k * R * .98, hy + R * .05, R * .16, R * .22, sk, ow)
        # head shape
        oval(d, hx, hy, R, R * .98, sk, ow)
        if a == "panda":
            for k in (-1, 1):
                oval(d, hx + k * R * .38, hy - R * .02, R * .26, R * .32, rgb("#222222"))
        if a in ("monkey", "bear", "dog", "fox", "cat", "lion", "mouse", "pig", "panda"):
            mc = rgb("#f3d7b6") if a == "monkey" else shade(sk, 1.45)
            if a == "monkey":
                oval(d, hx, hy + R * .12, R * .78, R * .66, mc)
            oval(d, hx, hy + R * .42, R * .42, R * .3, mc)
            oval(d, hx, hy + R * .3, R * .13, R * .09, rgb("#ff8fa3") if a == "pig" else INK)
        if a == "elephant":
            trunk = [(hx, hy + R * .3), (hx + R * .05, hy + R * .8), (hx + R * .25, hy + R * 1.1 + math.sin(pose["t"] * 2) * R * .08)]
            d.line(trunk, fill=INK, width=int(R * .34 + 2 * ow), joint="curve")
            d.line(trunk, fill=sk, width=int(R * .34), joint="curve")
        if a == "owl" or a == "chick":
            d.polygon([(hx - R * .12, hy + R * .22), (hx + R * .12, hy + R * .22), (hx, hy + R * .45)], fill=rgb("#ff9f1c"), outline=INK, width=int(ow))
        # front hair
        if st not in ("none", "bald") and not a:
            d.chord([hx - R * 1.08, hy - R * 1.12, hx + R * 1.08, hy + R * .32], 180, 360, fill=hc, outline=INK, width=int(ow))
            for i in range(5):  # fringe bumps
                bx = hx - R * .78 + i * R * .39
                oval(d, bx, hy - R * .44, R * .24, R * .17, hc)
            if st == "spiky":
                for i in range(5):
                    bx = hx - R * .8 + i * R * .4
                    d.polygon([(bx - R * .22, hy - R * .85), (bx, hy - R * 1.45), (bx + R * .22, hy - R * .85)], fill=hc, outline=INK, width=int(ow))
            if st == "curly":
                for i in range(7):
                    ang = math.pi + i / 6 * math.pi
                    oval(d, hx + math.cos(ang) * R * .95, hy - R * .25 + math.sin(ang) * R * .85, R * .28, R * .28, hc, ow)
            if st == "bun":
                oval(d, hx, hy - R * 1.15, R * .36, R * .32, hc, ow)
        self._face(d, hx, hy, R, ow, pose)
        acc = self.acc
        if "glasses" in acc:
            for k in (-1, 1):
                d.ellipse([hx + k * R * .38 - R * .27, hy - R * .25, hx + k * R * .38 + R * .27, hy + R * .25], outline=INK, width=int(ow * 1.2))
            d.line([(hx - R * .11, hy), (hx + R * .11, hy)], fill=INK, width=int(ow))
        if "mustache" in acc:
            for k in (-1, 1):
                oval(d, hx + k * R * .22, hy + R * .38, R * .25, R * .1, self.hair_color)
        if "cap" in acc:
            c = rgb("#e53935")
            d.chord([hx - R * 1.05, hy - R * 1.2, hx + R * 1.05, hy + R * .1], 180, 360, fill=c, outline=INK, width=int(ow))
            d.rounded_rectangle([hx, hy - R * .55, hx + R * 1.5, hy - R * .38], radius=R * .08, fill=shade(c, .8), outline=INK, width=int(ow))
        if "straw_hat" in acc or "hat" in acc:
            c = rgb("#e9c46a")
            oval(d, hx, hy - R * .62, R * 1.55, R * .28, c, ow)
            d.chord([hx - R * .8, hy - R * 1.45, hx + R * .8, hy - R * .25], 180, 360, fill=c, outline=INK, width=int(ow))
            d.rectangle([hx - R * .78, hy - R * .8, hx + R * .78, hy - R * .66], fill=rgb("#d62828"))
        if "bow" in acc:
            for k in (-1, 1):
                d.polygon([(hx + R * .55, hy - R * .85), (hx + R * .55 + k * R * .38, hy - R * 1.08), (hx + R * .55 + k * R * .38, hy - R * .6)], fill=rgb("#ff4d8d"), outline=INK, width=int(ow))
        if "scarf" in acc or "tie" in acc:
            d.polygon([(hx - R * .15, hy + R * 1.0), (hx + R * .15, hy + R * 1.0), (hx, hy + R * 1.6)], fill=rgb("#c62828"), outline=INK, width=int(ow))

    def _face(self, d, hx, hy, R, ow, pose):
        ex = pose["expr"]
        lx, ly = pose["look"]
        blink = pose["blink"]
        big = 1.12 if ex in ("surprised", "scared", "excited") else 1.0
        ey = hy - R * .02
        for k in (-1, 1):
            cx = hx + k * R * .38
            if blink or ex == "laugh":
                d.arc([cx - R * .2, ey - R * .12, cx + R * .2, ey + R * .12], 200 if ex == "laugh" else 20,
                      340 if ex == "laugh" else 160, fill=INK, width=int(ow * 1.4))
            else:
                rx, ry = R * .2 * big, R * .26 * big
                oval(d, cx, ey, rx, ry, (255, 255, 255, 255), ow * .7)
                px, py = cx + lx * rx * .45, ey + ly * ry * .4 + R * .03
                oval(d, px, py, R * .125 * big, R * .145 * big, self.eye)
                oval(d, px - R * .045, py - R * .06, R * .045, R * .045, (255, 255, 255, 255))
            # brows
            by = ey - R * .37 - (R * .08 if ex in ("surprised", "excited", "scared") else 0)
            tilt = {"angry": -1, "sad": 1, "scared": 1, "worried": 1}.get(ex, 0) * R * .1
            if ex == "thinking" and k > 0:
                by -= R * .08
            inner, outer = cx - k * R * .14, cx + k * R * .14
            d.line([(inner, by - tilt), (outer, by + tilt)], fill=shade(self.hair_color, .8) if not self.animal else INK, width=int(R * .07))
        if not self.animal or self.animal in ("monkey",):
            for k in (-1, 1):
                oval(d, hx + k * R * .6, hy + R * .3, R * .14, R * .08, (255, 120, 140, 110))
        # mouth
        my = hy + R * (.55 if self.animal in ("monkey", "bear", "dog", "fox", "cat", "lion", "mouse", "pig", "panda") else .45)
        o = pose["mouth"]
        mw = R * .36
        if o > .1 or ex in ("excited", "laugh", "surprised", "scared"):
            oo = max(o, .55 if ex in ("excited", "laugh") else .45 if ex in ("surprised", "scared") else 0)
            if ex in ("surprised", "scared") and o < .1:
                oval(d, hx, my, R * .12, R * .16, rgb("#7a1f2b"), ow * .7)
            else:
                hh = R * (.08 + .28 * oo)
                d.chord([hx - mw, my - hh, hx + mw, my + hh], 0, 180, fill=rgb("#7a1f2b"), outline=INK, width=int(ow * .8))
                d.rectangle([hx - mw * .7, my - 1, hx + mw * .7, my + hh * .12], fill=(255, 255, 255, 255))
                oval(d, hx, my + hh * .62, mw * .45, hh * .3, rgb("#ff7b8a"))
        elif ex in ("sad", "worried", "angry"):
            d.arc([hx - mw * .8, my, hx + mw * .8, my + R * .3], 200, 340, fill=INK, width=int(ow * 1.3))
        elif ex == "thinking":
            d.line([(hx - mw * .4, my + R * .05), (hx + mw * .5, my - R * .02)], fill=INK, width=int(ow * 1.3))
        else:
            d.arc([hx - mw, my - R * .2, hx + mw, my + R * .16], 20, 160, fill=INK, width=int(ow * 1.4))

    def _render_sprite(self, pose):
        """AI/user image characters: squash-stretch, hop, sway, talk pulses."""
        sp = self.sprite
        h = self.h
        w = int(sp.width * h / sp.height)
        sy = 1 + .02 * math.sin(pose["t"] * 2.4) + pose["mouth"] * .05 + pose["squash"]
        sx = 1 / max(.6, sy)
        img = sp.resize((max(1, int(w * sx)), max(1, int(h * sy))), Image.BICUBIC)
        ang = pose["sway"]
        if ang:
            img = img.rotate(ang, resample=Image.BICUBIC, expand=True)
        if pose["facing"] < 0:
            img = img.transpose(Image.FLIP_LEFT_RIGHT)
        return img, (img.width / 2, img.height)


# ------------------------------------------------------------------ actions -> pose
GESTURES = {"wave", "jump", "celebrate", "point", "think", "nod", "shake", "cry", "clap", "talk", "shrug", "bow", "dance", "hop"}


class Actor:
    def __init__(self, puppet: Puppet, cast, actions, W):
        self.p = puppet
        self.x0 = float(cast.get("x", .5))
        self.y = float(cast.get("y", 0))  # lift above ground (fraction of H)
        self.face0 = -1 if cast.get("facing", "right") == "left" else 1
        self.expr0 = cast.get("expression", "happy")
        self.layer = cast.get("layer", 0)
        self.acts = sorted([a for a in actions if a.get("who") == puppet.id], key=lambda a: float(a.get("at", 0)))
        self.W = W

    def state(self, t, talk_amp):
        x, facing, expr, look = self.x0, self.face0, self.expr0, (0.0, 0.0)
        moving, speed, gest = False, 0.0, []
        for a in self.acts:
            at, dur = float(a.get("at", 0)), float(a.get("dur", 1.0))
            do = a.get("do")
            if at > t:
                break
            if do in ("walk", "run", "enter", "move", "exit"):
                frm = float(a.get("from", x))
                to = float(a.get("to", x))
                if t < at + dur:
                    p = (t - at) / dur
                    x = lerp(frm, to, ease(p, "linear" if do == "run" else "inout"))
                    moving, speed = True, (2.0 if do == "run" else 1.0)
                    facing = 1 if to >= frm else -1
                else:
                    x = to
                    facing = 1 if to >= frm else -1
            elif do == "turn":
                facing = -1 if a.get("value", "left") == "left" else 1
            elif do in ("expression", "feel"):
                expr = a.get("value", "happy")
            elif do == "look":
                look = {"left": (-1, 0), "right": (1, 0), "up": (0, -1), "down": (0, 1), "center": (0, 0)}.get(a.get("value"), (0, 0))
            elif do in GESTURES and t < at + dur:
                gest.append((do, (t - at) / dur, a))
            elif do == "place":
                x = float(a.get("x", x))
        if "facing" in [a.get("do") for a in self.acts]:
            pass
        return x, facing, expr, look, moving, speed, gest

    def pose(self, t, mouth):
        x, facing, expr, look, moving, speed, gest = self.state(t, mouth)
        P = dict(t=t, legL=0.0, legR=0.0, armL=8.0, armR=8.0, lean=0.0, head_dx=0.0, head_dy=0.0,
                 crouch=0.0, lift=0.0, expr=expr, look=(look[0] * facing if look[0] else 0.0 + (.35 if not look[0] else 0), look[1]),
                 blink=False, mouth=mouth, tears=False, facing=facing, squash=0.0, sway=0.0)
        P["look"] = (look[0] if look[0] else .3, look[1])
        P["armL"] = 8 + 3 * math.sin(t * 1.7)
        P["armR"] = 8 + 3 * math.sin(t * 1.7 + 1)
        if moving:
            ph = t * 2 * math.pi * (1.6 * speed)
            amp = 26 if speed > 1 else 20
            P["legL"], P["legR"] = amp * math.sin(ph), -amp * math.sin(ph)
            P["armL"], P["armR"] = 10 + amp * .8 * math.sin(ph), 10 - amp * .8 * math.sin(ph)
            P["lift"] = abs(math.sin(ph)) * .025 * speed
            P["lean"] = .15 * speed
            P["sway"] = 4 * math.sin(ph)
            P["squash"] = -.03 * abs(math.sin(ph))
        for g, p, a in gest:
            if g == "wave":
                P["armR"] = 150 + 22 * math.sin(p * math.tau * 3)
                P["head_dx"] = .05 * math.sin(p * math.tau * 2)
            elif g in ("jump", "hop"):
                hgt = .16 if g == "jump" else .07
                P["lift"] = 4 * p * (1 - p) * hgt
                P["crouch"] = .03 if p < .12 or p > .9 else 0
                P["armL"] = P["armR"] = 40 + 100 * (4 * p * (1 - p))
                P["legL"], P["legR"] = -10, 10
                P["squash"] = .06 * math.sin(p * math.pi)
            elif g == "celebrate":
                P["armL"] = P["armR"] = 155 + 15 * math.sin(p * math.tau * 4)
                P["lift"] = abs(math.sin(p * math.tau * 2)) * .06
                if P["expr"] in ("happy", "neutral"):
                    P["expr"] = "excited"
            elif g == "point":
                P["armR"] = 95
            elif g == "think":
                P["armR"] = 150
                P["expr"] = "thinking"
                P["look"] = (.4, -.8)
                P["head_dx"] = .05
            elif g == "nod":
                P["head_dy"] = .07 * math.sin(p * math.tau * 3)
            elif g == "shake":
                P["head_dx"] = .1 * math.sin(p * math.tau * 3)
            elif g == "cry":
                P["expr"] = "sad"
                P["tears"] = True
                P["head_dy"] = .04
            elif g == "clap":
                c = abs(math.sin(p * math.tau * 4))
                P["armL"] = P["armR"] = -(28 + 22 * c)
            elif g == "shrug":
                P["armL"] = P["armR"] = 55
                P["head_dx"] = .06
            elif g == "bow":
                P["lean"] = .5 * math.sin(p * math.pi)
                P["head_dy"] = .25 * math.sin(p * math.pi)
            elif g == "dance":
                P["armL"] = 120 + 40 * math.sin(p * math.tau * 4)
                P["armR"] = 120 - 40 * math.sin(p * math.tau * 4)
                P["lift"] = abs(math.sin(p * math.tau * 4)) * .04
                P["sway"] = 8 * math.sin(p * math.tau * 2)
                P["legL"], P["legR"] = 15 * math.sin(p * math.tau * 4), -15 * math.sin(p * math.tau * 4)
            elif g == "talk":
                pass
        if mouth > .1:
            P["head_dy"] += .02 * mouth
        P["blink"] = any(b <= t < b + .12 for b in self.p.blinks) and P["expr"] != "laugh"
        return x, P


# ------------------------------------------------------------------ background + props
SKY = {"day": ("#6ec6ff", "#d8f1ff"), "sunset": ("#ff8a65", "#ffd59e"), "night": ("#0b1d4a", "#2a3f7a"),
       "morning": ("#9ad7ff", "#fff1c9"), "evening": ("#5b5fc7", "#ffb199")}
GROUND = {"grass": ("#7cc46b", "#5aa84e"), "field": ("#c9a96e", "#9c7a45"), "sand": ("#f4d9a0", "#e2bd78"),
          "dirt": ("#c79a6b", "#a97c50"), "snow": ("#f4f8ff", "#d6e4f5"), "road": ("#8a8f99", "#6e737d")}


def vgrad(w, h, top, bottom):
    t, b = np.array(rgb(top)[:3], float), np.array(rgb(bottom)[:3], float)
    a = np.linspace(0, 1, h)[:, None]
    row = (t * (1 - a) + b * a).astype(np.uint8)
    return Image.fromarray(np.repeat(row[:, None, :], w, axis=1), "RGB").convert("RGBA")


def draw_prop(d: ImageDraw.ImageDraw, kind, x, y, s, p=None, t=0.0, ow=3):
    """Props are drawn with their base at (x, y), scale s (~px of a kid's height)."""
    p = p or {}
    c = lambda k, dflt: rgb(p.get(k, dflt))  # noqa: E731
    if kind == "tree":
        oval(d, x, y - s * .02, s * .25, s * .05, (0, 0, 0, 40))
        d.rounded_rectangle([x - s * .07, y - s * .7, x + s * .07, y], radius=s * .03, fill=c("trunk", "#8d5a3b"), outline=INK, width=ow)
        leaf = c("color", "#4caf50")
        for (dx, dy, r) in ((0, -1.05, .42), (-.33, -.82, .32), (.33, -.84, .32), (0, -.72, .34)):
            oval(d, x + dx * s, y + dy * s, r * s, r * s * .9, leaf, ow)
        for (dx, dy) in ((-.12, -1.15), (.18, -.95)):
            oval(d, x + dx * s, y + dy * s, s * .09, s * .06, shade(leaf, 1.25))
        if p.get("fruit"):
            for (dx, dy) in ((-.2, -.9), (.15, -1.1), (.25, -.75), (-.05, -.68)):
                oval(d, x + dx * s, y + dy * s, s * .045, s * .045, c("fruit_color", "#ff5252"), ow * .6)
    elif kind == "pine":
        d.rectangle([x - s * .05, y - s * .2, x + s * .05, y], fill=rgb("#7b4b2a"), outline=INK, width=ow)
        for i in range(3):
            w = s * (.38 - i * .09)
            yy = y - s * (.15 + i * .28)
            d.polygon([(x - w, yy), (x + w, yy), (x, yy - s * .42)], fill=c("color", "#2e7d32"), outline=INK, width=ow)
    elif kind == "bush":
        col = c("color", "#43a047")
        for dx in (-.18, 0, .18):
            oval(d, x + dx * s, y - s * .13, s * .17, s * .14, col, ow)
        if p.get("flowers", True):
            for dx in (-.2, .05, .2):
                oval(d, x + dx * s, y - s * .2, s * .03, s * .03, rgb("#ffeb3b"))
    elif kind == "flower":
        g = float(p.get("grow", 1))
        hgt = s * .3 * g
        d.line([(x, y), (x, y - hgt)], fill=rgb("#388e3c"), width=max(2, int(s * .02)))
        if g > .4:
            col = c("color", "#ff4081")
            r = s * .05 * min(1, (g - .4) / .6)
            for i in range(5):
                a = i / 5 * math.tau + t
                oval(d, x + math.cos(a) * r, y - hgt + math.sin(a) * r, r * .75, r * .75, col, ow * .5)
            oval(d, x, y - hgt, r * .55, r * .55, rgb("#ffd54f"))
    elif kind in ("house", "hut"):
        wall, roof = c("wall", "#ffe0b2" if kind == "house" else "#d7b98e"), c("roof", "#e53935" if kind == "house" else "#a1887f")
        w, hh = s * .9, s * .6
        d.rectangle([x - w / 2, y - hh, x + w / 2, y], fill=wall, outline=INK, width=ow)
        d.polygon([(x - w * .62, y - hh), (x + w * .62, y - hh), (x, y - hh - s * .45)], fill=roof, outline=INK, width=ow)
        d.rectangle([x - w * .1, y - hh * .55, x + w * .1, y], fill=rgb("#8d5a3b"), outline=INK, width=ow)
        for k in (-1, 1):
            d.rectangle([x + k * w * .3 - s * .08, y - hh * .75, x + k * w * .3 + s * .08, y - hh * .45], fill=rgb("#bbdefb"), outline=INK, width=ow)
    elif kind == "barn":
        w, hh = s * 1.0, s * .65
        d.rectangle([x - w / 2, y - hh, x + w / 2, y], fill=c("wall", "#c62828"), outline=INK, width=ow)
        d.polygon([(x - w * .55, y - hh), (x + w * .55, y - hh), (x + w * .3, y - hh - s * .3), (x - w * .3, y - hh - s * .3)], fill=rgb("#6d4c41"), outline=INK, width=ow)
        d.rectangle([x - w * .18, y - hh * .6, x + w * .18, y], fill=rgb("#fff3e0"), outline=INK, width=ow)
        d.line([(x - w * .18, y - hh * .6), (x + w * .18, y)], fill=INK, width=ow)
        d.line([(x + w * .18, y - hh * .6), (x - w * .18, y)], fill=INK, width=ow)
    elif kind == "fence":
        w = s * float(p.get("width", 1.2))
        col = c("color", "#f5deb3")
        n = max(3, int(w / (s * .12)))
        for i in range(n + 1):
            px = x - w / 2 + i * w / n
            d.polygon([(px - s * .035, y), (px - s * .035, y - s * .22), (px, y - s * .26), (px + s * .035, y - s * .22), (px + s * .035, y)], fill=col, outline=INK, width=ow)
        for yy in (.08, .17):
            d.rectangle([x - w / 2, y - s * yy - s * .015, x + w / 2, y - s * yy + s * .015], fill=shade(col, .9), outline=INK, width=max(1, ow // 2))
    elif kind == "rock":
        oval(d, x, y - s * .08, s * .16, s * .1, c("color", "#9e9e9e"), ow)
    elif kind in ("pot_plant", "plant"):
        g = float(p.get("grow", 1))
        d.polygon([(x - s * .1, y - s * .16), (x + s * .1, y - s * .16), (x + s * .075, y), (x - s * .075, y)], fill=c("pot", "#d9734e"), outline=INK, width=ow)
        d.rectangle([x - s * .115, y - s * .19, x + s * .115, y - s * .15], fill=shade(c("pot", "#d9734e"), .85), outline=INK, width=ow)
        if g > 0:
            hgt = s * .35 * g
            sway = math.sin(t * 1.5) * s * .01
            d.line([(x, y - s * .18), (x + sway, y - s * .18 - hgt)], fill=rgb("#2e7d32"), width=max(3, int(s * .02)))
            for i in range(int(1 + g * 4)):
                ly = y - s * .2 - hgt * (i + 1) / 5
                k = 1 if i % 2 else -1
                oval(d, x + sway + k * s * .05, ly, s * .05 * min(1, g * 1.5), s * .025, rgb("#43a047"), ow * .5)
            if g > .75:
                r = s * .04 * (g - .75) / .25
                for (dx, dy) in ((-.05, .55), (.05, .7)):
                    oval(d, x + sway + dx * s, y - s * .18 - hgt * dy, r, r, c("fruit_color", "#e53935"), ow * .5)
    elif kind == "crops":
        w = s * float(p.get("width", 2))
        g = float(p.get("grow", 1))
        for i in range(int(w / (s * .12))):
            px = x - w / 2 + i * s * .12
            hh = s * .12 * g
            d.line([(px, y), (px, y - hh)], fill=rgb("#558b2f"), width=max(2, int(s * .015)))
            if g > .3:
                oval(d, px, y - hh, s * .025 * g, s * .035 * g, c("color", "#7cb342"))
    elif kind == "table":
        w = s * float(p.get("width", .9))
        top = c("color", "#a1887f")
        d.rectangle([x - w / 2, y - s * .42, x + w / 2, y - s * .37], fill=top, outline=INK, width=ow)
        for k in (-1, 1):
            d.rectangle([x + k * w * .42 - s * .025, y - s * .37, x + k * w * .42 + s * .025, y], fill=shade(top, .8), outline=INK, width=ow)
        if p.get("food", True):
            for dx in (-.25, 0, .25):
                oval(d, x + dx * w, y - s * .43, s * .07, s * .02, (255, 255, 255, 255), ow * .5)
                oval(d, x + dx * w, y - s * .45, s * .035, s * .02, rgb(random.Random(dx).choice(["#ff7043", "#ffca28", "#66bb6a"])))
    elif kind == "chalkboard":
        w, hh = s * 1.1, s * .55
        d.rectangle([x - w / 2, y - hh, x + w / 2, y], fill=rgb("#2e5e4e"), outline=rgb("#8d6e63"), width=int(ow * 3))
        for i in range(3):
            d.line([(x - w * .35, y - hh * (.75 - i * .2)), (x + w * (.1 + i * .08), y - hh * (.75 - i * .2))], fill=(255, 255, 255, 150), width=max(2, ow))
    elif kind == "window":
        w, hh = s * .5, s * .5
        d.rectangle([x - w / 2, y - hh, x + w / 2, y], fill=rgb(p.get("sky", "#9ad7ff")), outline=rgb("#ffffff"), width=int(ow * 3))
        d.line([(x, y - hh), (x, y)], fill=(255, 255, 255, 255), width=int(ow * 2))
        d.line([(x - w / 2, y - hh / 2), (x + w / 2, y - hh / 2)], fill=(255, 255, 255, 255), width=int(ow * 2))
    elif kind == "picture":
        d.rectangle([x - s * .15, y - s * .25, x + s * .15, y], fill=rgb("#fff8e1"), outline=rgb("#8d6e63"), width=int(ow * 2))
        d.polygon([(x - s * .12, y - s * .03), (x - s * .02, y - s * .15), (x + s * .12, y - s * .03)], fill=rgb("#81c784"))
        oval(d, x + s * .07, y - s * .18, s * .03, s * .03, rgb("#ffca28"))
    elif kind == "lamp":
        d.line([(x, y), (x, y - s * .5)], fill=INK, width=max(2, ow))
        d.polygon([(x - s * .1, y - s * .5), (x + s * .1, y - s * .5), (x + s * .06, y - s * .65), (x - s * .06, y - s * .65)], fill=rgb("#ffe082"), outline=INK, width=ow)
    elif kind == "sofa":
        col = c("color", "#7e57c2")
        d.rounded_rectangle([x - s * .5, y - s * .38, x + s * .5, y - s * .12], radius=s * .06, fill=col, outline=INK, width=ow)
        d.rounded_rectangle([x - s * .55, y - s * .22, x + s * .55, y - s * .02], radius=s * .06, fill=shade(col, 1.15), outline=INK, width=ow)
    elif kind == "sun":
        r = s * .18
        for i in range(12):
            a = i / 12 * math.tau + t * .2
            d.line([(x + math.cos(a) * r * 1.2, y + math.sin(a) * r * 1.2), (x + math.cos(a) * r * 1.6, y + math.sin(a) * r * 1.6)], fill=rgb("#ffca28"), width=max(3, int(r * .12)))
        oval(d, x, y, r, r, rgb("#ffd54f"), ow)
    elif kind == "moon":
        oval(d, x, y, s * .14, s * .14, rgb("#fff9c4"))
    elif kind == "star_burst":  # magic sparkle effect
        for i in range(8):
            a = i / 8 * math.tau + t * 3
            rr = s * .12 * (1 + .3 * math.sin(t * 6 + i))
            oval(d, x + math.cos(a) * rr, y + math.sin(a) * rr, s * .015, s * .015, rgb("#fff59d"))


def cloud_sprite(w, seed):
    rnd = random.Random(seed)
    img = Image.new("RGBA", (int(w * 1.2), int(w * .6)), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    base = img.height * .72
    for i in range(5):
        cx = w * (.2 + i * .2) + rnd.uniform(-w * .04, w * .04)
        r = w * rnd.uniform(.13, .22) * (1.2 if i in (1, 2, 3) else .9)
        d.ellipse([cx - r, base - r * 1.3, cx + r, base + r * .4], fill=(255, 255, 255, 235))
    d.rectangle([w * .15, base - w * .06, w * 1.0, base + w * .05], fill=(255, 255, 255, 235))
    return img


class Stage:
    def __init__(self, spec, W, H, unit, ss):
        self.W, self.H, self.ss = W, H, ss
        self.mx, self.my = .12, .08
        self.WW, self.WH = int(W * (1 + 2 * self.mx)), int(H * (1 + 2 * self.my))
        bg = spec.get("background", {}) if isinstance(spec.get("background"), dict) else {"preset": spec.get("background", "outdoor")}
        self.bg = bg
        self.indoor = bg.get("preset", "outdoor") in ("indoor", "room", "classroom", "kitchen", "bedroom")
        self.time = bg.get("time", "day")
        self.weather = None if self.indoor else bg.get("weather")
        if self.weather in ("rain", "storm") and self.time != "night":
            bg.setdefault("sky_top", "#5d6b7d")
            bg.setdefault("sky_bottom", "#9aa7b5")
            bg.setdefault("sun", False)
        self.ground_y = self.my * H + H * float(bg.get("ground", .74 if H > W else .84))
        self.unit = unit
        s = unit * .62  # kid height in px = prop scale reference
        self.s = s
        self.props = list(spec.get("props") or bg.get("props") or [])
        self.anim_props = [i for i, p in enumerate(self.props) if p.get("animated") or p.get("type") in ("flower", "pot_plant", "plant", "crops", "sun", "star_burst")]
        self.back = self._back()
        self.front = self._front()
        self.clouds = []
        if not self.indoor and self.time != "night":
            rnd = random.Random(7)
            for i in range(int(bg.get("clouds", 4))):
                w = rnd.uniform(.22, .38) * W
                self.clouds.append((cloud_sprite(w, i), rnd.uniform(0, self.WW), self.my * H + rnd.uniform(.04, .3) * H, rnd.uniform(8, 22)))

    def wx(self, x):
        return self.mx * self.W + x * self.W

    def _back(self):
        W, H, WW, WH = self.W, self.H, self.WW, self.WH
        bg = self.bg
        if self.indoor:
            wall = bg.get("wall", "#ffe9c7" if bg.get("preset") != "classroom" else "#d7ecd9")
            img = vgrad(WW, WH, shade(wall, 1.05), shade(wall, .92))
            return img
        top, bot = SKY.get(self.time, SKY["day"])
        img = vgrad(WW, WH, bg.get("sky_top", top), bg.get("sky_bottom", bot))
        d = ImageDraw.Draw(img, "RGBA")
        if self.time == "night":
            rnd = random.Random(3)
            for _ in range(140):
                x, y = rnd.uniform(0, WW), rnd.uniform(0, self.ground_y * .8)
                r = rnd.uniform(1, 3.2)
                d.ellipse([x - r, y - r, x + r, y + r], fill=(255, 255, 230, rnd.randint(120, 255)))
            draw_prop(d, "moon", WW * .78, self.ground_y * .22, self.s * 1.6, ow=0)
        elif bg.get("sun", True):
            sy = self.ground_y * (.55 if self.time == "sunset" else .2)
            draw_prop(d, "sun", WW * .8, sy, self.s * 1.2, ow=3)
        # distant hills
        far = shade(GROUND.get(bg.get("ground_type", "grass"), GROUND["grass"])[0], .85 if self.time != "night" else .45)
        gy = self.ground_y
        for k, (amp, base, col) in enumerate(((.10, .10, shade(far, 1.15)), (.07, .04, far))):
            pts = [(0, WH)]
            for i in range(0, WW + 20, 20):
                pts.append((i, gy - H * base - H * amp * (.5 + .5 * math.sin(i / WW * math.tau * (1.3 + k) + k))))
            pts.append((WW, WH))
            d.polygon(pts, fill=col)
        if bg.get("village"):
            rnd = random.Random(11)
            for i in range(6):
                x = rnd.uniform(.05, .95) * WW
                draw_prop(d, "house", x, gy - H * .045, self.s * .35, {"wall": "#e8d6c0", "roof": "#c0705a"}, ow=2)
        return img

    def _front(self):
        W, H, WW, WH = self.W, self.H, self.WW, self.WH
        img = Image.new("RGBA", (WW, WH), (0, 0, 0, 0))
        d = ImageDraw.Draw(img, "RGBA")
        gy = self.ground_y
        if self.indoor:
            floor = rgb(self.bg.get("floor", "#c8a27c"))
            d.rectangle([0, gy - H * .06, WW, WH], fill=floor)
            for i in range(0, WW, int(W * .12)):
                d.line([(i, gy - H * .06), (i - W * .05, WH)], fill=shade(floor, .9), width=3)
            d.rectangle([0, gy - H * .075, WW, gy - H * .06], fill=shade(self.bg.get("wall", "#ffe9c7"), .7))
        else:
            gt = self.bg.get("ground_type", "grass")
            top, bot = GROUND.get(gt, GROUND["grass"])
            if self.time == "night":
                top, bot = shade(top, .45), shade(bot, .45)
            g = vgrad(WW, int(WH - gy + H * .02), top, bot)
            img.paste(g, (0, int(gy - H * .02)))
            if gt == "field":
                for i in range(12):
                    yy = gy + (WH - gy) * (i / 12) ** 1.5
                    d.line([(0, yy), (WW, yy)], fill=shade(bot, .85), width=3)
            elif gt == "grass":
                rnd = random.Random(5)
                for _ in range(260):
                    x, y = rnd.uniform(0, WW), rnd.uniform(gy, WH)
                    d.line([(x, y), (x + rnd.uniform(-4, 4), y - rnd.uniform(6, 14))], fill=shade(top, .82), width=2)
            if self.bg.get("path"):
                d.polygon([(WW * .42, gy), (WW * .58, gy), (WW * .75, WH), (WW * .25, WH)], fill=rgb("#e0c28f"))
        ow = max(2, int(self.unit * .006))
        for i, p in enumerate(self.props):
            if i in self.anim_props or p.get("layer") == "front":
                continue
            self._draw_prop(d, p, 0.0, ow)
        return img

    def _draw_prop(self, d, p, t, ow):
        x = self.wx(float(p.get("x", .5)))
        y = self.my * self.H + self.H * float(p["y"]) if "y" in p else self.ground_y + float(p.get("depth", 0)) * self.H
        if p.get("type") in ("sun", "moon") and "y" not in p:
            y = self.ground_y * .25
        draw_prop(d, p.get("type", "tree"), x, y, self.s * float(p.get("scale", 1)), p, t, ow)


# ------------------------------------------------------------------ camera
def camera(spec, t, dur, focus):
    cam = spec.get("camera", "static")
    if isinstance(cam, dict):
        kind, cdict = cam.get("move", "static"), cam
    else:
        kind, cdict = cam, {}
    p = ease(t / max(dur, 1e-6))
    z, ox, oy = 1.0, 0.0, 0.0
    amt = float(cdict.get("amount", 1))
    if kind == "push-in":
        z = 1 + .14 * amt * p
    elif kind in ("pull-out", "reveal"):
        z = 1.16 - .16 * amt * p
    elif kind == "pan-right":
        ox = (-1 + 2 * p) * .08 * amt
    elif kind == "pan-left":
        ox = (1 - 2 * p) * .08 * amt
    elif kind == "crash-zoom":
        z = 1 + .35 * ease(min(1, t / .35), "out")
    elif kind == "tilt-up":
        oy = (1 - 2 * p) * .05
        z = 1.08
    elif kind == "static":
        z = 1.02 + .02 * p
    elif kind.startswith("follow"):
        z = 1.08
    elif kind == "close-up":
        z = 1.45 + .05 * p
    elif kind == "medium":
        z = 1.2 + .04 * p
    sh = float(cdict.get("shake", 6 if kind == "shake" else 0))
    if kind == "shake":
        z = 1.08
    return z, ox, oy, sh


# ------------------------------------------------------------------ render a scene
def render_scene(spec, out, W, H, fps, seconds, puppets=None, audio=None, audio_start=0.0, fast=False, log=print, audio_lead=0.0):
    """spec: motion block (background, props, cast, actions, camera, speaker). puppets: {id: puppet spec}."""
    ss = 1 if fast else 2
    unit = min(W * .9, H * .5)
    stage = Stage(spec, W, H, unit, ss)
    puppets = puppets or {}
    cast = spec.get("cast") or []
    actions = spec.get("actions") or []
    actors = []
    for c in cast:
        cid = c["id"] if isinstance(c, dict) else c
        c = c if isinstance(c, dict) else {"id": c}
        actors.append(Actor(Puppet(cid, puppets.get(cid, c.get("puppet")), unit), c, actions, W))
    n = max(1, int(round(seconds * fps)))
    env = None
    if audio:
        env = audio_envelope(audio, audio_start, max(.05, seconds - audio_lead), fps)
        if env is not None and audio_lead > 0:  # voice starts a little into the scene
            env = np.concatenate([np.zeros(int(round(audio_lead * fps))), env])
    speakers = spec.get("speaker") or []
    speakers = [speakers] if isinstance(speakers, str) else list(speakers)
    talk_windows = [(a["who"], float(a.get("at", 0)), float(a.get("at", 0)) + float(a.get("dur", 1)))
                    for a in actions if a.get("do") == "talk"]
    ow = max(2, int(unit * .006))
    cmd = [ffmpeg_exe(), "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(fps),
           "-i", "-", "-c:v", "libx264", "-preset", "ultrafast" if fast else "veryfast", "-crf", "24" if fast else "17",
           "-pix_fmt", "yuv420p", str(out)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    rnd_shake = random.Random(1)
    try:
        for f in range(n):
            t = f / fps
            # sky / back layer
            back = stage.back
            if stage.clouds:
                back = stage.back.copy()
                for spr, x0, y0, spd in stage.clouds:
                    x = (x0 + t * spd * W / 100) % (stage.WW + spr.width) - spr.width
                    back.alpha_composite(spr, (int(x), int(y0)))
            front = stage.front.copy()
            fd = ImageDraw.Draw(front, "RGBA")
            for i in stage.anim_props:
                p = dict(stage.props[i])
                for a in actions:
                    if a.get("do") == "grow" and int(a.get("prop", -1)) == i:
                        at, du = float(a.get("at", 0)), float(a.get("dur", 2))
                        p["grow"] = lerp(float(a.get("from", 0)), float(a.get("to", 1)), ease((t - at) / du)) if t >= at else float(a.get("from", 0))
                if p.get("layer") != "front":
                    stage._draw_prop(fd, p, t, ow)
            # actors
            focus = []
            for ac in sorted(actors, key=lambda a: a.layer):
                mouth = 0.0
                talking = ac.p.id in speakers or any(w == ac.p.id and s <= t < e for w, s, e in talk_windows)
                if talking:
                    mouth = (float(env[f]) if f < len(env) else 0.0) if env is not None else (.5 + .5 * math.sin(t * 18)) * (.6 if int(t * 3) % 4 else 0)
                x, pose = ac.pose(t, mouth)
                img, (ax, ay) = ac.p.render(pose, ss)
                wx = stage.wx(x)
                gy = stage.ground_y - ac.y * H - pose["lift"] * ac.p.h
                sw = ac.p.h * .32 * (1 - pose["lift"] * 2)
                fd.ellipse([wx - sw, stage.ground_y - sw * .18, wx + sw, stage.ground_y + sw * .12], fill=(0, 0, 0, 45))
                front.alpha_composite(img, (int(wx - ax), int(gy - ay)))
                focus.append((wx, gy - ac.p.h * .75))
            for p in stage.props:
                if p.get("layer") == "front":
                    stage._draw_prop(fd, p, t, ow)
            # camera
            z, ox, oy, sh = camera(spec, t, seconds, focus)
            if focus:
                fxw = sum(a for a, _ in focus) / len(focus)
                fyw = sum(b for _, b in focus) / len(focus)
            else:
                fxw, fyw = stage.WW / 2, stage.WH / 2
            cam = spec.get("camera", "static")
            follow = (cam if isinstance(cam, str) else "").startswith("follow")
            cw, ch = W / z, H / z
            cx = (fxw if (z > 1.001 or follow) else stage.WW / 2) + ox * W
            cy = (fyw if z > 1.15 else stage.WH / 2) + oy * H
            if sh:
                cx += rnd_shake.uniform(-sh, sh) * W / 400
                cy += rnd_shake.uniform(-sh, sh) * W / 400
            frame = None
            for layer, par in ((back, .45), (front, 1.0)):
                lx = stage.WW / 2 + (cx - stage.WW / 2) * par - cw / 2
                ly = stage.WH / 2 + (cy - stage.WH / 2) * par - ch / 2
                lx = max(0, min(stage.WW - cw, lx))
                ly = max(0, min(stage.WH - ch, ly))
                im = layer.resize((W, H), Image.BILINEAR, box=(lx, ly, lx + cw, ly + ch))
                frame = im if frame is None else Image.alpha_composite(frame, im)
            if stage.weather:
                frame = _weather(frame, stage.weather, t, W, H)
            if spec.get("vignette", True):
                frame = Image.alpha_composite(frame, _vignette(W, H))
            proc.stdin.write(frame.convert("RGB").tobytes())
            if f and f % (fps * 5) == 0:
                log(f"    motion {f}/{n} frames")
    finally:
        proc.stdin.close()
        proc.wait()
    if proc.returncode:
        raise RuntimeError("ffmpeg failed while encoding motion scene")
    return out


def _weather(frame, kind, t, W, H):
    """Rain / storm / snow particles in screen space (deterministic per frame time)."""
    ov = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov, "RGBA")
    rnd = random.Random(42)
    if kind in ("rain", "storm"):
        n = 180 if kind == "storm" else 120
        for _ in range(n):
            x0, y0, sp = rnd.uniform(0, W * 1.2), rnd.uniform(0, H), rnd.uniform(1.6, 2.4) * H
            y = (y0 + t * sp) % (H + 80) - 40
            x = (x0 - t * sp * .18) % (W * 1.2) - W * .1
            ln = H * .035
            d.line([(x, y), (x - ln * .18, y + ln)], fill=(220, 235, 255, 150), width=max(2, W // 540))
        if kind == "storm" and (t % 4.0) < .12:
            d.rectangle([0, 0, W, H], fill=(255, 255, 255, 120))
    elif kind == "snow":
        for _ in range(110):
            x0, y0, sp, r = rnd.uniform(0, W), rnd.uniform(0, H), rnd.uniform(.08, .16) * H, rnd.uniform(2, 6) * W / 1080
            y = (y0 + t * sp) % (H + 20) - 10
            x = x0 + math.sin(t * 1.3 + y0) * W * .02
            d.ellipse([x - r, y - r, x + r, y + r], fill=(255, 255, 255, 220))
    elif kind == "leaves":
        for _ in range(24):
            x0, y0, sp = rnd.uniform(0, W), rnd.uniform(0, H), rnd.uniform(.06, .12) * H
            y = (y0 + t * sp) % (H + 40) - 20
            x = (x0 + t * W * .05 + math.sin(t * 2 + y0) * W * .03) % W
            d.ellipse([x - 9, y - 5, x + 9, y + 5], fill=(240, 140, 40, 230))
    return Image.alpha_composite(frame, ov)


_VIG = {}


def _vignette(W, H):
    if (W, H) not in _VIG:
        y, x = np.ogrid[:H, :W]
        r = np.sqrt(((x - W / 2) / (W / 2)) ** 2 + ((y - H / 2) / (H / 2)) ** 2)
        a = (np.clip(r - .75, 0, 1) * 110).astype(np.uint8)
        arr = np.zeros((H, W, 4), np.uint8)
        arr[..., 3] = a
        _VIG[(W, H)] = Image.fromarray(arr, "RGBA")
    return _VIG[(W, H)]


# ------------------------------------------------------------------ CLI
DEMO = {
    "background": {"preset": "outdoor", "time": "day", "ground_type": "grass", "village": True},
    "props": [{"type": "tree", "x": .1, "fruit": True}, {"type": "house", "x": .85, "scale": 1.1},
              {"type": "pot_plant", "x": .55, "grow": 0}, {"type": "fence", "x": .3, "width": 1.5, "scale": .8},
              {"type": "bush", "x": .72, "layer": "front", "depth": .08}],
    "cast": [{"id": "meera", "x": -.15}, {"id": "dad", "x": .78, "facing": "left", "expression": "neutral"}],
    "actions": [{"who": "meera", "do": "walk", "from": -.15, "to": .38, "at": 0, "dur": 2},
                {"who": "meera", "do": "wave", "at": 2, "dur": 1.2},
                {"who": "dad", "do": "expression", "value": "surprised", "at": 2.2},
                {"do": "grow", "prop": 2, "from": 0, "to": 1, "at": 2.5, "dur": 2.5},
                {"who": "meera", "do": "point", "at": 3.2, "dur": 1.5},
                {"who": "dad", "do": "talk", "at": 3.4, "dur": 1.2},
                {"who": "meera", "do": "celebrate", "at": 5, "dur": 1.5},
                {"who": "dad", "do": "clap", "at": 5, "dur": 1.5},
                {"who": "dad", "do": "expression", "value": "excited", "at": 5}],
    "camera": "push-in",
    "speaker": [],
}
DEMO_PUPPETS = {
    "meera": {"kind": "kid", "skin": "#e8b48a", "hair": "ponytail", "hair_color": "#2b1b12", "top": "#ff6f91",
              "bottom": "#ffd54f", "dress": True, "accessory": ["bow"]},
    "dad": {"kind": "adult", "skin": "#c98d5f", "hair": "short", "top": "#4fc3f7", "bottom": "#3e4a7a",
            "accessory": ["mustache", "straw_hat"]},
}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("demo")
    d.add_argument("out")
    d.add_argument("--format", default="reel-9x16")
    d.add_argument("--seconds", type=float, default=6.5)
    d.add_argument("--fast", action="store_true")
    r = sub.add_parser("render")
    r.add_argument("spec")
    r.add_argument("out")
    r.add_argument("--format", default="reel-9x16")
    r.add_argument("--seconds", type=float, default=5)
    r.add_argument("--fps", type=int, default=30)
    r.add_argument("--audio")
    r.add_argument("--audio-start", type=float, default=0)
    r.add_argument("--fast", action="store_true")
    a = ap.parse_args()
    W, H = FORMATS[a.format]
    if a.cmd == "demo":
        render_scene(DEMO, a.out, W, H, 30, a.seconds, DEMO_PUPPETS, fast=a.fast)
    else:
        spec = json.loads(Path(a.spec).read_text(encoding="utf-8"))
        render_scene(spec, a.out, W, H, a.fps, a.seconds, spec.get("puppets"), a.audio, a.audio_start, a.fast)
    print(f"wrote {a.out}")


if __name__ == "__main__":
    main()
