import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from autopost import edge_voice


class EdgeVoiceCacheTests(unittest.TestCase):
    def test_revoices_when_saved_stamp_is_stale(self):
        with tempfile.TemporaryDirectory() as tmp:
            vdir = Path(tmp)
            (vdir / "script.json").write_text(
                json.dumps({"chapters": [{"scenes": [{"say": "hello world"}]}]}),
                encoding="utf-8",
            )
            out = vdir / "voice"
            out.mkdir()
            (out / "001.wav").write_bytes(b"old")
            (out / "001.json").write_text("{}", encoding="utf-8")
            (out / "001.txt").write_text("old-voice|old text", encoding="utf-8")
            calls = []

            async def fake_speak(text, voice, rate, mp3):
                calls.append(text)
                return [{"w": "hello", "s": 0.0, "e": 0.4}], []

            with (
                patch.object(edge_voice, "_speak", side_effect=fake_speak),
                patch.object(edge_voice, "_to_wav", return_value=1.0),
            ):
                made = edge_voice.build(vdir)
                self.assertEqual(made, 1)
                self.assertEqual(len(calls), 1)
                # Same script/stamp now matches the cache, so no new synth call.
                made_again = edge_voice.build(vdir)
                self.assertEqual(made_again, 0)
                self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
