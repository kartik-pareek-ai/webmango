import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from autopost import long_video, scheduler


class TopUpTests(unittest.TestCase):
    def test_counts_ready_videos_instead_of_build_attempts(self):
        ready = []
        builds = 0

        def build():
            nonlocal builds
            builds += 1
            if builds > 1:
                ready.append({"slug": f"video-{builds}"})

        with (
            patch.object(scheduler.config, "get", return_value="anima"),
            patch.object(scheduler, "pending_videos", side_effect=lambda: ready),
            patch("autopost.anima_pipeline.build", side_effect=build),
        ):
            made = scheduler.top_up(target=3)

        self.assertEqual(len(ready), 3)
        self.assertEqual(made, 3)
        self.assertEqual(builds, 4)

    def test_marks_topic_used_after_build_adds_video(self):
        ready = []

        def build():
            ready.append({"slug": "video-1"})
            return {"topic": "A fresh true story"}

        with (
            patch.object(scheduler.config, "get", return_value="anima"),
            patch.object(scheduler, "pending_videos", side_effect=lambda: ready),
            patch("autopost.anima_pipeline.build", side_effect=build),
            patch.object(scheduler.research, "mark_topic_used") as mark,
        ):
            made = scheduler.top_up(target=1)

        self.assertEqual(made, 1)
        mark.assert_called_once_with("A fresh true story")

    def test_failed_build_does_not_mark_topic_used(self):
        with (
            patch.object(scheduler.config, "get", return_value="anima"),
            patch.object(scheduler, "pending_videos", return_value=[]),
            patch("autopost.anima_pipeline.build", side_effect=RuntimeError("boom")),
            patch.object(scheduler.research, "mark_topic_used") as mark,
        ):
            made = scheduler.top_up(target=1)

        self.assertEqual(made, 0)
        mark.assert_not_called()


class CatchupWeeklyLongTests(unittest.TestCase):
    def _catchup(self, state, owed):
        with (
            patch.object(scheduler, "_load_state", return_value=state),
            patch.object(scheduler, "_purge_blacklisted"),
            patch.object(scheduler, "_maybe_weekly_learn"),
            patch.object(scheduler, "_weekly_analytics"),
            patch.object(scheduler, "_owed_upload_days", return_value=owed),
            patch.object(scheduler, "pending_videos", return_value=[]),
            patch.object(scheduler, "buffer_target", return_value=3),
            patch.object(scheduler, "top_up", return_value=0) as top_up,
            patch.object(scheduler, "_maybe_weekly_long") as weekly_long,
        ):
            code = scheduler.catchup()
            top_up.assert_called_once()
            weekly_long.assert_called_once()
        return code

    def test_runs_weekly_long_when_no_upload_owed(self):
        self.assertEqual(self._catchup({}, []), 0)

    def test_runs_weekly_long_after_upload_already_done_today(self):
        today = datetime.now().strftime("%Y-%m-%d")
        self.assertEqual(self._catchup({"last_upload_day": today}, [today]), 0)

    def test_maybe_long_does_not_repeat_same_day(self):
        today = datetime.now().date()
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "long_state.json"
            state.write_text(json.dumps({"uploaded_days": [today.isoformat()]}), encoding="utf-8")
            with (
                patch.object(long_video, "_long_days", return_value={today.weekday()}),
                patch.object(long_video, "build_weekly_long") as build,
            ):
                result = long_video.maybe_long(state_path=state)
        self.assertIsNone(result)
        build.assert_not_called()



class SameDayRetryTests(unittest.TestCase):
    def _run(self, state, pending, upload_code=0, pending_after=None):
        today = datetime.now().strftime("%Y-%m-%d")
        have = {"pending": list(pending)}
        after = list(pending) if pending_after is None else list(pending_after)
        calls = []

        def upload(st, day):
            calls.append(day)
            have["pending"] = list(after)
            return upload_code

        with (
            patch.object(scheduler, "_load_state", return_value=state),
            patch.object(scheduler, "_purge_blacklisted"),
            patch.object(scheduler, "_maybe_weekly_learn"),
            patch.object(scheduler, "_weekly_analytics"),
            patch.object(scheduler, "_owed_upload_days", return_value=[today]),
            patch.object(scheduler, "pending_videos", side_effect=lambda: have["pending"]),
            patch.object(scheduler, "buffer_target", return_value=3),
            patch.object(scheduler, "top_up", return_value=0),
            patch.object(scheduler, "_maybe_weekly_long"),
            patch.object(scheduler, "_save_state"),
            patch.object(scheduler, "_upload_day", side_effect=upload),
        ):
            code = scheduler.catchup()
        return code, calls, state

    def test_retries_leftover_instagram_after_youtube_posted_today(self):
        today = datetime.now().strftime("%Y-%m-%d")
        state = {"last_upload_day": today}
        code, calls, state = self._run(state, [{"slug": "usb-plug"}], pending_after=[])
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 1)
        self.assertEqual(state["retry_attempts"], 0)

    def test_retry_limit_stops_same_day_attempts(self):
        today = datetime.now().strftime("%Y-%m-%d")
        state = {"last_upload_day": today, "retry_day": today,
                 "retry_attempts": scheduler.SAME_DAY_RETRY_LIMIT}
        code, calls, _ = self._run(state, [{"slug": "usb-plug"}])
        self.assertEqual(code, 0)
        self.assertEqual(calls, [])

    def test_failed_retry_is_counted_and_reported(self):
        today = datetime.now().strftime("%Y-%m-%d")
        state = {"last_upload_day": today}
        code, calls, state = self._run(state, [{"slug": "usb-plug"}], upload_code=1)
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 1)
        self.assertEqual(state["retry_attempts"], 1)

    def test_platform_upload_failure_does_not_fail_catchup(self):
        today = datetime.now().strftime("%Y-%m-%d")
        partial = {"slug": "a", "title": "A", "posted": {"instagram": "ig-1"}}
        state = {"last_upload_day": today, "platform_days": {"instagram": today}}
        with (
            patch.object(scheduler, "ready_videos", return_value=[partial]),
            patch.object(scheduler, "pending_videos", return_value=[partial]),
            patch.object(scheduler.dm_pipeline, "post", return_value=partial),
            patch.object(scheduler, "_record_posted"),
            patch.object(scheduler, "_remove_posted_video"),
            patch.object(scheduler, "_save_state"),
        ):
            code = scheduler._upload_day(state, today, platforms={"youtube"})
        self.assertEqual(code, 0)

    def test_new_day_resets_retry_counter(self):
        today = datetime.now().strftime("%Y-%m-%d")
        state = {"last_upload_day": today, "retry_day": "2000-01-01",
                 "retry_attempts": scheduler.SAME_DAY_RETRY_LIMIT}
        code, calls, state = self._run(state, [{"slug": "usb-plug"}], pending_after=[])
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 1)
        self.assertEqual(state["retry_attempts"], 0)

class SameDayNoDuplicateTests(unittest.TestCase):
    def test_fresh_buffer_does_not_trigger_retry_after_daily_upload(self):
        today = datetime.now().strftime("%Y-%m-%d")
        state = {
            "last_upload_day": today,
            "platform_days": {"youtube": today, "instagram": today},
        }
        fresh = [{"slug": "buffer-next", "posted": {}}]
        with (
            patch.object(scheduler, "_load_state", return_value=state),
            patch.object(scheduler, "_purge_blacklisted"),
            patch.object(scheduler, "_maybe_weekly_learn"),
            patch.object(scheduler, "_weekly_analytics"),
            patch.object(scheduler, "_owed_upload_days", return_value=[today]),
            patch.object(scheduler, "pending_videos", return_value=fresh),
            patch.object(scheduler, "buffer_target", return_value=3),
            patch.object(scheduler, "top_up", return_value=0),
            patch.object(scheduler, "_maybe_weekly_long"),
            patch.object(scheduler, "_save_state"),
            patch.object(scheduler, "_upload_day") as upload,
        ):
            code = scheduler.catchup()
        self.assertEqual(code, 0)
        upload.assert_not_called()

    def test_upload_day_does_not_reupload_on_platform_done_today(self):
        today = datetime.now().strftime("%Y-%m-%d")
        partial = {"slug": "a", "title": "A", "posted": {"youtube": "yt-1"}}
        fresh = {"slug": "b", "title": "B", "posted": {}}
        videos = [partial, fresh]
        state = {"last_upload_day": today, "platform_days": {"youtube": today}}
        calls = []

        def fake_post(meta, privacy, to_youtube, to_instagram):
            calls.append((meta["slug"], to_youtube, to_instagram, privacy))
            if to_instagram:
                meta["posted"]["instagram"] = "ig-1"
            return meta

        with (
            patch.object(scheduler, "ready_videos", side_effect=lambda: videos),
            patch.object(
                scheduler,
                "pending_videos",
                side_effect=lambda: [m for m in videos if not scheduler._all_done(m)],
            ),
            patch.object(scheduler.dm_pipeline, "post", side_effect=fake_post),
            patch.object(scheduler, "_record_posted"),
            patch.object(scheduler, "_remove_posted_video"),
            patch.object(scheduler, "_save_state"),
        ):
            code = scheduler._upload_day(state, today)

        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "a")
        self.assertFalse(calls[0][1])
        self.assertTrue(calls[0][2])
        self.assertEqual(state["platform_days"].get("instagram"), today)

    def test_retry_pending_targets_only_unfinished_platform(self):
        today = datetime.now().strftime("%Y-%m-%d")
        state = {"last_upload_day": today, "platform_days": {"youtube": today}}
        partial = [{"slug": "a", "posted": {"youtube": "yt-1"}}]
        with (
            patch.object(scheduler, "pending_videos", return_value=partial),
            patch.object(scheduler, "_save_state"),
            patch.object(scheduler, "_upload_day", return_value=0) as upload,
        ):
            code = scheduler._retry_pending_today(state, today)
        self.assertEqual(code, 0)
        upload.assert_called_once()
        self.assertEqual(upload.call_args.kwargs.get("platforms"), {"instagram"})


if __name__ == "__main__":
    unittest.main()
