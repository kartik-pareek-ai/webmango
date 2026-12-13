"""
media.py - what is in pictures/ and clips/, and what the code can see in it.

- list_media: every picture and clip with a number (the number on the contact sheet), size, length, and a shot id
  if the file name holds one (S05, s5, shot 5).
- text_bands: horizontal bands of BIG lettering in a picture (a headline), so crops keep them whole or leave them out.
- analyse_clip: per-frame signals of a Flow clip (motion, frozen stretches, sudden jumps, brightness/colour drift,
  line drop, a bump in pink-skin area = an extra hand or face) -> flagged stretches and the passing stretches.
- source_picture: which picture a clip was made from (its first frame looks like it).
"""
import os, re, math

import numpy as np
from PIL import Image, ImageFilter

from base import (PIC_EXT, CLIP_EXT, probe, decode_video, clamp)

SIG_W, SIG_H = 144, 256          # clip signals are measured on this small copy (24 fps)


# ============================================================================ listing
def shot_id_of(name):
    """'S05_hotel_x_2K.jpg' -> 5; 'shot 12 ...' -> 12; else None."""
    stem = os.path.splitext(name)[0]
    m = re.search(r'(?i)(?:^|[^a-z0-9])(?:s|shot[ _-]?)(\d{1,3})(?=[^0-9]|$)', stem)
    return int(m.group(1)) if m else None


def list_media(project):
    items = []
    for kind, sub, ext in (('picture', 'pictures', PIC_EXT), ('clip', 'clips', CLIP_EXT)):
        d = os.path.join(project, sub)
        if not os.path.isdir(d):
            continue
        for f in sorted(os.listdir(d), key=lambda s: s.lower()):
            if f.lower().endswith(ext) and not f.startswith('.'):
                items.append({'kind': kind, 'file': f, 'path': os.path.join(d, f), 'sid': shot_id_of(f)})
    for k, it in enumerate(items):
        it['n'] = k + 1
        st = os.stat(it['path'])
        it['key'] = '%d-%d' % (st.st_size, int(st.st_mtime))
        if it['kind'] == 'picture':
            with Image.open(it['path']) as im:
                it['w'], it['h'] = im.size
        else:
            p = probe(it['path'])
            it.update(w=p['w'], h=p['h'], duration=p['duration'], fps=p['fps'])
    return items


def find_item(items, ref):
    """A shot's "file" as a model writes it: the sheet number (7, "7", "#7"), the full name, the name without its
    extension, or a part of the name that only one file has. Returns the item or None."""
    if ref is None:
        return None
    m = re.fullmatch(r'(?i)\s*(?:s|shot)\s*0*(\d{1,3})\s*', str(ref))
    if m:                     # a shot id from message 1 ("S05"): the file whose name holds it, a clip first
        hits = [it for it in items if it.get('sid') == int(m.group(1))]
        clips = [it for it in hits if it['kind'] == 'clip']
        return (clips or hits or [None])[0]
    if isinstance(ref, (int, float)) or re.fullmatch(r'\s*#?\s*\d+\s*', str(ref)):
        n = int(re.sub(r'\D', '', str(ref)))
        return next((it for it in items if it['n'] == n), None)
    r = str(ref).strip().replace('\\', '/').split('/')[-1].lower()
    for it in items:
        if it['file'].lower() == r or os.path.splitext(it['file'])[0].lower() == r:
            return it
    hits = [it for it in items if r and r in it['file'].lower()]
    return hits[0] if len(hits) == 1 else None


# ============================================================================ pictures
def text_bands(path):
    """Bands (y0, y1 as 0..1 of the height) holding BIG lettering: a row of many separate thick dark strokes on a
    light ground, with clear rows above and below it (a line of type). Thin ink lines vanish under the erosion; a
    dark coat is one wide blob; a lattice or hatching has no clear rows around it; a face has skin between its strokes."""
    rgb = Image.open(path).convert('RGB')
    w = 480
    h = int(round(rgb.height * w / rgb.width))
    a = np.asarray(rgb.resize((w, h), Image.BILINEAR), np.float32)
    g = a.mean(-1)
    sat = (a.max(-1) - a.min(-1)) / np.maximum(a.max(-1), 1.0)
    dark = Image.fromarray(((g < 95) * 255).astype(np.uint8))
    thick = np.asarray(dark.filter(ImageFilter.MinFilter(3)).filter(ImageFilter.MaxFilter(3))) > 0
    light = (g > 150) & (sat < 0.28)                 # paper: light and nearly colourless (not pink skin, not sky)
    cover = thick.mean(axis=1)                       # share of each row covered by thick dark strokes
    band = max(6, int(h * 0.03))
    rows = []
    for y0 in range(0, h - band, max(2, band // 3)):
        sl = thick[y0:y0 + band]
        cols = sl.any(axis=0)
        runs, x = [], 0
        while x < w:
            if cols[x]:
                x1 = x
                while x1 < w and cols[x1]:
                    x1 += 1
                runs.append((x, x1))
                x = x1
            else:
                x += 1
        letters = [r for r in runs if 0.006 * w <= r[1] - r[0] <= 0.09 * w]
        span = (letters[-1][1] - letters[0][0]) / w if len(letters) >= 2 else 0.0
        bg = float(light[y0:y0 + band].mean())
        ok = len(letters) >= 7 and span >= 0.35 and bg >= 0.45 and len(letters) >= 0.6 * len(runs)
        if ok:
            # type sits on paper: the gaps between the letters are light. Between the eyes and brows of a face
            # they are skin, even when the sky beside the head is light.
            gap = ~cols[letters[0][0]:letters[-1][1]]
            ok = bool(gap.any()) and float(light[y0:y0 + band, letters[0][0]:letters[-1][1]][:, gap].mean()) >= 0.5
        rows.append((y0, y0 + band, ok))
    bands = []
    for y0, y1, ok in rows:
        if not ok:
            continue
        if bands and y0 <= bands[-1][1] + 2:
            bands[-1][1] = max(bands[-1][1], y1)
        else:
            bands.append([y0, y1])
    out = []
    for y0, y1 in bands:
        bh = y1 - y0
        if bh / h < 0.03 or bh / h > 0.24:           # one stray row is not a headline; a whole face is not type
            continue
        # a line of type has clear (light, nearly stroke-free) rows just above and below it
        gap = max(3, int(bh * 0.35))
        above = cover[max(0, y0 - gap):y0]
        below = cover[y1:min(h, y1 + gap)]
        clear = lambda c: len(c) == 0 or float(c.min()) < 0.045
        if not (clear(above) and clear(below)):
            continue
        out.append((round(max(0.0, y0 / h - 0.012), 3), round(min(1.0, y1 / h + 0.012), 3)))
    return out


INK_W, INK_H = 18, 32             # the ink map: where the drawing is busy (for cut-ins with no focus given)


def ink_map(path, at=None):
    """Where the drawing is: ink-line energy (dark thin strokes) plus colour accents (a saturated area that differs
    from its surroundings), on an 18 x 32 grid, normalised to sum 1. Flat skies, walls and floors score low, so a
    crop that keeps most of this mass keeps the people and objects. `at` = seconds into a clip (else a picture)."""
    if at is None:
        im = Image.open(path).convert('RGB')
    else:
        fr = first_frame(path, at=at, size=(270, 480))
        im = Image.fromarray(np.asarray(fr, np.uint8)) if fr is not None else Image.new('RGB', (270, 480))
    im = im.resize((270, 480), Image.BILINEAR)
    a = np.asarray(im, np.float32) / 255.0
    g = a.mean(axis=2)
    gx = np.abs(np.diff(g, axis=1))[:-1, :]
    gy = np.abs(np.diff(g, axis=0))[:, :-1]
    edge = np.maximum(gx, gy)
    dark = (g[:-1, :-1] < 0.40).astype(np.float32)
    ink = edge * (0.5 + dark)
    mx, mn = a.max(axis=2), a.min(axis=2)
    sat = (mx - mn) / np.maximum(mx, 1e-3)
    blur = np.asarray(Image.fromarray((sat * 255).astype(np.uint8)).filter(ImageFilter.BoxBlur(24)), np.float32) / 255.0
    accent = np.clip(np.abs(sat - blur) - 0.12, 0, None)[:-1, :-1]
    m = ink / max(1e-6, ink.mean()) + 0.6 * accent / max(1e-6, accent.mean() + 1e-3)
    h, w = m.shape
    grid = m[:h - h % INK_H, :w - w % INK_W].reshape(INK_H, h // INK_H, INK_W, w // INK_W).mean(axis=(1, 3))
    grid = grid / max(1e-9, grid.sum())
    return [[round(float(v), 5) for v in row] for row in grid]


def auto_window(grid, scale, keep=0.8, min_scale=1.24, prefer=(0.5, 0.42), slack=0.05):
    """The crop (centre x, centre y, scale) for a cut-in with no focus: the window at `scale` that holds the most of
    the ink map; if even the best one holds less than `keep` of it, the scale comes down, but never below min_scale: a cut-in must still read as a cut (position does the rest)."""
    g = np.asarray(grid, np.float64)
    H, W = g.shape
    ii = np.pad(g.cumsum(0).cumsum(1), ((1, 0), (1, 0)))
    s = scale
    best = (0.5, 0.5, 0.0)
    while True:
        wh, ww = max(1, int(round(H / s))), max(1, int(round(W / s)))
        wins = []
        for y in range(0, H - wh + 1):
            for x in range(0, W - ww + 1):
                v = ii[y + wh, x + ww] - ii[y, x + ww] - ii[y + wh, x] + ii[y, x]
                wins.append(((x + ww / 2) / W, (y + wh / 2) / H, v))
        top = max(w[2] for w in wins)
        # of the windows nearly as full as the best, the one nearest the usual film framing (faces upper middle)
        near = [w for w in wins if w[2] >= max(top - slack, min(keep, top))]
        best = min(near, key=lambda w: (w[0] - prefer[0]) ** 2 + (w[1] - prefer[1]) ** 2)
        if top >= keep or s <= min_scale + 1e-6:
            return round(best[0], 3), round(best[1], 3), round(s, 3), round(best[2], 3)
        s = max(min_scale, s - 0.04)


def thumb(path, size):
    im = Image.open(path).convert('RGB')
    im.thumbnail(size, Image.LANCZOS)
    return im


# ============================================================================ clips
def _hsv_sv(a):
    a = a.astype(np.float32) / 255.0
    mx = a.max(-1)
    mn = a.min(-1)
    s = np.where(mx > 0, (mx - mn) / np.maximum(mx, 1e-6), 0)
    return s.mean(axis=(1, 2)), mx.mean(axis=(1, 2))


def _skin(a):
    """Share of the frame in the style's flat rosy-pink skin (about #F08C90 and its shadow side)."""
    r, g, b = a[..., 0].astype(np.int16), a[..., 1].astype(np.int16), a[..., 2].astype(np.int16)
    m = (r > 185) & (r - g > 45) & (r - g < 125) & (b > g - 25) & (b < g + 40) & (r - b > 40)
    return m.mean(axis=(1, 2))


def _smooth(x, n):
    if n <= 1:
        return x.copy()
    k = np.ones(n) / n
    p = np.pad(x, (n // 2, n - 1 - n // 2), mode='edge')
    return np.convolve(p, k, mode='valid')


def _runs(mask):
    out, i, n = [], 0, len(mask)
    while i < n:
        if mask[i]:
            j = i
            while j < n and mask[j]:
                j += 1
            out.append((i, j))
            i = j
        else:
            i += 1
    return out


FROZEN_DIFF = 0.6       # mean frame-to-frame change (0-255 grey, small copy) below this = nothing moves
FROZEN_MIN = 0.6        # ... for this long (s) = a frozen stretch (reads as a still picture)
LATE_SHARE = 0.5        # without a model range, only the first half of a clip is used (Veo breaks in the 2nd half)
LATE_MIN = 3.0          # ... but at least its first 3 s


def late_cap(dur):
    return max(LATE_MIN, LATE_SHARE * dur)
TAIL = 0.3              # never the last 0.3 s
MARGIN = 0.2            # keep this far from a flagged stretch


def analyse_clip(path, dur=None, fps=24.0):
    """Signals and flags of one clip. Times are seconds into the clip."""
    a = decode_video(path, size=(SIG_W, SIG_H), fps=fps)
    n = len(a)
    if n < 6:
        return {'n': n, 'flags': [], 'passing': [], 'signals': {}}
    dur = dur or n / fps
    g = a.astype(np.float32).mean(-1)
    mot = np.abs(np.diff(g, axis=0)).mean(axis=(1, 2))
    mot = np.r_[mot[0], mot]
    sat, val = _hsv_sv(a)
    edge = (np.abs(np.diff(g, axis=2)) > 40).mean(axis=(1, 2))
    skin = _skin(a)
    q = int(round(fps * 0.25))
    ms, es, ss, vs, ks = _smooth(mot, q), _smooth(edge, q), _smooth(sat, q), _smooth(val, q), _smooth(skin, q)
    t = np.arange(n) / fps
    flags = []

    def flag(kind, i0, i1, why):
        flags.append({'kind': kind, 't0': round(max(0.0, i0 / fps), 2), 't1': round(min(dur, i1 / fps), 2), 'why': why})

    # frozen: nothing moves for FROZEN_MIN or longer
    lead = 0
    for i0, i1 in _runs(ms < FROZEN_DIFF):
        if i0 == 0 and (i1 - i0) / fps <= 0.6:
            lead = i1                                   # the start picture held for a moment: just skip it
            continue
        if (i1 - i0) / fps >= FROZEN_MIN:
            flag('frozen', i0, i1, 'nothing moves for %.1f s (reads as a still picture)' % ((i1 - i0) / fps))
    # sudden jump: one frame changes far more than the frames around it
    w = int(fps * 0.5)
    for i in range(2, n):
        loc = np.median(mot[max(0, i - w):min(n, i + w)])
        if mot[i] > max(5.0, 2.6 * loc) and mot[i] > 1.8 * max(mot[i - 1], 0.5):
            flag('jump', i - 3, i + 4, 'sudden change of the whole picture')
    # brightness / colour: a fast change (0.5 s) or a slow drift away from the start
    ref0 = max(lead, 0)
    vr, sr = np.median(vs[ref0:ref0 + w + 1]), np.median(ss[ref0:ref0 + w + 1])
    for i in range(w, n):
        dv, dsat = vs[i] - vs[i - w], ss[i] - ss[i - w]
        if (abs(dv) > 0.04 and abs(dsat) > 0.02) or abs(dv) > 0.06 or abs(dsat) > 0.045:
            flag('colour', i - w // 2, i + w // 2, 'brightness/colour jumps (%+.2f / %+.2f)' % (dv, dsat))
        elif abs(vs[i] - vr) > 0.05 or abs(ss[i] - sr) > 0.04:
            flag('drift', i, i + 1, 'brightness/colour drift from the start (%+.2f / %+.2f)' % (vs[i] - vr, ss[i] - sr))
    # lines: the ink lines thin out or smear fast (paper bending, wash-out, smear)
    for i in range(w, n):
        top = es[i - w:i].max()
        if top > 0.02 and es[i] < 0.80 * top:
            flag('lines', i - w // 2, i + w // 2, 'ink lines drop %.0f %% in 0.5 s' % (100 * (1 - es[i] / top)))
    # pink skin bump: skin area rises and falls back within ~2.5 s = an extra hand or a face that changes
    for i in range(n):
        before = ks[max(0, i - int(fps * 2)):i + 1].min()
        after = ks[i:min(n, i + int(fps * 2))].min()
        if ks[i] > 0.01 and ks[i] > 1.3 * before and ks[i] > 1.3 * after and ks[i] - min(before, after) > 0.012:
            flag('skin', i - 2, i + 3, 'pink skin area bumps up %.0f %% and back (an extra hand or face?)'
                 % (100 * (ks[i] / max(1e-6, min(before, after)) - 1)))
    flags = merge_flags(flags)
    cap = late_cap(dur)
    passing = passing_stretches(flags, dur, start=lead / fps, cap=cap)
    sig = {k: [round(float(x), 4) for x in v] for k, v in
           (('motion', mot), ('edges', es), ('saturation', ss), ('brightness', vs), ('skin', ks))}
    return {'n': n, 'fps': fps, 'duration': round(dur, 3), 'lead_still': round(lead / fps, 2), 'flags': flags,
            'late_cap': round(cap, 2), 'passing': passing, 'signals': sig}


def merge_flags(flags):
    out = []
    for f in sorted(flags, key=lambda f: (f['kind'], f['t0'])):
        if out and out[-1]['kind'] == f['kind'] and f['t0'] <= out[-1]['t1'] + 0.05:
            out[-1]['t1'] = max(out[-1]['t1'], f['t1'])
        else:
            out.append(dict(f))
    return sorted(out, key=lambda f: f['t0'])


def passing_stretches(flags, dur, start=0.0, cap=None, min_len=0.4):
    """Seconds that pass every code check (MARGIN kept from each flag), before the late cap and the last TAIL s."""
    end = min(dur - TAIL, cap if cap is not None else late_cap(dur))
    bad = sorted((max(0.0, f['t0'] - MARGIN), f['t1'] + MARGIN) for f in flags)
    out, p = [], start
    for b0, b1 in bad:
        if b0 > p:
            out.append((p, min(b0, end)))
        p = max(p, b1)
        if p >= end:
            break
    if p < end:
        out.append((p, end))
    return [(round(a, 2), round(b, 2)) for a, b in out if b - a >= min_len]


def parse_ranges(s, dur):
    """"0-2, 3.4-7.9" or [[0, 2], [3.4, 7.9]] -> [(0, 2), (3.4, 7.9)], kept inside the clip minus its last TAIL."""
    if s is None:
        return None
    if isinstance(s, str):
        rs = []
        for part in re.split(r'[,;]', s):
            m = re.match(r'\s*([\d.]+)\s*(?:-|to|–)\s*([\d.]+)\s*', part)
            if m:
                rs.append((float(m.group(1)), float(m.group(2))))
    else:
        rs = []
        for r in s:
            if isinstance(r, (list, tuple)) and len(r) == 2:
                rs.append((float(r[0]), float(r[1])))
    end = dur - TAIL
    rs = [(max(0.0, a), min(end, b)) for a, b in rs if min(end, b) - max(0.0, a) > 0.1]
    return sorted(rs) or None


def subtract_ranges(keep, skip):
    out = []
    for a, b in keep:
        segs = [(a, b)]
        for s0, s1 in skip:
            nxt = []
            for x, y in segs:
                if s1 <= x or s0 >= y:
                    nxt.append((x, y))
                else:
                    if s0 > x:
                        nxt.append((x, s0))
                    if s1 < y:
                        nxt.append((s1, y))
            segs = nxt
        out += segs
    return [(round(x, 2), round(y, 2)) for x, y in out if y - x >= 0.3]


def first_frame(path, at=0.0, size=(SIG_W, SIG_H)):
    a = decode_video(path, at=at, dur=0.2, size=size)
    return a[0] if len(a) else None


def similarity(img_a, img_b):
    """0..1: how alike two frames are (grey structure + colour), both given as arrays of the same size."""
    ga, gb = img_a.astype(np.float32).mean(-1), img_b.astype(np.float32).mean(-1)
    ga, gb = ga - ga.mean(), gb - gb.mean()
    ncc = float((ga * gb).sum() / math.sqrt((ga * ga).sum() * (gb * gb).sum() + 1e-9))
    ca, cb = img_a.reshape(-1, 3).mean(0), img_b.reshape(-1, 3).mean(0)
    col = 1.0 - min(1.0, float(np.abs(ca - cb).mean()) / 40.0)
    return round(0.75 * max(0.0, ncc) + 0.25 * col, 3)


def source_picture(clip_item, pictures, lead=0.0):
    """The picture this clip was made from (Flow clips start on their picture), or None. Returns (item, score)."""
    f0 = first_frame(clip_item['path'], at=lead)
    if f0 is None:
        return None, 0.0
    best = (None, 0.0)
    for p in pictures:
        im = Image.open(p['path']).convert('RGB').resize((SIG_W, SIG_H), Image.BILINEAR)
        s = similarity(f0, np.asarray(im))
        if s > best[1]:
            best = (p, s)
    return best if best[1] >= 0.80 else (None, best[1])
