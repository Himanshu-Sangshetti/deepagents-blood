"""The `deepagents` package as upstream's tests see it, answered by Blood.

This is a test harness, not a product: it lets upstream's Python tests run unmodified against the port.
"""

from deepagents import _stubs

_stubs.install()
from deepagents.graph import create_deep_agent
from deepagents.middleware.filesystem import FilesystemPermission, FsToolName
from deepagents.middleware.rubric import RubricMiddleware
from deepagents.profiles import GeneralPurposeSubagentProfile, HarnessProfile, HarnessProfileConfig, register_harness_profile

__getattr__ = _stubs.attribute(__name__, {"__version__": "_version.__version__"})
