import sys
from typing import TYPE_CHECKING

import bugtracking
from bugtracking.integrations import Integration
from bugtracking.utils import (
    capture_internal_exceptions,
    event_from_exception,
)

if TYPE_CHECKING:
    from typing import Any, Callable


class UnraisablehookIntegration(Integration):
    identifier = "unraisablehook"

    @staticmethod
    def setup_once() -> None:
        sys.unraisablehook = _make_unraisable(sys.unraisablehook)


def _make_unraisable(
    old_unraisablehook: "Callable[[sys.UnraisableHookArgs], Any]",
) -> "Callable[[sys.UnraisableHookArgs], Any]":
    def bugtracking_unraisablehook(unraisable: "sys.UnraisableHookArgs") -> None:
        integration = bugtracking.get_client().get_integration(UnraisablehookIntegration)

        # Note: If  we replace this with ensure_integration_enabled then
        # we break the exceptiongroup backport;
        # See: https://github.com/cipl-sheik/bugtrack-python/issues/3097
        if integration is None:
            return old_unraisablehook(unraisable)

        if unraisable.exc_value and unraisable.exc_traceback:
            with capture_internal_exceptions():
                event, hint = event_from_exception(
                    (
                        unraisable.exc_type,
                        unraisable.exc_value,
                        unraisable.exc_traceback,
                    ),
                    mechanism={"type": "unraisablehook", "handled": False},
                )
                bugtracking.capture_event(event, hint=hint)

        return old_unraisablehook(unraisable)

    return bugtracking_unraisablehook
