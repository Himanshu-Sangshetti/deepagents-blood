"""The `deepagents` package as upstream's tests see it, answered by Blood.

This is a test harness, not a product: it lets upstream's Python tests run unmodified against the port.
"""

from deepagents import _stubs

_stubs.install()
__getattr__ = _stubs.attribute(__name__, {"__version__": "_version.__version__"})
