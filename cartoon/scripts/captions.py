"""
captions.py - word-timed captions: gold #E6B012, Poppins ExtraBold ~78 px, tracking -0.035 of the size, a 3 px dark
stroke and a soft blurred shadow, centred at 80 % of the height, 2-3 words at a time (4 at most). Latin letters only
(English, Roman Urdu, Hinglish).

The chunk rules for English come from FLOW FILM's text.py (break after punctuation and before conjunctions, never end
on an article or a little leading word, keep names and numbers together).
"""
import os, re

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from base import ASSETS, W, H

FONT = os.path.join(ASSETS, 'fonts', 'Poppins-ExtraBold.ttf')
GOLD = (0xE6, 0xB0, 0x12)
SIZE = 78
Y = 0.80
MAX_CHARS = 24          # longer chunks are split (or shrink to fit 86 % of the width); v2 went to 24
CHUNK_COST = 2.0       # each extra caption costs (fewer, fuller captions, like v2)
FOUR_COST = 1.0

EN_STRONG_BEFORE = {'and', 'but', 'then', 'which', 'who', 'when', 'while', 'after', 'before', 'because', 'until', 'so',
                    'where', 'although', 'though', 'since', 'whose', 'aur', 'lekin', 'magar', 'phir', 'jab', 'kyunki'}
EN_BREAK_BEFORE = {'or', 'as', 'yet', 'with', 'from', 'into', 'to', 'for', 'in', 'on', 'by', 'that', 'than', 'within',
                   'without', 'during', 'across', 'through', 'against', 'under', 'over', 'beyond', 'between', 'among',
                   'toward', 'towards', 'near', 'around', 'along', 'behind', 'below', 'above', 'at', 'only', 'just'}
EN_ARTICLES = {'the', 'a', 'an', 'of', 'his', 'her', 'their', 'its', 'my', 'our', 'your', 'this', 'these', 'those',
               'ek', 'yeh', 'woh'}
EN_LEAD = {'in', 'on', 'at', 'to', 'by', 'for', 'from', 'with', 'into', 'onto', 'and', 'or', 'but', 'had', 'has', 'have',
           'be', 'been', 'will', 'would', 'could', 'can', 'did', 'not', 'no', 'as', 'than',
           'very', 'most', 'more', 'some', 'every', 'each', 'only', 'just', 'such', 'own', 'also', 'even', 'still', 'who',
           'which', 'so', 'nearly', 'about', 'almost', 'over', 'around', 'under', 'first', 'last', 'too', 'aur', 'ki', 'ka',
           'ke'}
SCALE_WORDS = {'thousand', 'million', 'billion', 'trillion', 'lakh', 'crore', 'hundred', 'percent', 'per'}


def _bare(w):
    return w.lower().strip('"\'()[],.;:!?…')


def chunks(words, target=3, hi=4):
    """Split one sentence (a list of words) into chunks of about `target` words, never more than `hi`.
    Returns [(i0, i1)] index ranges (i1 exclusive)."""
    n = len(words)
    chars = lambda i, j: len(' '.join(words[i:j]))
    if n <= target or (n <= hi and chars(0, n) <= MAX_CHARS):
        return [(0, n)]
    INF = 1e18
    best = [INF] * (n + 1)
    back = [0] * (n + 1)
    best[0] = 0.0
    for j in range(1, n + 1):
        for i in range(max(0, j - hi), j):
            if best[i] >= INF:
                continue
            L = j - i
            c = 0.45 * (L - target) ** 2 + (40.0 if L <= 1 and n > 3 else 0.0) + FOUR_COST * max(0, L - (hi - 1))
            c += CHUNK_COST                                   # every extra caption costs: fewer, fuller captions
            c += 0.6 * max(0, chars(i, j) - MAX_CHARS)      # a long chunk would shrink the type
            if j < n:
                w0, w1 = words[j - 1], _bare(words[j])
                last = _bare(w0)
                if re.search(r'[,;:—–-]$', w0) or re.search(r'[.!?…]$', w0):
                    c -= 7.0
                else:
                    if w1 in EN_STRONG_BEFORE:
                        c -= 4.0
                    elif w1 in EN_BREAK_BEFORE:
                        c -= 3.0
                    if last in EN_ARTICLES:
                        c += 14.0
                    elif last in EN_LEAD:
                        c += 9.0
                    elif j >= 2 and _bare(words[j - 2]) in ('a', 'an', 'the') and words[j][:1].islower()                             and w1 not in EN_STRONG_BEFORE and w1 not in EN_BREAK_BEFORE:
                        c += 5.0                              # "a con | man": keep a short noun phrase together
                    if words[j][:1].isupper() and not w0[:1].isupper():
                        c -= 2.0                              # a name starts a chunk: "His name is | Victor Lustig"
                    if w0[:1].isupper() and words[j][:1].isupper() and j - 1 > 0:
                        c += 9.0
                    if re.match(r'^\d', w0) or (last in SCALE_WORDS and re.match(r'^\d', words[j - 2] if j >= 2 else '')):
                        c += 9.0
                    if w1 in SCALE_WORDS:
                        c += 12.0
            if best[i] + c < best[j]:
                best[j], back[j] = best[i] + c, i
    cuts, j = [], n
    while j > 0:
        cuts.append((back[j], j))
        j = back[j]
    return cuts[::-1]


def display(word):
    """A script word as the caption shows it: a leading '...' (a line that continues the one before) is dropped."""
    return re.sub(r'^(\.\.\.|…)\s*', '', word)


def plan_captions(words, end):
    """words: film-time words [{w, ws, we, line}]. Returns [(t0, t1, text)] with the v2 hold rule: a caption shows
    0.04 s before its first word and holds until the next one, unless the gap is 0.6 s or more (then it clears
    0.45 s after its last word)."""
    groups, cur = [], []
    for k, w in enumerate(words):
        cur.append(k)
        last = k + 1 == len(words) or words[k + 1]['line'] != w['line']
        if last or re.search(r'([.!?]|\.\.\.|…)["\')]*$', w['w']):
            groups.append(cur)
            cur = []
    caps = []
    for g in groups:
        ws = [words[k]['w'] for k in g]
        for i0, i1 in chunks(ws):
            caps.append((g[i0], g[i1 - 1]))
    spans = []
    for k, (a, b) in enumerate(caps):
        t0 = words[a]['ws'] - 0.04
        nxt = words[caps[k + 1][0]]['ws'] - 0.04 if k + 1 < len(caps) else end
        t1 = nxt if nxt - words[b]['we'] < 0.6 else words[b]['we'] + 0.45
        text = ' '.join(display(words[i]['w']) for i in range(a, b + 1)).strip()
        spans.append({'t0': round(t0, 3), 't1': round(min(t1, end), 3), 'text': text, 'w0': a, 'w1': b})
    return spans


def render(text):
    """The caption as an RGBA image (v2's look). Long chunks shrink to fit 86 % of the width (never below 50 px)."""
    size = SIZE
    while True:
        f = ImageFont.truetype(FONT, size)
        track = -0.035 * size
        widths = [f.getlength(ch) for ch in text]
        for i, ch in enumerate(text):                  # apostrophes sit tight against their letters
            if ch in "'’":
                widths[i] -= 0.05 * size
                if i:
                    widths[i - 1] -= 0.035 * size
        tw = sum(widths) + track * (len(text) - 1)
        if tw <= W * 0.86 or size <= 50:
            break
        size -= 2
    pad = 40
    asc, desc = f.getmetrics()
    cw, ch = int(tw + 2 * pad), asc + desc + 2 * pad

    def draw_text(img, fill, stroke=0, stroke_fill=None, dy=0):
        d = ImageDraw.Draw(img)
        x = pad
        for ch_, wdt in zip(text, widths):
            xo = -0.02 * size if ch_ in "'’" else 0.0
            d.text((x + xo, pad + dy), ch_, font=f, fill=fill, stroke_width=stroke, stroke_fill=stroke_fill)
            x += wdt + track
    shadow = Image.new('RGBA', (cw, ch), (0, 0, 0, 0))
    draw_text(shadow, (0, 0, 0, 150), stroke=4, stroke_fill=(0, 0, 0, 150), dy=5)
    shadow = shadow.filter(ImageFilter.GaussianBlur(6))
    body = Image.new('RGBA', (cw, ch), (0, 0, 0, 0))
    draw_text(body, GOLD + (255,), stroke=3, stroke_fill=(26, 20, 12, 235))
    return Image.alpha_composite(shadow, body)


def position(img):
    return int((W - img.width) / 2), int(H * Y - img.height / 2)
