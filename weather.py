#!/usr/bin/env python3
"""Fetch and summarize London's 2022 daily weather from Open-Meteo."""

from __future__ import annotations

import argparse
import json
import logging
import math
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Mapping, Sequence

import requests

API_URL = "https://archive-api.open-meteo.com/v1/archive"
API_PARAMS = {
    "latitude": 51.5072,
    "longitude": -0.1276,
    "start_date": "2022-01-01",
    "end_date": "2022-12-31",
    "daily": "temperature_2m_max,precipitation_sum,weather_code",
    "timezone": "UTC",
}
REQUEST_TIMEOUT_SECONDS = 15
logger = logging.getLogger(__name__)


class WeatherError(Exception):
    """An expected operational or input-data error for the CLI."""


@dataclass(frozen=True)
class DailyRecord:
    """A normalized daily observation for a valid date in 2022."""

    day: date
    temperature_max: float | None
    precipitation: float | None
    weather_code: str


def _finite_number(value: Any) -> float | None:
    """Return a finite numeric value, or None for missing/invalid input."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _weather_code(value: Any) -> str:
    """Normalize an integer weather code; missing or invalid codes are unknown."""
    if value is None or isinstance(value, bool):
        return "unknown"
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return "unknown"
    if not math.isfinite(number) or not number.is_integer():
        return "unknown"
    return str(int(number))


def fetch_weather_data(session: Any = requests) -> dict[str, Any]:
    """Fetch the complete API JSON document, retrying one timeout once."""
    for attempt in range(2):
        try:
            response = session.get(
                API_URL,
                params=API_PARAMS,
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
        except requests.Timeout:
            if attempt == 0:
                logger.debug(
                    "Request timed out on attempt %d/2; retrying (attempt 2/2).",
                    attempt + 1,
                )
                continue
            raise WeatherError("The Open-Meteo request timed out after 2 attempts.") from None
        except requests.RequestException as exc:
            raise WeatherError(f"Could not fetch weather data: {exc}") from None

        status_code = getattr(response, "status_code", None)
        if status_code != 200:
            raise WeatherError(
                f"Open-Meteo API returned HTTP {status_code}; expected HTTP 200."
            )
        try:
            payload = response.json()
        except (ValueError, json.JSONDecodeError):
            raise WeatherError("Open-Meteo returned a response that was not valid JSON.") from None
        if not isinstance(payload, dict):
            raise WeatherError("Open-Meteo returned JSON with an unexpected top-level type.")
        return payload

    # The loop always returns or raises; this keeps the return contract explicit.
    raise WeatherError("The Open-Meteo request failed.")


def write_cache(payload: Mapping[str, Any], cache_path: Path | str) -> None:
    """Write the complete JSON response to the cache file."""
    path = Path(cache_path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8") as cache_file:
            json.dump(payload, cache_file, ensure_ascii=False, indent=2)
            cache_file.write("\n")
    except OSError as exc:
        raise WeatherError(f"Could not write cache file '{path}': {exc}") from None


def read_cache(cache_path: Path | str) -> dict[str, Any]:
    """Read a cached JSON response, reporting invalid or inaccessible files."""
    path = Path(cache_path)
    try:
        with path.open("r", encoding="utf-8") as cache_file:
            payload = json.load(cache_file)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise WeatherError(f"Cache file '{path}' contains invalid JSON or invalid UTF-8.") from None
    except OSError as exc:
        raise WeatherError(f"Could not read cache file '{path}': {exc}") from None

    if not isinstance(payload, dict):
        raise WeatherError(f"Cache file '{path}' must contain a JSON object.")
    return payload


def load_weather_data(
    cache_path: Path | str = "weather.json",
    refresh: bool = False,
    session: Any = requests,
) -> dict[str, Any]:
    """Load from cache unless refreshing; cache every successful API response."""
    path = Path(cache_path)
    if path.exists() and not refresh:
        logger.debug("Loading weather data from cache: %s", path)
        return read_cache(path)

    if refresh:
        logger.debug("Refresh requested; ignoring any existing cache: %s", path)
    else:
        logger.debug("Cache not found at %s; fetching from the API.", path)

    payload = fetch_weather_data(session=session)
    write_cache(payload, path)
    logger.debug("Saved complete API response to cache: %s", path)
    return payload


def _array(daily: Mapping[str, Any], name: str, expected_length: int) -> list[Any]:
    """Get a daily array, logging missing values and length mismatches."""
    values = daily.get(name)
    if not isinstance(values, list):
        logger.debug("daily.%s is missing or is not an array; treating values as missing.", name)
        return []
    if len(values) != expected_length:
        logger.debug(
            "daily.%s has %d values but daily.time has %d; unmatched values will be ignored or missing.",
            name,
            len(values),
            expected_length,
        )
    return values


def parse_daily_records(payload: Mapping[str, Any]) -> list[DailyRecord]:
    """Convert Open-Meteo parallel arrays into safe records for calendar year 2022."""
    if not isinstance(payload, Mapping):
        raise WeatherError("Weather data must be a JSON object.")

    daily = payload.get("daily")
    if not isinstance(daily, Mapping):
        logger.debug("The response has no usable 'daily' object; processing zero records.")
        return []

    dates = daily.get("time")
    if not isinstance(dates, list):
        logger.debug("daily.time is missing or is not an array; processing zero records.")
        return []

    temperatures = _array(daily, "temperature_2m_max", len(dates))
    precipitation = _array(daily, "precipitation_sum", len(dates))
    codes = _array(daily, "weather_code", len(dates))

    records: list[DailyRecord] = []
    skipped_dates = 0
    for index, raw_day in enumerate(dates):
        try:
            parsed_day = date.fromisoformat(raw_day) if isinstance(raw_day, str) else None
        except ValueError:
            parsed_day = None
        if parsed_day is None:
            skipped_dates += 1
            logger.debug("Skipping record %d: invalid date %r.", index, raw_day)
            continue
        if parsed_day.year != 2022:
            logger.debug("Skipping record %d: date %s is outside 2022.", index, parsed_day)
            continue

        raw_temperature = temperatures[index] if index < len(temperatures) else None
        raw_precipitation = precipitation[index] if index < len(precipitation) else None
        raw_code = codes[index] if index < len(codes) else None

        temperature_value = _finite_number(raw_temperature)
        precipitation_value = _finite_number(raw_precipitation)
        # Precipitation totals cannot be negative; treat such values as invalid/missing.
        if precipitation_value is not None and precipitation_value < 0:
            precipitation_value = None
            logger.debug("Record %s has a negative precipitation value; treating it as missing.", parsed_day)
        if raw_temperature is not None and temperature_value is None:
            logger.debug("Record %s has an invalid maximum temperature; treating it as missing.", parsed_day)
        if raw_precipitation is not None and precipitation_value is None:
            logger.debug("Record %s has an invalid precipitation value; treating it as missing.", parsed_day)
        code = _weather_code(raw_code)
        if raw_code is not None and code == "unknown":
            logger.debug("Record %s has an invalid weather code; using unknown.", parsed_day)

        records.append(
            DailyRecord(
                day=parsed_day,
                temperature_max=temperature_value,
                precipitation=precipitation_value,
                weather_code=code,
            )
        )

    if skipped_dates:
        logger.debug("Skipped %d records with invalid dates.", skipped_dates)
    logger.debug("Processed %d valid daily records for 2022.", len(records))
    return records


def format_report(records: Sequence[DailyRecord]) -> str:
    """Format the annual total, dry/rainy counts, and rainy-day ratio."""
    valid_precipitation = [
        record.precipitation for record in records if record.precipitation is not None
    ]
    dry_days = sum(value == 0 for value in valid_precipitation)
    rainy_days = sum(value > 0 for value in valid_precipitation)
    ratio = (rainy_days / len(valid_precipitation) * 100) if valid_precipitation else 0.0
    return (
        f"Total: {len(records)} | Dry: {dry_days} | Rainy: {rainy_days} "
        f"| Rainy-day ratio: {ratio:.0f}%"
    )


def format_rainfall(records: Sequence[DailyRecord]) -> str:
    """Format average daily precipitation, counting missing values as zero."""
    if not records:
        average = 0.0
    else:
        total = sum(
            record.precipitation if record.precipitation is not None else 0.0
            for record in records
        )
        average = total / len(records)
    return f"Average rainfall per day: {average:.2f} mm"


def format_weather_codes(records: Sequence[DailyRecord]) -> str:
    """Format weather-code frequencies, highest count first then alphabetically."""
    counts = Counter(record.weather_code for record in records)
    if not counts:
        return "No valid weather records."
    ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return "\n".join(f"{code} — {count}" for code, count in ordered)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Summarize London's historical daily weather for 2022."
    )
    parser.add_argument(
        "--action",
        required=True,
        choices=("report", "rainfall", "weather-codes"),
        help="report type to print",
    )
    parser.add_argument("--verbose", "-v", action="store_true", help="show diagnostic logs")
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="ignore the cache and fetch fresh data",
    )
    parser.add_argument(
        "--cache",
        type=Path,
        default=Path("weather.json"),
        metavar="PATH",
        help="cache-file path (default: weather.json)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(levelname)s: %(message)s",
        stream=sys.stderr,
        force=True,
    )

    try:
        payload = load_weather_data(cache_path=args.cache, refresh=args.refresh)
        records = parse_daily_records(payload)
        if args.action == "report":
            output = format_report(records)
        elif args.action == "rainfall":
            output = format_rainfall(records)
        else:
            output = format_weather_codes(records)
        print(output)
        return 0
    except WeatherError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
