from __future__ import annotations

__all__ = [
    "LoggingConfiguration",
    "configure_logging",
    "decommutator",
    "l05_to_l1",
    "l1_to_l2",
    "utils",
]

import importlib
import logging
from typing import TYPE_CHECKING

# Library code only creates loggers; applications such as the command
# line tools configure handlers. The NullHandler prevents Python's
# "last resort" handler from printing warnings to stderr when the
# application has not configured logging.
logging.getLogger(__name__).addHandler(logging.NullHandler())

from pyfaradaycup._logging import LoggingConfiguration, configure_logging

_SUBPACKAGES = frozenset({"decommutator", "l05_to_l1", "l1_to_l2", "utils"})

if TYPE_CHECKING:
    import types

    from pyfaradaycup import decommutator, l05_to_l1, l1_to_l2, utils


def __getattr__(name: str) -> types.ModuleType:
    if name in _SUBPACKAGES:
        module = importlib.import_module(f"{__name__}.{name}")
        globals()[name] = module
        return module
    msg = f"module {__name__!r} has no attribute {name!r}"
    raise AttributeError(msg)


def __dir__() -> list[str]:
    return sorted(set(globals()) | _SUBPACKAGES)
