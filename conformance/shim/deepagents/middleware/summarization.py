"""Only the middleware's public exclusion name is ported."""

from deepagents import _stubs
from deepagents._blood import call


class _DeepAgentsSummarizationMiddleware(_stubs.missing(__name__, "SummarizationMiddleware")):
    serialized_name = "SummarizationMiddleware"

    @property
    def name(self):
        return call("profiles.harness.summarization_name",
                    is_base=type(self) is _DeepAgentsSummarizationMiddleware, class_name=type(self).__name__)


__getattr__ = _stubs.attribute(__name__)
