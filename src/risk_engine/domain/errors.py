"""Typed errors. Source adapters raise the first six; the worker maps them to retry policy."""


class RiskEngineError(Exception):
    pass


class SourceError(RiskEngineError):
    """Base for adapter errors."""


class Transient(SourceError): ...
class RateLimited(SourceError):
    def __init__(self, message: str = "", retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after
class AuthRequired(SourceError): ...
class NotYetAvailable(SourceError): ...
class SchemaChanged(SourceError): ...
class PermanentSource(SourceError): ...


RETRYABLE = (Transient, RateLimited, NotYetAvailable)


class ConfigError(RiskEngineError): ...
class StaleVersion(RiskEngineError):
    """A write carried an out-of-date version."""
