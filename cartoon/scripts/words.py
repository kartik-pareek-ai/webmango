"""
words.py - word times for the film: faster-whisper word timestamps aligned to the script's own words.

The script's spelling always wins (captions show script.txt); the speech model only gives the times. Script words
are matched to the heard words by dynamic programming over a letter similarity (numbers compared as spoken, one
script word may take up to 3 heard words and two script words may share one). Script words that find no partner
get times between their neighbours. If the speech model cannot run, pausealign.py times the words from the
voice's pauses instead (less exact) and the log says so.

Run alone (any Python that has faster-whisper):
    python words.py --script script.txt --voice voice.mp3 --out words.json [--lang en]
"""
import os, re, sys, json, time, argparse, difflib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

MODEL_NAME = 'small'               # the same size the PC clipper uses (Systran/faster-whisper-small, MIT)
MODEL_REPO = 'Systran/faster-whisper-small'
MODEL_REV = '536b0662742c02347bc0e980a01041f333bce120'
MODEL_FILES = ('config.json', 'model.bin', 'tokenizer.json', 'vocabulary.txt')
CACHE = os.path.join(os.path.dirname(HERE), 'cache', 'faster-whisper-small')


# ---------------------------------------------------------------------------- script words
def read_lines(path):
    with open(path, encoding='utf-8-sig') as f:
        return [re.sub(r'\s+', ' ', l).strip() for l in f.read().splitlines() if l.strip()]


def script_words(lines):
    out = []
    for li, l in enumerate(lines):
        for w in l.split():
            if re.search(r'\w', w):
                out.append({'w': w, 'line': li})
            elif out:                                   # a lone dash or '...' sticks to the word before
                out[-1]['w'] += ' ' + w
    return out


_ONES = ['', 'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine', 'ten', 'eleven', 'twelve',
         'thirteen', 'fourteen', 'fifteen', 'sixteen', 'seventeen', 'eighteen', 'nineteen']
_TENS = ['', '', 'twenty', 'thirty', 'forty', 'fifty', 'sixty', 'seventy', 'eighty', 'ninety']


def _say(n):
    if n < 20:
        return _ONES[n]
    if n < 100:
        return _TENS[n // 10] + _ONES[n % 10]
    if n < 1000:
        return _ONES[n // 100] + 'hundred' + (_say(n % 100) if n % 100 else '')
    for d, w in ((10 ** 9, 'billion'), (10 ** 6, 'million'), (1000, 'thousand')):
        if n >= d:
            return _say(n // d) + w + (_say(n % d) if n % d else '')
    return ''


def norm(w):
    """Letters only, lower case; whole numbers as they are spoken (1925 -> nineteentwentyfive)."""
    t = w.lower().replace('’', "'")
    t = re.sub(r"[^\w']", '', t).replace("'", '')
    m = re.fullmatch(r'(\d+)(s|st|nd|rd|th)?', t)
    if m:
        n = int(m.group(1))
        if len(m.group(1)) == 4 and 1100 <= n <= 2099 and not 2000 <= n <= 2009:
            hi, lo = divmod(n, 100)
            t = _say(hi) + ('hundred' if lo == 0 else ('o' + _say(lo) if lo < 10 else _say(lo)))
        elif n < 10 ** 12:
            t = _say(n) or 'zero'
    return t


def sim(a, b):
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def align_words(sw, hw):
    """sw: script words [{'w'}]; hw: heard words [{'w','s','e'}]. Returns sw with s/e and 'how' (matched/split/
    filled). DP moves: 1 script : 1..3 heard, 2 script : 1 heard, skip a script word, skip a heard word."""
    n, m = len(sw), len(hw)
    a = [norm(x['w']) for x in sw]
    b = [norm(x['w']) for x in hw]
    INF = 1e9
    cost = [[INF] * (m + 1) for _ in range(n + 1)]
    back = [[None] * (m + 1) for _ in range(n + 1)]
    cost[0][0] = 0.0
    GAP_S, GAP_H = 0.75, 0.55
    for i in range(n + 1):
        for j in range(m + 1):
            c = cost[i][j]
            if c >= INF:
                continue
            if i < n:                                            # script word with no heard partner
                if c + GAP_S < cost[i + 1][j]:
                    cost[i + 1][j], back[i + 1][j] = c + GAP_S, ('s', i, j)
            if j < m:                                            # heard word with no script partner
                if c + GAP_H < cost[i][j + 1]:
                    cost[i][j + 1], back[i][j + 1] = c + GAP_H, ('h', i, j)
            if i < n:
                for k in (1, 2, 3):                              # 1 script word : k heard words
                    if j + k > m:
                        break
                    s = sim(a[i], ''.join(b[j:j + k]))
                    cc = c + (1 - s) + 0.15 * (k - 1)
                    if s >= 0.5 and cc < cost[i + 1][j + k]:
                        cost[i + 1][j + k], back[i + 1][j + k] = cc, ('m', i, j, 1, k)
            if i + 1 < n and j < m:                              # 2 script words : 1 heard word
                s = sim(a[i] + a[i + 1], b[j])
                cc = c + (1 - s) + 0.15
                if s >= 0.6 and cc < cost[i + 2][j + 1]:
                    cost[i + 2][j + 1], back[i + 2][j + 1] = cc, ('m', i, j, 2, 1)
    out = [dict(x, s=None, e=None, how='filled') for x in sw]
    i, j = n, m
    while i > 0 or j > 0:
        bk = back[i][j]
        if bk is None:
            break
        if bk[0] == 'm':
            _, i0, j0, ns, nh = bk
            s0, e0 = hw[j0]['s'], hw[j0 + nh - 1]['e']
            if ns == 1:
                out[i0].update(s=s0, e=e0, how='matched')
            else:                                                # share by letters
                la, lb = max(1, len(a[i0])), max(1, len(a[i0 + 1]))
                mid = s0 + (e0 - s0) * la / (la + lb)
                out[i0].update(s=s0, e=mid, how='split')
                out[i0 + 1].update(s=mid, e=e0, how='split')
            i, j = i0, j0
        else:
            _, i, j = bk
    # fill words with no partner between their neighbours, by letters
    k = 0
    while k < n:
        if out[k]['s'] is not None:
            k += 1
            continue
        k1 = k
        while k1 < n and out[k1]['s'] is None:
            k1 += 1
        t0 = out[k - 1]['e'] if k > 0 else (hw[0]['s'] if hw else 0.0)
        t1 = out[k1]['s'] if k1 < n else (hw[-1]['e'] if hw else t0 + 0.4 * (k1 - k))
        if t1 <= t0:
            t1 = t0 + 0.08 * (k1 - k)
        L = [max(1, len(a[q])) for q in range(k, k1)]
        acc = t0
        for q, l in zip(range(k, k1), L):
            d = (t1 - t0) * l / sum(L)
            out[q].update(s=acc, e=acc + d)
            acc += d
        k = k1
    for x in out:
        x['s'], x['e'] = round(float(x['s']), 3), round(float(x['e']), 3)
    return out


# ---------------------------------------------------------------------------- the speech model
def model_path(allow_download):
    """Our own cache first, else the Hugging Face cache (no network), else (if allowed) the pinned files."""
    if all(os.path.isfile(os.path.join(CACHE, f)) for f in MODEL_FILES):
        return CACHE
    hub = os.environ.get('HF_HUB_CACHE') or os.path.join(
        os.environ.get('HF_HOME') or os.path.join(os.path.expanduser('~'), '.cache', 'huggingface'), 'hub')
    snaps = os.path.join(hub, 'models--' + MODEL_REPO.replace('/', '--'), 'snapshots')
    for rev in ([MODEL_REV] + sorted(os.listdir(snaps)) if os.path.isdir(snaps) else []):
        d = os.path.join(snaps, rev)
        if all(os.path.isfile(os.path.join(d, f)) for f in MODEL_FILES):
            return d
    if not allow_download:
        return None
    return download_model()


def download_model():
    """The four files of the pinned revision into cache/ (each file retried up to 6 times)."""
    import urllib.request, shutil
    os.makedirs(CACHE, exist_ok=True)
    for name in MODEL_FILES:
        dest = os.path.join(CACHE, name)
        if os.path.isfile(dest):
            continue
        url = 'https://huggingface.co/%s/resolve/%s/%s' % (MODEL_REPO, MODEL_REV, name)
        tmp = dest + '.part'
        for attempt in range(6):
            try:
                req = urllib.request.Request(url, headers={'User-Agent': 'cartoon-film'})
                with urllib.request.urlopen(req, timeout=60) as r, open(tmp, 'wb') as f:
                    shutil.copyfileobj(r, f, 1 << 20)
                os.replace(tmp, dest)
                break
            except Exception:
                time.sleep(3 + 5 * attempt)
        else:
            return None
    return CACHE


def heard_words(voice, lang, prompt, allow_download=False):
    from faster_whisper import WhisperModel
    path = model_path(allow_download)
    if path is None:
        raise RuntimeError('the speech model is not on this computer')
    threads = max(1, min(4, (os.cpu_count() or 4) - 2))
    m = WhisperModel(path, device='cpu', compute_type='int8', cpu_threads=threads)
    # the voice goes in as samples (decoded by our ffmpeg): faster-whisper's own decoder breaks with newer PyAV
    import numpy as np, subprocess
    from base import ffmpeg_exe
    raw = subprocess.run([ffmpeg_exe(), '-v', 'error', '-i', voice, '-ac', '1', '-ar', '16000', '-f', 's16le', '-'],
                         capture_output=True).stdout
    audio = np.frombuffer(raw, np.int16).astype(np.float32) / 32768.0
    if audio.size < 16000:
        raise RuntimeError('could not read the voice file')
    segs, info = m.transcribe(audio, language=lang, word_timestamps=True, beam_size=5, temperature=0.0,
                              condition_on_previous_text=False, initial_prompt=prompt[:800] if prompt else None,
                              vad_filter=False)
    out = []
    for s in segs:
        for w in (s.words or []):
            if w.word.strip():
                out.append({'w': w.word.strip(), 's': float(w.start), 'e': float(w.end), 'p': float(w.probability)})
    return out


def voice_db(voice):
    """10 ms frame levels of the voice in dB, plus its floor and its loud level (8th / 92nd percentile)."""
    import numpy as np, subprocess
    from base import ffmpeg_exe
    raw = subprocess.run([ffmpeg_exe(), '-v', 'error', '-i', voice, '-ac', '1', '-ar', '16000', '-f', 's16le', '-'],
                         capture_output=True).stdout
    a = np.frombuffer(raw, np.int16).astype(np.float32) / 32768.0
    n = len(a) // 160
    rms = np.sqrt((a[:n * 160].reshape(n, 160) ** 2).mean(1) + 1e-10)
    db = 20 * np.log10(np.convolve(rms, np.ones(3) / 3, mode='same') + 1e-9)
    return db, float(np.percentile(db, 8)), float(np.percentile(db, 92))


def refine(words, voice):
    """Speech models put a word that follows a pause too early: its start sits in the silence, or in the tail of the
    word before with the silence inside the word. Move such starts to where the voice really starts (the first
    frame within 24 dB of the word's own peak), and let a word's end run on while the voice keeps sounding."""
    db, lo, hi = voice_db(voice)
    n = len(db)
    quiet = db < lo + 0.45 * (hi - lo)                       # silence between words
    sounding = db > lo + 0.40 * (hi - lo)                    # still sounding at a word end
    f = lambda t: min(n - 1, max(0, int(round(t * 100))))
    moved = 0
    for k, w in enumerate(words):
        s, e = w['s'], w['e']
        s0 = s
        # (a) a silence of 0.12 s or more inside the first 70 % of the word: the word starts after it
        i, i_end, last = f(s), f(s + 0.7 * (e - s)), None
        while i <= i_end:
            if quiet[i]:
                j = i
                while j < n and quiet[j]:
                    j += 1
                if j - i >= 12:
                    last = j
                i = j
            else:
                i += 1
        if last is not None:
            s = last / 100.0
        # (b) the start is far quieter than the word itself: move it to the onset
        pk = float(db[f(s):max(f(s) + 1, f(e))].max())
        if db[f(s)] < pk - 24:
            for i in range(f(s), min(n, f(s) + 50)):
                if db[i] >= pk - 24:
                    s = i / 100.0 - 0.01
                    break
        if s - s0 > 0.03:
            w['s'] = round(s, 3)
            moved += 1
            if k and words[k - 1]['e'] > w['s']:
                words[k - 1]['e'] = round(w['s'] - 0.01, 3)
        nxt = words[k + 1]['s'] if k + 1 < len(words) else w['e'] + 1.0
        if sounding[f(w['e'])] and nxt - w['e'] > 0.1:        # the voice goes on past the end: follow it
            i = f(w['e'])
            while i + 1 < n and sounding[i + 1] and (i + 1) / 100 < min(nxt - 0.02, w['e'] + 0.4):
                i += 1
            w['e'] = round(max(w['e'], i / 100 + 0.01), 3)
        if w['e'] <= w['s']:
            w['e'] = round(w['s'] + 0.05, 3)
    return moved


def whisper_times(lines, voice, lang='en', allow_download=False, heard=None):
    sw = script_words(lines)
    t0 = time.time()
    hw = heard if heard is not None else heard_words(voice, lang, ' '.join(lines), allow_download)
    words = align_words(sw, hw)
    moved = refine(words, voice)
    nm = sum(1 for w in words if w['how'] == 'matched')
    info = {'method': 'whisper-%s' % MODEL_NAME, 'heard': len(hw), 'script': len(sw), 'matched': nm,
            'split': sum(1 for w in words if w['how'] == 'split'), 'filled': sum(1 for w in words if w['how'] == 'filled'),
            'starts_moved_out_of_silence': moved, 'seconds': round(time.time() - t0, 1)}
    return words, info, hw


def pause_times(lines, voice):
    import pausealign
    words = pausealign.word_times_by_pauses(lines, voice)
    return words, {'method': 'pauses', 'script': len(words)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--script', required=True)
    ap.add_argument('--voice', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--lang', default='en')
    ap.add_argument('--allow-download', action='store_true')
    ap.add_argument('--reuse', action='store_true', help='re-align the heard words already in --out (no model run)')
    a = ap.parse_args()
    if os.environ.get('CARTOON_OFFLINE'):
        os.environ['HF_HUB_OFFLINE'] = '1'
    lines = read_lines(a.script)
    heard = None
    if a.reuse and os.path.isfile(a.out):
        with open(a.out, encoding='utf-8') as f:
            heard = json.load(f).get('heard')
    words, info, hw = whisper_times(lines, a.voice, a.lang, a.allow_download, heard)
    with open(a.out, 'w', encoding='utf-8') as f:
        json.dump({'info': info, 'words': words, 'heard': hw}, f, indent=1, ensure_ascii=False)
    print('WORDS %s' % json.dumps(info))


if __name__ == '__main__':
    main()
