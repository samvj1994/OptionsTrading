import unittest
from datetime import datetime, timedelta, timezone

from smc_engine import analyze, backtest


def candles(closes, wick=0):
    start = datetime(2026, 1, 1, 9, 15, tzinfo=timezone.utc)
    rows = []
    for index, close in enumerate(closes):
        previous = closes[index - 1] if index else close
        opening = (previous + close) / 2
        rows.append({"time": start + timedelta(minutes=index * 5), "open": opening,
                     "high": max(opening, close) + wick, "low": min(opening, close) - wick,
                     "close": close, "volume": 1000 + index * 10})
    return rows


class SmcEngineTests(unittest.TestCase):
    def test_insufficient_data_fails_closed(self):
        result = analyze(candles([100, 101, 102]))
        self.assertEqual(result["status"], "insufficient_data")
        self.assertEqual(result["setups"], [])

    def test_swings_are_confirmed_after_right_bars(self):
        result = analyze(candles([100, 102, 105, 101, 103, 108, 104, 107, 110, 106]))
        self.assertTrue(result["swings"])
        for swing in result["swings"]:
            self.assertGreaterEqual(swing["index"], 2)
            self.assertEqual(swing["confirmation_status"], "confirmed")
            self.assertLessEqual(swing["index"] + 2, len(candles([100, 102, 105, 101, 103, 108, 104, 107, 110, 106])))

    def test_fvg_is_detected_from_three_candles(self):
        rows = candles([100, 101, 106, 108, 109, 110, 111, 112, 113, 114])
        rows[0]["high"], rows[2]["low"] = 100.5, 105
        result = analyze(rows)
        self.assertTrue(any(zone["direction"] == "bullish" for zone in result["fvg"]))

    def test_bos_and_choc_events_are_distinct(self):
        result = analyze(candles([100, 104, 101, 106, 102, 111, 103, 98, 96, 99, 94, 92]))
        event_types = {event["type"] for event in result["events"]}
        self.assertTrue(event_types.intersection({"BOS", "CHoCH"}))
        for event in result["events"]:
            self.assertIn(event["mode"], {"close", "wick"})
            self.assertIn("level", event)

    def test_backtest_processes_in_time_order(self):
        result = backtest(candles([100, 102, 99, 104, 101, 106, 103, 108, 105, 110, 107, 112, 109, 114, 111]))
        timestamps = [trade["timestamp"] for trade in result["trades"]]
        self.assertEqual(timestamps, sorted(timestamps))


if __name__ == "__main__":
    unittest.main()
