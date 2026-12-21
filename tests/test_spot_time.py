"""UTC timestamps in POTA spots."""
import datetime as dt
import unittest

from spots import spot_time


class SpotTimeTests(unittest.TestCase):
    def test_seconds(self):
        result = spot_time({"spotTime": "2026-12-17T03:04:05"})
        self.assertEqual(
            result,
            dt.datetime(2026, 12, 17, 3, 4, 5, tzinfo=dt.timezone.utc),
        )
        self.assertEqual(result.utcoffset(), dt.timedelta(0))

    def test_minutes_default_to_zero_seconds(self):
        result = spot_time({"spotTime": "2026-12-17T03:04"})
        self.assertEqual(
            result,
            dt.datetime(2026, 12, 17, 3, 4, tzinfo=dt.timezone.utc),
        )
        self.assertEqual(result.utcoffset(), dt.timedelta(0))

    def test_empty_missing_or_invalid(self):
        for spot in ({"spotTime": ""}, {}, {"spotTime": None}, {"spotTime": "invalid"}):
            with self.subTest(spot=spot):
                self.assertIsNone(spot_time(spot))
