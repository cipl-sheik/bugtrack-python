from typing import TYPE_CHECKING

import bugtracking
from bugtracking.integrations import DidNotEnable, Integration, _check_minimum_version
from bugtracking.utils import (
    capture_internal_exceptions,
    event_from_exception,
    parse_version,
)

if TYPE_CHECKING:
    from types import TracebackType
    from typing import Any, Callable, Optional, Type

    Excepthook = Callable[
        [Type[BaseException], BaseException, Optional[TracebackType]],
        Any,
    ]

try:
    import typer
    from typer import __version__ as TYPER_VERSION
    from typer.main import except_hook
except ImportError:
    raise DidNotEnable("Typer not installed or incompatible")


class TyperIntegration(Integration):
    identifier = "typer"

    @staticmethod
    def setup_once() -> None:
        version = parse_version(TYPER_VERSION)
        _check_minimum_version(TyperIntegration, version)

        typer.main.except_hook = _make_excepthook(except_hook)  # type: ignore


def _make_excepthook(old_excepthook: "Excepthook") -> "Excepthook":
    def bugtracking_excepthook(
        type_: "Type[BaseException]",
        value: BaseException,
        traceback: "Optional[TracebackType]",
    ) -> None:
        integration = bugtracking.get_client().get_integration(TyperIntegration)

        # Note: If we replace this with ensure_integration_enabled then
        # we break the exceptiongroup backport;
        # See: https://github.com/cipl-sheik/bugtrack-python/issues/3097
        if integration is None:
            return old_excepthook(type_, value, traceback)

        with capture_internal_exceptions():
            event, hint = event_from_exception(
                (type_, value, traceback),
                mechanism={"type": "typer", "handled": False},
            )
            bugtracking.capture_event(event, hint=hint)

        return old_excepthook(type_, value, traceback)

    return bugtracking_excepthook
