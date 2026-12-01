class ProtopathError(ValueError):
    """Base class for every validation, budget or commit failure."""


class PathSyntaxError(ProtopathError):
    """Raised when a path cannot be tokenized."""


class NegativeIndexError(ProtopathError):
    """Raised when a bracket index carries a minus sign."""


class UnsafePathError(ProtopathError):
    """Raised when a normalized segment targets a dangerous property."""

    def __init__(self, message, segment, segment_index, reason, raw_path=None):
        super().__init__(message)
        self.segment = segment
        self.segment_index = segment_index
        self.reason = reason
        self.raw_path = raw_path


class PathDepthError(ProtopathError):
    """Raised when a path resolves more segments than the policy allows."""


class NodeBudgetError(ProtopathError):
    """Raised when the parsed-node or new-node budget is exceeded."""


class ContainerTypeError(ProtopathError):
    """Raised when a path descends through a scalar or mismatched container."""


class NonPlainDataError(ProtopathError):
    """Raised when a payload contains a non-plain JSON data node."""


class TransactionCommitError(ProtopathError):
    """Raised when the publish callback fails after a successful dry run."""
