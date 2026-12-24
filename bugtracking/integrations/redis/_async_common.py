from typing import TYPE_CHECKING

from bugtracking._conventions.attributes import ATTRIBUTE

import bugtracking
from bugtracking.consts import OP
from bugtracking.integrations.redis.consts import (
    SPAN_ORIGIN,
)
from bugtracking.integrations.redis.modules.caches import (
    _compile_cache_span_properties,
    _get_cache_attributes,
    _set_cache_data,
)
from bugtracking.integrations.redis.modules.queries import _compile_db_span_properties
from bugtracking.integrations.redis.utils import (
    _extract_key,
    _get_client_attributes,
    _get_safe_command,
)
from bugtracking.utils import capture_internal_exceptions

if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Any, Optional, Union

    from redis.asyncio.client import Pipeline, Redis
    from redis.asyncio.cluster import ClusterPipeline, RedisCluster

    from bugtracking._types import Attributes
    from bugtracking.traces import Span


def patch_redis_async_pipeline(
    pipeline_cls: "Union[type[Pipeline[Any]], type[ClusterPipeline[Any]]]",
    is_cluster: bool,
    get_command_args_fn: "Any",
    get_db_attributes_fn: "Callable[[Any], Attributes]",
) -> None:
    old_execute = pipeline_cls.execute
    if getattr(old_execute, "_bugtrack_patched", False):
        return

    from bugtracking.integrations.redis import RedisIntegration  # noqa: PLC0415

    async def _bugtrack_execute(self: "Any", *args: "Any", **kwargs: "Any") -> "Any":
        client = bugtracking.get_client()
        if client.get_integration(RedisIntegration) is None:
            return await old_execute(self, *args, **kwargs)

        bugtracking.add_breadcrumb(
            message="redis.pipeline.execute",
            type="redis",
            category="redis",
            data={
                "redis.is_cluster": is_cluster,
                "redis.transaction": False if is_cluster else self.is_transaction,
            },
        )

        if bugtracking.get_current_span() is None:
            return await old_execute(self, *args, **kwargs)

        db_attributes: "Attributes" = {}
        with capture_internal_exceptions():
            db_attributes = get_db_attributes_fn(self)

        span = bugtracking.start_span(
            name="redis.pipeline.execute",
            attributes={
                **db_attributes,
                ATTRIBUTE.BUGTRACK_ORIGIN: SPAN_ORIGIN,
                ATTRIBUTE.BUGTRACK_OP: OP.DB_QUERY,
            },
        )

        with span:
            return await old_execute(self, *args, **kwargs)

    _bugtrack_execute._bugtrack_patched = True  # type: ignore[attr-defined]
    pipeline_cls.execute = _bugtrack_execute  # type: ignore


def patch_redis_async_client(
    cls: "Union[type[Redis[Any]], type[RedisCluster[Any]]]",
    is_cluster: bool,
    get_db_attributes_fn: "Callable[[Any], Attributes]",
) -> None:
    old_execute_command = cls.execute_command
    if getattr(old_execute_command, "_bugtrack_patched", False):
        return

    from bugtracking.integrations.redis import RedisIntegration  # noqa: PLC0415

    async def _bugtrack_execute_command(
        self: "Any", name: str, *args: "Any", **kwargs: "Any"
    ) -> "Any":
        client = bugtracking.get_client()
        integration = client.get_integration(RedisIntegration)
        if integration is None:
            return await old_execute_command(self, name, *args, **kwargs)

        db_properties = _compile_db_span_properties(integration, name, args)

        breadcrumb_data = {
            "redis.is_cluster": is_cluster,
            "redis.command": name,
            "db.operation": name,
        }
        key = _extract_key(name, args)
        if key is not None:
            breadcrumb_data["redis.key"] = key

        bugtracking.add_breadcrumb(
            message=db_properties["description"],
            type="redis",
            category="redis",
            data=breadcrumb_data,
        )

        if bugtracking.get_current_span() is None:
            return await old_execute_command(self, name, *args, **kwargs)

        cache_properties = _compile_cache_span_properties(
            name,
            args,
            kwargs,
            integration,
        )

        additional_cache_span_attributes: "Attributes" = {}
        with capture_internal_exceptions():
            additional_cache_span_attributes[ATTRIBUTE.DB_QUERY_TEXT] = (
                _get_safe_command(name, args)
            )

        cache_span: "Optional[Span]" = None
        if cache_properties["is_cache_key"] and cache_properties["op"] is not None:
            with capture_internal_exceptions():
                additional_cache_span_attributes.update(
                    _get_cache_attributes(self, cache_properties)
                )

            cache_span = bugtracking.start_span(
                name=cache_properties["description"],
                attributes={
                    ATTRIBUTE.BUGTRACK_OP: cache_properties["op"],
                    ATTRIBUTE.BUGTRACK_ORIGIN: SPAN_ORIGIN,
                    **additional_cache_span_attributes,
                },
            )

        additional_db_span_attributes: "Attributes" = {}
        with capture_internal_exceptions():
            additional_db_span_attributes[ATTRIBUTE.DB_QUERY_TEXT] = _get_safe_command(
                name, args
            )
        with capture_internal_exceptions():
            additional_db_span_attributes.update(get_db_attributes_fn(self))
        additional_db_span_attributes.update(_get_client_attributes(name, args))

        db_span = bugtracking.start_span(
            name=db_properties["description"],
            attributes={
                ATTRIBUTE.BUGTRACK_OP: db_properties["op"],
                ATTRIBUTE.BUGTRACK_ORIGIN: SPAN_ORIGIN,
                **additional_db_span_attributes,
            },
        )

        try:
            value = await old_execute_command(self, name, *args, **kwargs)

            if cache_span:
                _set_cache_data(cache_span, cache_properties, value)

            return value
        finally:
            db_span.end()

            if cache_span:
                cache_span.end()

    _bugtrack_execute_command._bugtrack_patched = True  # type: ignore[attr-defined]
    cls.execute_command = _bugtrack_execute_command  # type: ignore
