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


if __name__ == "__main__":
    unittest.main()
