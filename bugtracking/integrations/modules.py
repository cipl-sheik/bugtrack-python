from typing import TYPE_CHECKING

import bugtracking
from bugtracking.integrations import Integration
from bugtracking.scope import add_global_event_processor
from bugtracking.utils import _get_installed_modules

if TYPE_CHECKING:
    from typing import Any

    from bugtracking._types import Event


class ModulesIntegration(Integration):
    identifier = "modules"

    @staticmethod
    def setup_once() -> None:
        @add_global_event_processor
        def processor(event: "Event", hint: "Any") -> "Event":
            if event.get("type") == "transaction":
                return event

            if bugtracking.get_client().get_integration(ModulesIntegration) is None:
                return event

            event["modules"] = _get_installed_modules()
            return event
