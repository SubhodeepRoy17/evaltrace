"""Public SDK for recording and replaying tool calls."""

from .policy import FaultRule
from .recorder import record, trace, wrap_tools
from .replayer import CassetteMismatchError, InjectedFault, RateLimitError, replay
from .session import EvalTraceSession

__version__ = "1.2.1"

__all__ = [
    "__version__",
    "CassetteMismatchError",
    "EvalTraceSession",
    "FaultRule",
    "InjectedFault",
    "RateLimitError",
    "record",
    "replay",
    "trace",
    "wrap_tools",
]
