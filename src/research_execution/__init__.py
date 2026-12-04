"""Research task execution (local and Windows HTCondor backends)."""
from .task import Task, Resources
from .local import LocalExecutor, RunResult

__all__ = ["Task", "Resources", "LocalExecutor", "RunResult"]

from .condor import CondorExecutor, CondorJob, JobStatus, CondorResult, CondorError
__all__ += ['CondorExecutor', 'CondorJob', 'JobStatus', 'CondorResult', 'CondorError']
