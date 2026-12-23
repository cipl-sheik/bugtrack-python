from unittest import mock

import bugtracking
from bugtracking.sessions import track_session


def sorted_aggregates(item):
    aggregates = item["aggregates"]
    aggregates.sort(key=lambda item: (item["started"], item.get("did", "")))
    return aggregates


def test_basic(sentry_init, capture_envelopes):
    sentry_init(release="fun-release", environment="not-fun-env")
    envelopes = capture_envelopes()

    bugtracking.get_isolation_scope().start_session()

    try:
        scope = bugtracking.get_current_scope()
        scope.set_user({"id": "42"})
        raise Exception("all is wrong")
    except Exception:
        bugtracking.capture_exception()

    bugtracking.get_isolation_scope().end_session()
    bugtracking.flush()

    assert len(envelopes) == 2
    assert envelopes[0].get_event() is not None

    sess = envelopes[1]
    assert len(sess.items) == 1
    sess_event = sess.items[0].payload.json

    assert sess_event["attrs"] == {
        "release": "fun-release",
        "environment": "not-fun-env",
    }
    assert sess_event["did"] == "42"
    assert sess_event["init"]
    assert sess_event["status"] == "exited"
    assert sess_event["errors"] == 1


def test_aggregates(sentry_init, capture_envelopes):
    sentry_init(
        release="fun-release",
        environment="not-fun-env",
    )
    envelopes = capture_envelopes()

    with bugtracking.isolation_scope() as scope:
        with track_session(scope, session_mode="request"):
            try:
                scope.set_user({"id": "42"})
                raise Exception("all is wrong")
            except Exception:
                bugtracking.capture_exception()

    with bugtracking.isolation_scope() as scope:
        with track_session(scope, session_mode="request"):
            pass

    bugtracking.get_isolation_scope().start_session(session_mode="request")
    bugtracking.get_isolation_scope().end_session()
    bugtracking.flush()

    assert len(envelopes) == 2
    assert envelopes[0].get_event() is not None

    sess = envelopes[1]
    assert len(sess.items) == 1
    sess_event = sess.items[0].payload.json
    assert sess_event["attrs"] == {
        "release": "fun-release",
        "environment": "not-fun-env",
    }

    aggregates = sorted_aggregates(sess_event)
    assert len(aggregates) == 1
    assert aggregates[0]["exited"] == 2
    assert aggregates[0]["errored"] == 1


def test_aggregates_explicitly_disabled_session_tracking_request_mode(
    sentry_init, capture_envelopes
):
    sentry_init(
        release="fun-release", environment="not-fun-env", auto_session_tracking=False
    )
    envelopes = capture_envelopes()

    with bugtracking.isolation_scope() as scope:
        with track_session(scope, session_mode="request"):
            try:
                raise Exception("all is wrong")
            except Exception:
                bugtracking.capture_exception()

    with bugtracking.isolation_scope() as scope:
        with track_session(scope, session_mode="request"):
            pass

    bugtracking.get_isolation_scope().start_session(session_mode="request")
    bugtracking.get_isolation_scope().end_session()
    bugtracking.flush()

    sess = envelopes[1]
    assert len(sess.items) == 1
    sess_event = sess.items[0].payload.json

    aggregates = sorted_aggregates(sess_event)
    assert len(aggregates) == 1
    assert aggregates[0]["exited"] == 1
    assert "errored" not in aggregates[0]


def test_no_thread_on_shutdown_no_errors(sentry_init):
    sentry_init(
        release="fun-release",
        environment="not-fun-env",
    )

    # make it seem like the interpreter is shutting down
    with mock.patch(
        "threading.Thread.start",
        side_effect=RuntimeError("can't create new thread at interpreter shutdown"),
    ):
        with bugtracking.isolation_scope() as scope:
            with track_session(scope, session_mode="request"):
                try:
                    raise Exception("all is wrong")
                except Exception:
                    bugtracking.capture_exception()

        with bugtracking.isolation_scope() as scope:
            with track_session(scope, session_mode="request"):
                pass

        bugtracking.get_isolation_scope().start_session(session_mode="request")
        bugtracking.get_isolation_scope().end_session()
        bugtracking.flush()

    # If we reach this point without error, the test is successful.


def test_top_level_start_session_basic(sentry_init, capture_envelopes):
    """Test that top-level start_session starts a session on the isolation scope."""
    sentry_init(release="test-release", environment="test-env")
    envelopes = capture_envelopes()

    # Start a session using the top-level API
    bugtracking.start_session()

    # End the session
    bugtracking.end_session()
    bugtracking.flush()

    # Check that we got a session envelope
    assert len(envelopes) == 1
    sess = envelopes[0]
    assert len(sess.items) == 1
    sess_event = sess.items[0].payload.json

    assert sess_event["attrs"] == {
        "release": "test-release",
        "environment": "test-env",
    }
    assert sess_event["status"] == "exited"


def test_top_level_start_session_with_mode(sentry_init, capture_envelopes):
    """Test that top-level start_session accepts session_mode parameter."""
    sentry_init(release="test-release", environment="test-env")
    envelopes = capture_envelopes()

    # Start a session with request mode
    bugtracking.start_session(session_mode="request")
    bugtracking.end_session()
    bugtracking.flush()

    # Request mode sessions are aggregated
    assert len(envelopes) == 1
    sess = envelopes[0]
    assert len(sess.items) == 1
    sess_event = sess.items[0].payload.json

    assert sess_event["attrs"] == {
        "release": "test-release",
        "environment": "test-env",
    }
    # Request sessions show up as aggregates
    assert "aggregates" in sess_event
