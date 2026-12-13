"""
render.py - the picture: every shot of the plan as 1080x1920 frames at 24 fps, captions on top, H.264.

Moves are eased (cosine). Zoom-through seams (forward Z, velocity-matched): the outgoing shot's push speeds up
(power3.in) for the last 0.22 s to x1.2, pulled toward the next shot's centre, with blur up to 18 px; the cut lands at
peak blur; the incoming shot starts wider (x1/1.2) and keeps pushing (expo.out over 0.5 s) while the blur clears.
The exit is sampled at each frame's END, so the last outgoing frame reaches full zoom and blur. Captions are drawn
after the blur, so they stay sharp through a seam.
"""
import os, subprocess, time

import numpy as np
from PIL import Image, ImageFilter, ImageDraw

from base import W, H, ffmpeg_exe, decode_video, ease_io, power3_in, expo_out, say
import captions as CAP

ASPECT = W / H
_pics = {}


def picture(path):
    if path not in _pics:
        if len(_pics) > 6:
            _pics.clear()
        _pics[path] = Image.open(path).convert('RGB')
    return _pics[path]


def window(iw, ih, s, cx, cy):
    """Crop box (in source pixels) for zoom s (1 = the largest 9:16 frame) centred at (cx, cy) 0..1, kept inside."""
    if iw / ih > ASPECT:
        fw, fh = ih * ASPECT, ih
    else:
        fw, fh = iw, iw / ASPECT
    bw, bh = fw / s, fh / s
    x0 = min(max(cx * iw - bw / 2, 0), iw - bw)
    y0 = min(max(cy * ih - bh / 2, 0), ih - bh)
    return (x0, y0, x0 + bw, y0 + bh)


def seam(sh, t, fps):
    """(extra zoom, pull toward the next centre 0..1, blur px) of a shot at film time t."""
    z, pull, blur = 1.0, 0.0, 0.0
    so, si = sh.get('seam_out'), sh.get('seam_in')
    t0, t1 = sh['t0'], sh['t1']
    if so and t + 1.0 / fps > t1 - so['d']:
        e = power3_in(min(1.0, (t + 1.0 / fps - (t1 - so['d'])) / so['d']))
        z *= 1 + (so['z'] - 1) * e
        pull, blur = e, so['blur'] * e
    if si and t < t0 + si['d']:
        f = expo_out((t - t0) / si['d'])
        z *= si['frm'] + (1 - si['frm']) * f
        blur = max(blur, si['blur'] * (1 - f))
    return z, pull, blur


def shot_state(sh, t, fps):
    """Zoom, centre and blur of a shot at film time t (the numbers the frame is made from)."""
    mv = sh['move']
    e = ease_io((t - sh['t0']) / max(1e-6, sh['t1'] - sh['t0']))
    s = mv['s0'] + (mv['s1'] - mv['s0']) * e
    cx = mv['c0'][0] + (mv['c1'][0] - mv['c0'][0]) * e
    cy = mv['c0'][1] + (mv['c1'][1] - mv['c0'][1]) * e
    sz, pull, bl = seam(sh, t, fps)
    if sh.get('seam_out'):
        tx, ty = sh['seam_out']['c']
        cx, cy = cx + (tx - cx) * pull, cy + (ty - cy) * pull
    return max(1.0, s * sz), cx, cy, bl, sz


def _blur(img, b):
    return img.filter(ImageFilter.GaussianBlur(b)) if b > 0.3 else img


class ShotFrames:
    """Frames of one shot, at any film time inside it."""

    def __init__(self, sh, fps):
        self.sh, self.fps = sh, fps
        self.frames = None
        if sh['kind'] == 'clip':
            a = decode_video(sh['path'], at=sh['src'][0], dur=(sh['src'][1] - sh['src'][0]) + 0.15, fps=fps)
            self.frames = [Image.fromarray(x) for x in a]
            need = int(round((sh['src'][1] - sh['src'][0]) * fps))
            self.frames = self.frames[:max(1, need)]
        elif sh['kind'] == 'still':
            a = decode_video(sh['path'], at=sh['at'], dur=0.1)
            self.frames = [Image.fromarray(a[0])]

    def at(self, t):
        sh = self.sh
        s, cx, cy, bl, _ = shot_state(sh, t, self.fps)
        if sh['kind'] == 'picture':
            im = picture(sh['path'])
            res = Image.BICUBIC
        else:
            i = min(len(self.frames) - 1, max(0, int(round((t - sh['t0']) * self.fps))))   # past the end: hold
            im = self.frames[i]
            res = Image.LANCZOS
        box = window(im.width, im.height, s, cx, cy)
        return _blur(im.resize((W, H), res, box=box), bl)


def caption_layer(plan):
    out = []
    for c in plan['captions']:
        img = CAP.render(c['text'])
        out.append((c['t0'], c['t1'], img, CAP.position(img)))
    return out


def with_caption(img, t, caps):
    for a, b, c, pos in caps:
        if a <= t < b:
            img = img.convert('RGBA')
            img.alpha_composite(c, pos)
            return img.convert('RGB')
    return img


def seam_checks(plan):
    """The numbers at each seam: last outgoing frame and first incoming frame (zoom vs its own move, blur)."""
    fps = plan['fps']
    for k, sh in enumerate(plan['shots']):
        if not sh.get('seam_in'):
            continue
        pv = plan['shots'][k - 1]
        i_cut = int(round(sh['t0'] * fps))
        t_last, t_first = (i_cut - 1) / fps, i_cut / fps
        _, _, _, bo, zo = shot_state(pv, t_last, fps)
        _, _, _, bi, zi = shot_state(sh, t_first, fps)
        sh['seam_check'] = dict(cut_frame=i_cut, out_last=dict(zoom=round(zo, 3), blur=round(bo, 1)),
                                in_first=dict(zoom=round(zi, 3), blur=round(bi, 1)))


def stills(plan, out, cols=10):
    """One frame per shot (at 60 % of it) with its caption: the plan check before a full render."""
    caps = caption_layer(plan)
    tw, th = 216, 384
    shots = plan['shots']
    rows = (len(shots) + cols - 1) // cols
    sheet = Image.new('RGB', (cols * (tw + 4) + 4, rows * (th + 40) + 4), (16, 16, 18))
    d = ImageDraw.Draw(sheet)
    from sheets import fnt
    for k, sh in enumerate(shots):
        t = sh['t0'] + 0.6 * (sh['t1'] - sh['t0'])
        img = with_caption(ShotFrames(sh, plan['fps']).at(t), t, caps).resize((tw, th), Image.LANCZOS)
        x, y = 4 + (k % cols) * (tw + 4), 4 + (k // cols) * (th + 40)
        sheet.paste(img, (x, y))
        d.text((x + 2, y + th + 2), '%d  %.2f-%.2f  #%d %s' % (k + 1, sh['t0'], sh['t1'], sh['n'], sh['kind']),
               font=fnt(12), fill=(230, 230, 230))
        d.text((x + 2, y + th + 19), '%s %.2f>%.2f%s' % (sh['move']['how'], sh['move']['s0'], sh['move']['s1'],
                                                       '  SEAM' if sh.get('seam_in') else ''), font=fnt(11),
               fill=(150, 150, 150))
    sheet.save(out, quality=86)
    return out


def render(plan, out_mp4, progress=None):
    """The whole picture (no sound) -> out_mp4. Returns seconds taken."""
    t_start = time.time()
    fps = plan['fps']
    caps = caption_layer(plan)
    seam_checks(plan)
    tmp = out_mp4 + '.part.mp4'
    enc = subprocess.Popen([ffmpeg_exe(), '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', '%dx%d' % (W, H),
                            '-r', str(fps), '-i', '-', '-c:v', 'libx264', '-preset', 'medium', '-crf', '18',
                            '-maxrate', '12M', '-bufsize', '24M', '-pix_fmt', 'yuv420p', '-r', str(fps),
                            '-movflags', '+faststart', tmp], stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    total = int(round(plan['end'] * fps))
    n = 0
    try:
        for k, sh in enumerate(plan['shots']):
            sf = ShotFrames(sh, fps)
            i0, i1 = int(round(sh['t0'] * fps)), int(round(sh['t1'] * fps))
            for i in range(i0, min(i1, total)):
                t = i / fps
                enc.stdin.write(with_caption(sf.at(t), t, caps).tobytes())
                n += 1
            if progress:
                progress(k + 1, len(plan['shots']), n, total)
        enc.stdin.close()
    except BrokenPipeError:
        pass
    err = enc.stderr.read().decode('utf-8', 'replace')
    enc.wait()
    if enc.returncode:
        raise RuntimeError('the video encoder failed: %s' % err.strip()[-500:])
    os.replace(tmp, out_mp4)
    return round(time.time() - t_start, 1), n
