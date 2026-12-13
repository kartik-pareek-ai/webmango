"""
sheets.py - proof sheets (JPG) the model reads before it says anything is right.

  contact.jpg      every picture and clip with its number, a 0-1 grid for "focus", detected big text in red
  clip_NN.jpg      one clip at 8 fps with timestamps, the code flags under each frame and the window in use
  shots.jpg        one frame per shot of the finished film (from the MP4), with time, source and window
  seams.jpg        each zoom-through: frames at 12 fps around the cut, anchored on the last outgoing and the first
                   incoming frame, with their zoom and blur
  cues.jpg         every sound cue: the frame before/after and the finished mix's waveform around it
"""
import os, math, subprocess

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from base import ASSETS, FPS, ffmpeg_exe, decode_video, decode_audio

BG = (16, 16, 18)
INK = (232, 232, 232)
DIM = (150, 150, 150)
GOLD = (230, 176, 18)
FLAG_COL = {'frozen': (70, 140, 255), 'jump': (235, 60, 60), 'colour': (255, 150, 40), 'drift': (255, 210, 60),
            'lines': (200, 90, 220), 'skin': (255, 105, 180), 'late': (120, 120, 120), 'skip': (90, 90, 90)}
_F = {}


def fnt(px):
    if px not in _F:
        try:
            _F[px] = ImageFont.truetype(os.path.join(ASSETS, 'fonts', 'Poppins-ExtraBold.ttf'), px)
        except OSError:
            _F[px] = ImageFont.load_default()
    return _F[px]


def _grid(im, step=0.1, col=(255, 255, 255)):
    d = ImageDraw.Draw(im, 'RGBA')
    w, h = im.size
    for k in range(1, 10):
        a = 110 if k == 5 else 55
        d.line([(w * k * step, 0), (w * k * step, h)], fill=col + (a,), width=1)
        d.line([(0, h * k * step), (w, h * k * step)], fill=col + (a,), width=1)
    f = fnt(max(9, w // 22))
    for k in (2, 4, 6, 8):
        d.text((w * k * step + 2, 1), '.%d' % k, font=f, fill=(255, 255, 255, 200), stroke_width=1, stroke_fill=(0, 0, 0, 200))
        d.text((1, h * k * step - f.size // 2), '.%d' % k, font=f, fill=(255, 255, 255, 200), stroke_width=1,
               stroke_fill=(0, 0, 0, 200))


def _wrap(text, width_px, f, d):
    words = text.replace('_', ' ').split()
    lines, cur = [], ''
    for w in words:
        t = (cur + ' ' + w).strip()
        if d.textlength(t, font=f) <= width_px:
            cur = t
        else:
            if cur:
                lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines


def contact_sheet(items, analysis, out, tw=240, th=427, cols=7):
    """All media, numbered, with the focus grid. Pictures with big text get their text bands in red."""
    pad, cap = 8, 64
    rows = (len(items) + cols - 1) // cols
    sheet = Image.new('RGB', (cols * (tw + pad) + pad, rows * (th + cap + pad) + pad + 40), BG)
    d = ImageDraw.Draw(sheet)
    d.text((pad, 8), 'CONTACT SHEET: number = what film.json calls "file"; grid lines every 0.1 (x across, y down) for "focus"',
           font=fnt(16), fill=INK)
    for k, it in enumerate(items):
        x, y = pad + (k % cols) * (tw + pad), 40 + pad + (k // cols) * (th + cap + pad)
        if it['kind'] == 'picture':
            im = Image.open(it['path']).convert('RGB').resize((tw, th), Image.BILINEAR)
        else:
            a = decode_video(it['path'], at=analysis.get(it['file'], {}).get('lead_still', 0.0), dur=0.1, size=(tw, th))
            im = Image.fromarray(a[0]) if len(a) else Image.new('RGB', (tw, th))
        bands = analysis.get(it['file'], {}).get('text', [])
        if bands:
            dd = ImageDraw.Draw(im, 'RGBA')
            for y0, y1 in bands:
                dd.rectangle([0, y0 * th, tw - 1, y1 * th], outline=(255, 40, 40, 255), width=2, fill=(255, 40, 40, 40))
        _grid(im)
        sheet.paste(im, (x, y))
        tag = '%d  %s' % (it['n'], 'PICTURE' if it['kind'] == 'picture' else 'CLIP %.1f s' % (it.get('duration') or 0))
        if it.get('sid'):
            tag += '  (shot S%02d)' % it['sid']
        d.rectangle([x, y, x + int(d.textlength(tag, font=fnt(15))) + 10, y + 22], fill=(0, 0, 0))
        d.text((x + 5, y + 2), tag, font=fnt(15), fill=GOLD if it['kind'] == 'clip' else INK)
        for j, ln in enumerate(_wrap(it['file'], tw, fnt(12), d)[:3]):
            d.text((x, y + th + 4 + j * 17), ln, font=fnt(12), fill=DIM)
    sheet.save(out, quality=86)
    return out


def text_overlay_sheet(items, analysis, out, tw=200, th=356, cols=7):
    """Pictures only, with the detected big-text bands (red) - to check the text detector."""
    pics = [it for it in items if it['kind'] == 'picture']
    rows = (len(pics) + cols - 1) // cols
    sheet = Image.new('RGB', (cols * (tw + 6) + 6, rows * (th + 30) + 6), BG)
    d = ImageDraw.Draw(sheet)
    for k, it in enumerate(pics):
        x, y = 6 + (k % cols) * (tw + 6), 6 + (k // cols) * (th + 30)
        im = Image.open(it['path']).convert('RGB').resize((tw, th), Image.BILINEAR)
        dd = ImageDraw.Draw(im, 'RGBA')
        for y0, y1 in analysis.get(it['file'], {}).get('text', []):
            dd.rectangle([0, y0 * th, tw - 1, y1 * th], outline=(255, 40, 40, 255), width=2, fill=(255, 40, 40, 50))
        sheet.paste(im, (x, y))
        d.text((x, y + th + 4), '%d  text: %s' % (it['n'], analysis.get(it['file'], {}).get('text', [])), font=fnt(11), fill=INK)
    sheet.save(out, quality=86)
    return out


def clip_sheet(it, an, used, out, tw=135, th=240, cols=12):
    """One clip at 8 fps. Under each frame: its time and coloured bars for the code flags; a green bar where the
    film uses it (from the plan), grey after the late cap. A small chart of the signals at the bottom."""
    a = decode_video(it['path'], size=(tw, th), fps=8)
    n = len(a)
    rows = (n + cols - 1) // cols
    head, cap, chart = 70, 34, 150
    W_ = cols * (tw + 4) + 8
    sheet = Image.new('RGB', (W_, head + rows * (th + cap) + chart + 30), BG)
    d = ImageDraw.Draw(sheet)
    d.text((8, 6), 'CLIP %d  %s  (%.2f s)' % (it['n'], it['file'], it.get('duration') or 0), font=fnt(18), fill=GOLD)
    fl = an.get('flags', [])
    legend = '   '.join('%s %.2f-%.2f' % (f['kind'], f['t0'], f['t1']) for f in fl) or 'no code flags'
    d.text((8, 32), 'flags: ' + legend[:220], font=fnt(12), fill=INK)
    d.text((8, 50), 'passing (code): %s    used in the film: %s' % (
        ', '.join('%.2f-%.2f' % tuple(p) for p in an.get('passing', [])) or '-',
        ', '.join('%.2f-%.2f' % tuple(u) for u in used) or '-'), font=fnt(12), fill=(140, 220, 140))
    for i in range(n):
        t = i / 8.0
        x, y = 8 + (i % cols) * (tw + 4), head + (i // cols) * (th + cap)
        sheet.paste(Image.fromarray(a[i]), (x, y))
        d.text((x + 3, y + th + 2), '%.3f s' % t, font=fnt(12), fill=INK)
        bars = [FLAG_COL.get(f['kind'], (200, 200, 200)) for f in fl if f['t0'] - 1e-3 <= t <= f['t1'] + 1e-3]
        for j, c in enumerate(bars[:3]):
            d.rectangle([x + 62 + j * 22, y + th + 6, x + 80 + j * 22, y + th + 14], fill=c)
        if any(u0 - 1e-3 <= t <= u1 + 1e-3 for u0, u1 in used):
            d.rectangle([x, y + th + 22, x + tw - 1, y + th + 28], fill=(60, 200, 90))
            d.rectangle([x, y, x + tw - 1, y + th - 1], outline=(60, 200, 90), width=3)
    # signal chart
    sig = an.get('signals', {})
    y0 = head + rows * (th + cap) + 10
    d.text((8, y0 - 2), 'motion (white)  edges (violet)  brightness (yellow)  skin (pink)   x = clip time', font=fnt(11), fill=DIM)
    y0 += 16
    cw, chh = W_ - 16, chart - 20
    dur = it.get('duration') or 1
    d.rectangle([8, y0, 8 + cw, y0 + chh], outline=(60, 60, 60))
    for s in range(int(dur) + 1):
        xx = 8 + cw * s / dur
        d.line([(xx, y0), (xx, y0 + chh)], fill=(50, 50, 50))
        d.text((xx + 2, y0 + chh - 14), '%d' % s, font=fnt(10), fill=DIM)
    for key, col in (('motion', (235, 235, 235)), ('edges', (200, 90, 220)), ('brightness', (255, 210, 60)),
                     ('skin', (255, 105, 180))):
        v = np.array(sig.get(key, []), np.float32)
        if len(v) < 2:
            continue
        lo, hi = float(v.min()), float(v.max())
        if hi - lo < 1e-6:
            hi = lo + 1
        pts = [(8 + cw * i / (len(v) - 1), y0 + chh - 4 - (chh - 8) * (float(x) - lo) / (hi - lo)) for i, x in enumerate(v)]
        d.line(pts, fill=col, width=1)
    sheet.save(out, quality=84)
    return out


def frames_at(video, times, size):
    """Frames of the finished film at film times (seconds), scaled to size."""
    out = []
    for t in times:
        # ffmpeg's -ss gives the first frame that STARTS at or after the time, so ask half a frame early for the
        # frame that is on screen at t (frame floor(t * fps))
        n = int(np.floor(t * FPS + 1e-6))
        ts = max(0.0, (n - 0.5) / FPS)
        raw = subprocess.run([ffmpeg_exe(), '-v', 'error', '-ss', '%.4f' % ts, '-i', video, '-frames:v', '1',
                              '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', '%dx%d' % size, '-'], capture_output=True).stdout
        out.append(Image.frombytes('RGB', size, raw) if len(raw) == size[0] * size[1] * 3 else Image.new('RGB', size))
    return out


def shots_sheet(video, plan, out, tw=216, th=384, cols=10):
    shots = plan['shots']
    rows = (len(shots) + cols - 1) // cols
    cap = 58
    sheet = Image.new('RGB', (cols * (tw + 4) + 4, rows * (th + cap) + 4), BG)
    d = ImageDraw.Draw(sheet)
    times = [sh['t0'] + (sh['t1'] - sh['t0']) * 0.6 for sh in shots]
    ims = frames_at(video, times, (tw, th))
    for k, (sh, im) in enumerate(zip(shots, ims)):
        x, y = 4 + (k % cols) * (tw + 4), 4 + (k // cols) * (th + cap)
        sheet.paste(im, (x, y))
        src = ('#%d clip %.2f-%.2f' % (sh['n'], sh['src'][0], sh['src'][1])) if sh['kind'] == 'clip' else '#%d picture' % sh['n']
        d.text((x + 2, y + th + 2), '%d  %.2f-%.2f  (%.2f s)' % (k + 1, sh['t0'], sh['t1'], sh['t1'] - sh['t0']),
               font=fnt(12), fill=INK)
        d.text((x + 2, y + th + 18), src + ('  cut-in' if sh.get('part', 0) else ''), font=fnt(11),
               fill=GOLD if sh['kind'] == 'clip' else DIM)
        tag = []
        if sh.get('seam_in'):
            tag.append('seam in')
        if sh.get('text'):
            tag.append('text kept')
        if sh.get('freeze'):
            tag.append('freeze %.2f' % sh['freeze'])
        if tag:
            d.text((x + 2, y + th + 34), ', '.join(tag), font=fnt(11), fill=(140, 220, 140))
    sheet.save(out, quality=86)
    return out


def seams_sheet(video, plan, out, tw=180, th=320):
    seams = [(k, sh) for k, sh in enumerate(plan['shots']) if sh.get('seam_in')]
    if not seams:
        im = Image.new('RGB', (600, 80), BG)
        ImageDraw.Draw(im).text((10, 30), 'no zoom-through seams in this film', font=fnt(16), fill=INK)
        im.save(out, quality=86)
        return out
    fps = plan['fps']
    offs = [-7, -5, -3, -1, 0, 2, 4, 6]
    sheet = Image.new('RGB', (len(offs) * (tw + 4) + 4, len(seams) * (th + 70) + 4), BG)
    d = ImageDraw.Draw(sheet)
    for r, (k, sh) in enumerate(seams):
        ic = int(round(sh['t0'] * fps))
        ims = frames_at(video, [(ic + o + 0.5) / fps for o in offs], (tw, th))
        y = 4 + r * (th + 70)
        prev = plan['shots'][k - 1]
        p_last, p_first = sh.get('seam_check', {}).get('out_last', {}), sh.get('seam_check', {}).get('in_first', {})
        d.text((6, y), 'SEAM into shot %d at %.3f s (frame %d): #%d -> #%d' % (k + 1, sh['t0'], ic, prev['n'], sh['n']),
               font=fnt(14), fill=GOLD)
        for j, (o, im) in enumerate(zip(offs, ims)):
            x = 4 + j * (tw + 4)
            sheet.paste(im, (x, y + 22))
            lab = 'f%+d' % o if o else 'CUT f0'
            if o == -1:
                lab = 'last out f-1'
            d.text((x + 2, y + 24 + th), lab, font=fnt(11), fill=(255, 120, 120) if o in (-1, 0) else INK)
        d.text((6, y + 44 + th), 'last outgoing: zoom x%.3f blur %.1f px | first incoming: zoom x%.3f (vs its shot) blur %.1f px'
               % (p_last.get('zoom', 0), p_last.get('blur', 0), p_first.get('zoom', 0), p_first.get('blur', 0)),
               font=fnt(12), fill=INK)
    sheet.save(out, quality=86)
    return out


def cues_sheet(video, report, out):
    SR = 16000
    a = decode_audio(video, sr=SR, mono=True)
    cells = []
    for c in report['cues']:
        t = c['t']
        cw, ch = 250, 336
        im = Image.new('RGB', (cw, ch), (24, 24, 24))
        f0, f1 = frames_at(video, [t - 0.10, t + 0.10], (120, 213))
        im.paste(f0, (2, 2))
        im.paste(f1, (128, 2))
        d = ImageDraw.Draw(im)
        y0, hh = 222, 66
        seg = a[max(0, int((t - 0.6) * SR)):int((t + 0.6) * SR)]
        n = cw - 4
        if len(seg):
            for x, b in enumerate(np.array_split(np.abs(seg), n)):
                v = float(b.max()) if len(b) else 0.0
                d.line([(2 + x, y0 + hh // 2 - v * hh / 2), (2 + x, y0 + hh // 2 + v * hh / 2)], fill=(150, 150, 150))
        xc = 2 + n // 2
        d.line([(xc, y0 - 4), (xc, y0 + hh + 4)], fill=GOLD, width=2)
        d.text((4, 292), '%d  %.2fs  %s' % (c['idx'], t, c['name'][:22]), font=fnt(11), fill=(235, 235, 235))
        d.text((4, 308), '%.1f dB under voice level  %s' % (c['under_VL'], 'over words' if c['talk'] else 'in a gap'),
               font=fnt(11), fill=(200, 200, 200))
        cells.append(im)
    cols = 7
    rows = max(1, (len(cells) + cols - 1) // cols)
    sheet = Image.new('RGB', (cols * 254, rows * 340), (10, 10, 10))
    for k, im in enumerate(cells):
        sheet.paste(im, ((k % cols) * 254, (k // cols) * 340))
    sheet.save(out, quality=84)
    return out
