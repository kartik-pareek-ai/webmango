"""
pausealign.py - word times from the voice's pauses, with no speech-to-text (the fallback when the speech model
cannot run). Copied from FLOW FILM's voice.py (alignment part only; its plan() is not used here).

`align` finds the voice's pauses and picks N-1 of them as sentence ends with dynamic programming, using each
sentence's spoken length as the prior; inside a sentence every word gets a share of the time proportional to its
spoken length (numbers count as the words they are spoken as, a comma adds a short pause).
Measured on FLOW FILM's demo: sentence starts within ~0.085 s, words median 0.1 s, worst ~0.3 s.
"""
import re, sys, subprocess

import numpy as np

from base import ffmpeg_exe


def log(*a):
    print(*a, file=sys.stderr, flush=True)



# ============================================================================ audio
def decode_audio(path, sr=16000):
    raw = subprocess.run([ffmpeg_exe(), '-v', 'error', '-i', path, '-ac', '1', '-ar', str(sr), '-f', 's16le', '-'],
                         capture_output=True).stdout
    if not raw:
        raise RuntimeError('cannot read the voice file %s' % path)
    return np.frombuffer(raw, np.int16).astype(np.float32) / 32768.0, sr


# ============================================================================ sentences + spoken length
SENT_END = re.compile(r'(?<=[.!?।۔؟])\s+')     # . ! ? and the Hindi / Urdu full stops and question mark


def split_sentences(line):
    line = re.sub(r'\s+', ' ', line.strip())
    return [p.strip() for p in SENT_END.split(line) if p.strip()]


def read_lines(path):
    """script.txt -> non-empty lines (one per picture by default)."""
    with open(path, encoding='utf-8-sig') as f:
        return [re.sub(r'\s+', ' ', l).strip() for l in f.read().splitlines() if l.strip()]


_ONES = [0, 3, 3, 5, 4, 4, 3, 5, 5, 4, 3, 6, 6, 8, 8, 7, 7, 9, 8, 8]      # letters in one..nineteen
_TENS = [0, 0, 6, 6, 5, 5, 5, 7, 6, 6]                                     # twenty..ninety


def _say(n):
    """Letters in the English words for a whole number (828 -> 'eight hundred twentyeight' = 23)."""
    if n < 20:
        return _ONES[n]
    if n < 100:
        return _TENS[n // 10] + _ONES[n % 10]
    if n < 1000:
        return _ONES[n // 100] + 7 + (_say(n % 100) if n % 100 else 0)
    for d, w in ((10 ** 9, 7), (10 ** 6, 7), (1000, 8)):
        if n >= d:
            return _say(n // d) + w + (_say(n % d) if n % d else 0)
    return 0


def _num_len(tok):
    """How long a number is when spoken, in letters: years in pairs (1979 = nineteen seventynine, 2010 = twenty ten),
    other numbers in words, decimals digit by digit."""
    ip, _, fp = tok.replace(',', '').partition('.')
    if not ip.isdigit():
        return 4 * len(ip)
    n = int(ip)
    if len(ip) == 4 and 1100 <= n <= 2099 and not (2000 <= n <= 2009):
        k = _say(n // 100) + (_say(n % 100) if n % 100 >= 10 else (7 if n % 100 == 0 else 1 + _say(n % 100)))
    elif len(ip) > 12:
        k = 4 * len(ip)
    else:
        k = max(4, _say(n)) if n else 4
    return k + (5 + 4 * len(fp) if fp else 0)


def _letters(t):
    t2 = re.sub(r'\d[\d,]*(\.\d+)?', lambda m: 'x' * _num_len(m.group(0)), t)
    return len(re.sub(r'[^\w]', '', t2))


def spoken_weight(t):
    return max(4.0, _letters(t) + 5.0 * len(re.findall(r'[,;:]|\s[—–-]\s|—', t)))


def word_weights(words):
    """Spoken length per word, plus the short pause a comma leaves after it."""
    w = [max(1.0, _letters(x)) + 1.2 for x in words]
    p = [3.5 if re.search(r'[,;:—–]$', x) else 0.0 for x in words]
    return w, p


def sentence_word_times(words, t0, t1, a, sr):
    """Word times inside one aligned sentence. A sentence with commas is first split into clauses, and the clauses
    are aligned to the pauses inside the sentence (the same `align`, on that stretch of the voice); then each word
    gets its share of its clause by spoken length."""
    cl, cur = [], []
    for w in words:
        cur.append(w)
        if re.search(r'[,;:—–]$', w):
            cl.append(cur)
            cur = []
    if cur:
        cl.append(cur)
    if len(cl) > 1 and t1 - t0 > 1.0:
        seg = a[int(t0 * sr):int(t1 * sr)]
        try:
            ct = align([' '.join(c) for c in cl], seg, sr)
            ct = [(t0 + x, t0 + y) for x, y in ct]
            ok = all(y - x >= 0.12 for x, y in ct) and ct[0][0] - t0 < 0.25 and t1 - ct[-1][1] < 0.3
        except Exception:
            ok = False
        if ok:
            out = []
            for c, (x, y) in zip(cl, ct):
                out += word_times(c, x if out else t0, y)
            return out
    return word_times(words, t0, t1)


def word_times(words, t0, t1):
    """[(start, end)] per word inside one aligned sentence, proportional to the spoken length."""
    w, p = word_weights(words)
    tot = sum(w) + sum(p[:-1])
    k = (t1 - t0) / max(1e-6, tot)
    out, acc = [], t0
    for i, (a, b) in enumerate(zip(w, p)):
        out.append((acc, acc + a * k))
        acc += (a + (b if i < len(w) - 1 else 0)) * k
    return out


# ============================================================================ alignment (copied from kit.py v4)
def find_pauses(a, sr):
    hop = int(sr * 0.01)
    n = len(a) // hop
    rms = np.sqrt((a[:n * hop].reshape(n, hop) ** 2).mean(1) + 1e-10)
    db = 20 * np.log10(np.convolve(rms, np.ones(3) / 3, mode='same') + 1e-9)
    lo, hi = np.percentile(db, 8), np.percentile(db, 92)
    voiced = db > lo + 0.32 * (hi - lo)
    idx = np.nonzero(voiced)[0]
    if len(idx) == 0:
        return 0.0, n * 0.01, []
    pauses, i = [], idx[0]
    while i < idx[-1]:
        if not voiced[i]:
            j = i
            while j < idx[-1] and not voiced[j]:
                j += 1
            if (j - i) * 0.01 >= 0.12:
                pauses.append((i * 0.01, j * 0.01))
            i = j
        else:
            i += 1
    return idx[0] * 0.01, (idx[-1] + 1) * 0.01, pauses


def align(texts, a, sr):
    """Pick N-1 pauses as sentence ends: dynamic programming, prior = each sentence's spoken length."""
    on, off, pauses = find_pauses(a, sr)
    N, M = len(texts), len(pauses)
    w = np.array([spoken_weight(t) for t in texts])
    exp_d = w / w.sum() * max(0.5, off - on)
    if N == 1:
        return [(on, off)]
    if M < N - 1:                      # too few pauses: share time by length
        acc = on + np.concatenate([[0], np.cumsum(exp_d)])
        return [(acc[k], acc[k + 1] - 0.05) for k in range(N)]
    mids = np.array([(p[0] + p[1]) / 2 for p in pauses])
    bonus = 0.6 * np.log1p(np.array([p[1] - p[0] for p in pauses]) / 0.2)

    def dc(d, e):
        return (np.log(np.maximum(d, 0.15) / e) / 0.22) ** 2
    cost = np.full((N - 1, M), 1e18)
    back = np.zeros((N - 1, M), int)
    cost[0] = dc(mids - on, exp_d[0]) - bonus
    for k in range(1, N - 1):
        for j in range(k, M):
            c = cost[k - 1, :j] + dc(mids[j] - mids[:j], exp_d[k])
            i = int(np.argmin(c))
            cost[k, j], back[k, j] = c[i] - bonus[j], i
    j = int(np.argmin(cost[N - 2] + dc(off - mids, exp_d[-1])))
    ch = [j]
    for k in range(N - 2, 0, -1):
        j = back[k, j]
        ch.append(j)
    cuts = [pauses[j] for j in ch[::-1]]
    starts = [on] + [c[1] for c in cuts]
    ends = [c[0] for c in cuts] + [off]
    return list(zip(starts, ends))




def word_times_by_pauses(lines, voice_path):
    """[{w, s, e, line}] in voice seconds for every script word, from the pauses alone."""
    a, sr = decode_audio(voice_path)
    sent, sent_line = [], []
    for li, l in enumerate(lines):
        for s in split_sentences(l):
            sent.append(s)
            sent_line.append(li)
    times = align(sent, a, sr)
    out = []
    for k, (s, (t0, t1)) in enumerate(zip(sent, times)):
        ws = s.split()
        for w, (x, y) in zip(ws, sentence_word_times(ws, t0, t1, a, sr)):
            out.append({'w': w, 's': round(float(x), 3), 'e': round(float(y), 3), 'line': sent_line[k]})
    return out
