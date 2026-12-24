import functools
from typing import TYPE_CHECKING

from bugtracking._conventions.attributes import ATTRIBUTE

import bugtracking
from bugtracking.consts import OP
from bugtracking.traces import Span

if TYPE_CHECKING:
    from typing import Any

from bugtracking.integrations.django.asgi import iscoroutinefunction, wrap_async_view


def patch_views() -> None:
    from django.core.handlers.base import BaseHandler  # noqa: PLC0415
    from django.template.response import SimpleTemplateResponse  # noqa: PLC0415

    from bugtracking.integrations.django import DjangoIntegration  # noqa: PLC0415

    old_make_view_atomic = BaseHandler.make_view_atomic
    old_render = SimpleTemplateResponse.render

    def bugtrack_patched_render(self: "SimpleTemplateResponse") -> "Any":
        if bugtracking.get_current_span() is None:
            return old_render(self)

        with bugtracking.start_span(
            name="serialize response",
            attributes={
                ATTRIBUTE.BUGTRACK_OP: OP.VIEW_RENDER,
                ATTRIBUTE.BUGTRACK_ORIGIN: DjangoIntegration.origin,
            },
        ):
            return old_render(self)

    @functools.wraps(old_make_view_atomic)
    def bugtrack_patched_make_view_atomic(
        self: "Any", *args: "Any", **kwargs: "Any"
    ) -> "Any":
        callback = old_make_view_atomic(self, *args, **kwargs)

        # XXX: The wrapper function is created for every request. Find more
        # efficient way to wrap views (or build a cache?)

        integration = bugtracking.get_client().get_integration(DjangoIntegration)
        if integration is None:
            return callback

        if iscoroutinefunction(callback):
            return wrap_async_view(callback)

        return _wrap_sync_view(callback)

    SimpleTemplateResponse.render = bugtrack_patched_render
    BaseHandler.make_view_atomic = bugtrack_patched_make_view_atomic


def _wrap_sync_view(callback: "Any") -> "Any":
    from bugtracking.integrations.django import DjangoIntegration  # noqa: PLC0415

    @functools.wraps(callback)
    def bugtrack_wrapped_callback(request: "Any", *args: "Any", **kwargs: "Any") -> "Any":
        client = bugtracking.get_client()

        current_span = bugtracking.get_current_span()
        if type(current_span) is Span:
            segment = current_span._segment
            segment._update_active_thread()

        integration = client.get_integration(DjangoIntegration)
        if not integration or not integration.middleware_spans:
            return callback(request, *args, **kwargs)

        if bugtracking.get_current_span() is None:
            return callback(request, *args, **kwargs)

        with bugtracking.start_span(
            name=request.resolver_match.view_name,
            attributes={
                ATTRIBUTE.BUGTRACK_OP: OP.VIEW_RENDER,
                ATTRIBUTE.BUGTRACK_ORIGIN: DjangoIntegration.origin,
            },
        ):
            return callback(request, *args, **kwargs)

    return bugtrack_wrapped_callback
