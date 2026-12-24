import functools
import inspect
import sys

from bugtracking._conventions.attributes import ATTRIBUTE

import bugtracking
from bugtracking.consts import OP
from bugtracking.integrations import DidNotEnable, Integration, _check_minimum_version
from bugtracking.traces import SegmentNameSource
from bugtracking.utils import (
    event_from_exception,
    logger,
    parse_version,
    qualname_from_function,
    reraise,
)

try:
    import ray  # type: ignore[import-not-found]
    from ray import __version__ as RAY_VERSION
    from ray import remote
except ImportError:
    raise DidNotEnable("Ray not installed or incompatible")

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Any, Optional

    from bugtracking.utils import ExcInfo


def _check_bugtrack_initialized() -> None:
    if bugtracking.get_client().is_active():
        return

    logger.debug(
        "[Tracing] AppRadar not initialized in ray cluster worker, performance data will be discarded."
    )


def _insert_bugtrack_tracing_in_signature(func: "Callable[..., Any]") -> None:
    # Patching new_func signature to add the _bugtrack_tracing parameter to it
    # Ray later inspects the signature and finds the unexpected parameter otherwise
    signature = inspect.signature(func)
    params = list(signature.parameters.values())
    bugtrack_tracing_param = inspect.Parameter(
        "_bugtrack_tracing",
        kind=inspect.Parameter.KEYWORD_ONLY,
        default=None,
    )

    # Keyword only arguments are penultimate if function has variadic keyword arguments
    if params and params[-1].kind is inspect.Parameter.VAR_KEYWORD:
        params.insert(-1, bugtrack_tracing_param)
    else:
        params.append(bugtrack_tracing_param)

    func.__signature__ = signature.replace(parameters=params)  # type: ignore[attr-defined]


def _patch_ray_remote() -> None:
    old_remote = remote

    @functools.wraps(old_remote)
    def new_remote(
        f: "Optional[Callable[..., Any]]" = None, *args: "Any", **kwargs: "Any"
    ) -> "Callable[..., Any]":
        if inspect.isclass(f):
            # Ray Actors
            # (https://docs.ray.io/en/latest/ray-core/actors.html)
            # are not supported
            # (Only Ray Tasks are supported)
            return old_remote(f, *args, **kwargs)

        def wrapper(user_f: "Callable[..., Any]") -> "Any":
            if inspect.isclass(user_f):
                # Ray Actors
                # (https://docs.ray.io/en/latest/ray-core/actors.html)
                # are not supported
                # (Only Ray Tasks are supported)
                return old_remote(*args, **kwargs)(user_f)

            @functools.wraps(user_f)
            def new_func(
                *f_args: "Any",
                _bugtrack_tracing: "Optional[dict[str, Any]]" = None,
                **f_kwargs: "Any",
            ) -> "Any":
                _check_bugtrack_initialized()

                bugtracking.continue_trace(_bugtrack_tracing or {})

                function_name = qualname_from_function(user_f)
                with bugtracking.start_span(
                    name="unknown Ray task" if function_name is None else function_name,
                    attributes={
                        ATTRIBUTE.BUGTRACK_OP: OP.QUEUE_PROCESS,
                        ATTRIBUTE.BUGTRACK_ORIGIN: RayIntegration.origin,
                        ATTRIBUTE.BUGTRACK_SEGMENT_NAME_SOURCE: SegmentNameSource.TASK,
                    },
                    parent_span=None,
                ):
                    try:
                        result = user_f(*f_args, **f_kwargs)
                    except Exception:
                        exc_info = sys.exc_info()
                        _capture_exception(exc_info)
                        reraise(*exc_info)

                    return result

            _insert_bugtrack_tracing_in_signature(new_func)

            if f:
                rv = old_remote(new_func)
            else:
                rv = old_remote(*args, **kwargs)(new_func)
            old_remote_method = rv.remote

            def _remote_method_with_header_propagation(
                *args: "Any", **kwargs: "Any"
            ) -> "Any":
                """
                Ray Client
                """
                function_name = qualname_from_function(user_f)

                if bugtracking.get_current_span() is None:
                    tracing = {
                        k: v
                        for k, v in bugtracking.get_current_scope().iter_trace_propagation_headers()
                    }
                    try:
                        result = old_remote_method(
                            *args, **kwargs, _bugtrack_tracing=tracing
                        )
                    except Exception:
                        exc_info = sys.exc_info()
                        _capture_exception(exc_info)
                        reraise(*exc_info)

                    return result

                with bugtracking.start_span(
                    name="unknown Ray task" if function_name is None else function_name,
                    attributes={
                        ATTRIBUTE.BUGTRACK_OP: OP.QUEUE_PUBLISH,
                        ATTRIBUTE.BUGTRACK_ORIGIN: RayIntegration.origin,
                    },
                ):
                    tracing = {
                        k: v
                        for k, v in bugtracking.get_current_scope().iter_trace_propagation_headers()
                    }
                    try:
                        result = old_remote_method(
                            *args, **kwargs, _bugtrack_tracing=tracing
                        )
                    except Exception:
                        exc_info = sys.exc_info()
                        _capture_exception(exc_info)
                        reraise(*exc_info)

                    return result

            rv.remote = _remote_method_with_header_propagation

            return rv

        if f is not None:
            return wrapper(f)
        else:
            return wrapper

    ray.remote = new_remote


def _capture_exception(exc_info: "ExcInfo", **kwargs: "Any") -> None:
    event, hint = event_from_exception(
        exc_info,
        mechanism={
            "handled": False,
            "type": RayIntegration.identifier,
        },
    )
    bugtracking.capture_event(event, hint=hint)


class RayIntegration(Integration):
    identifier = "ray"
    origin = f"auto.queue.{identifier}"

    @staticmethod
    def setup_once() -> None:
        version = parse_version(RAY_VERSION)
        _check_minimum_version(RayIntegration, version)

        _patch_ray_remote()
