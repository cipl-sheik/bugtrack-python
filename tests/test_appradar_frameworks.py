"""End-to-end: frameworks report 401, 403, 404 and 5xx to AppRadar, and skip other 4xx."""

import json
import os
import subprocess
import sys
import textwrap

import pytest

import bugtracking

from tests.test_appradar_ingest import KEY, _Server  # noqa: F401


@pytest.fixture
def server(monkeypatch):
    s = _Server()
    monkeypatch.setenv("BUGTRACK_ENABLED", "true")
    monkeypatch.setenv("BUGTRACK_URL", "http://127.0.0.1:%d/api/v1/ingest" % s.port)
    monkeypatch.setenv("BUGTRACK_KEY", KEY)
    monkeypatch.setenv("BUGTRACK_ENVIRONMENT", "local")
    monkeypatch.delenv("BUGTRACK_DSN", raising=False)
    yield s
    bugtracking.get_client().close()
    s.httpd.shutdown()
    s.httpd.server_close()


def _events(server):
    bugtracking.flush(timeout=5)
    return [json.loads(r["body"]) for r in server.ingest()]


def test_flask(server):
    flask = pytest.importorskip("flask")
    bugtracking.init()
    app = flask.Flask(__name__)

    @app.route("/boom")
    def boom():
        raise ValueError("flask boom")

    @app.route("/bad")
    def bad():
        flask.abort(400)

    client = app.test_client()
    assert client.get("/bad").status_code == 400
    assert client.get("/boom").status_code == 500

    (event,) = _events(server)
    assert event["exception"]["type"] == "ValueError"
    assert event["exception"]["message"] == "flask boom"
    assert event["environment"] == "local"
    assert event["framework"] == "flask"
    assert event["sdk"]["name"] == "ciplnew.bugtracking.python.flask"
    assert event["request"]["url"].endswith("/boom")
    assert event["response"]["status"] == 500


def test_fastapi(server):
    fastapi = pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    bugtracking.init()
    app = fastapi.FastAPI()

    @app.get("/boom")
    def boom():
        raise ValueError("fastapi boom")

    @app.get("/bad")
    def bad():
        raise fastapi.HTTPException(status_code=400)

    client = TestClient(app, raise_server_exceptions=False)
    assert client.get("/bad").status_code == 400
    assert client.get("/boom").status_code == 500

    (event,) = _events(server)
    assert event["exception"]["type"] == "ValueError"
    assert event["exception"]["message"] == "fastapi boom"
    assert event["framework"] == "fastapi"
    assert event["sdk"]["name"] == "ciplnew.bugtracking.python.fastapi"
    assert event["request"]["url"].endswith("/boom")
    assert event["response"]["status"] == 500


def test_fastapi_http_exception_keeps_its_status(server):
    fastapi = pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    bugtracking.init()
    app = fastapi.FastAPI()

    @app.get("/broken")
    def broken():
        raise fastapi.HTTPException(status_code=500, detail="Failed to open stream")

    client = TestClient(app, raise_server_exceptions=False)
    assert client.get("/broken").status_code == 500

    (event,) = _events(server)
    assert event["exception"]["type"] == "HTTPException"
    assert event["response"]["status"] == 500


def test_django(server, tmp_path):
    pytest.importorskip("django")
    # Django settings are process-global, so run it in a fresh interpreter.
    (tmp_path / "app_urls.py").write_text(
        textwrap.dedent(
            """
            from django.urls import path

            def boom(request):
                raise ValueError("django boom")

            def bad(request):
                from django.http import HttpResponseBadRequest
                return HttpResponseBadRequest()

            urlpatterns = [path("boom", boom), path("bad", bad)]
            """
        )
    )
    (tmp_path / "run.py").write_text(
        textwrap.dedent(
            """
            import bugtracking
            from django.conf import settings

            settings.configure(DEBUG=False, ROOT_URLCONF="app_urls", ALLOWED_HOSTS=["*"],
                               SECRET_KEY="x", MIDDLEWARE=[])
            bugtracking.init()

            import django
            django.setup()
            from django.test import Client

            c = Client(raise_request_exception=False)
            assert c.get("/bad").status_code == 400
            assert c.get("/boom").status_code == 500
            bugtracking.flush(5)
            """
        )
    )
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(tmp_path), os.getcwd()]))
    subprocess.run([sys.executable, str(tmp_path / "run.py")], check=True, env=env, cwd=str(tmp_path))

    (event,) = _events(server)
    assert event["exception"]["type"] == "ValueError"
    assert event["exception"]["message"] == "django boom"
    assert event["framework"] == "django"
    assert event["sdk"]["name"] == "ciplnew.bugtracking.python.django"
    assert event["response"]["status"] == 500


def _statuses(events):
    return sorted(event["response"]["status"] for event in events)


def test_flask_reports_401_403_and_404(server):
    flask = pytest.importorskip("flask")
    bugtracking.init()
    app = flask.Flask(__name__)

    @app.route("/unauth")
    def unauth():
        flask.abort(401)

    @app.route("/denied")
    def denied():
        flask.abort(403)

    @app.route("/missing")
    def missing():
        flask.abort(404)

    client = app.test_client()
    assert client.get("/unauth").status_code == 401
    assert client.get("/denied").status_code == 403
    assert client.get("/missing").status_code == 404

    assert _statuses(_events(server)) == [401, 403, 404]


def test_fastapi_reports_401_403_and_404(server):
    fastapi = pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    bugtracking.init()
    app = fastapi.FastAPI()

    @app.get("/unauth")
    def unauth():
        raise fastapi.HTTPException(status_code=401, detail="login required")

    @app.get("/denied")
    def denied():
        raise fastapi.HTTPException(status_code=403, detail="forbidden")

    @app.get("/missing")
    def missing():
        raise fastapi.HTTPException(status_code=404, detail="missing")

    client = TestClient(app, raise_server_exceptions=False)
    assert client.get("/unauth").status_code == 401
    assert client.get("/denied").status_code == 403
    assert client.get("/missing").status_code == 404

    assert _statuses(_events(server)) == [401, 403, 404]


def test_django_reports_403_and_404(server, tmp_path):
    pytest.importorskip("django")
    (tmp_path / "app_urls.py").write_text(
        textwrap.dedent(
            """
            from django.core.exceptions import PermissionDenied
            from django.http import Http404
            from django.urls import path

            def denied(request):
                raise PermissionDenied()

            def missing(request):
                raise Http404()

            urlpatterns = [path("denied", denied), path("missing", missing)]
            """
        )
    )
    (tmp_path / "run.py").write_text(
        textwrap.dedent(
            """
            import bugtracking
            from django.conf import settings

            settings.configure(DEBUG=False, ROOT_URLCONF="app_urls", ALLOWED_HOSTS=["*"],
                               SECRET_KEY="x", MIDDLEWARE=[])
            bugtracking.init()

            import django
            django.setup()
            from django.test import Client

            c = Client(raise_request_exception=False)
            assert c.get("/denied").status_code == 403
            assert c.get("/missing").status_code == 404
            bugtracking.flush(5)
            """
        )
    )
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(tmp_path), os.getcwd()]))
    subprocess.run([sys.executable, str(tmp_path / "run.py")], check=True, env=env, cwd=str(tmp_path))

    assert _statuses(_events(server)) == [403, 404]


def test_plain_script_uncaught_exception(server, tmp_path):
    script = tmp_path / "job.py"
    script.write_text(
        textwrap.dedent(
            """
            import bugtracking
            bugtracking.init()

            def job():
                raise RuntimeError("script crashed")

            job()
            """
        )
    )
    result = subprocess.run([sys.executable, str(script)], env=dict(os.environ), capture_output=True)
    assert result.returncode != 0

    (event,) = _events(server)
    assert event["exception"]["type"] == "RuntimeError"
    assert event["exception"]["function"] == "job"
    assert event["level"] in ("error", "fatal")
    assert "response" not in event
    # Framework packages are installed in the test environment, but a plain
    # script is not a framework app.
    assert "framework" not in event
    assert event["sdk"]["name"] == "ciplnew.bugtracking.python"


def test_dotenv_file(server, tmp_path, monkeypatch):
    pytest.importorskip("dotenv")
    (tmp_path / ".env").write_text(
        "BUGTRACK_ENABLED=true\nBUGTRACK_URL=%s\nBUGTRACK_KEY=%s\nBUGTRACK_ENVIRONMENT=from-dotenv\n"
        % (os.environ["BUGTRACK_URL"], KEY)
    )
    (tmp_path / "job.py").write_text(
        textwrap.dedent(
            """
            from dotenv import load_dotenv
            load_dotenv()

            import bugtracking
            bugtracking.init()
            bugtracking.capture_message("hello from dotenv")
            """
        )
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith("BUGTRACK_")}
    subprocess.run([sys.executable, "job.py"], check=True, env=env, cwd=str(tmp_path))

    (event,) = _events(server)
    assert event["exception"]["message"] == "hello from dotenv"
    assert event["environment"] == "from-dotenv"
