"""Absent worker errors must remain absent at the API boundary."""
import unittest
from pc.service import scrub_error


class ErrorStatusTests(unittest.TestCase):
    def test_null_stays_null_and_actual_errors_stay_redacted(self):
        self.assertIsNone(scrub_error(None))
        self.assertEqual(scrub_error("Decoder failed"), "Decoder failed")
        message = scrub_error(RuntimeError("Request https://media.invalid/file?api_key=private failed"))
        self.assertIn("[media URL]", message)
        self.assertNotIn("private", message)
