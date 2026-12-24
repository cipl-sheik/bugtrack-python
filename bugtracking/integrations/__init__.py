import sys
from abc import ABC, abstractmethod
from importlib import import_module
from itertools import zip_longest
from threading import Lock
from typing import TYPE_CHECKING

from bugtracking.utils import logger

if TYPE_CHECKING:
    from collections.abc import Sequence
    from typing import Any, Callable, Dict, Iterator, List, Optional, Set, Type, Union


# 5xx, plus the client errors AppRadar shows as service codes.
_DEFAULT_FAILED_REQUEST_STATUS_CODES = frozenset({401, 403, 404, *range(500, 600)})


_installer_lock = Lock()

# Set of all integration identifiers we have attempted to install
_processed_integrations: "Set[str]" = set()

# Set of all integration identifiers we have actually installed
_installed_integrations: "Set[str]" = set()


def _generate_default_integrations_iterator(
    integrations: "List[str]",
    auto_enabling_integrations: "List[str]",
) -> "Callable[[bool], Iterator[Type[Integration]]]":
    def iter_default_integrations(
        with_auto_enabling_integrations: bool,
    ) -> "Iterator[Type[Integration]]":
        """Returns an iterator of the default integration classes:"""
        if with_auto_enabling_integrations:
            all_import_strings = integrations + auto_enabling_integrations
        else:
            all_import_strings = integrations

        for import_string in all_import_strings:
            try:
                module, cls = import_string.rsplit(".", 1)
                yield getattr(import_module(module), cls)
            except (DidNotEnable, SyntaxError) as e:
                logger.debug(
                    "Did not import default integration %s: %s", import_string, e
                )

    if isinstance(iter_default_integrations.__doc__, str):
        for import_string in integrations:
            iter_default_integrations.__doc__ += "\n- `{}`".format(import_string)

    return iter_default_integrations


_DEFAULT_INTEGRATIONS = [
    # stdlib/base runtime integrations
    "bugtracking.integrations.argv.ArgvIntegration",
    "bugtracking.integrations.atexit.AtexitIntegration",
    "bugtracking.integrations.dedupe.DedupeIntegration",
    "bugtracking.integrations.excepthook.ExcepthookIntegration",
    "bugtracking.integrations.modules.ModulesIntegration",
    "bugtracking.integrations.stdlib.StdlibIntegration",
    "bugtracking.integrations.threading.ThreadingIntegration",
]

if sys.version_info >= (3, 8):
    _DEFAULT_INTEGRATIONS.append(
        "bugtracking.integrations.unraisablehook.UnraisablehookIntegration"
    )

_AUTO_ENABLING_INTEGRATIONS = [
    "bugtracking.integrations.aiohttp.AioHttpIntegration",
    "bugtracking.integrations.anthropic.AnthropicIntegration",
    "bugtracking.integrations.ariadne.AriadneIntegration",
    "bugtracking.integrations.arq.ArqIntegration",
    "bugtracking.integrations.asyncpg.AsyncPGIntegration",
    "bugtracking.integrations.boto3.Boto3Integration",
    "bugtracking.integrations.bottle.BottleIntegration",
    "bugtracking.integrations.celery.CeleryIntegration",
    "bugtracking.integrations.chalice.ChaliceIntegration",
    "bugtracking.integrations.clickhouse_driver.ClickhouseDriverIntegration",
    "bugtracking.integrations.cohere.CohereIntegration",
    "bugtracking.integrations.django.DjangoIntegration",
    "bugtracking.integrations.falcon.FalconIntegration",
    "bugtracking.integrations.fastapi.FastApiIntegration",
    "bugtracking.integrations.flask.FlaskIntegration",
    "bugtracking.integrations.gql.GQLIntegration",
    "bugtracking.integrations.google_genai.GoogleGenAIIntegration",
    "bugtracking.integrations.graphene.GrapheneIntegration",
    "bugtracking.integrations.httpx.HttpxIntegration",
    "bugtracking.integrations.httpx2.Httpx2Integration",
    "bugtracking.integrations.huey.HueyIntegration",
    "bugtracking.integrations.huggingface_hub.HuggingfaceHubIntegration",
    "bugtracking.integrations.langchain.LangchainIntegration",
    "bugtracking.integrations.langgraph.LanggraphIntegration",
    "bugtracking.integrations.litestar.LitestarIntegration",
    "bugtracking.integrations.mcp.MCPIntegration",
    "bugtracking.integrations.openai.OpenAIIntegration",
    "bugtracking.integrations.openai_agents.OpenAIAgentsIntegration",
    "bugtracking.integrations.pydantic_ai.PydanticAIIntegration",
    "bugtracking.integrations.pymongo.PyMongoIntegration",
    "bugtracking.integrations.pyramid.PyramidIntegration",
    "bugtracking.integrations.quart.QuartIntegration",
    "bugtracking.integrations.redis.RedisIntegration",
    "bugtracking.integrations.rq.RqIntegration",
    "bugtracking.integrations.sanic.SanicIntegration",
    "bugtracking.integrations.sqlalchemy.SqlalchemyIntegration",
    "bugtracking.integrations.starlette.StarletteIntegration",
    "bugtracking.integrations.starlite.StarliteIntegration",
    "bugtracking.integrations.tornado.TornadoIntegration",
]

iter_default_integrations = _generate_default_integrations_iterator(
    integrations=_DEFAULT_INTEGRATIONS,
    auto_enabling_integrations=_AUTO_ENABLING_INTEGRATIONS,
)

del _generate_default_integrations_iterator


_MIN_VERSIONS = {
    "aiohttp": (3, 7),
    "aiomysql": (0, 3, 0),
    "anthropic": (0, 16),
    "apscheduler": (3, 3),
    "ariadne": (0, 20),
    "arq": (0, 23),
    "asyncpg": (0, 23),
    "beam": (2, 12),
    "boto3": (1, 16),  # botocore
    "bottle": (0, 12),
    "celery": (5, 0, 0),
    "chalice": (1, 22, 0),
    "clickhouse_driver": (0, 2, 0),
    "cohere": (5, 4, 0),
    "django": (2, 0),
    "dramatiq": (1, 9),
    "elasticsearch": (8, 13),
    "falcon": (3, 0),
    "fastapi": (0, 85, 0),
    "flask": (2, 0, 0),
    "gql": (3, 4, 1),
    "graphene": (3, 3),
    "google_genai": (1, 29, 0),  # google-genai
    "grpc": (1, 32, 0),  # grpcio
    "httpx": (0, 16, 0),
    "httpx2": (2, 0, 0),
    "huey": (2, 0),
    "huggingface_hub": (2, 0, 0),
    "langchain": (0, 1, 0),
    "langgraph": (0, 6, 6),
    "launchdarkly": (9, 8, 0),
    "litestar": (2, 0, 0),
    "litellm": (1, 77, 5),
    "loguru": (0, 7, 0),
    "mcp": (2, 0),
    "mistral": (2, 0, 5),
    "openai": (1, 0, 0),
    "openai_agents": (0, 10, 3),
    "openfeature": (0, 7, 1),
    "pydantic_ai": (1, 76, 0),
    "pymongo": (3, 5, 0),
    "pyramid": (2, 0),
    "pyreqwest": (0, 11, 6),
    "quart": (0, 19, 0),
    "ray": (2, 7, 0),
    "redis": (3, 4, 1),
    "requests": (2, 30, 0),
    "rq": (1, 0),
    "sanic": (22, 0),
    "spark": (3, 0),  # pyspark
    "sqlalchemy": (1, 4),
    "starlette": (0, 20),
    "starlite": (1, 48),
    "statsig": (0, 55, 3),
    "strawberry": (0, 209, 5),
    "tornado": (6, 0),
    "trytond_wsgi": (5, 4),
    "typer": (0, 15),
    "typesafe": (0, 7),
    "unleash": (6, 0, 1),
}


def setup_integrations(
    integrations: "Sequence[Integration]",
    with_defaults: bool = True,
    with_auto_enabling_integrations: bool = False,
    disabled_integrations: "Optional[Sequence[Union[type[Integration], Integration]]]" = None,
    options: "Optional[Dict[str, Any]]" = None,
) -> "Dict[str, Integration]":
    """
    Given a list of integration instances, this installs them all.

    When `with_defaults` is set to `True` all default integrations are added
    unless they were already provided before.

    `disabled_integrations` takes precedence over `with_defaults` and
    `with_auto_enabling_integrations`.
    """
    integrations = dict(
        (integration.identifier, integration) for integration in integrations or ()
    )

    logger.debug("Setting up integrations (with default = %s)", with_defaults)

    # Integrations that will not be enabled
    disabled_integrations = [
        integration if isinstance(integration, type) else type(integration)
        for integration in disabled_integrations or []
    ]

    # Integrations that are not explicitly set up by the user.
    used_as_default_integration = set()

    if with_defaults:
        for integration_cls in iter_default_integrations(
            with_auto_enabling_integrations
        ):
            if integration_cls.identifier not in integrations:
                instance = integration_cls()
                integrations[instance.identifier] = instance
                used_as_default_integration.add(instance.identifier)

    for identifier, integration in integrations.items():
        with _installer_lock:
            if identifier not in _processed_integrations:
                if type(integration) in disabled_integrations:
                    logger.debug("Ignoring integration %s", identifier)
                else:
                    logger.debug(
                        "Setting up previously not enabled integration %s", identifier
                    )
                    try:
                        type(integration).setup_once()
                        integration.setup_once_with_options(options)
                    except DidNotEnable as e:
                        if identifier not in used_as_default_integration:
                            raise

                        logger.debug(
                            "Did not enable default integration %s: %s", identifier, e
                        )
                    else:
                        _installed_integrations.add(identifier)

                _processed_integrations.add(identifier)

    integrations = {
        identifier: integration
        for identifier, integration in integrations.items()
        if identifier in _installed_integrations
    }

    for identifier in integrations:
        logger.debug("Enabling integration %s", identifier)

    return integrations


def _check_minimum_version(
    integration: "type[Integration]",
    version: "Optional[tuple[int, ...]]",
    package: "Optional[str]" = None,
) -> None:
    package = package or integration.identifier

    if version is None:
        raise DidNotEnable(f"Unparsable {package} version.")

    min_version = _MIN_VERSIONS.get(integration.identifier)
    if min_version is None:
        return

    # We can't use normal tuple comparison here because the version tuples might
    # not have the same length, in which case they wouldn't compare as expected.
    for v, min in zip_longest(version, min_version, fillvalue=0):
        if v == min:
            continue
        elif v < min:
            raise DidNotEnable(
                f"Integration only supports {package} {'.'.join(map(str, min_version))} or newer."
            )
        elif v > min:
            return


class DidNotEnable(Exception):
    """
    The integration could not be enabled due to a trivial user error like
    `flask` not being installed for the `FlaskIntegration`.

    This exception is silently swallowed for default integrations, but reraised
    for explicitly enabled integrations.
    """


class Integration(ABC):
    """Baseclass for all integrations.

    To accept options for an integration, implement your own constructor that
    saves those options on `self`.
    """

    install = None
    """Legacy method, do not implement."""

    identifier: "str" = None  # type: ignore[assignment]
    """String unique ID of integration type"""

    @staticmethod
    @abstractmethod
    def setup_once() -> None:
        """
        Initialize the integration.

        This function is only called once, ever. Configuration is not available
        at this point, so the only thing to do here is to hook into exception
        handlers, and perhaps do monkeypatches.

        Inside those hooks `Integration.current` can be used to access the
        instance again.
        """
        pass

    def setup_once_with_options(
        self, options: "Optional[Dict[str, Any]]" = None
    ) -> None:
        """
        Called after setup_once in rare cases on the instance and with options since we don't have those available above.
        """
        pass
