"""
sound.py - the soundtrack (numpy + ffmpeg; nothing synthesized).

    voice    the narration, 70 Hz high-pass and a peak limiter on the voice alone (oversampled), placed so its first
             word lands at the plan's lead
    effects  real recordings: the bundled CC0 set (whooshes, hits, riser, pop, boom) and story sounds from a small
             catalogue by keyword (door knock, stamp, paper, train, rain, ...), downloaded from Mixkit at render time
             into the user's sounds/ folder (never bundled)
    music    the user's own track in music/, else ONE Mixkit track by mood (downloaded at render time), started where
             the cuts and big hits land nearest its beat, side-chain ducked under the voice
    master   two-pass loudnorm to -14 LUFS, true peak <= -2.4 dBTP (MP4 <= -2.0), measured again on the MP4, plus a mono check

Levels are set and measured the way the approved reels were: each cue ALONE, its 50 ms RMS peak, against the voice
level VL (the median 50 ms RMS of the voice while it speaks). Hits sit ~4 dB under VL, whooshes ~7.5, effects whose
loud part lands on words >= 7.5, the bed ~17.5 dB under.
"""
import os, re, json, time, shutil, subprocess, urllib.request

import numpy as np

from base import ASSETS, ffmpeg_exe, decode_audio, offline, run, say, probe

SR = 48000
TARGET_I, CEIL_TP = -14.0, -2.4   # AAC adds 0.1-0.3 dB: -2.2 measured -2.1 on the MP4 once (the rule is <= -2.0)
VOICE_LIMIT_OVER_LUFS = 15.3       # the voice limiter sits this far above the voice's own loudness
UNDER = {'hit': 4.0, 'boom': 3.5, 'whoosh': 7.5, 'swish': 9.0, 'pop': 7.0, 'riser': 9.5, 'story': 8.0}
OVER_WORDS = 7.5                   # an effect whose loudest moment sits on a word is at least this far under VL
HIT_OVER_WORDS = 5.0               # ...except hits and booms: short, so they stay audible (brief: hits 2-6 dB under)
BED_UNDER = 17.4       # v2's measure: VL - (bed LUFS in the mix - 1 dB); the approved film sat at 17.4
DUCK = 'sidechaincompress=threshold=0.03:ratio=4:attack=35:release=550:makeup=1:knee=4'

SFX_DIR = os.path.join(ASSETS, 'sfx')
# bundled CC0 effects: key -> (file, kind, title, maker, link)
CC0 = {
    'whoosh_air': ('whip-woosh-air.ogg', 'whoosh', 'Whoosh', 'qubodup', 'https://freesound.org/people/qubodup/sounds/60013/'),
    'whoosh_low': ('whip-woosh-low.ogg', 'whoosh', 'woosh', 'florianreichelt', 'https://freesound.org/people/florianreichelt/sounds/683096/'),
    'swish': ('dissolve-swish.ogg', 'swish', 'swoosh', 'Halgrimm', 'https://freesound.org/people/Halgrimm/sounds/169867/'),
    'boom': ('title-boom.ogg', 'boom', 'Dramatic Hit', 'qubodup', 'https://freesound.org/people/qubodup/sounds/222517/'),
    'hit_low': ('punch-hit-low.ogg', 'hit', 'lowFrequency_explosion_001', 'Kenney (Sci-fi Sounds)', 'https://kenney.nl/assets/sci-fi-sounds'),
    'hit_body': ('punch-hit-body.ogg', 'hit', 'Oil Drum Soft Impact', 'DeVern', 'https://freesound.org/people/DeVern/sounds/524817/'),
    'riser': ('punch-riser.ogg', 'riser', 'Cinematic Riser #3 subtle', 'BeaconStudio', 'https://freesound.org/people/BeaconStudio/sounds/859482/'),
    'pop': ('kit-pop.ogg', 'pop', 'POP SFX Neutral', 'ethernel0', 'https://freesound.org/people/ethernel0/sounds/776016/'),
}

# Mixkit sound effects (Mixkit Sound Effects Free License), downloaded at render time into sounds/mixkit-<id>.mp3.
# at: 'peak' = loudest moment on the time, 'start' = file starts at the time. place: where in the line.
MIXKIT_SFX = {
    'drum_hit': dict(id=546, title='Mystery trailer drum hit', kind='hit', at='peak', dur=1.7, fade=0.9),
    'deep_impact': dict(id=563, title='Drum deep impact', kind='hit', at='peak', dur=1.8, fade=1.0),
    'stamp': dict(id=2182, title='Wood hard hit', kind='hit', at='peak', place='shot'),
    'paper': dict(id=2368, title='Signing on a paper', kind='story', at='start', dur=1.0, fade=0.35, fin=0.1, place='word'),
    'knock': dict(id=197, title='Knocking thick wooden door', kind='story', at='start', dur=0.62, fade=0.15, place='line_end'),
    'train_horn': dict(id=1654, title='Distant train horn', kind='story', at='start', dur=2.3, fade=0.9, place='before_line'),
    'train': dict(id=1636, title='Train passenger passing by rattle', kind='story', at='start', dur=3.6, fade=0.8, fin=0.3,
                  skip=8.0, place='word'),
    'rain': dict(id=2400, title='Heavy storm rain loop', kind='story', at='start', dur=4.0, fade=1.2, fin=0.6, place='line'),
    'thunder': dict(id=1296, title='Thunder', kind='story', at='peak', dur=3.0, fade=1.2, place='word'),
    'creak': dict(id=178, title='Creaking floorboard', kind='story', at='start', dur=1.2, fade=0.3, place='word'),
    'crowd': dict(id=461, title='Army crowd marching', kind='story', at='start', dur=3.0, fade=1.0, fin=0.5, place='line'),
}
MIXKIT_SFX_URL = 'https://assets.mixkit.co/active_storage/sfx/{id}/{id}-preview.mp3'
MIXKIT_SFX_LICENSE = 'Mixkit Sound Effects Free License (https://mixkit.co/license/#sfxFree)'
# story keywords (lowercase words or phrases in a narration line) -> catalogue keys
STORY_WORDS = [
    (('forge', 'forges', 'forged', 'stamp', 'stamps', 'stamped', 'seal', 'sealed'), ['stamp']),
    (('papers', 'letter', 'letters', 'contract', 'documents', 'signs', 'signed', 'sign'), ['paper']),
    (('secret meeting', 'door', 'knock', 'knocks', 'visits'), ['knock']),
    (('train', 'trains', 'railway'), ['train_horn', 'train']),
    (('rain', 'storm', 'raining'), ['rain']),
    (('thunder', 'lightning'), ['thunder']),
    (('crowd', 'army', 'soldiers', 'march', 'marches'), ['crowd']),
    (('creaks', 'floorboard', 'stairs', 'attic'), ['creak']),
]
TURN_WORDS = ('that night', 'but ', 'then ', 'suddenly', 'one day', 'years later', 'a month later', 'meanwhile',
              'the next day', 'phir', 'lekin', 'magar', 'achanak')
MUSIC = {
    'tension': dict(id=723, title='Other World', artist='Lily J'),
    'calm': dict(id=419, title='Pilates and Yoga', artist='Arulo'),
    'uplifting': dict(id=634, title='Your Breath', artist='Eugenio Mininni'),
}
MIXKIT_MUSIC_URL = 'https://assets.mixkit.co/music/{id}/{id}.mp3'
MIXKIT_MUSIC_LICENSE = 'Mixkit Stock Music Free License (https://mixkit.co/license/#musicFree)'
AUDIO_EXT = ('.mp3', '.wav', '.m4a', '.aac', '.ogg', '.flac', '.opus')


def db(x):
    return 20 * np.log10(max(float(x), 1e-9))


def env50(x):
    """50 ms moving RMS (dB) of the mono sum."""
    m = (x.mean(axis=1) if x.ndim == 2 else x).astype(np.float64) ** 2
    n = int(0.05 * SR)
    c = np.concatenate([[0.0], np.cumsum(m)])
    i = np.arange(len(m))
    i0, i1 = np.clip(i - n // 2, 0, len(m)), np.clip(i + n - n // 2, 0, len(m))
    return 10 * np.log10((c[i1] - c[i0]) / np.maximum(1, i1 - i0) + 1e-12)


def pocket(x, f0=2000.0, gain_db=-4.0, q=1.2):
    """A -4 dB dip around 2 kHz where the voice lives (zero-phase, by FFT), so the effects never sit on the words."""
    if len(x) < 16:
        return x
    A = 10 ** (gain_db / 40)
    w0 = 2 * np.pi * f0 / SR
    al = np.sin(w0) / (2 * q)
    b = np.array([1 + al * A, -2 * np.cos(w0), 1 - al * A])
    a = np.array([1 + al / A, -2 * np.cos(w0), 1 - al / A])
    n = 1 << int(np.ceil(np.log2(len(x) + 1024)))
    w = np.linspace(0, np.pi, n // 2 + 1)
    z = np.exp(-1j * w)
    H = np.abs((b[0] + b[1] * z + b[2] * z * z) / (a[0] + a[1] * z + a[2] * z * z))
    X = np.fft.rfft(x, n=n, axis=0)
    y = np.fft.irfft(X * (H[:, None] if x.ndim == 2 else H), n=n, axis=0)[:len(x)]
    return y.astype(np.float32)


# ============================================================================ files
def _download(url, dest, what):
    if offline():
        return False, 'offline: %s not downloaded' % what
    err = None
    for attempt in range(3):
        tmp = dest + '.part'
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (cartoon-film)'})
            with urllib.request.urlopen(req, timeout=60) as r, open(tmp, 'wb') as f:
                shutil.copyfileobj(r, f)
            if os.path.getsize(tmp) < 2000:
                raise RuntimeError('the download was too small')
            os.replace(tmp, dest)
            return True, None
        except Exception as e:
            err = e
            try:
                os.remove(tmp)
            except OSError:
                pass
            time.sleep(2 + 3 * attempt)
    return False, 'could not download %s (%s)' % (what, str(err)[:100])


def mixkit_sound(project, key):
    """Path of a catalogue sound in sounds/ (any file named mixkit-<id>...), downloading it if needed."""
    spec = MIXKIT_SFX[key]
    d = os.path.join(project, 'sounds')
    os.makedirs(d, exist_ok=True)
    for f in sorted(os.listdir(d)):
        if re.match(r'(?i)mixkit-%d(\D|$)' % spec['id'], f) and f.lower().endswith(AUDIO_EXT):
            return os.path.join(d, f), None
    dest = os.path.join(d, 'mixkit-%d.mp3' % spec['id'])
    ok, why = _download(MIXKIT_SFX_URL.format(id=spec['id']), dest, 'the "%s" sound (Mixkit #%d)' % (spec['title'], spec['id']))
    return (dest, None) if ok else (None, why)


def find_music(project, mood):
    """(path, credit) of the music: the user's own track in music/ wins; else the Mixkit track for the mood."""
    if mood in (None, '', 'none', 'off'):
        return None, 'no music (mood "none")'
    d = os.path.join(project, 'music')
    os.makedirs(d, exist_ok=True)
    own = sorted(f for f in os.listdir(d) if f.lower().endswith(AUDIO_EXT) and not f.lower().startswith('mixkit-'))
    if own:
        return os.path.join(d, own[0]), {'own': True, 'file': own[0]}
    tr = MUSIC.get(str(mood).lower()) or MUSIC['tension']
    cred = dict(tr, own=False, license=MIXKIT_MUSIC_LICENSE)
    for f in sorted(os.listdir(d)):
        if re.match(r'(?i)mixkit-%d(\D|$)' % tr['id'], f) and f.lower().endswith(AUDIO_EXT):
            return os.path.join(d, f), cred
    dest = os.path.join(d, 'mixkit-%d.mp3' % tr['id'])
    ok, why = _download(MIXKIT_MUSIC_URL.format(id=tr['id']), dest, 'the music "%s" (Mixkit #%d)' % (tr['title'], tr['id']))
    return (dest, cred) if ok else (None, why)


# ============================================================================ the beat grid (numpy)
def beat_grid(y, sr=22050, hop=512, nfft=2048):
    """Tempo and a constant beat grid of a music track, then checked against its kicks (below 120 Hz)."""
    nfr = 1 + (len(y) - nfft) // hop
    idx = np.arange(nfft)[None, :] + hop * np.arange(nfr)[:, None]
    win = np.hanning(nfft).astype(np.float32)
    S = np.abs(np.fft.rfft(y[idx] * win, axis=1))
    # onsets of the low end (kick and bass, below 150 Hz): in a music bed they sit on the beat; the full band also
    # holds off-beat hats and syncopation that pull the tempo to 3/2 or 2/3 (seen on Mixkit #723)
    L = np.log1p(100 * S[:, :int(150 * nfft / sr) + 1])
    flux = np.maximum(0.0, np.diff(L, axis=0)).sum(axis=1)
    oenv = np.r_[0.0, flux]
    oenv = oenv - np.convolve(oenv, np.ones(16) / 16, mode='same')
    oenv = np.maximum(0.0, oenv)
    fps = sr / hop
    x = oenv - oenv.mean()
    ac = np.correlate(x, x, mode='full')[len(x) - 1:]
    lags = np.arange(len(ac))
    bpm = 60.0 * fps / np.maximum(lags, 1)
    prior = np.exp(-0.5 * (np.log2(np.maximum(bpm, 1) / 120.0) / 0.5) ** 2)
    ok = (bpm >= 60) & (bpm <= 200)
    score = np.where(ok, ac * prior, -np.inf)
    l0 = int(np.argmax(score))
    if 1 <= l0 < len(ac) - 1:                         # parabolic peak for a fractional lag
        a_, b_, c_ = ac[l0 - 1], ac[l0], ac[l0 + 1]
        den = a_ - 2 * b_ + c_
        lag = l0 + (0.5 * (a_ - c_) / den if den else 0.0)
    else:
        lag = float(l0)
    coarse = lag / fps
    # period and phase together: the constant grid that collects the most onset energy over the whole track
    # (a 1-frame error in the lag is ~5 %, which drifts a long grid off the beat)
    fr = np.arange(len(oenv))
    best, period, phase = -1.0, coarse, 0.0
    for per in coarse * np.arange(0.97, 1.03, 0.0005):
        nb = int((len(oenv) / fps) / per)
        ph = np.arange(0, per, 0.5 / fps)
        t = ph[:, None] + per * np.arange(nb)[None, :]
        v = np.interp(t * fps, fr, oenv).sum(axis=1) / nb
        j = int(np.argmax(v))
        if v[j] > best:
            best, period, phase = float(v[j]), float(per), float(ph[j])
    nb = int((len(oenv) / fps) / period)
    c0 = (nfft / 2) / sr                              # frame i is centred at i*hop + nfft/2
    beats = c0 + phase + period * np.arange(nb)
    beats = beats[beats < len(y) / sr]
    # kicks, checked on the waveform: below 120 Hz (zero-phase), 20 ms RMS, the loudest point near each beat
    Y = np.fft.rfft(y)
    f = np.fft.rfftfreq(len(y), 1.0 / sr)
    Y[f > 120] *= np.clip((160 - f[f > 120]) / 40.0, 0, 1)
    low = np.fft.irfft(Y, n=len(y))
    k = int(0.02 * sr)
    env = np.sqrt(np.convolve(low * low, np.ones(k) / k, mode='same'))[::22]   # ~1 kHz
    efs = sr / 22.0
    thr = np.percentile(env, 75)
    offs = []
    for bt in beats:
        i0, i1 = int((bt - period / 2) * efs), int((bt + period / 2) * efs)
        if i0 < 0 or i1 >= len(env):
            continue
        j = i0 + int(np.argmax(env[i0:i1]))
        if env[j] >= thr:
            offs.append(j / efs - bt)
    med = float(np.median(offs)) if offs else 0.0
    shifted = abs(med) > 0.04 and len(offs) > 8
    if shifted:
        beats = beats + med
    rms_fps = fps
    rms = np.sqrt((S ** 2).mean(axis=1))
    return dict(bpm=60.0 / period, period=period, beats=beats, kick_offset=med, kicks_checked=len(offs),
                shifted=shifted, rms=rms, rms_fps=rms_fps, duration=len(y) / sr)


def pick_offset(g, end, cuts, big):
    """Where to start the track so the cuts and big hits land nearest the beat, never on a quiet stretch."""
    rms, fps = g['rms'], g['rms_fps']
    rt = np.arange(len(rms)) / fps
    ref = np.percentile(rms, 60)
    best = None
    for o in np.arange(0.0, max(0.01, g['duration'] - end - 1.0), 0.01):
        seg = rms[(rt >= o) & (rt < o + end)]
        if seg.size == 0 or np.percentile(seg, 10) < ref * 0.25:
            continue
        head = rms[(rt >= o) & (rt < o + 1.5)]
        if head.size == 0 or head.mean() < ref * 0.5:
            continue
        bt = g['beats'] - o
        err = lambda t: float(np.min(np.abs(bt - t)))
        score = (np.mean([err(t) for t in cuts]) if cuts else 0) + 2 * (np.mean([err(t) for t in big]) if big else 0)
        if best is None or score < best[0]:
            best = (score, o)
    if best is None:
        return 0.0, []
    o = round(float(best[1]), 2)
    bt = g['beats'] - o
    errs = [(round(t, 2), int(round(1000 * float((bt - t)[np.argmin(np.abs(bt - t))])))) for t in sorted(set(cuts + big))]
    return o, errs


# ============================================================================ cues
def _line_text(plan, L):
    return ' '.join(w['w'] for w in plan['words'] if w['line'] == L)


def _norm_line(s):
    return ' ' + re.sub(r'[^a-z0-9 ]', '', s.lower().replace('...', ' ').replace('’', "'")) + ' '


def cue_list(plan, film):
    """The sound beats of the film from the plan, the narration and film.json (code defaults first)."""
    fw, shots, end = plan['words'], plan['shots'], plan['end']
    cues = []

    def add(key, t, **kw):
        cues.append(dict(key=key, t=round(t, 3), **kw))
    nl = plan['lines']
    lw = {L: [i for i, w in enumerate(fw) if w['line'] == L] for L in range(nl)}
    lw = {L: v for L, v in lw.items() if v}
    pause_after = lambda i: (fw[i + 1]['ws'] - fw[i]['we']) if i + 1 < len(fw) else 9.0
    # 1. open: a soft swish under the first frame
    add('swish', 0.0, at='start', why='open')
    # 2. cuts: whooshes on cuts to a new source (alternating takes), seams always; cut-ins stay quiet
    last_w, alt = -9.0, 0
    for k in range(1, len(shots)):
        sh, pv = shots[k], shots[k - 1]
        if sh.get('seam_in'):
            add('whoosh_low', sh['t0'], why='zoom-through into shot %d' % (k + 1))
            last_w = sh['t0']
            continue
        if sh['n'] == pv['n'] and sh['kind'] == pv['kind']:
            continue
        if sh['t0'] - last_w < 1.6:
            add('swish', sh['t0'] - 0.12, at='start', why='cut to shot %d (soft: a whoosh just before)' % (k + 1))
        else:
            add(('whoosh_air', 'whoosh_low')[alt % 2], sh['t0'], why='cut to shot %d' % (k + 1))
            alt += 1
            last_w = sh['t0']
    # 3. the hook: a hit in the pause after line 1
    L0 = min(lw)
    i_last = lw[L0][-1]
    t_hook = fw[i_last]['we'] + 0.05 if pause_after(i_last) >= 0.25 else fw[i_last + 1]['ws'] - 0.06
    add('drum_hit', t_hook, fallback='boom', dur=1.7, fade=0.9, big=True, why='hook (end of line 1)')
    # 4. a name reveal ("his name is ...")
    for L, ids in lw.items():
        if 'name is' in _norm_line(_line_text(plan, L)) or ' naam ' in _norm_line(_line_text(plan, L)):
            if L != L0:
                add('hit_low', fw[ids[-1]]['we'] + 0.06, dur=0.9, fade=0.4, why='name reveal (line %d)' % (L + 1))
            break
    # 5. text picture reveal: a hit as the big lettering comes on
    for k, sh in enumerate(shots):
        if k and sh.get('text') and sh['phase'] == 0 and shots[k - 1]['n'] != sh['n']:
            add('hit_body', sh['t0'], why='text reveal (shot %d)' % (k + 1))
    # 6. the turn: one line that starts with a turn word, nearest 2/3 of the film -> riser into it + deep impact
    turns = [L for L, ids in lw.items() if L != L0 and any(_norm_line(_line_text(plan, L)).startswith(' ' + tw.strip() + ' ')
                                                       or _norm_line(_line_text(plan, L)).startswith(' ' + tw)
                                                       for tw in TURN_WORDS)]
    if turns:
        L = min(turns, key=lambda q: abs(fw[lw[q][0]]['ws'] - 0.66 * end))
        tc = fw[lw[L][0]]['ws'] - 0.06
        add('riser', tc, at='end', why='riser into the turn (line %d)' % (L + 1))
        add('deep_impact', tc, fallback='hit_low', dur=1.8, fade=1.0, big=True, why='the turn (line %d)' % (L + 1))
    # 7. payoff pop: the words after a "..." inside a line
    pops = 0
    for i in range(len(fw) - 1):
        if pops < 2 and re.search(r'(\.\.\.|…)$', fw[i]['w']) and fw[i + 1]['line'] == fw[i]['line']:
            add('pop', fw[i + 1]['ws'] - 0.06, why='payoff after "..." (line %d)' % (fw[i]['line'] + 1))
            pops += 1
    # 8. story sounds by keyword (film.json "sound": key adds one, "none" turns them off for that line)
    asked = {}
    for e in (film.get('shots') or []):
        if isinstance(e, dict) and e.get('sound') is not None:
            try:
                asked.setdefault(int(e.get('line', 0)) - 1, []).extend(
                    k for k in re.split(r'[,;+ ]+', str(e['sound']).strip().lower()) if k)
            except (TypeError, ValueError):
                pass
    nstory = 0
    for L, ids in sorted(lw.items()):
        text = _norm_line(_line_text(plan, L))
        keys, kw_word = [], None
        if L in asked:
            keys = [k for k in asked[L] if k in MIXKIT_SFX]
            if 'none' in asked[L]:
                continue
        if not keys:
            for words, ks in STORY_WORDS:
                hit = next((w for w in words if (' ' + w + ' ') in text), None)
                if hit:
                    keys, kw_word = ks, hit
                    break
        if not keys or nstory >= 6:
            continue
        nstory += 1
        first = kw_word.split()[0] if kw_word else None
        iw = next((i for i in ids if first and re.sub(r'[^a-z0-9]', '', fw[i]['w'].lower()) == first), ids[0])
        for key in keys:
            sp = MIXKIT_SFX[key]
            place = sp.get('place', 'word')
            if place == 'shot':        # on the cut of the shot that shows it (the line's first shot)
                sh = next((s for s in shots if s['line'] == L), None)
                t = sh['t0'] if sh else fw[ids[0]]['ws'] - 0.06
            elif place == 'line_end':
                t = fw[ids[-1]]['we'] + 0.05
            elif place == 'before_line':
                t = fw[ids[0]]['ws'] - 0.45
            elif place == 'line':
                t = fw[ids[0]]['ws'] - 0.2
            else:
                t = fw[iw]['ws']
            add(key, t, big=(sp['kind'] == 'hit'), why='story: "%s" (line %d)' % (kw_word or key, L + 1))
    # 9. the ending: a boom right after the last word, trimmed before the end and faded
    add('boom', fw[-1]['we'] + 0.04, dur=1.6, fade=1.0, big=True, why='ending')
    return sorted(cues, key=lambda c: c['t'])


def cue_audio(project, c):
    """(stereo float32 at SR, spec, credit) for a cue, or (None, None, why)."""
    key = c['key']
    if key in CC0:
        f, kind, title, maker, link = CC0[key]
        path = os.path.join(SFX_DIR, f)
        cred = '"%s" by %s, CC0 - %s' % (title, maker, link)
        spec = dict(kind=kind, at=c.get('at', 'peak'), dur=c.get('dur'), fade=c.get('fade', 0.25), fin=0.0, skip=0.0)
    elif key in MIXKIT_SFX:
        sp = MIXKIT_SFX[key]
        path, why = mixkit_sound(project, key)
        if path is None:
            fb = c.get('fallback')
            if fb:
                c2 = dict(c, key=fb)
                a, spec, cred = cue_audio(project, c2)
                return a, spec, cred if a is not None else why
            return None, None, why
        cred = '"%s", Mixkit #%d, %s' % (sp['title'], sp['id'], MIXKIT_SFX_LICENSE)
        spec = dict(kind=sp['kind'], at=c.get('at', sp.get('at', 'peak')), dur=c.get('dur', sp.get('dur')),
                    fade=c.get('fade', sp.get('fade', 0.25)), fin=sp.get('fin', 0.0), skip=sp.get('skip', 0.0))
    else:
        return None, None, 'unknown sound "%s"' % key
    a = decode_audio(path, sr=SR)
    if not len(a):
        return None, None, 'could not read %s' % os.path.basename(path)
    a = a / max(float(np.abs(a).max()), 1e-6)
    if spec['skip']:
        a = a[int(spec['skip'] * SR):]
    if spec['dur']:
        a = a[:int(spec['dur'] * SR)]
    a = np.array(a, np.float32)
    if spec['fin']:
        m = min(len(a), int(spec['fin'] * SR))
        a[:m] *= np.linspace(0, 1, m, dtype=np.float32)[:, None]
    return a, spec, cred


def build_bus(project, cues, fw, end, VL, notes):
    """All cues placed and levelled against the voice level -> (bus, placed rows, credit lines)."""
    n = int(round(end * SR))
    bus = np.zeros((n, 2), np.float32)
    placed, creds = [], []
    speaking = lambda t0, t1: any(w['ws'] < t1 and w['we'] > t0 for w in fw)
    for k, c in enumerate(cues):
        a, spec, cred = cue_audio(project, c)
        if a is None:
            notes.append('sound "%s" at %.2f s left out: %s' % (c['key'], c['t'], cred))
            continue
        e = env50(a)
        pk = float(np.argmax(e)) / SR
        if spec['at'] == 'peak':
            start = c['t'] - pk
        elif spec['at'] == 'end':
            start = c['t'] - len(a) / SR
        else:
            start = c['t']
        room = int((end - 0.03 - max(0.0, start)) * SR)          # never cut dead at the last frame
        if len(a) > room > 0:
            a = a[:room].copy()
        f = min(int(spec['fade'] * SR), len(a))
        if f:
            a[-f:] *= np.linspace(1, 0, f, dtype=np.float32)[:, None]
        if start < 0:
            a, start = a[int(-start * SR):], 0.0
        if not len(a):
            continue
        a = pocket(a)
        e = env50(a)
        own = float(e.max())
        tpk = start + float(np.argmax(e)) / SR
        talk = speaking(tpk - 0.02, tpk + 0.20)   # -0.02: a hit just after a word's end is not on it
        under = UNDER.get(spec['kind'], 8.0)
        if talk:
            under = max(under, HIT_OVER_WORDS if spec['kind'] in ('hit', 'boom') else OVER_WORDS)
        g = (VL - under) - own
        a = a * (10 ** (g / 20))
        i0 = int(round(start * SR))
        seg = a[:max(0, n - i0)]
        bus[i0:i0 + len(seg)] += seg
        placed.append(dict(idx=len(placed) + 1, key=c['key'], name=c['key'], t=c['t'], start=round(start, 3),
                           peak_t=round(tpk, 3), kind=spec['kind'], why=c.get('why', ''), talk=talk, big=c.get('big', False),
                           target_under=under, rms50=round(own + g, 2), gain_db=round(g, 2), credit=cred))
        if cred not in creds:
            creds.append(cred)
    return bus, placed, creds


# ============================================================================ the mix
def voice_track(voice, shift, end, work, notes):
    """The voice: high-pass, a peak limiter relative to its own loudness (oversampled), placed at film time."""
    raw_i = loudness(voice)['I'] or -23.0
    lim_db = min(-1.0, raw_i + VOICE_LIMIT_OVER_LUFS)
    proc = os.path.join(work, 'voice_proc.wav')
    run([ffmpeg_exe(), '-v', 'error', '-y', '-i', voice, '-af',
         'highpass=f=70,aresample=%d,alimiter=limit=%.5f:attack=1:release=60:level=disabled,aresample=%d'
         % (SR * 4, 10 ** (lim_db / 20), SR), '-ac', '2', '-c:a', 'pcm_f32le', proc], 'voice clean-up')
    v = decode_audio(proc, sr=SR)
    n = int(round(end * SR))
    out = np.zeros((n, 2), np.float32)
    off = int(round(shift * SR))
    if off >= 0:
        seg = v[:max(0, n - off)]
        out[off:off + len(seg)] = seg
    else:
        seg = v[-off:][:n]
        out[:len(seg)] = seg
    return out, dict(voice_lufs_raw=round(raw_i, 2), voice_limit_dbfs=round(lim_db, 2))


def voice_level(v):
    e = env50(v)
    return float(np.median(e[e > e.max() - 30]))


def loudness(path_or_wav):
    r = subprocess.run([ffmpeg_exe(), '-hide_banner', '-nostats', '-i', path_or_wav, '-af',
                        'ebur128=peak=true:framelog=quiet', '-f', 'null', '-'], capture_output=True, text=True,
                       encoding='utf-8', errors='replace')
    s = r.stderr[r.stderr.rfind('Summary:'):]

    def g(pat):
        m = re.search(pat, s, re.S)
        try:
            return float(m.group(1)) if m else None
        except ValueError:
            return None
    return {'I': g(r'I:\s*(-?[\d.]+)\s*LUFS'), 'LRA': g(r'LRA:\s*(-?[\d.]+)\s*LU'),
            'TP': g(r'True peak:\s*Peak:\s*(-?[\d.]+)\s*dBFS')}


def write_wav(path, a):
    a = np.ascontiguousarray(a, np.float32)
    p = subprocess.Popen([ffmpeg_exe(), '-v', 'error', '-y', '-f', 'f32le', '-ar', str(SR), '-ac', '2', '-i', '-',
                          '-c:a', 'pcm_f32le', path], stdin=subprocess.PIPE)
    p.stdin.write(a.tobytes())
    p.stdin.close()
    p.wait()


def music_bed(music, offset, end, voice_wav, work):
    """The music from `offset`, at -20 LUFS, a slow leveller, a 2.4 kHz dip, fades, ducked under the voice (key)."""
    out = os.path.join(work, 'bed0.wav')
    mdur = probe(music)['duration'] or 0
    loop = ''
    if mdur and mdur - offset < end + 0.5:
        loop = 'aloop=loop=%d:size=%d,' % (int(end // max(1.0, mdur - 0.1)) + 1, int(mdur * SR))
        offset = 0.0
    raw_i = loudness(music)['I']
    pre = -20.0 - raw_i if raw_i is not None and raw_i > -60 else 0.0
    chain = ('[0:a]aformat=sample_rates=%d:channel_layouts=stereo,%satrim=%.3f:%.3f,asetpts=PTS-STARTPTS,volume=%.2fdB,'
             'acompressor=threshold=0.05:ratio=3:attack=1500:release=3500:makeup=1,equalizer=f=2400:t=q:w=1.1:g=-4,'
             'afade=t=in:d=1.2,afade=t=out:st=%.3f:d=%.3f[m];[1:a]aformat=sample_rates=%d:channel_layouts=stereo[k];'
             '[m][k]%s[o]' % (SR, loop, offset, offset + end, pre, max(0.0, end - 3.0), min(3.0, end), SR, DUCK))
    run([ffmpeg_exe(), '-v', 'error', '-y', '-i', music, '-i', voice_wav, '-filter_complex', chain, '-map', '[o]',
         '-c:a', 'pcm_f32le', out], 'music bed')
    b = decode_audio(out, sr=SR)
    n = int(round(end * SR))
    if len(b) < n:
        b = np.vstack([b, np.zeros((n - len(b), 2), np.float32)])
    return b[:n]


def master(premix_wav, out_m4a, end):
    """Two-pass loudnorm (linear) to -14 LUFS / -2.4 dBTP, with an oversampled peak limiter first if needed."""
    def measure(chain):
        r = run([ffmpeg_exe(), '-hide_banner', '-nostats', '-i', premix_wav, '-af',
                 (chain + ',' if chain else '') + 'loudnorm=I=%.1f:TP=%.1f:LRA=20:print_format=json' % (TARGET_I, CEIL_TP),
                 '-f', 'null', '-'], 'loudnorm pass 1')
        return json.loads(re.findall(r'\{[^{}]*"input_i"[^{}]*\}', r.stderr, re.S)[-1])

    def limiter(d):
        return 'aresample=%d,alimiter=limit=%.5f:attack=1:release=60:level=disabled,aresample=%d' % (SR * 4, 10 ** (d / 20), SR)
    m = measure('')
    ptp = float(m['input_tp'])
    chain, lim = '', None
    for _ in range(5):
        over = float(m['input_tp']) + (TARGET_I - float(m['input_i'])) - (CEIL_TP - 0.1)
        if over <= 0:
            break
        lim = (float(m['input_tp']) if lim is None else lim) - over - 0.15
        chain = limiter(lim)
        m = measure(chain)
    ln = ('loudnorm=I=%.1f:TP=%.1f:LRA=20:measured_I=%s:measured_TP=%s:measured_LRA=%s:measured_thresh=%s:offset=%s:'
          'linear=true:print_format=json' % (TARGET_I, CEIL_TP, m['input_i'], m['input_tp'], m['input_lra'],
                                             m['input_thresh'], m['target_offset']))
    r = run([ffmpeg_exe(), '-hide_banner', '-nostats', '-y', '-i', premix_wav, '-af',
             (chain + ',' if chain else '') + ln + ',aresample=%d,atrim=0:%.3f' % (SR, end),
             '-c:a', 'aac', '-b:a', '256k', '-ar', str(SR), out_m4a], 'loudnorm pass 2')
    m2 = json.loads(re.findall(r'\{[^{}]*"input_i"[^{}]*\}', r.stderr, re.S)[-1])
    return dict(master_gain_db=round(TARGET_I - float(m['input_i']), 2), peak_limit_db=round(ptp - lim, 2) if lim else 0.0,
                loudnorm=m2.get('normalization_type'), premix_lufs=float(m['input_i']))


def soundtrack(project, plan, film, voice, work):
    """Voice + effects + music -> work/mix.m4a. Returns (path, report, credit lines, notes)."""
    t0 = time.time()
    notes = []
    end = plan['end']
    rep = {}
    vtrack, vr = voice_track(voice, plan['shift'], end, work, notes)
    rep.update(vr)
    VL = voice_level(vtrack)
    rep['VL_raw'] = round(VL, 2)
    vwav = os.path.join(work, 'voice_film.wav')
    write_wav(vwav, vtrack)
    cues = cue_list(plan, film)
    bus, placed, creds = build_bus(project, cues, plan['words'], end, VL, notes)
    # music
    music, mcred = find_music(project, film.get('mood', 'tension'))
    bed = None
    if music is None:
        notes.append('No music: %s. The film has the voice and the sound effects only.' % mcred)
        mcred = None
    else:
        y = decode_audio(music, sr=22050, mono=True)
        g = beat_grid(y)
        cuts = [s['t0'] for s in plan['shots'][1:]]
        big = [c['peak_t'] for c in placed if c['big']]
        off, errs = pick_offset(g, end, cuts, big)
        rep['music'] = dict(file=os.path.basename(music), bpm=round(g['bpm'], 1), period=round(g['period'], 3),
                            kick_offset_ms=round(1000 * g['kick_offset']), kicks_checked=g['kicks_checked'],
                            grid_shifted=g['shifted'], offset=off, beat_err_ms=errs)
        bed0 = music_bed(music, off, end, vwav, work)
        e = env50(bed0)
        speak = np.zeros(len(e), bool)
        for w in plan['words']:
            speak[int(w['ws'] * SR):int(w['we'] * SR)] = True
        # v2's measure: the ducked bed's integrated loudness - 1 dB, against VL (approved film: 17.4 dB under)
        b0 = os.path.join(work, 'bed0.wav')
        write_wav(b0, bed0)
        b_i = loudness(b0)['I']
        gb = (VL - BED_UNDER + 1.0) - b_i if b_i is not None and b_i > -70 else -30.0
        bed = bed0 * (10 ** (gb / 20))
        rep['music']['gain_db'] = round(gb, 2)
        # never drops out: quietest 1 s of the bed vs its median
        # (measured on the track itself from the chosen start, before ducking and fades, as v2 did)
        raw = decode_audio(music, sr=SR, mono=True)
        raw = raw[int(off * SR):int((off + end) * SR)] if len(raw) > int((off + end) * SR) else raw
        w1 = [float(np.sqrt(np.mean(raw[j:j + SR] ** 2))) for j in range(0, len(raw) - SR, SR // 2)]
        rep['music']['quietest_1s_under_median_db'] = round(db(np.median(w1)) - db(min(w1)), 1) if w1 else None
    premix = vtrack + bus + (bed if bed is not None else 0)
    pre_wav = os.path.join(work, 'premix.wav')
    write_wav(pre_wav, premix)
    out = os.path.join(work, 'mix.m4a')
    rep.update(master(pre_wav, out, end))
    mg = rep['master_gain_db']
    rep['VL_mix'] = round(VL + mg, 2)
    for p in placed:
        p['under_VL'] = round(VL - p['rms50'], 1)
    if bed is not None:
        eb = env50(bed)
        bw = os.path.join(work, 'bed_mix.wav')
        write_wav(bw, bed * (10 ** (mg / 20)))
        rep['music']['bed_lufs_in_mix'] = loudness(bw)['I']
        rep['music']['bed_under_VL'] = round(rep['VL_mix'] - (rep['music']['bed_lufs_in_mix'] - 1.0), 1)
        rep['music']['bed_rms_under_VL_while_speaking'] = round(VL - float(np.median(eb[speak & (eb > -90)])), 1)
    rep['cues'] = placed
    rep['seconds'] = round(time.time() - t0, 1)
    credits = ['Sound effects'] + creds + ['', 'Music']
    if mcred:
        credits.append('Your own track: %s' % mcred['file'] if mcred.get('own') else
                       '"%s" by %s, Mixkit #%d, %s' % (mcred['title'], mcred['artist'], mcred['id'], mcred['license']))
    else:
        credits.append('none')
    credits += ['', 'Narration: %s' % os.path.basename(voice)]
    return out, rep, credits, notes


def final_checks(mp4):
    st = loudness(mp4)
    r = subprocess.run([ffmpeg_exe(), '-hide_banner', '-nostats', '-i', mp4, '-ac', '1', '-af', 'ebur128=peak=true:framelog=quiet',
                        '-f', 'null', '-'], capture_output=True, text=True, encoding='utf-8', errors='replace')
    s = r.stderr[r.stderr.rfind('Summary:'):]
    mi = re.search(r'I:\s*(-?[\d.]+)\s*LUFS', s)
    mp = re.search(r'True peak:\s*Peak:\s*(-?[\d.]+)\s*dBFS', s, re.S)
    st['mono_I'] = float(mi.group(1)) if mi else None
    st['mono_TP'] = float(mp.group(1)) if mp else None
    a = decode_audio(mp4, sr=SR)
    tail = a[-int(0.05 * SR):]
    st['last_50ms_dbfs'] = round(db(np.sqrt(np.mean(tail ** 2))) if len(tail) else -120.0, 1)
    return st


def report_text(rep, final):
    L = ['SOUND REPORT', '']
    L.append('final: %.1f LUFS integrated, true peak %.1f dBTP, LRA %.1f LU | mono %.1f LUFS, peak %.1f dBTP | last 50 ms %.1f dBFS'
             % (final['I'], final['TP'], final['LRA'] or 0, final['mono_I'], final['mono_TP'], final['last_50ms_dbfs']))
    L.append('voice: raw %.1f LUFS, limiter at %.1f dBFS (voice only); voice level VL in the mix %.1f dB (median 50 ms RMS '
             'while speaking); master gain %+.1f dB, master peak limiter %.1f dB' % (
                 rep['voice_lufs_raw'], rep['voice_limit_dbfs'], rep['VL_mix'], rep['master_gain_db'], rep['peak_limit_db']))
    m = rep.get('music')
    if m:
        L.append('music: %s, %.1f BPM (beat %.3f s), kicks vs grid %+d ms over %d beats%s, starts %.2f s into the track; '
                 'bed %.1f dB under VL (%s LUFS in the mix); quietest 1 s %.1f dB under its median'
                 % (m['file'], m['bpm'], m['period'], m['kick_offset_ms'], m['kicks_checked'],
                    ' (grid shifted)' if m['grid_shifted'] else '', m['offset'], m['bed_under_VL'],
                    m['bed_lufs_in_mix'], m['quietest_1s_under_median_db'] or 0))
        L.append('cuts/hits to the nearest beat (ms): ' + ' '.join('%.2f:%+d' % (t, e) for t, e in m['beat_err_ms']))
    else:
        L.append('music: none')
    L += ['', ' #   time  sound          under VL  where     why']
    for c in rep['cues']:
        L.append('%2d %6.2f  %-14s %5.1f dB  %-8s  %s' % (c['idx'], c['t'], c['key'], c['under_VL'],
                                                       'on words' if c['talk'] else 'in a gap', c['why']))
    return '\n'.join(L)
