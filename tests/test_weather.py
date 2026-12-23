import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests

import weather


class FakeResponse:
    def __init__(self, payload=None, status_code=200):
        self.payload = payload
        self.status_code = status_code

    def json(self):
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


class WeatherCliTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.cache = Path(self.temp_dir.name) / "cache" / "weather.json"

    @staticmethod
    def sample_payload():
        return {
            "latitude": 51.5072,
            "longitude": -0.1276,
            "daily": {
                "time": ["2022-01-01", "2022-01-02", "2022-01-03"],
                "temperature_2m_max": [12.3, 11.8, 10.0],
                "precipitation_sum": [0.0, 1.4, 2.2],
                "weather_code": [3, 61, 61],
            },
        }

    @patch("weather.requests.get")
    def test_successful_fetch_writes_complete_cache(self, mock_get):
        payload = self.sample_payload()
        mock_get.return_value = FakeResponse(payload)

        result = weather.load_weather_data(self.cache, refresh=True)

        self.assertEqual(result, payload)
        self.assertTrue(self.cache.exists())
        self.assertEqual(json.loads(self.cache.read_text(encoding="utf-8")), payload)
        mock_get.assert_called_once_with(
            weather.API_URL,
            params=weather.API_PARAMS,
            timeout=15,
        )

    @patch("weather.requests.get")
    def test_cache_is_reused_without_http_request(self, mock_get):
        payload = self.sample_payload()
        self.cache.parent.mkdir(parents=True)
        self.cache.write_text(json.dumps(payload), encoding="utf-8")

        result = weather.load_weather_data(self.cache)

        self.assertEqual(result, payload)
        mock_get.assert_not_called()

    @patch("weather.requests.get")
    def test_refresh_ignores_existing_cache_and_replaces_it(self, mock_get):
        old_payload = {"daily": {"time": ["2022-01-01"]}}
        new_payload = self.sample_payload()
        self.cache.parent.mkdir(parents=True)
        self.cache.write_text(json.dumps(old_payload), encoding="utf-8")
        mock_get.return_value = FakeResponse(new_payload)

        result = weather.load_weather_data(self.cache, refresh=True)

        self.assertEqual(result, new_payload)
        self.assertEqual(json.loads(self.cache.read_text(encoding="utf-8")), new_payload)
        mock_get.assert_called_once()

    @patch("weather.requests.get")
    def test_timeout_is_retried_once(self, mock_get):
        mock_get.side_effect = [requests.Timeout(), FakeResponse(self.sample_payload())]

        result = weather.fetch_weather_data()

        self.assertEqual(result, self.sample_payload())
        self.assertEqual(mock_get.call_count, 2)

    @patch("weather.requests.get")
    def test_second_timeout_raises_clear_error(self, mock_get):
        mock_get.side_effect = [requests.Timeout(), requests.Timeout()]

        with self.assertRaisesRegex(weather.WeatherError, "timed out after 2 attempts"):
            weather.fetch_weather_data()
        self.assertEqual(mock_get.call_count, 2)

    @patch("weather.requests.get")
    def test_non_200_response_raises_clear_error(self, mock_get):
        mock_get.return_value = FakeResponse({}, status_code=503)

        with self.assertRaisesRegex(weather.WeatherError, "HTTP 503"):
            weather.fetch_weather_data()

    def test_invalid_cached_json_raises_clear_error(self):
        self.cache.parent.mkdir(parents=True)
        self.cache.write_text("{not valid json", encoding="utf-8")

        with self.assertRaisesRegex(weather.WeatherError, "invalid JSON"):
            weather.load_weather_data(self.cache)

    def test_invalid_utf8_cache_raises_clear_error(self):
        self.cache.parent.mkdir(parents=True)
        self.cache.write_bytes(b"\xff\xfe\xff")

        with self.assertRaisesRegex(weather.WeatherError, "invalid UTF-8"):
            weather.load_weather_data(self.cache)

    def test_cli_reports_invalid_cache_without_traceback(self):
        self.cache.parent.mkdir(parents=True)
        self.cache.write_bytes(b"\xff\xfe\xff")

        result = subprocess.run(
            [
                sys.executable,
                str(Path(weather.__file__)),
                "--action",
                "report",
                "--cache",
                str(self.cache),
            ],
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn("Error:", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_verbose_logs_go_to_stderr_while_report_goes_to_stdout(self):
        payload = {
            "daily": {
                "time": ["2022-01-01"],
                "precipitation_sum": [0],
                "weather_code": [0],
            }
        }
        self.cache.parent.mkdir(parents=True)
        self.cache.write_text(json.dumps(payload), encoding="utf-8")

        result = subprocess.run(
            [
                sys.executable,
                str(Path(weather.__file__)),
                "--action",
                "report",
                "--verbose",
                "--cache",
                str(self.cache),
            ],
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 0)
        self.assertEqual(
            result.stdout.strip(),
            "Total: 1 | Dry: 1 | Rainy: 0 | Rainy-day ratio: 0%",
        )
        self.assertIn("Loading weather data from cache", result.stderr)
        self.assertIn("Processed 1 valid daily records", result.stderr)

    def test_missing_daily_object_returns_no_records(self):
        self.assertEqual(weather.parse_daily_records({}), [])
        self.assertEqual(weather.parse_daily_records({"daily": None}), [])

    def test_missing_and_mismatched_arrays_are_handled(self):
        payload = {
            "daily": {
                "time": ["2022-01-01", "not-a-date", "2022-01-03", "2023-01-01"],
                "precipitation_sum": [0.0, "bad", float("nan")],
                # temperature and weather_code are deliberately missing/short.
            }
        }

        records = weather.parse_daily_records(payload)

        self.assertEqual(len(records), 2)
        self.assertEqual(records[0].precipitation, 0.0)
        self.assertEqual(records[0].weather_code, "unknown")
        self.assertIsNone(records[1].precipitation)
        self.assertEqual(records[1].weather_code, "unknown")
        self.assertIsNone(records[0].temperature_max)

    def test_report_action_calculates_ratio_excluding_invalid_precipitation(self):
        records = weather.parse_daily_records(
            {
                "daily": {
                    "time": ["2022-01-01", "2022-01-02", "2022-01-03", "2022-01-04"],
                    "precipitation_sum": [0, 2, None, "invalid"],
                    "weather_code": [0, 1, 2, 3],
                }
            }
        )

        self.assertEqual(
            weather.format_report(records),
            "Total: 4 | Dry: 1 | Rainy: 1 | Rainy-day ratio: 50%",
        )

    def test_rainfall_action_counts_missing_precipitation_as_zero(self):
        records = weather.parse_daily_records(
            {
                "daily": {
                    "time": ["2022-01-01", "2022-01-02", "2022-01-03"],
                    "precipitation_sum": [0.0, 3.0],
                }
            }
        )

        self.assertEqual(weather.format_rainfall(records), "Average rainfall per day: 1.00 mm")

    def test_weather_codes_action_sorts_by_count_then_alphabetically(self):
        records = weather.parse_daily_records(
            {
                "daily": {
                    "time": [
                        "2022-01-01",
                        "2022-01-02",
                        "2022-01-03",
                        "2022-01-04",
                        "2022-01-05",
                    ],
                    "weather_code": [3, 0, 3, 0, None],
                }
            }
        )

        self.assertEqual(
            weather.format_weather_codes(records),
            "0 — 2\n3 — 2\nunknown — 1",
        )


if __name__ == "__main__":
    unittest.main()
