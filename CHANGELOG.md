# Changelog

## Unreleased

- Performance: with `traces_sample_rate` or `traces_sampler` set, traces are
  sent to AppRadar's `/api/v1/performance/transactions`. Tracing stays off by
  default.

## 3.1.2

- HTTP 401, 403 and 404 are reported, with `response.status` set to that code.
  Other 4xx responses, such as 400, are still skipped.

## 3.1.1

- HTTP errors now include `response.status`, so AppRadar can show the service code.

## 3.1.0

- First AppRadar Python SDK release.
- Reports Django, Flask, FastAPI and plain Python errors to AppRadar ingest.
