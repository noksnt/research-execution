"""Research task execution (local backend)."""
from .task import Task, Resources
from .local import LocalExecutor, RunResult

__all__ = ["Task", "Resources", "LocalExecutor", "RunResult"]
