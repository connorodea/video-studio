"""DaVinci Resolve Studio as a finisher: connector, edit decision list, plan_edit tool, executor.

Nothing here needs Resolve at import time; `connector.connect()` is the only call that does.
"""

from .connector import ResolveError, connect, status  # noqa: F401
