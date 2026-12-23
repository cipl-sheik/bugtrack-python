import bugtracking


def test_span_in_segment(sentry_init):
    sentry_init(traces_sample_rate=1.0)

    with bugtracking.start_span(name="test"):
        with bugtracking.start_span(name="test2") as span:
            # Ensure the headers are there
            next(span._iter_headers())


def test_span_in_span_in_segment(sentry_init):
    sentry_init(traces_sample_rate=1.0)

    with bugtracking.start_span(name="test"):
        with bugtracking.start_span(name="test2"):
            with bugtracking.start_span(name="test3") as span_inner:
                # Ensure the headers are there
                next(span_inner._iter_headers())
