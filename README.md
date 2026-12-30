# ciplnew-bugtracking

Python SDK for AppRadar bug tracking. Reports unhandled exceptions and messages
from Django, Flask, FastAPI and plain Python apps to an AppRadar project.

## Install

```bash
pip install ciplnew-bugtracking
```

## Configure

Same settings as the other AppRadar packages. In `.env` (never commit the key):

```env
BUGTRACK_ENABLED=true
BUGTRACK_URL=https://appradar.colanapps.in/api/v1/ingest
BUGTRACK_KEY=btk_<prefix>_<secret>
BUGTRACK_ENVIRONMENT=production

# Alternative to URL + KEY:
# BUGTRACK_DSN=https://btk_<prefix>_<secret>@appradar.colanapps.in/1
```

Python does not read `.env` by itself; use `python-dotenv` (or whatever your app
already uses). Then call `init()` once at startup. With no arguments it reads the
variables above, and Django, Flask and FastAPI are detected automatically.

### Django (bottom of `settings.py`)

```python
from dotenv import load_dotenv
load_dotenv()

import bugtracking
bugtracking.init()
```

### Flask (before `Flask(__name__)`)

```python
from dotenv import load_dotenv
load_dotenv()

import bugtracking
bugtracking.init()

from flask import Flask
app = Flask(__name__)
```

### FastAPI (before `FastAPI()`, no middleware needed)

```python
from dotenv import load_dotenv
load_dotenv()

import bugtracking
bugtracking.init()

from fastapi import FastAPI
app = FastAPI()
```

### Plain Python (scripts, workers, cron jobs)

```python
from dotenv import load_dotenv
load_dotenv()

import bugtracking
bugtracking.init()   # uncaught exceptions are reported automatically
```

HTTP 401, 403, 404 and 5xx errors are reported, along with uncaught exceptions.
Other 4xx responses, such as 400 validation errors, are skipped.
Pending events are sent automatically when the process exits.

For a plain ASGI app that is not Starlette/FastAPI, wrap it:
`app = bugtracking.ASGIMiddleware(app)`.

The same values can be passed directly:
`bugtracking.init(url=..., api_key=..., environment=..., enabled=...)`.
`BUGTRACK_ENABLED=false` turns reporting off without removing the setup.
Other variables: `BUGTRACK_RELEASE`, `BUGTRACK_DEBUG`.

```python
bugtracking.capture_message("Something happened")
try:
    risky()
except Exception:
    bugtracking.capture_exception()
```

## Performance

Performance tracking is off until you set a sample rate. With one set, each
sampled request or task is sent to AppRadar's Performance page with its
duration, HTTP method and status, and the spans inside it (database queries,
outgoing HTTP calls).

```python
bugtracking.init(traces_sample_rate=0.2)   # busy app: 1 request in 5
bugtracking.init(traces_sample_rate=1.0)   # low-traffic app: every request
```

Use `traces_sampler` instead to decide per request, for example to skip health
checks. Timings are collected in memory and sent by the same background worker
as errors, so a slow or unreachable AppRadar does not delay your requests.

For code outside a web request (scripts, workers, cron jobs), wrap the work:

```python
with bugtracking.start_span(name="nightly-report"):
    build_report()
```

## What this package sends

- Events go to `BUGTRACK_URL` with the `X-BugTrack-Key` header, as plain JSON.
- HTTP errors include `response.status`, which AppRadar shows as the service code.
  That includes 401, 403, 404 and 5xx. An unhandled exception during a request is sent as `500`.
- Error and message events are sent. With `traces_sample_rate` or
  `traces_sampler` set, traces go to `/api/v1/performance/transactions` on the
  same host, one request per transaction with up to 200 spans. Sessions, logs,
  metrics, profiles and attachments are dropped.
- Only the outermost exception of a chained exception is reported.
- Events are trimmed to AppRadar's ingest limits (2 MB body, 2000-character
  message, 128 frames, 100 breadcrumbs, 64 tags).
- Off by default: session tracking, client reports, compression, and
  trace headers on outgoing HTTP requests.
