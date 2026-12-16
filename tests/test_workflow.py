import unittest
from pathlib import Path


class WorkflowTests(unittest.TestCase):
    def test_daily_video_has_fallback_crons_and_rebases_before_push(self):
        workflow = (
            Path(__file__).resolve().parent.parent
            / ".github"
            / "workflows"
            / "daily-video.yml"
        ).read_text(encoding="utf-8")
        for cron in ("30 1 * * *", "30 4 * * *", "30 8 * * *", "30 14 * * *"):
            self.assertIn(f'cron: "{cron}"', workflow)
        self.assertLess(
            workflow.index("git pull --rebase origin main"),
            workflow.index("git push"),
        )


if __name__ == "__main__":
    unittest.main()
