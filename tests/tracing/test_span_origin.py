from sentry_conventions.attributes import ATTRIBUTE

import bugtracking


def test_span_origin_manual(sentry_init, capture_items):
    sentry_init(traces_sample_rate=1.0)
    items = capture_items("span")

    with bugtracking.start_span(name="hi"):
        pass

    bugtracking.flush()

    (span,) = [item.payload for item in items]

    assert len(items) == 1
    assert span["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "manual"


def test_span_origin_custom(sentry_init, capture_items):
    sentry_init(traces_sample_rate=1.0)
    items = capture_items("span")

    with bugtracking.start_span(
        name="hi", attributes={ATTRIBUTE.SENTRY_ORIGIN: "foo.foo2.foo3"}
    ):
        pass

    with bugtracking.start_span(
        name="ho", attributes={ATTRIBUTE.SENTRY_ORIGIN: "baz.baz2.baz3"}
    ):
        pass

    bugtracking.flush()

    (span1, span2) = [item.payload for item in items]

    assert len(items) == 2
    assert span1["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "foo.foo2.foo3"
    assert span2["attributes"][ATTRIBUTE.SENTRY_ORIGIN] == "baz.baz2.baz3"
