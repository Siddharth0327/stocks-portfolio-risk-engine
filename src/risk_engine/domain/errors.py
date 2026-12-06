"""Typed errors. Source adapters raise the `SourceError` family so the retry
policy can decide what to do without inspecting messages."""
from __future__ import annotations


class RiskEngineError(Exception):
    """Base class for all engine errors."""


class SourceError(RiskEngineError):
    """Base for adapter errors. `retry_after` is seconds, when the source says."""

    retryable = False

    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


class Transient(SourceError):
    retryable = True


class RateLimited(SourceError):
    retryable = True


class NotYetAvailable(SourceError):
    retryable = True


class AuthRequired(SourceError):
    """Needs a user action (sign in / new token). Never retried."""


class SchemaChanged(SourceError):
    """Source payload no longer matches the expected schema. Never retried."""


class PermanentSource(SourceError):
    """Source refused permanently (not found, forbidden). Never retried."""


class StaleVersion(RiskEngineError):
    """A write carried a version the user viewed, but the record has moved on."""


class ValidationFailed(RiskEngineError):
    """A service command was rejected (bad holdings, bad setting, ...)."""


class RunCancelled(RiskEngineError):
    """Raised inside a run when cancellation was requested."""


class RunFailed(RiskEngineError):
    """A run-failing condition from the stage table (schema change, source down)."""

    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code


class VerificationFailed(RiskEngineError):
    """Verify stage found a missing key, bad range or checksum mismatch."""
