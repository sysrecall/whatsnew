"""Error taxonomy shared by every stage.

The distinction that matters operationally:

* ``TransientError``  - worth retrying later (network blips, 5xx, rate limits).
  Trigger functions let these propagate so the platform retries the message.
* ``PermanentError``  - retrying will never help (invalid URL, 404 page, schema
  that can never validate). Stages record the failure in the database and then
  either complete the message (scraper) or let it run to the dead-letter queue
  (evaluator) depending on whether an operator needs to see it.
"""

from __future__ import annotations


class PipelineError(Exception):
    """Base class for all expected pipeline failures."""


class TransientError(PipelineError):
    """A failure that is expected to succeed if retried later."""


class RateLimitedError(TransientError):
    """The upstream API asked us to slow down."""

    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


class PermanentError(PipelineError):
    """A failure that retrying cannot fix."""


class InvalidUrlError(PermanentError):
    """URL failed validation (scheme, host, SSRF guard...)."""


class PageGoneError(PermanentError):
    """The job page no longer exists (404/410) - the posting is closed."""


class LLMOutputError(PipelineError):
    """The model answered, but not with a valid evaluation, after all attempts."""

    def __init__(self, message: str, attempts: int, last_raw: str | None = None):
        super().__init__(message)
        self.attempts = attempts
        self.last_raw = last_raw


class ConfigError(PermanentError):
    """Missing or invalid configuration."""
