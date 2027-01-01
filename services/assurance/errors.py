"""Visible bounded failures for the offline checker."""


class AssuranceError(Exception):
    """Operator-visible failure with a stable code."""

    def __init__(self, code, message, details=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}

    def as_dict(self):
        return {
            "error": self.code,
            "message": self.message,
            "details": self.details,
        }


class RejectedInput(AssuranceError):
    """Malformed, oversized, unsupported, or digest-mismatched input."""


class BoundError(AssuranceError):
    """A published cap was exceeded."""


class ResumeError(AssuranceError):
    """Resume identity, digest, or writer rules failed."""


class WriterBusy(AssuranceError):
    """Another process holds the single-writer lock for this run."""


class ConflictError(AssuranceError):
    """The same request id arrived with a different payload."""


class OverloadError(AssuranceError):
    """The durable inbox is at capacity."""


class WorkerUnavailable(AssuranceError):
    """No local worker is listening on the private channel."""


class IsolationError(AssuranceError):
    """The application adapter could not prove a disposable isolated instance."""
