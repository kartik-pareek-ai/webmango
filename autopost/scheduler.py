"""Buffer + upload scheduler that works whenever the PC is ON.

No fixed morning time. Two simple commands run from Task Scheduler or by hand:

  python -m autopost.scheduler status            buffer + next slot
  python -m autopost.scheduler build --count 3   make 3 buffer videos, no upload
  python -m autopost.scheduler tick              upload one if due (for Task Scheduler)
  python -m autopost.scheduler tick --force      upload the oldest buffer video now
  python -m autopost.scheduler catchup           on PC ON: catch up missed uploads (max 1/day owed),
                                                   then top up buffer. Best for logon trigger.
  python -m autopost.scheduler loop              run forever: build buffer + daily upload

Rules (easy to understand):
- Upload days: every day by default (.env UPLOAD_DAYS, e.g. 0,1,2,3,4,5,6).
- Catchup: if PC was off on an upload day, the NEXT time PC is on it uploads
  one owed video, then tops up the buffer. One upload per calendar day max.
- 7-8 din chutti / laptop band: kuch upload nahi hoga (no cloud server).
  PC wapas on hote hi catchup ek owed video upload karega aur buffer bharega.
  Backlog ek saath nahi upload hoga (roz 1 hi, taaki spam/acount risk na ho).
- Buffer: PC ON time mein BUFFER_TARGET (default 3, holiday se pehle 5-7 badha sakte ho)
  videos pehle se bana kar rakhega.

.env keys: BUFFER_TARGET, UPLOAD_DAYS (e.g. 0,1,2,3,4,5,6 = har din)
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

from . import config, dm_pipeline, learn, research

ROOT = config.ROOT
READY = ROOT / "ready"
STATE_FILE = ROOT / "buffer_state.json"
POSTED_LOG = ROOT / "posted_log.json"

# Purani (drawing-less) videos jo buffer me atak gayi hain - slug prefix se.
# Inmein draw scenes nahi hain, isliye upload nahi honge. Nayi videos hamesha
# fresh slug se banti hain, inhe ye affect nahi karta.
SKIP_SLUGS = {"ganga-s-sacred-journey-20261212-174602"}


def _is_blacklisted(meta: dict) -> bool:
    return (meta.get("slug") or "") in SKIP_SLUGS


def _purge_blacklisted() -> None:
    # ready_videos() blacklist wale videos pehle se skip kar deti hai,
    # isliye yahan seedha READY folder scan karo.
    if not READY.exists():
        return
    for d in READY.iterdir():
        if d.is_dir() and d.name in SKIP_SLUGS:
            for folder in (d, VIDEOS_DIR / d.name):
                if folder.exists() and folder.is_dir():
                    shutil.rmtree(folder, ignore_errors=True)
                    print(f"[purge] purani bina-drawing video hata di: {folder.name}")


def _load_state() -> dict:
    # Primary: buffer_state.json (git committed hai, har run me).
    # Cache file backup hai. Jo file nayi hai (mtime) use karo, taaki
    # ek stale committed state kisi fresh cached state ko overwrite na kare.
    candidates = []
    for path in (STATE_FILE, ROOT / ".buffer_state.cache.json"):
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                candidates.append((path.stat().st_mtime, data))
            except Exception:  # noqa: BLE001
                continue
    if not candidates:
        return {}
    candidates.sort(key=lambda item: item[0])
    return candidates[-1][1]


def _save_state(state: dict) -> None:
    STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")
    # Cache backup bhi likho (.buffer_state.cache.json), taaki purani
    # cache-restore wali workflow runs me state kho na jaye.
    try:
        (ROOT / ".buffer_state.cache.json").write_text(
            json.dumps(state, indent=2), encoding="utf-8")
    except Exception:
        pass


VIDEOS_DIR = ROOT / "docmachine" / "videos"


PLATFORMS = ("youtube", "instagram")

# Aaj ka upload ho jane ke baad bhi atki platform ko itni baar dobara try karte hain.
SAME_DAY_RETRY_LIMIT = 3


def _platform_done(meta: dict, platform: str) -> bool:
    """Kya is platform par video ja chuki hai (ya retry chhod diya hai)?"""
    posted = meta.get("posted") or {}
    return bool(posted.get(platform)) or bool(posted.get(f"{platform}_gave_up"))


def _all_done(meta: dict) -> bool:
    """Video tabhi poori maani jaati hai jab DONO platform par ja chuki ho."""
    return all(_platform_done(meta, p) for p in PLATFORMS)


def _platform_uploaded_today(state: dict, platform: str, today_key: str) -> bool:
    days = state.get("platform_days") or {}
    return isinstance(days, dict) and days.get(platform) == today_key


def _mark_platform_uploaded(state: dict, platform: str, today_key: str) -> None:
    days = state.get("platform_days")
    if not isinstance(days, dict):
        days = {}
    days[platform] = today_key
    state["platform_days"] = days


def _leftover_platforms(pending: list[dict]) -> set[str]:
    """Atki hui platforms: jin videos ka ek platform ho chuka hai, doosra baaki hai."""
    stuck: set[str] = set()
    for meta in pending:
        posted = meta.get("posted")
        if posted is None:
            # Purane meta me posted field nahi hota: tab purana behaviour rakho.
            stuck.update(PLATFORMS)
            continue
        if not isinstance(posted, dict):
            continue
        if any(_platform_done(meta, p) for p in PLATFORMS):
            for platform in PLATFORMS:
                if not _platform_done(meta, platform):
                    stuck.add(platform)
    return stuck


def _post_error(meta: dict) -> str:
    posted = meta.get("posted") or {}
    return " ".join(str(posted.get(f"{p}_error") or "") for p in PLATFORMS).strip()


def _posted_log() -> list[dict]:
    # posted_log.json git me durable hai; har upload yahi record hota hai.
    try:
        return json.loads(POSTED_LOG.read_text(encoding="utf-8")) if POSTED_LOG.exists() else []
    except Exception:
        return []


def _record_posted(meta: dict) -> None:
    # Ek platform upload hote hi turant likho, taaki cache kho jaye
    # to bhi agle run me duplicate upload na ho.
    posted = dict(meta.get("posted") or {})
    if not posted:
        return
    slug = meta.get("slug") or ""
    log = _posted_log()
    for entry in log:
        if entry.get("slug") == slug:
            entry["posted"] = posted
            entry["gave_up"] = [p for p in PLATFORMS if posted.get(p + "_gave_up")]
            break
    else:
        log.append({
            "title": meta.get("title"),
            "slug": slug,
            "posted": posted,
            "gave_up": [p for p in PLATFORMS if posted.get(p + "_gave_up")],
            "uploaded_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        })
    try:
        POSTED_LOG.write_text(json.dumps(log, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def _remove_posted_video(meta: dict) -> None:
    """Dono platform par upload ke baad hi video folder hatao (space saaf).

    Ek platform baaki hai to folder rakha jaata hai, taaki agle run me
    wahi video us platform par dobara try ho. Folder hatne se pehle meta
    ka chhota record posted_log.json me jaata hai (title + ids).
    """
    if not _all_done(meta):
        print("[cleanup] ek platform baaki hai, video rakhi gayi hai")
        return
    _record_posted(meta)
    # 2) ready/ + docmachine/videos/ + anima_projects/ copies hatao
    slug = meta.get("slug", "")
    for folder in [
        Path(meta.get("_ready_dir") or str(READY / slug)),
        VIDEOS_DIR / slug if slug else None,
        ROOT / "anima_projects" / slug if slug else None,
    ]:
        if folder and folder.exists() and folder.is_dir():
            try:
                shutil.rmtree(folder)
                print(f"[cleanup] hata diya: {folder.name}")
            except Exception as exc:
                print(f"[cleanup] hata nahi paya {folder}: {exc}")


def clean_space() -> int:
    """Purane posted videos aur bade faltu files hatao (manual safety)."""
    removed = 0
    for meta in ready_videos():
        if _all_done(meta):
            _remove_posted_video(meta)
            removed += 1
    # docmachine/videos me renders/cache junk (voice rakho, renders hatao)
    if VIDEOS_DIR.exists():
        for vdir in VIDEOS_DIR.iterdir():
            if not vdir.is_dir():
                continue
            for sub in ("renders", "renders-preview", ".assemble", "stills"):
                p = vdir / sub
                if p.exists():
                    shutil.rmtree(p, ignore_errors=True)
    print(f"[cleanup] {removed} posted video(s) saaf ki")
    return 0


def ready_videos() -> list[dict]:
    """Buffer entries (videos with a final mp4) oldest first."""
    out = []
    if not READY.exists():
        return out
    log_posted = {e.get("slug"): (e.get("posted") or {}) for e in _posted_log()}
    for d in sorted(READY.iterdir(), key=lambda p: p.stat().st_mtime):
        if not d.is_dir():
            continue
        meta_file = d / "meta.json"
        if not meta_file.exists():
            continue
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            continue
        saved = log_posted.get(meta.get("slug"))
        if saved:
            merged = dict(meta.get("posted") or {})
            merged.update(saved)
            meta["posted"] = merged
        video = Path(meta.get("video") or "")
        # ready/ copies keep the mp4; meta["video"] still points at docmachine/videos/<slug>
        if not video.exists():
            candidates = sorted(d.glob("*.mp4"))
            if candidates:
                video = candidates[0]
                meta["video"] = str(video)
        if video.exists() and not _is_blacklisted(meta):
            meta["_ready_dir"] = str(d)
            out.append(meta)
    return out


def pending_videos() -> list[dict]:
    """Videos jinme kuch upload baaki hai (ek ya dono platform)."""
    return [m for m in ready_videos() if not _all_done(m)]


def _next_for(platform: str, skip: set[str] | None = None) -> dict | None:
    """Sabse purani video jis par ye platform baaki hai (dobara wahi try)."""
    skip = skip or set()
    for meta in ready_videos():
        if meta.get("slug") in skip:
            continue
        if not _platform_done(meta, platform):
            return meta
    return None


def buffer_target() -> int:
    try:
        return max(1, int(config.get("BUFFER_TARGET", "3") or 3))
    except ValueError:
        return 3


def upload_days() -> list[int]:
    raw = config.get("UPLOAD_DAYS", "0,1,2,3,4,5,6") or "0,1,2,3,4,5,6"
    days = []
    for part in raw.split(","):
        part = part.strip()
        if part.isdigit() and 0 <= int(part) <= 6:
            days.append(int(part))
    return days or [0, 1, 2, 3, 4, 5, 6]


def upload_hour() -> int:
    try:
        return int(config.get("UPLOAD_HOUR", "7") or 7) % 24
    except ValueError:
        return 7


def upload_minute() -> int:
    try:
        return int(config.get("UPLOAD_MINUTE", "0") or 0) % 60
    except ValueError:
        return 0


def next_slot(now: datetime | None = None) -> datetime:
    now = now or datetime.now()
    days = set(upload_days())
    h, m = upload_hour(), upload_minute()
    for offset in range(8):
        day = (now + timedelta(days=offset)).date()
        if day.weekday() not in days:
            continue
        slot = datetime(day.year, day.month, day.day, h, m)
        if slot > now:
            return slot
    return now + timedelta(days=1)


def top_up(target: int | None = None) -> int:
    """Build videos until the buffer holds `target` unposted videos."""
    target = target or buffer_target()
    made = 0
    tries = 0
    while len(pending_videos()) < target and tries < target + 2:
        tries += 1
        before = len(pending_videos())
        print(f"[buffer] building video {before + 1}/{target}...")
        meta = None
        try:
            pipeline = config.get("PIPELINE", "dm").lower()
            if pipeline == "film":
                from . import film_pipeline
                meta = film_pipeline.build()
            elif pipeline == "anima":
                from . import anima_pipeline
                meta = anima_pipeline.build()
            else:
                meta = dm_pipeline.build()
        except Exception as exc:  # noqa: BLE001 - ek build fail ho to din ruke nahi
            print(f"[buffer] build fail ({exc}); agla try...")
        added = max(0, len(pending_videos()) - before)
        made += added
        if added and meta and meta.get("topic"):
            research.mark_topic_used(meta["topic"])
        if not added:
            print("[buffer] build did not add a ready video; agla try...")
    print(f"[buffer] ready: {len(pending_videos())} unposted video(s) in buffer")
    return made


def _owed_upload_days(state: dict, now: datetime | None = None) -> list[str]:
    """Upload days (YYYY-MM-DD) since last upload that had no upload yet."""
    now = now or datetime.now()
    days = set(upload_days())
    last = state.get("last_upload_day", "")
    if not last:
        # First run: purane din ginna nahi hai. Sirf kal + aaj dekho.
        start = (now - timedelta(days=1)).date()
        owed = []
        for offset in (1, 0):
            d = (now - timedelta(days=offset)).date()
            if d >= start and d.weekday() in days:
                owed.append(d.strftime("%Y-%m-%d"))
        return sorted(owed)
    # Search back from today; anything after last upload that was an upload day is owed.
    owed = []
    for offset in range(0, 31):
        d = (now - timedelta(days=offset)).date()
        if d.weekday() not in days:
            continue
        key = d.strftime("%Y-%m-%d")
        if key <= last:
            continue
        owed.append(key)
    return sorted(owed)[:1]  # status me sirf ye dikhao ki owed hai ya nahi; catchup roz 1 hi upload karega


def run_weekly_learn() -> int:
    result = learn.run_trial_once()
    print(f"[learn] weekly winner={result.get('last_trial', {}).get('winner')}")
    return 0


def _maybe_weekly_learn(state: dict) -> None:
    """Hafte me ek baar style trial chalao (Monday ya 7 din baad).

    Alag FacelessLearn task ki zaroorat nahi — catchup (logon) se hi
    chalega. Trial fail ho to bhi catchup nahi rukta.
    """
    today = datetime.now().date()
    last = state.get("last_learn_day", "")
    try:
        last_date = datetime.strptime(last, "%Y-%m-%d").date() if last else None
    except Exception:
        last_date = None
    due = last_date is None or (today - last_date).days >= 7
    if not due:
        return
    print("[learn] weekly trial chal raha hai...")
    try:
        result = learn.run_trial_once()
        print(f"[learn] winner={result.get('last_trial', {}).get('winner')}")
    except Exception as exc:
        print(f"[learn] trial fail (ignore): {exc}")
    state["last_learn_day"] = today.strftime("%Y-%m-%d")
    _save_state(state)


def _upload_day(state: dict, today_key: str, platforms=None) -> int:
    """Ek din ka upload: har platform par max 1 video.

    - YouTube: sabse purani video jis par YouTube baaki hai.
    - Instagram: sabse purani video jis par Instagram baaki hai.
      Isliye kal Instagram fail hua ho to aaj WAHI video Instagram par
      dobara jayegi, aur YouTube par aaj ki nayi video — dono atakti nahi.
    - Agar ek platform par aaj upload ho chuka hai, use dobara nahi bhejte
      (retry bhi sirf atki platform par hoti hai).
    - Video tabhi delete hoti hai jab DONO platform par upload ho jaye.
    """
    if not pending_videos():
        print("[upload] buffer empty, pehle video banao")
        top_up()
    posted_any = False
    last_slug = ""
    chosen = PLATFORMS if platforms is None else tuple(p for p in PLATFORMS if p in set(platforms))
    for platform in chosen:
        if _platform_uploaded_today(state, platform, today_key):
            print(f"[upload] {platform}: aaj upload ho chuka, dobara nahi")
            continue
        meta = _next_for(platform)
        if not meta:
            continue
        print(f"[upload] {platform}: {meta.get('title')}")
        try:
            result = dm_pipeline.post(meta, config.youtube_privacy(), platform == "youtube", platform == "instagram")
        except Exception as exc:  # noqa: BLE001 - ek file ki galti se din ruke nahi
            print(f"[upload] {platform} crash: {exc}")
            continue
        if _platform_done(result, platform):
            _record_posted(result)
            posted_any = True
            last_slug = meta.get("slug", last_slug)
            _mark_platform_uploaded(state, platform, today_key)
            state["last_upload_day"] = today_key
            state["last_upload_slug"] = last_slug
            # Turant save karo: agar doosre platform me crash ho to bhi
            # ye platform "aaj ho chuka" rahe aur duplicate na ho.
            _save_state(state)
            print(f"[upload] {platform} done: {meta.get('title')}")
            if _all_done(result):
                print("[upload] dono platform done, folder saaf kiya ja raha hai")
                _remove_posted_video(result)
            else:
                print(f"[upload] {platform} done, doosra platform pending — video rakhi")
        else:
            print(f"[upload] {platform} fail, agle run par dobara: {_post_error(result)}")
            # Error aur attempt count posted_log.json me likho, taaki cache
            # kho jaye to bhi pata rahe kaunsa platform atka hai.
            _record_posted(result)
    if not posted_any:
        # Platform failure (token/quota/block) ek expected outcome hai: error
        # posted_log.json me likha ja chuka hai aur agla run wahi platform
        # dobara try karega. Workflow ko fail mat karo, warna har slot par
        # run red dikhta hai jab tak user token refresh na kare.
        print("[upload] koi platform upload nahi hua; agle run par dobara try hoga")
        return 0
    state["last_upload_day"] = today_key
    state["last_upload_slug"] = last_slug
    _save_state(state)
    return 0


def _retry_pending_today(state: dict, today_key: str) -> int:
    """Aaj ka upload ho chuka ho par koi platform atka ho to use dobara bhejo.

    Pehle sirf YouTube par video jaane se din "done" maan liya jaata tha aur
    Instagram hamesha ke liye pending reh jaata tha. Ab aise mein din me
    SAME_DAY_RETRY_LIMIT baar tak sirf atki platform dobara try hoti hai.
    """
    if state.get("retry_day") != today_key:
        state["retry_day"] = today_key
        state["retry_attempts"] = 0
    pend = pending_videos()
    stuck = _leftover_platforms(pend)
    stuck = {p for p in stuck if not _platform_uploaded_today(state, p, today_key)}
    if not pend or not stuck:
        # Buffer me sirf nayi (kabhi upload na hui) videos hain: same-day
        # retry nahi, warna har fallback slot ek aur video upload kar dega.
        print("[catchup] no upload owed today")
        if state.get("retry_attempts"):
            state["retry_attempts"] = 0
            _save_state(state)
        return 0
    attempts = int(state.get("retry_attempts", 0) or 0)
    if attempts >= SAME_DAY_RETRY_LIMIT:
        print(f"[catchup] aaj ke retries khatam ({attempts}/{SAME_DAY_RETRY_LIMIT}); agle din dobara try hoga")
        return 0
    state["retry_attempts"] = attempts + 1
    _save_state(state)
    print(f"[catchup] aaj ka upload adhoora hai ({len(pend)} video); retry {attempts + 1}/{SAME_DAY_RETRY_LIMIT}")
    if stuck == set(PLATFORMS):
        code = _upload_day(state, today_key)
    else:
        code = _upload_day(state, today_key, platforms=stuck)
    if code == 0 and not pending_videos():
        state["retry_attempts"] = 0
        _save_state(state)
    return code


def _weekly_analytics() -> None:
    """Hafton me ek baar views analysis (10+ din purani videos). Fail-safe."""
    try:
        from . import analytics, lessons as channel_lessons
        state = channel_lessons.load_state()
        last = str(state.get("last_analyzed_day") or "")
        from datetime import datetime
        try:
            gap = (datetime.now().date() - datetime.strptime(last[:10], "%Y-%m-%d").date()).days if last else 99
        except Exception:  # noqa: BLE001
            gap = 99
        if gap >= 7:
            analytics.analyze()
    except Exception as exc:  # noqa: BLE001 - analysis fail ho to catchup nahi rukta
        print(f"[analytics] skip ({exc})")


def _maybe_weekly_long() -> None:
    """Hafta me 2 baar long video (Wed + Sun IST default, LONG_DAYS env).

    Shorts/upload flow se alag hai. Fail ho to catchup kabhi nahi rukta.
    Alag workflow nahi hai - yehi daily run ke andar chalta hai, isliye
    extra GitHub minutes nahi lagte.
    """
    try:
        from . import long_video
        long_video.maybe_long()
    except Exception as exc:  # noqa: BLE001
        print(f"[long] weekly long skip ({exc})")


def catchup() -> int:
    """PC ON hote hi chalao: owed upload (max 1 per platform) + buffer top-up."""
    state = _load_state()
    _purge_blacklisted()
    _maybe_weekly_learn(state)
    now = datetime.now()
    today_key = now.strftime("%Y-%m-%d")
    owed = _owed_upload_days(state, now)
    print(f"[catchup] owed upload days: {owed or 'none'} buffer={len(pending_videos())}/{buffer_target()}")
    _weekly_analytics()
    # Ek din mein max ek upload, chahe kitne din miss hue hon
    if not owed or state.get("last_upload_day", "") == today_key:
        code = 0
        if state.get("last_upload_day", "") == today_key:
            code = _retry_pending_today(state, today_key)
        else:
            print("[catchup] no upload owed today")
        top_up()
        _maybe_weekly_long()
        return 0
    _upload_day(state, today_key)
    top_up()
    _maybe_weekly_long()
    # Upload fail (token/quota/block) workflow ko fail nahi karta; error
    # posted_log.json me hai aur agla slot wahi platform dobara try karega.
    return 0


def once() -> int:
    """Ek button wala flow: 1 nayi video banao, phir USI video ko upload karo."""
    pipeline = config.get("PIPELINE", "dm").lower()
    if pipeline == "film":
        from . import film_pipeline
        meta = film_pipeline.build()
    elif pipeline == "anima":
        from . import anima_pipeline
        meta = anima_pipeline.build()
    else:
        meta = dm_pipeline.build()
    print(f"[once] video ready: {meta.get('title')}")
    try:
        result = dm_pipeline.post(meta, config.youtube_privacy(), True, True)
    except Exception as exc:  # noqa: BLE001
        print(f"[once] upload crash: {exc}")
        return 1
    posted_any = False
    today_key = datetime.now().strftime("%Y-%m-%d")
    state = _load_state()
    for platform in PLATFORMS:
        if _platform_done(result, platform):
            _record_posted(result)
            posted_any = True
            _mark_platform_uploaded(state, platform, today_key)
            print(f"[once] {platform} done: {meta.get('title')}")
    if _all_done(result):
        _remove_posted_video(result)
    if posted_any:
        state["last_upload_day"] = today_key
        _save_state(state)
    return 0


def tick(force: bool = False) -> int:
    """Upload the oldest buffered video if an upload slot is due (or --force)."""
    state = _load_state()
    now = datetime.now()
    today_key = now.strftime("%Y-%m-%d")
    last_day = state.get("last_upload_day", "")
    due = force or (last_day != today_key and now.weekday() in upload_days()
                    and (now.hour, now.minute) >= (upload_hour(), upload_minute()))
    if not due:
        # Aaj ka upload ho chuka ho par koi platform atka ho, to usi din retry karo.
        if last_day == today_key and pending_videos():
            return _retry_pending_today(state, today_key)
        print(f"[tick] no upload due now (next slot {next_slot(now)})")
        return 0
    return _upload_day(state, today_key)


def loop() -> int:
    """Forever: top up the buffer, then sleep until the next slot/tick check."""
    print("[loop] scheduler started (Ctrl+C to stop)")
    while True:
        try:
            top_up()
            tick()
        except Exception as exc:  # noqa: BLE001 - keep the loop alive
            print(f"[loop] error: {exc}")
        now = datetime.now()
        wake = min(next_slot(now), now + timedelta(minutes=30))
        wait = max(60, int((wake - now).total_seconds()))
        print(f"[loop] next check in {wait // 60} min")
        time.sleep(wait)


def status() -> int:
    pend = pending_videos()
    print(f"buffer: {len(pend)} pending video(s) (target {buffer_target()})")
    for m in pend:
        left = [p for p in PLATFORMS if not _platform_done(m, p)]
        print(f"  - {m.get('created', '?')}  {m.get('title')}  [baaki: {', '.join(left) or '-'}]")
    print(f"upload days: {upload_days()} (Mon=0 .. Sun=6)")
    print(f"owed uploads: {_owed_upload_days(_load_state()) or 'none'}")
    print(f"next upload slot: {next_slot()}  (agar PC on hua to catchup turant upload karega)")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scheduler", description="Buffer + weekly upload scheduler")
    sub = parser.add_subparsers(dest="command", required=True)

    p_status = sub.add_parser("status", help="show buffer and next slot")
    p_status.set_defaults(func=lambda a: status())

    p_build = sub.add_parser("build", help="top up the buffer (build videos, no upload)")
    p_build.add_argument("--count", type=int, default=0, help="buffer target to reach")
    p_build.set_defaults(func=lambda a: (top_up(a.count or None), 0)[1])

    p_once = sub.add_parser("once", help="ek button: 1 video banao + turant upload karo")
    p_once.set_defaults(func=lambda a: once())

    p_tick = sub.add_parser("tick", help="upload one due video (Task Scheduler entry point)")
    p_tick.add_argument("--force", action="store_true", help="upload now regardless of slot")
    p_tick.set_defaults(func=lambda a: tick(a.force))

    p_learn = sub.add_parser("learn", help="run a style trial and update learnings (weekly)")
    p_learn.set_defaults(func=lambda a: run_weekly_learn())

    p_catchup = sub.add_parser("catchup", help="on PC ON: upload one owed video (if any) + top up buffer")
    p_catchup.set_defaults(func=lambda a: catchup())

    p_clean = sub.add_parser("clean", help="purane posted videos hatao, space saaf karo")
    p_clean.set_defaults(func=lambda a: clean_space())

    p_loop = sub.add_parser("loop", help="run forever (build buffer + daily upload)")
    p_loop.set_defaults(func=lambda a: loop())

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
