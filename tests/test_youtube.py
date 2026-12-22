import unittest

from autopost import youtube


class SafeDetailTests(unittest.TestCase):
    def test_keeps_type_and_message(self):
        detail = youtube._safe_detail(ValueError("invalid_grant: Token has been expired or revoked."))
        self.assertIn("ValueError", detail)
        self.assertIn("invalid_grant", detail)

    def test_redacts_secret_values(self):
        detail = youtube._safe_detail(
            RuntimeError('{"refresh_token": "1//secret", "access_token": "ya29.secret"}')
        )
        self.assertNotIn("1//secret", detail)
        self.assertNotIn("ya29.secret", detail)
        self.assertIn("***", detail)


if __name__ == "__main__":
    unittest.main()
