"""Typed errors.

Every error raised by the integration layer is an ``IntegrationError`` whose
``str()`` is safe and useful to show to an end user. The CLI catches these and
prints a friendly message; anything else is a genuine bug and gets a traceback.
"""

from __future__ import annotations


class IntegrationError(Exception):
    """Base class for all expected, user-facing failures."""


class ConfigError(IntegrationError):
    """Missing / invalid configuration (API address, credentials, ...)."""


class ValidationError(IntegrationError):
    """User input failed validation before any request was sent."""


class ConfirmationRequired(IntegrationError):
    """The action wants the user to confirm something first (e.g. a duplicate title).

    ``override`` holds the input values that mean "yes, do it anyway".
    """

    def __init__(self, message: str, override: dict):
        super().__init__(message)
        self.override = override


class NetworkError(IntegrationError):
    """The API could not be reached (DNS, TLS, timeout, connection reset)."""


class ApiError(IntegrationError):
    """The API answered with a non-success status."""

    def __init__(self, message: str, status: int | None = None, details: object = None, code: str | None = None):
        super().__init__(message)
        self.status = status
        self.details = details
        self.code = code  # API error code from the body, e.g. "not_found"


class AuthError(ApiError):
    """401: credentials missing, wrong, or expired."""


class ForbiddenError(ApiError):
    """403: credentials are valid but lack permission / scope."""


class NotFoundError(ApiError):
    """404: the resource does not exist (or is hidden from this token)."""


class UnexpectedResponseError(ApiError):
    """The API answered successfully but not in the shape we expect (schema/version change)."""


class RateLimitError(ApiError):
    """429 (or provider-specific equivalent) that we chose not to wait out."""

    def __init__(self, message: str, retry_after: float | None = None, status: int | None = 429):
        super().__init__(message, status=status)
        self.retry_after = retry_after
