import unittest
from unittest.mock import patch

from autopost import scheduler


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


if __name__ == "__main__":
    unittest.main()
