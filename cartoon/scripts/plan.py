"""
plan.py - the edit plan: what is on screen when, how it moves, where the zoom-throughs are, and the captions.
Every choice has a code default; film.json may set more (see REVIEW.md).

film.json (loose JSON: // comments and trailing commas are fine). Only "shots" with "line" + "file" is needed:
{
  "mood": "tension",                         // music: tension | calm | uplifting | none
  "clips": {"15": "2.9-5.0"},                // optional, per clip number: the seconds to use ("skip 1-2.5" also works)
  "shots": [                                 // film order; one or more shots per narration line (lines count from 1)
    {"line": 1, "file": 11},
    {"line": 1, "file": 17, "from": "sells"},           // optional: this shot starts on that word
    {"line": 11, "file": 3, "focus": [0.66, 0.34], "seam": true},
    {"line": 7, "file": 16, "sound": "knock"}
  ]
}
"file" is the number on the contact sheet, the file name, or a part of the name only one file has; "id": "S05"
also works when the file names carry shot ids.
"""
import re, math

from base import Stop, say, clamp
import media as M
import captions as CAP

FPS = 24
LEAD = 0.30            # the first word lands 0.30 s into the film
CUT_EARLY = 0.06       # cuts land this much before their word
END_HOLD = 1.15        # the film ends this long after the last word
END_MIN = 0.75         # ... or a little sooner (not under this) if the last clip runs out
TARGET = 1.9           # a shot is about this long
MAX_SHOT = 2.5
SPLIT_OVER = 2.6       # a source on screen longer than this gets code cut-ins
MIN_SHOT = 0.8         # never shorter (window splits); the planner aims for >= 1.2
MAX_HOLD = 0.25        # a clip may hold its last frame this long
MAX_SEAMS = 3
TEXT_MAX_SCALE = 1.09
CUTIN_CENTRE = (0.5, 0.42)   # cut-ins frame the upper middle (faces in film framing) unless a focus is given
REUSE_GAP = 6.0        # a clip may start over only if its last use ended this long before
SEAM = dict(exit_d=0.22, exit_z=1.2, blur=18.0, entry_d=0.5, entry_frm=1 / 1.2)


# ============================================================================ film.json
def read_film(film, items, nlines):
    shots = film.get('shots') if isinstance(film, dict) else None
    if not shots:
        raise Stop('film.json has no "shots". Write one entry per shot: {"line": 1, "file": 7}.')
    out, notes, last_line = [], [], 1
    for k, e in enumerate(shots):
        if not isinstance(e, dict):
            continue
        it = None
        if e.get('file') not in (None, ''):
            it = M.find_item(items, e['file'])
        elif e.get('id'):
            m = re.search(r'\d+', str(e['id']))
            hits = [x for x in items if m and x['sid'] == int(m.group(0))]
            clips = [x for x in hits if x['kind'] == 'clip']
            it = (clips or hits or [None])[0]
        if it is None:
            notes.append('shot %d: file %r not found; skipped' % (k + 1, e.get('file', e.get('id'))))
            continue
        try:
            line = int(e.get('line', last_line))
        except (TypeError, ValueError):
            line = last_line
        line = min(max(1, line), nlines)
        last_line = line
        foc = e.get('focus')
        if isinstance(foc, (list, tuple)) and len(foc) == 2:
            foc = (clamp(float(foc[0])), clamp(float(foc[1])))
        else:
            foc = None
        out.append(dict(item=it, line=line - 1, frm=e.get('from'), focus=foc, seam=bool(e.get('seam')),
                        sound=e.get('sound'), order=k))
    out.sort(key=lambda e: (e['line'], e['order']))
    return out, notes


def clip_review(film, it):
    """The model's use/skip ranges for a clip: film["clips"]["15"] = "2.9-5" / "skip 1-2.5" / {"use":..,"skip":..}."""
    cl = film.get('clips') or {}
    v = None
    for key in (str(it['n']), it['file'], it['file'].rsplit('.', 1)[0]):
        if key in cl:
            v = cl[key]
            break
    if v is None or (isinstance(v, str) and v.strip().lower() in ('auto', 'default', '')):
        return None, None
    if isinstance(v, dict):
        return v.get('use'), v.get('skip')
    if isinstance(v, str) and v.strip().lower().startswith('skip'):
        return None, v.strip()[4:]
    if isinstance(v, str) and v.strip().lower().startswith('use'):
        return v.strip()[3:], None
    return v, None


def clip_windows(it, an, film):
    """Clip seconds the film may use, in time order."""
    dur = it['duration'] or an.get('duration') or 0
    use, skip = clip_review(film, it)
    wins = M.parse_ranges(use, dur) if use else None
    by_model = wins is not None
    if not by_model:
        wins = [tuple(p) for p in an.get('passing', [])]
    if skip:
        wins = M.subtract_ranges(wins, M.parse_ranges(skip, dur) or [])
    # a frozen stretch reads as a still picture: never more than 0.8 s of one
    frozen = [(f['t0'] + 0.8, f['t1']) for f in an.get('flags', []) if f['kind'] == 'frozen' and f['t1'] - f['t0'] > 0.8]
    if frozen:
        wins = M.subtract_ranges(wins, frozen)
    lead = an.get('lead_still', 0.0)
    if not by_model and lead:
        wins = [(max(a, lead), b) for a, b in wins if b - max(a, lead) >= 0.3]
    return [(round(a, 3), round(b, 3)) for a, b in wins if b - a >= 0.3], by_model


# ============================================================================ time
def film_words(words, lead=LEAD):
    """Voice-time words -> film-time words. Returns (words, shift) with film time = voice time + shift."""
    shift = lead - words[0]['s']
    fw = [dict(w=x['w'], line=x['line'], ws=round(x['s'] + shift, 3), we=round(x['e'] + shift, 3)) for x in words]
    return fw, shift


def cut_of(fw, i):
    return round(fw[i]['ws'] - CUT_EARLY, 3)


def _bare(w):
    return re.sub(r'[^a-z0-9]', '', w.lower())


def best_cuts(t0, t1, cands, k=None, target=TARGET):
    """Split [t0, t1] at some of the candidate cut times. cands: [(t, pause_before_word)]. With k, exactly k parts
    of about equal length; else as many as fit about `target` each. Returns the inner cut times."""
    pts = [(t0, 0.0)] + [c for c in cands if t0 + MIN_SHOT <= c[0] <= t1 - MIN_SHOT] + [(t1, 0.0)]
    n = len(pts)
    want = (t1 - t0) / k if k else target
    INF = 1e18

    def cost(L, pause):
        c = (L - want) ** 2
        if L > MAX_SHOT:
            c += 6.0 * (L - MAX_SHOT)
        if L < 1.2:
            c += 6.0 * (1.2 - L)
        return c - 0.25 * min(pause, 0.5)
    maxk = k or n
    dp = [[INF] * (maxk + 1) for _ in range(n)]
    bk = [[-1] * (maxk + 1) for _ in range(n)]
    dp[0][0] = 0.0
    for j in range(1, n):
        for i in range(j):
            L = pts[j][0] - pts[i][0]
            if L < MIN_SHOT - 1e-6:
                continue
            c = cost(L, pts[i][1] if i else 0.0)
            for m in range(1, maxk + 1):
                if dp[i][m - 1] + c < dp[j][m]:
                    dp[j][m], bk[j][m] = dp[i][m - 1] + c, i
    if k:
        m = k if dp[n - 1][k] < INF else None
        if m is None:
            return None
    else:
        m = min(range(1, maxk + 1), key=lambda q: dp[n - 1][q])
    cuts, j = [], n - 1
    while j > 0:
        i = bk[j][m]
        if i > 0:
            cuts.append(pts[i][0])
        j, m = i, m - 1
    return sorted(cuts)


# ============================================================================ framing
def win_y(s, cy):
    bh = 1.0 / s
    y0 = min(max(cy - bh / 2, 0.0), 1.0 - bh)
    return y0, y0 + bh


def fit_text(mv, bands, tight):
    """Keep big lettering whole: the frame holds the whole text band (scale <= 1.09) or none of it."""
    if not bands:
        return mv, None
    b0, b1 = min(b[0] for b in bands), max(b[1] for b in bands)
    s_hi = max(mv['s0'], mv['s1'])
    if tight:
        bh = 1.0 / s_hi
        below, above = 1.0 - b1, b0
        if below >= bh + 0.01:
            lo = b1 + bh / 2 + 0.005
            for c in ('c0', 'c1'):
                mv[c] = (mv[c][0], max(mv[c][1], lo))
            return mv, 'frames below the text'
        if above >= bh + 0.01:
            hi = b0 - bh / 2 - 0.005
            for c in ('c0', 'c1'):
                mv[c] = (mv[c][0], min(mv[c][1], hi))
            return mv, 'frames above the text'
    # contain: scale <= 1.09 and the band inside the frame at both ends
    mv['s0'], mv['s1'] = min(mv['s0'], TEXT_MAX_SCALE), min(mv['s1'], TEXT_MAX_SCALE)
    if mv['s0'] == mv['s1']:
        mv['s0'] = max(1.0, mv['s1'] - 0.05)
    for c, s in (('c0', mv['s0']), ('c1', mv['s1'])):
        bh = 1.0 / s
        lo, hi = b1 - bh / 2 + 0.005, b0 + bh / 2 - 0.005
        cy = mv[c][1]
        cy = min(max(cy, lo), hi) if lo <= hi else (b0 + b1) / 2
        mv[c] = (mv[c][0], cy)
    for e in (0.0, 0.5, 1.0):
        s = mv['s0'] + (mv['s1'] - mv['s0']) * e
        cy = mv['c0'][1] + (mv['c1'][1] - mv['c0'][1]) * e
        y0, y1 = win_y(s, cy)
        if y0 > b0 + 1e-3 or y1 < b1 - 1e-3:     # cannot hold it while moving: the whole picture, a slow push
            mv.update(s0=1.0, s1=1.05, c0=(0.5, 0.5), c1=(0.5, 0.5))
            break
    return mv, 'text kept whole (scale <= %.2f)' % TEXT_MAX_SCALE


def picture_move(phase, focus, variety, ink=None):
    """phase 0 = wide (a slow push or tilt), 1 = tight (a code cut-in)."""
    f = focus or (0.5, 0.5)
    if phase == 0:
        if variety % 2 == 0:       # push in, drifting toward the focus
            return dict(s0=1.00, s1=1.10, c0=(0.5, 0.5), c1=(0.5 + 0.5 * (f[0] - 0.5), 0.5 + 0.5 * (f[1] - 0.5)), how='push')
        s = 1.14                   # a slow tilt up across the focus, if the frame has room to travel
        lo, hi = 0.5 / s, 1 - 0.5 / s
        y0, y1 = min(hi, max(lo, f[1] + 0.06)), min(hi, max(lo, f[1] - 0.06))
        if abs(y0 - y1) >= 0.04:
            return dict(s0=s, s1=s, c0=(f[0], y0), c1=(f[0], y1), how='tilt')
        return dict(s0=1.00, s1=1.10, c0=(0.5, 0.5), c1=(0.5 + 0.5 * (f[0] - 0.5), 0.5 + 0.5 * (f[1] - 0.5)), how='push')
    s0 = 1.30 if variety % 2 == 0 else 1.36
    if focus:
        c = focus
    elif ink:                      # no focus given: the window that keeps most of the drawing (people, objects)
        cx, cy, s0, _ = M.auto_window(ink, s0)
        c = (cx, cy)
    else:
        c = CUTIN_CENTRE
    return dict(s0=s0, s1=s0 + 0.08, c0=(c[0], c[1] + 0.01), c1=(c[0], c[1] - 0.01), how='cut-in')


def clip_move(phase, focus):
    # Clips are faces and small actions: a cut-in without a focus keeps v2's framing (0.5, 0.42). Ink framing is
    # for pictures only: in a close-up the suit and hands hold more ink than the face, so an ink window drops
    # below the hat (tested on the 5 Victor clip cut-ins: auto windows at y 0.50-0.59, the reviewed focus points at
    # y 0.35-0.48).
    if phase == 0:
        c = focus or (0.5, 0.5)
        return dict(s0=1.00, s1=1.04, c0=c, c1=c, how='slow zoom')
    c = focus or CUTIN_CENTRE
    return dict(s0=1.25, s1=1.32, c0=c, c1=c, how='cut-in')


# ============================================================================ the plan
def make_plan(words, items, analysis, film, nlines):
    notes = []
    fw, shift = film_words(words)
    end = round(fw[-1]['we'] + END_HOLD, 3)
    entries, n1 = read_film(film, items, nlines)
    notes += n1
    if not entries:
        raise Stop('None of the files in film.json were found in pictures/ or clips/.')
    first_word = {}
    for i, w in enumerate(fw):
        first_word.setdefault(w['line'], i)
    lines = sorted(first_word)
    lstart = {L: (0.0 if L == lines[0] else cut_of(fw, first_word[L])) for L in lines}
    lend = {L: (lstart[lines[j + 1]] if j + 1 < len(lines) else end) for j, L in enumerate(lines)}
    cands_all = []
    for i in range(1, len(fw)):
        cands_all.append((cut_of(fw, i), max(0.0, fw[i]['ws'] - fw[i - 1]['we']), i))

    # ---- 1. line groups: a line with no shot continues the shot before it
    by_line = {L: [e for e in entries if e['line'] == L] for L in lines}
    groups = []
    for L in lines:
        if by_line[L] or not groups:
            groups.append({'lines': [L], 'entries': list(by_line[L])})
        else:
            groups[-1]['lines'].append(L)
            notes.append('line %d has no shot; the shot before it continues' % (L + 1))
    if not groups[0]['entries']:            # the first lines had no shot: the first shot starts the film
        if len(groups) > 1:
            groups[1]['lines'] = groups[0]['lines'] + groups[1]['lines']
            groups.pop(0)

    # ---- 2. slots: each shot entry gets a span of its group, split at word starts
    slots = []
    for g in groups:
        t0, t1 = lstart[g['lines'][0]], lend[g['lines'][-1]]
        es = g['entries']
        cands = [(c, p) for c, p, i in cands_all if t0 < c < t1]
        # forced starts ("from": a word)
        fixed = {}
        for k, e in enumerate(es):
            if k and e['frm']:
                tgt = _bare(str(e['frm']).split()[0]) if str(e['frm']).split() else ''
                prev = max([t0] + [fixed[j] for j in fixed if j < k])
                for c, p, i in cands_all:
                    if prev < c < t1 and fw[i]['line'] in g['lines'] and _bare(fw[i]['w']) == tgt:
                        fixed[k] = c
                        break
                else:
                    notes.append('shot "from": %r not found in line %d; ignored' % (e['frm'], e['line'] + 1))
        bounds = [0] + sorted(fixed) + [len(es)]
        times = [t0] + [fixed[k] for k in sorted(fixed)] + [t1]
        starts = []
        for j in range(len(bounds) - 1):
            k0, k1 = bounds[j], bounds[j + 1]
            a, b = times[j], times[j + 1]
            kk = k1 - k0
            cuts = best_cuts(a, b, [c for c in cands if a < c[0] < b], k=kk) if kk > 1 else []
            while cuts is None and kk > 1:     # too short for that many shots: drop the last ones
                notes.append('line %d is too short for %d shots; shot %r left out' % (es[k0]['line'] + 1, kk,
                                                                                      es[k0 + kk - 1]['item']['file']))
                es[k0 + kk - 1]['drop'] = True
                kk -= 1
                cuts = best_cuts(a, b, [c for c in cands if a < c[0] < b], k=kk) if kk > 1 else []
            ts = [a] + cuts
            q = 0
            for k in range(k0, k1):
                if es[k].get('drop'):
                    continue
                starts.append((es[k], ts[q]))
                q += 1
        for j, (e, s) in enumerate(starts):
            e_end = starts[j + 1][1] if j + 1 < len(starts) else t1
            slots.append(dict(e=e, t0=s, t1=e_end))

    # ---- 3. parts: a slot longer than SPLIT_OVER gets code cut-ins at word starts
    last_we = fw[-1]['we']
    for sl in slots:
        cands = [(c, p) for c, p, i in cands_all if sl['t0'] < c < sl['t1']]
        t1x = min(sl['t1'], last_we + 0.5)          # the closing hold after the last word does not count
        cuts = best_cuts(sl['t0'], t1x, cands) if t1x - sl['t0'] > SPLIT_OVER else []
        ts = [sl['t0']] + (cuts or []) + [sl['t1']]
        sl['parts'] = [dict(t0=ts[j], t1=ts[j + 1]) for j in range(len(ts) - 1)]
        sl['cands'] = cands

    # ---- 4. sources
    pics = [x for x in items if x['kind'] == 'picture']
    cursor = {}
    shots = []
    for si, sl in enumerate(slots):
        e, it = sl['e'], sl['e']['item']
        if it['kind'] == 'picture':
            for p in sl['parts']:
                shots.append(dict(kind='picture', n=it['n'], file=it['file'], path=it['path'], t0=p['t0'], t1=p['t1'],
                                  slot=si, focus=e['focus'], line=e['line'], why='picture'))
            continue
        an = analysis.get(it['file'], {})
        if it['n'] not in cursor:
            wins, by_model = clip_windows(it, an, film)
            cursor[it['n']] = dict(wins=wins, w=0, pos=wins[0][0] if wins else 0.0, last_end=None, by_model=by_model)
            if not wins:
                notes.append('clip %d has no usable seconds (every stretch is flagged); its picture is used instead'
                             % it['n'])
        cur = cursor[it['n']]
        # a clip used up long ago may start over (never in neighbouring shots)
        left = sum((b - (cur['pos'] if j == cur['w'] else a)) for j, (a, b) in enumerate(cur['wins']) if j >= cur['w'])
        if cur['wins'] and left < 0.5 * (sl['t1'] - sl['t0']) and cur['last_end'] is not None and \
                sl['t0'] - cur['last_end'] >= REUSE_GAP and shots and shots[-1].get('n') != it['n']:
            cur['w'], cur['pos'] = 0, cur['wins'][0][0]
            notes.append('clip %d is used again from its start (its last use ended %.1f s earlier)'
                         % (it['n'], sl['t0'] - cur['last_end']))
        queue = [dict(p) for p in sl['parts']]
        while queue:
            p = queue.pop(0)
            d = p['t1'] - p['t0']
            while cur['w'] < len(cur['wins']) and cur['wins'][cur['w']][1] - cur['pos'] < 0.3:
                cur['w'] += 1
                if cur['w'] < len(cur['wins']):
                    cur['pos'] = cur['wins'][cur['w']][0]
            if cur['w'] >= len(cur['wins']):
                queue.insert(0, p)
                break
            a, b = cur['wins'][cur['w']]
            avail = b - cur['pos']
            if not queue and si == len(slots) - 1 and p['t1'] >= end - 1e-6:
                short = d - MAX_HOLD - avail
                if 0 < short <= END_HOLD - END_MIN and p['t0'] + avail + MAX_HOLD - last_we >= END_MIN:
                    end = round(p['t0'] + avail + MAX_HOLD, 3)    # end on the clip, not on a cut to a picture
                    p['t1'] = end
                    d = p['t1'] - p['t0']
                    notes.append('the film ends %.2f s after the last word, where the clean seconds of clip %d end'
                                 % (end - last_we, it['n']))
            if avail < d - MAX_HOLD and not queue and si + 1 < len(slots) and abs(p['t1'] - sl['t1']) < 1e-6:
                # the clip ends a little early: cut in the pause before the next line instead (never on a word)
                spoken = [w['we'] for w in fw if w['we'] <= p['t1'] + 1e-6]
                earliest = (max(spoken) + 0.05) if spoken else p['t1']
                new_end = max(earliest, p['t0'] + avail)
                if new_end <= p['t0'] + avail + MAX_HOLD and new_end - p['t0'] >= MIN_SHOT and new_end < p['t1']:
                    nxt = slots[si + 1]
                    moved = p['t1'] - new_end
                    nxt['t0'] = nxt['parts'][0]['t0'] = round(new_end, 3)
                    p0 = nxt['parts'][0]
                    if p0['t1'] - p0['t0'] > SPLIT_OVER:      # the next shot grew: give it a cut-in
                        cc = best_cuts(p0['t0'], p0['t1'], [(c, pz) for c, pz in nxt['cands'] if p0['t0'] < c < p0['t1']])
                        if cc:
                            ts = [p0['t0']] + cc + [p0['t1']]
                            nxt['parts'][0:1] = [dict(t0=ts[q], t1=ts[q + 1]) for q in range(len(ts) - 1)]
                    sl['t1'] = p['t1'] = round(new_end, 3)
                    d = p['t1'] - p['t0']
                    notes.append('clip %d runs out %.2f s early: the cut moves into the pause before line %d'
                                 % (it['n'], moved, nxt['e']['line'] + 1))
            if avail >= d - MAX_HOLD:
                use = min(d, avail)
                shots.append(dict(kind='clip', n=it['n'], file=it['file'], path=it['path'], t0=p['t0'], t1=p['t1'],
                                  src=[round(cur['pos'], 3), round(cur['pos'] + use, 3)], hold=round(d - use, 3),
                                  slot=si, focus=e['focus'], line=e['line'],
                                  why='clip window %.2f-%.2f%s' % (a, b, ' (review)' if cur['by_model'] else '')))
                cur['pos'] += use
                cur['last_end'] = p['t1']
                continue
            # the window ends inside this part: cut earlier on a word, or jump to the next window
            fit = [c for c, pz in sl['cands'] if MIN_SHOT <= c - p['t0'] <= avail + MAX_HOLD and p['t1'] - c >= MIN_SHOT]
            if fit:
                good = [c for c in fit if p['t1'] - c >= 1.2]
                c = max(good) if good else max(fit)
                queue.insert(0, dict(t0=c, t1=p['t1']))
                queue.insert(0, dict(t0=p['t0'], t1=c))
                continue
            if cur['w'] + 1 < len(cur['wins']):
                cur['w'] += 1
                cur['pos'] = cur['wins'][cur['w']][0]
                queue.insert(0, p)
                continue
            cur['w'] = len(cur['wins'])
            queue.insert(0, p)
            break
        if queue:                                  # the clip ran out: its own picture (or its last frame) carries on
            sp = an.get('source')
            spi = next((x for x in pics if x['n'] == sp), None) if sp else None
            t0q, t1q = queue[0]['t0'], queue[-1]['t1']
            rest = [(c, pz) for c, pz in sl['cands'] if t0q < c < t1q]
            cuts = best_cuts(t0q, t1q, rest) if t1q - t0q > SPLIT_OVER else []
            ts = [t0q] + (cuts or []) + [t1q]
            joins = bool(shots) and shots[-1]['kind'] == 'clip' and shots[-1]['n'] == it['n']
            for j in range(len(ts) - 1):
                if spi:
                    shots.append(dict(kind='picture', n=spi['n'], file=spi['file'], path=spi['path'], t0=ts[j], t1=ts[j + 1],
                                      slot=si, focus=e['focus'], line=e['line'],
                                      after_clip=it['n'] if (j == 0 and joins) else None,
                                      why='clip %d ran out of clean seconds: its start picture carries on' % it['n']))
                else:
                    last = max(0.0, cur['pos'] - 1.0 / FPS) if cur['wins'] else an.get('lead_still', 0.0)
                    shots.append(dict(kind='still', n=it['n'], file=it['file'], path=it['path'], t0=ts[j], t1=ts[j + 1],
                                      at=round(last, 3), slot=si, focus=e['focus'], line=e['line'],
                                      why='clip %d ran out of clean seconds: its last clean frame as a still' % it['n']))
            notes.append('clip %d (line %d) has %.1f s too few clean seconds; %s' % (
                it['n'], e['line'] + 1, t1q - t0q, 'its start picture %d carries on' % spi['n'] if spi else
                'its last clean frame carries on as a still'))

    # ---- 5. framing: wide / tight alternate within a run of the same source
    run_phase, variety = 0, 0
    for k, sh in enumerate(shots):
        prev = shots[k - 1] if k else None
        if prev is not None and prev['kind'] == 'clip' and sh['kind'] == 'picture' and                 analysis.get(prev['file'], {}).get('source') == sh['n']:
            sh['after_clip'] = prev['n']          # a clip back to its own start picture = an earlier moment
        same = prev is not None and prev['n'] == sh['n'] and prev['kind'] == sh['kind']
        run_phase = (run_phase + 1) if same else 0
        if not same and sh['kind'] != 'clip':
            variety += 1
        phase = run_phase % 2
        if sh.get('after_clip'):
            phase = 1                             # into the picture tight, so it never shows an earlier moment wide
        if sh['kind'] == 'clip':
            mv = clip_move(phase, sh['focus'])
        else:
            a_ = analysis.get(sh['file'], {})          # a picture with big text keeps the text rule's framing
            mv = picture_move(phase, sh['focus'], variety,      # (into a clip's own picture: the v2 framing)
                              None if (a_.get('text') or sh.get('after_clip')) else a_.get('ink'))
        sh['phase'] = phase
        if sh['kind'] == 'picture':
            bands = analysis.get(sh['file'], {}).get('text', [])
            if bands:
                mv, why = fit_text(mv, bands, tight=bool(phase))
                sh['text'] = why
        if sh.get('after_clip'):
            mv['s0'], mv['s1'] = max(mv['s0'], 1.75), max(mv['s1'], 1.85)
        sh['move'] = mv

    # ---- 6. zoom-through seams: clip -> its own picture first (continuity), then the ones film.json asks for
    want = [k for k, sh in enumerate(shots) if k and sh.get('after_clip')]
    asked = [k for k, sh in enumerate(shots) if k and slots[sh['slot']]['e']['seam'] and
             (shots[k - 1]['slot'] != sh['slot']) and k not in want]
    chosen = (want + asked)[:MAX_SEAMS]
    for k in want + asked:
        if k not in chosen:
            notes.append('seam into shot %d left out (at most %d per film)' % (k + 1, MAX_SEAMS))
    for k in sorted(chosen):
        sh, pv = shots[k], shots[k - 1]
        if pv['t1'] - pv['t0'] < SEAM['exit_d'] + 0.3 or sh['t1'] - sh['t0'] < SEAM['entry_d'] + 0.3:
            notes.append('seam into shot %d left out (a shot next to it is too short)' % (k + 1))
            continue
        pv['seam_out'] = dict(d=SEAM['exit_d'], z=SEAM['exit_z'], blur=SEAM['blur'], c=list(sh['move']['c0']))
        sh['seam_in'] = dict(d=SEAM['entry_d'], frm=SEAM['entry_frm'], blur=SEAM['blur'])

    # ---- 7. checks
    # every cut on a frame edge (so seams peak on the cut); each edge goes to the nearer frame unless that would
    # push a clip's last-frame hold past MAX_HOLD
    def over(sh, a, b):
        if sh['kind'] != 'clip':
            return 0.0
        return max(0.0, (b - a) - (sh['src'][1] - sh['src'][0]) - MAX_HOLD - 1e-6)
    bounds = [sh['t0'] for sh in shots] + [shots[-1]['t1']]
    snapped = [0.0]
    for k in range(1, len(bounds)):
        b = bounds[k]
        cands = sorted({math.floor(b * FPS + 1e-6) / FPS, math.ceil(b * FPS - 1e-6) / FPS}, key=lambda x: abs(x - b))
        def bad(x):
            v = over(shots[k - 1], snapped[-1], x)
            if k < len(shots):
                v += over(shots[k], x, bounds[k + 1])
            return v
        snapped.append(min(cands, key=lambda x: (round(bad(x), 4), abs(x - b))))
    for k, sh in enumerate(shots):
        sh['k'] = k + 1
        sh['t0'], sh['t1'] = round(snapped[k], 4), round(snapped[k + 1], 4)
        if sh['kind'] == 'clip':
            sh['hold'] = round(max(0.0, (sh['t1'] - sh['t0']) - (sh['src'][1] - sh['src'][0])), 3)
    end = shots[-1]['t1']
    problems = check_plan(shots, end, last_we)
    caps = CAP.plan_captions(fw, end)
    return dict(fps=FPS, lead=LEAD, shift=round(shift, 4), end=end, words=fw, shots=shots, captions=caps,
                notes=notes, problems=problems, lines=nlines)


def check_plan(shots, end, last_we):
    out = []
    for k, sh in enumerate(shots):
        d = min(sh['t1'], last_we + 0.5) - sh['t0']      # the closing hold after the last word does not count
        if d > SPLIT_OVER:
            out.append('shot %d is %.2f s long (no word start to cut on)' % (k + 1, d))
        if d < MIN_SHOT - 1e-3:
            out.append('shot %d is only %.2f s' % (k + 1, d))
        if sh['kind'] == 'clip' and sh.get('hold', 0) > MAX_HOLD + 1e-3:
            out.append('shot %d holds its last frame %.2f s' % (k + 1, sh['hold']))
    for k in range(len(shots)):
        for j in range(max(0, k - 3), k):
            a, b = shots[j], shots[k]
            if a['kind'] == b['kind'] == 'clip' and a['n'] == b['n']:
                if min(a['src'][1], b['src'][1]) - max(a['src'][0], b['src'][0]) > 1.0 / FPS:
                    out.append('shots %d and %d repeat clip %d seconds %.2f-%.2f' % (
                        j + 1, k + 1, a['n'], max(a['src'][0], b['src'][0]), min(a['src'][1], b['src'][1])))
    if abs(shots[-1]['t1'] - end) > 1e-3 or shots[0]['t0'] != 0.0:
        out.append('the shots do not cover the film')
    return out


def report(plan):
    """The plan as a table (plan.txt)."""
    L = ['PLAN  %d shots, %.2f s, voice lead %.2f s, %d captions' % (len(plan['shots']), plan['end'], plan['lead'],
                                                                     len(plan['captions'])), '']
    L.append(' #   time          len   line  source                                    frame')
    for sh in plan['shots']:
        mv = sh['move']
        src = ''
        if sh['kind'] == 'clip':
            src = ' clip %.2f-%.2f%s' % (sh['src'][0], sh['src'][1], (' hold %.2f' % sh['hold']) if sh['hold'] > 0.01 else '')
        elif sh['kind'] == 'still':
            src = ' still frame at %.2f' % sh['at']
        what = '%s %d %s' % (sh['kind'], sh['n'], sh['file'][:26])
        frame = '%s %.2f>%.2f c(%.2f,%.2f)>(%.2f,%.2f)' % (mv['how'], mv['s0'], mv['s1'], mv['c0'][0], mv['c0'][1],
                                                          mv['c1'][0], mv['c1'][1])
        extra = []
        if sh.get('seam_in'):
            extra.append('SEAM IN')
        if sh.get('seam_out'):
            extra.append('seam out')
        if sh.get('text'):
            extra.append(sh['text'])
        L.append('%2d %6.2f-%6.2f %5.2f  %3d   %-40s %s  %s' % (sh['k'], sh['t0'], sh['t1'], sh['t1'] - sh['t0'],
                                                             sh['line'] + 1, what + src, frame, '; '.join(extra)))
    lw = plan['words'][-1]['we'] + 0.5
    lens = [min(sh['t1'], lw) - sh['t0'] for sh in plan['shots']]
    L += ['', 'shot lengths (the closing hold after the last word not counted): min %.2f  median %.2f  max %.2f s; '
          'over 2.5 s: %d' % (min(lens), sorted(lens)[len(lens) // 2], max(lens), sum(1 for x in lens if x > 2.5 + 1e-3))]
    L.append('seams: %s' % (', '.join('into shot %d at %.2f s' % (sh['k'], sh['t0']) for sh in plan['shots']
                                     if sh.get('seam_in')) or 'none'))
    clips = {}
    for sh in plan['shots']:
        if sh['kind'] == 'clip':
            clips.setdefault(sh['n'], []).append('%.2f-%.2f' % tuple(sh['src']))
    L.append('clip seconds used: ' + '; '.join('%d: %s' % (n, ', '.join(v)) for n, v in sorted(clips.items())))
    L.append('problems: %s' % ('; '.join(plan['problems']) or 'none (no repeated clip seconds, no hold over 0.25 s)'))
    if plan['notes']:
        L += ['', 'notes:'] + ['- ' + n for n in plan['notes']]
    L += ['', 'captions:'] + ['%6.2f-%6.2f  %s' % (c['t0'], c['t1'], c['text']) for c in plan['captions']]
    return '\n'.join(L)
