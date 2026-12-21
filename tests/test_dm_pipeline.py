import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from autopost import dm_pipeline


class DmPipelinePostTests(unittest.TestCase):
    def test_skips_platforms_already_done_or_gave_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            ready = Path(tmp)
            video = ready / "sample.mp4"
            video.write_bytes(b"video")
            meta = {
                "title": "Sample Title",
                "video": str(video),
                "slug": "sample",
                "posted": {
                    "youtube": "yt-id",
                    "instagram_gave_up": True,
                },
            }
            with (
                patch("autopost.youtube.upload") as upload_youtube,
                patch("autopost.instagram.publish_reel") as publish_instagram,
            ):
                result = dm_pipeline.post(meta, "public", True, True)

            upload_youtube.assert_not_called()
            publish_instagram.assert_not_called()
            self.assertEqual(result["posted"].get("youtube"), "yt-id")
            self.assertTrue(result["posted"].get("instagram_gave_up"))

    def test_records_platform_failure_without_raising(self):
        with tempfile.TemporaryDirectory() as tmp:
            ready = Path(tmp)
            video = ready / "sample.mp4"
            video.write_bytes(b"video")
            meta = {
                "title": "Sample Title",
                "video": str(video),
                "slug": "sample",
                "posted": {},
            }
            with (
                patch("autopost.youtube.upload", side_effect=RuntimeError("yt down")),
                patch("autopost.instagram.publish_reel", return_value="ig-id"),
            ):
                result = dm_pipeline.post(meta, "public", True, True)

            self.assertEqual(result["posted"].get("instagram"), "ig-id")
            self.assertIn("youtube_error", result["posted"])
            self.assertEqual(result["posted"].get("youtube_fails"), 1)


if __name__ == "__main__":
    unittest.main()
