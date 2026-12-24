from typing import TYPE_CHECKING

import bugtracking
from bugtracking.integrations import Integration
from bugtracking.scope import add_global_event_processor
from bugtracking.utils import capture_internal_exceptions, logger

if TYPE_CHECKING:
    from typing import Optional

    from bugtracking._types import Event, Hint


class DedupeIntegration(Integration):
    identifier = "dedupe"

    @staticmethod
    def setup_once() -> None:
        @add_global_event_processor
        def processor(event: "Event", hint: "Optional[Hint]") -> "Optional[Event]":
            if hint is None:
                return event

            integration = bugtracking.get_client().get_integration(DedupeIntegration)
            if integration is None:
                return event

            exc_info = hint.get("exc_info", None)
            if exc_info is None:
                return event

            exc = exc_info[1]

            if getattr(exc, "_handled_by_bugtrack", False):
                logger.info("DedupeIntegration dropped duplicated error event %s", exc)
                return None
            else:
                with capture_internal_exceptions():
                    exc._handled_by_bugtrack = True
                return event
