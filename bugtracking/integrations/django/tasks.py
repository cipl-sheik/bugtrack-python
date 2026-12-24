from functools import wraps

from bugtracking._conventions.attributes import ATTRIBUTE

import bugtracking
from bugtracking.consts import OP
from bugtracking.utils import qualname_from_function

try:
    # django.tasks were added in Django 6.0
    from django.tasks.base import Task
except ImportError:
    Task = None

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Any


def patch_tasks() -> None:
    if Task is None:
        return

    old_task_enqueue = Task.enqueue

    @wraps(old_task_enqueue)
    def _bugtrack_enqueue(self: "Any", *args: "Any", **kwargs: "Any") -> "Any":
        from bugtracking.integrations.django import DjangoIntegration  # noqa: PLC0415

        integration = bugtracking.get_client().get_integration(DjangoIntegration)
        if integration is None:
            return old_task_enqueue(self, *args, **kwargs)

        name = qualname_from_function(self.func) or "<unknown Django task>"

        if bugtracking.get_current_span() is None:
            return old_task_enqueue(self, *args, **kwargs)

        with bugtracking.start_span(
            name=name,
            attributes={
                ATTRIBUTE.BUGTRACK_OP: OP.QUEUE_PUBLISH,
                ATTRIBUTE.BUGTRACK_ORIGIN: DjangoIntegration.origin,
            },
        ):
            return old_task_enqueue(self, *args, **kwargs)

    Task.enqueue = _bugtrack_enqueue
