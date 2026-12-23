import logging
import sys
from logging import LogRecord

from bugtracking import get_client
from bugtracking.client import _client_init_debug
from bugtracking.utils import logger


class _DebugFilter(logging.Filter):
    def filter(self, record: "LogRecord") -> bool:
        if _client_init_debug.get(False):
            return True

        return get_client().options["debug"]


def init_debug_support() -> None:
    if not logger.handlers:
        configure_logger()


def configure_logger() -> None:
    _handler = logging.StreamHandler(sys.stderr)
    _handler.setFormatter(logging.Formatter(" [bugtracking] %(levelname)s: %(message)s"))
    logger.addHandler(_handler)
    logger.setLevel(logging.DEBUG)
    logger.addFilter(_DebugFilter())
