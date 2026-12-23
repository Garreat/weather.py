# London Weather CLI

A small command-line app that fetches London's daily weather for 2022 from the
Open-Meteo Archive API, caches the complete JSON response, and prints one of
three summaries.

## Setup

```bash
python -m venv .venv
# macOS/Linux:
source .venv/bin/activate
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# Windows Command Prompt:
.venv\Scripts\activate.bat
pip install -r requirements.txt
```

## Usage

```bash
python weather.py --action report
python weather.py --action rainfall -v
python weather.py --action weather-codes --refresh --cache .cache/weather.json
```

The default cache is `weather.json`. Existing valid cache data is reused unless
`--refresh` is supplied. Verbose diagnostics go to `stderr`; report output goes
to `stdout`.

## Tests

```bash
python -m unittest discover -s tests -v
```

The test suite uses mocked HTTP responses and temporary cache files, so it does
not require network access.
