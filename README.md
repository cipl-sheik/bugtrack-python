# ciplnew-bugtracking

Python SDK for AppRadar bug tracking. Reports unhandled exceptions and messages
from Django, Flask, FastAPI and plain Python apps to an AppRadar project.

This is a fork of [sentry-python](https://github.com/getsentry/sentry-python)
(MIT). The capture side and framework integrations are unchanged; the transport
sends each error event to AppRadar's `POST /api/v1/ingest` instead of Sentry.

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

Only 5xx errors and uncaught exceptions are reported; 4xx responses are skipped.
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

## Differences from sentry-python

- Events go to `<dsn host>/api/v1/ingest` with the `X-BugTrack-Key` header, as
  plain JSON (no envelope, no compression).
- Only error and message events are sent. Transactions, sessions, logs,
  metrics, profiles and attachments are dropped.
- Only the outermost exception of a chained exception is reported.
- Events are trimmed to AppRadar's ingest limits (2 MB body, 2000-character
  message, 128 frames, 100 breadcrumbs, 64 tags).
- Off by default: session tracking, client reports, compression, and
  `sentry-trace`/`baggage` headers on outgoing HTTP requests.
