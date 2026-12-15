import unittest
from unittest.mock import patch

import requests

from autopost import llm, research


class LLMResilienceTests(unittest.TestCase):
    def setUp(self):
        llm._RATE_LIMITED_PROVIDERS.clear()

    def tearDown(self):
        llm._RATE_LIMITED_PROVIDERS.clear()

    def test_rate_limited_provider_is_not_retried_or_reused_this_run(self):
        response = requests.Response()
        response.status_code = 429
        response.url = "https://provider.test/chat"

        with patch.object(llm.requests, "post", return_value=response) as post:
            with self.assertRaises(requests.HTTPError):
                llm._chat(response.url, "key", "model", "prompt")
            with self.assertRaisesRegex(RuntimeError, "rate-limited earlier"):
                llm._chat(response.url, "key", "model", "prompt")

        self.assertEqual(post.call_count, 1)

    def test_topic_prompt_is_bounded_for_free_provider_payload_limits(self):
        captured = {}

        def capture_prompt(_url, _key, _model, prompt, _headers):
            captured["prompt"] = prompt
            return "A surprising true story about an old lighthouse"

        candidates = [f"Candidate topic number {i}" for i in range(100)]
        trends = [f"Trending headline number {i}" for i in range(30)]
        with (
            patch.object(llm, "_providers", return_value=[("test", "url", "key", "model", {})]),
            patch.object(llm, "_chat", side_effect=capture_prompt),
            patch.object(research.random, "sample", side_effect=lambda values, count: values[:count]),
        ):
            result = research._llm_pick(candidates, trends)

        self.assertTrue(result)
        prompt = captured["prompt"]
        self.assertEqual(prompt.count("- Candidate topic number"), 12)
        self.assertEqual(prompt.count("- Trending headline number"), 8)


if __name__ == "__main__":
    unittest.main()
