"""
base.py - shared helpers for the CARTOON FILM engine (numpy + Pillow + ffmpeg only).

Adapted from FLOW FILM's base.py: easing, ffmpeg lookup (the imageio-ffmpeg binary first, so the kit runs on the
binary it ships with; ffprobe is never used), a forgiving JSON reader for files a model writes, the run log.
"""
import os, re, sys, json, math, shutil, subprocess

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)                       # the skill folder
ASSETS = os.path.join(ROOT, 'assets')
W, H, FPS = 1080, 1920, 24

PIC_EXT = ('.jpg', '.jpeg', '.png', '.webp')
CLIP_EXT = ('.mp4', '.mov', '.webm', '.m4v', '.mkv')
AUDIO_EXT = ('.mp3', '.wav', '.m4a', '.aac', '.ogg', '.flac', '.opus')


class Stop(Exception):
    """A plain-words problem the user can fix."""


def say(*a):
    print(*a, flush=True)


def offline():
    return os.environ.get('CARTOON_OFFLINE', '') not in ('', '0', 'no', 'false')


def clamp(x, a=0.0, b=1.0):
    return a if x < a else b if x > b else x


def lerp(a, b, t):
    return a + (b - a) * t


# ---------------------------------------------------------------------------- easing
def ease_io(x):
    """cosine ease in-out (the v2 camera moves)"""
    x = clamp(x)
    return 0.5 - 0.5 * math.cos(math.pi * x)


def power3_in(x):
    x = clamp(x)
    return x ** 3


def expo_out(x):
    x = clamp(x)
    return 1.0 if x >= 1 else 1 - 2 ** (-10 * x)


# ---------------------------------------------------------------------------- ffmpeg
_FF = None


def ffmpeg_exe():
    """The imageio-ffmpeg binary (the one the kit installs), else an ffmpeg on PATH. CARTOON_FFMPEG overrides."""
    global _FF
    if _FF:
        return _FF
    p = os.environ.get('CARTOON_FFMPEG')
    if not p:
        try:
            import imageio_ffmpeg
            p = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            p = shutil.which('ffmpeg')
    if not p:
        raise Stop('No ffmpeg found. Say start again: the setup installs it.')
    _FF = p
    return p


def run(cmd, what, text=True):
    r = subprocess.run(cmd, capture_output=True, text=text, **({'encoding': 'utf-8', 'errors': 'replace'} if text else {}))
    if r.returncode:
        err = r.stderr if text else r.stderr.decode('utf-8', 'replace')
        raise RuntimeError('%s failed: %s' % (what, err.strip()[-700:]))
    return r


def probe(path):
    """Duration (s), width, height, fps of a media file from ffmpeg's own header lines (no ffprobe)."""
    r = subprocess.run([ffmpeg_exe(), '-hide_banner', '-i', path], capture_output=True, text=True, encoding='utf-8',
                       errors='replace')
    s = r.stderr
    m = re.search(r'Duration:\s*(\d+):(\d+):([\d.]+)', s)
    dur = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)) if m else None
    w = h = fps = None
    mv = re.search(r'Stream #[^\n]*Video:[^\n]*?(\d{2,5})x(\d{2,5})[^\n]*?([\d.]+) fps', s)
    if mv:
        w, h, fps = int(mv.group(1)), int(mv.group(2)), float(mv.group(3))
    return {'duration': dur, 'w': w, 'h': h, 'fps': fps, 'audio': 'Audio:' in s}


def decode_audio(path, sr=48000, mono=False):
    raw = subprocess.run([ffmpeg_exe(), '-v', 'error', '-i', path, '-f', 'f32le', '-ac', '1' if mono else '2',
                          '-ar', str(sr), '-'], capture_output=True).stdout
    a = np.frombuffer(raw, np.float32)
    return a if mono else a.reshape(-1, 2)


def decode_video(path, at=0.0, dur=None, size=None, fps=None):
    """Frames of a clip as a uint8 array (n, h, w, 3). size=(w, h) scales (area filter); fps resamples."""
    vf = []
    if fps:
        vf.append('fps=%g' % fps)
    if size:
        vf.append('scale=%d:%d:flags=area' % size)
    cmd = [ffmpeg_exe(), '-v', 'error']
    if at > 0:
        cmd += ['-ss', '%.3f' % at]
    cmd += ['-i', path]
    if dur:
        cmd += ['-t', '%.3f' % dur]
    cmd += ['-an'] + (['-vf', ','.join(vf)] if vf else []) + ['-f', 'rawvideo', '-pix_fmt', 'rgb24', '-']
    raw = subprocess.run(cmd, capture_output=True).stdout
    if size:
        w, h = size
    else:
        p = probe(path)
        w, h = p['w'], p['h']
    n = len(raw) // (w * h * 3)
    return np.frombuffer(raw[:n * w * h * 3], np.uint8).reshape(n, h, w, 3)


# ---------------------------------------------------------------------------- files a model writes
def load_json_loose(path):
    """JSON as a weak model may write it: // comments, trailing commas and a BOM are forgiven."""
    with open(path, encoding='utf-8-sig') as f:
        s = f.read()
    s = re.sub(r'(?m)^\s*//.*$', '', s)
    s = re.sub(r'(?<!:)//[^\n"]*$', '', s, flags=re.M)
    s = re.sub(r',\s*([}\]])', r'\1', s)
    return json.loads(s)


def plain(o):
    """numpy numbers -> plain Python numbers (for JSON)."""
    if isinstance(o, dict):
        return {k: plain(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [plain(v) for v in o]
    if isinstance(o, np.integer):
        return int(o)
    if isinstance(o, np.floating):
        return round(float(o), 4)
    return o


def save_json(path, obj):
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(plain(obj), f, indent=1, ensure_ascii=False)
