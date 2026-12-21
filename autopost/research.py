"""Topic research + auto topic-pick for the faceless channel (free sources only).

- ``fetch_trends`` pulls headlines from free RSS feeds (Google News topics, HN).
- ``pick_topic`` asks the LLM a plain-text question (reuses autopost.llm._chat)
  to choose ONE topic; falls back to the first unused line in topics.txt,
  then to a built-in evergreen list. Never raises.
"""
from __future__ import annotations

import random
import re
import xml.etree.ElementTree as ET

import requests

from . import config, llm

# toonshorts idea-bank (MIT, Iconik sk_474db70e) — 200 checked true-story
# ideas across 20 niches: history, science, animals, space, money, myths...
IDEA_BANK_FILE = config.ROOT / "idea-bank.md"
_idea_cache: list[tuple[str, str]] | None = None

FEEDS = [
    "https://news.google.com/rss/search?q=India+top+news&hl=en-IN&gl=IN&ceid=IN:en",
    "https://news.google.com/rss/search?q=world+news+today&hl=en-IN&gl=IN&ceid=IN:en",
    "https://news.google.com/rss/search?q=history+discovery+science+India&hl=en-IN&gl=IN&ceid=IN:en",
    "https://news.google.com/rss/search?q=AI+technology+India&hl=en-IN&gl=IN&ceid=IN:en",
    "https://hnrss.org/frontpage",
]

# Koi topic fix nahi hai. Dimaag me rakho: history, geography, science,
# politics (sawal jawab wala, gussa nahi), current news, sports, paisa,
# aur tech - jo sahi lage wahi lo. Video atlas map style me banegi.
EVERGREEN = [
    "How the internet reached India: the full story",
    "The story of UPI: how India pays without cash",
    "How the Ganga became holy: history of a river",
    "Why the Moon looks bigger near the horizon",
    "The real story of the first train in India",
    "How maps changed the world: a short history",
    "5 science facts that sound fake but are true",
    "What happened on the day the internet stopped in India",
    "The story of the rupee: from silver coin to phone",
    "How elections work in India in two minutes",
    "The city that sank: a lost port of India",
    "Why planes fly: simple science explained",
    "5 free AI tools students actually use in 2026",
    "How to make money with AI as a beginner in India",
]


def _idea_bank() -> list[tuple[str, str]]:
    """(topic_line, source_url) pairs from idea-bank.md. Parsed once."""
    global _idea_cache
    if _idea_cache is not None:
        return _idea_cache
    out: list[tuple[str, str]] = []
    try:
        for ln in IDEA_BANK_FILE.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^\d+\.\s+(.*)$", ln.strip())
            if not m or "[source](" not in ln:
                continue
            text, _, rest = m.group(1).partition("[source](")
            url = rest.split(")", 1)[0].strip() if rest else ""
            text = re.sub(r"\*\*[^*]*\*\*", "", text)  # **[IN]** / **(numbers...)** marks
            text = re.sub(r"\s+", " ", text).strip(" .")
            if len(text.split()) >= 5:
                out.append((text, url))
    except Exception as exc:  # noqa: BLE001
        print(f"[research] idea-bank parse fail ({exc})")
    _idea_cache = out
    print(f"[research] idea-bank: {len(out)} topics loaded")
    return out


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", s.lower())


def _used_set() -> set[str]:
    if not config.USED_TOPICS_FILE.exists():
        return set()
    return {
        ln.strip().lower()
        for ln in config.USED_TOPICS_FILE.read_text(encoding="utf-8").splitlines()
        if ln.strip()
    }


def _is_used(text: str, used: set[str]) -> bool:
    """Exact ya first-6-words match — LLM kabhi candidate ko thoda paraphrase karta hai."""
    n = _norm(text)
    if not n:
        return False
    head = " ".join(n.split()[:6])
    for raw in used:
        u = _norm(raw)
        if not u:
            continue
        if n == u or (head and head in u) or (u and u in n):
            return True
    return False


def _wiki_summary(title: str, timeout: float = 15) -> str:
    headers = {"User-Agent": "Mozilla/5.0 (autopost research)"}
    summ = requests.get(
        "https://en.wikipedia.org/api/rest_v1/page/summary/" + requests.utils.quote(title),
        headers=headers, timeout=timeout).json()
    extract = re.sub(r"\s+", " ", str(summ.get("extract") or "")).strip()
    return extract[:700]


def research_topic(topic: str, timeout: float = 15) -> str:
    """Free per-topic research. Idea-bank match -> Wikipedia summary via source
    link; warna opensearch -> summary. Never raises, "" on fail."""
    try:
        n = _norm(topic)
        head_n = " ".join(n.split()[:6])
        for text, url in _idea_bank():
            nt = _norm(text)
            head_t = " ".join(nt.split()[:6])
            if (n == nt or n in nt or nt in n
                    or (head_n and head_n == head_t)
                    or (head_n and head_n in nt) or (head_t and head_t in n)):
                m = re.search(r"wikipedia\.org/wiki/([^?#]+)", url)
                if m:
                    title = requests.utils.unquote(m.group(1)).replace("_", " ")
                    extract = _wiki_summary(title, timeout)
                    return f"{title}: {extract}" if extract else text
                return text
        s = requests.get(
            "https://en.wikipedia.org/w/api.php",
            params={"action": "opensearch", "search": " ".join(topic.split()[:8]),
                    "limit": "1", "namespace": "0", "format": "json"},
            headers={"User-Agent": "Mozilla/5.0 (autopost research)"},
            timeout=timeout).json()
        title = s[1][0] if isinstance(s, list) and len(s) > 1 and s[1] else ""
        if not title:
            return ""
        extract = _wiki_summary(title, timeout)
        return f"{title}: {extract}" if extract else ""
    except Exception as exc:  # noqa: BLE001 - research best-effort hai
        print(f"[research] wiki fail for {topic[:40]!r}: {exc}")
        return ""


def fetch_trends(limit: int = 30, timeout: float = 20) -> list[str]:
    """Headline titles from free RSS feeds. Returns [] when offline."""
    titles: list[str] = []
    headers = {"User-Agent": "Mozilla/5.0 (autopost research)"}
    for url in FEEDS:
        try:
            resp = requests.get(url, headers=headers, timeout=timeout)
            resp.raise_for_status()
            root = ET.fromstring(resp.content)
            for item in root.iter("item"):
                title = (item.findtext("title") or "").strip()
                if title:
                    titles.append(re.sub(r"\s+", " ", title))
                if len(titles) >= limit:
                    break
        except Exception as exc:  # noqa: BLE001 - research is best-effort
            print(f"[research] feed failed: {url[:48]} ({exc})")
        if len(titles) >= limit:
            break
    return titles[:limit]


def _topic_queue() -> list[str]:
    if not config.TOPICS_FILE.exists():
        return []
    used = set()
    if config.USED_TOPICS_FILE.exists():
        used = {ln.strip().lower() for ln in config.USED_TOPICS_FILE.read_text(encoding="utf-8").splitlines()}
    return [
        ln.strip()
        for ln in config.TOPICS_FILE.read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.startswith("#") and ln.strip().lower() not in used
    ]


def _remember_topic(topic: str) -> None:
    """Chuna hua topic yaad rakho, taaki dobara na aaye (cloud par bhi).

    File chhoti text file hai (topics_used.txt); workflow ise cache aur
    git me rakhta hai, isliye cloud run bhi purane topics bhoolta nahi.
    """
    txt = re.sub(r"\s+", " ", (topic or "")).strip().lower()
    if not txt:
        return
    try:
        used = set()
        if config.USED_TOPICS_FILE.exists():
            used = {
                ln.strip().lower()
                for ln in config.USED_TOPICS_FILE.read_text(encoding="utf-8").splitlines()
                if ln.strip()
            }
        if txt in used:
            return
        with open(config.USED_TOPICS_FILE, "a", encoding="utf-8") as handle:
            handle.write(txt + "\n")
    except Exception as exc:  # noqa: BLE001 - history save fail ho to video ruke nahi
        print(f"[research] used-topic save fail ({exc})")


def _clean_topic(s: str) -> str:
    """LLM topic ko saaf karo: JSON ghusa ho ya quotes hon to sirf topic rakho."""
    import json as _json
    txt = (s or "").strip()
    if txt.startswith("{"):
        try:
            obj = _json.loads(txt)
            if isinstance(obj, dict):
                for k in ("topic", "title", "video_title"):
                    if obj.get(k):
                        txt = str(obj[k]).strip()
                        break
        except Exception:
            m = re.search(r'"(?:topic|title)"\s*:\s*"([^"]+)"', txt)
            if m:
                txt = m.group(1).strip()
    return txt.strip("-• \"'")


def _llm_pick(candidates: list[str], trends: list[str]) -> str:
    topic_candidates = random.sample(candidates, min(12, len(candidates)))
    prompt = (
        "You run a faceless animated-short channel (YouTube Shorts + Instagram Reels) "
        "for Indian viewers. Videos are cute code-drawn animated stories, 40 seconds. "
        "NO fixed topic — koi bhi field chalegi: history, science, animals, space, "
        "money, psychology, myths, everyday objects, current events. "
        "Pick ONE surprising true-story topic (under 12 words) that a short animated "
        "video can tell with a hook and a payoff. Prefer topics people already watch. "
        "You may also propose a fresh topic not in the lists if it is stronger. "
        + "Reply with ONLY the topic text, nothing else." + chr(10) + chr(10)
        + "Trending headlines:" + chr(10) + chr(10).join(f"- {t}" for t in trends[:8]) + chr(10) + chr(10)
        + "Candidate topics:" + chr(10) + chr(10).join(f"- {t}" for t in topic_candidates)
    )
    for name, url, key, model, headers in llm._providers():
        try:
            out = llm._chat(url, key, model, prompt, headers).strip()
            out = _clean_topic(out.splitlines()[0] if out else "")
            if 3 <= len(out) <= 140 and "{" not in out and len(out.split()) <= 20:
                print(f"[research] topic {name} ({model}) se mila")
                return out
            print(f"[research] {name} ({model}) ka jawab topic jaisa nahi: {out[:60]!r}")
        except Exception as exc:  # noqa: BLE001
            print(f"[research] LLM pick failed ({name} {model}): {exc}")
    return ""

def mark_topic_used(topic: str) -> None:
    """Mark a topic used only after its video is built successfully."""
    _remember_topic(topic)


def pick_topic() -> str:
    """One unused topic: LLM choice from idea-bank + trends + queue, else random bank idea.

    Caller marks the topic used after the video builds successfully.
    """
    queue = _topic_queue()
    trends = fetch_trends()
    used = _used_set()
    bank = [(t, u) for t, u in _idea_bank() if not _is_used(t, used)]
    fresh = [t for t in EVERGREEN if not _is_used(t, used)]
    candidates = list(dict.fromkeys(
        [t for t, _ in bank] + (fresh or EVERGREEN) + queue))
    picked = _llm_pick(candidates, trends)
    if picked:
        print(f"[research] picked: {picked}")
        return picked
    if bank:
        topic, _src = random.choice(bank)
        print(f"[research] picked idea-bank: {topic[:60]}")
        return topic
    if queue:
        print(f"[research] picked from queue: {queue[0]}")
        return queue[0]
    topic = random.choice(EVERGREEN)
    print(f"[research] picked evergreen: {topic}")
    return topic
