"""Error taxonomy shared by every stage.

* ``RetryableError``  - transient; safe to retry (network, 429, 5xx). The trigger
  re-delivers the message and the platform dead-letters/poisons it eventually.
* ``PermanentError``  - retrying will not help (bad URL, schema never satisfied,
  content blocked). Stages record the reason in the database and complete the
  message instead of burning more retries.
"""

from __future__ import annotations


class PipelineError(Exception):
    """Base class for all expected pipeline failures."""


class RetryableError(PipelineError):
    def __init__(self, message: str, *, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


class PermanentError(PipelineError):
    pass


class InvalidUrlError(PermanentError):
    pass


class ConfigurationError(PermanentError):
    """A required setting is missing. Fails fast with a clear message."""


class EvaluationSchemaError(PermanentError):
    """Gemini never produced output that satisfies the schema."""


class ContentBlockedError(PermanentError):
    """The LLM refused / blocked the content (safety filter)."""
