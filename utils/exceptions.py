"""Custom exception hierarchy for Shopee Affiliate Product Collector."""

from __future__ import annotations


class CollectorError(Exception):
    """Base exception for all collector operational errors."""


class InvalidInputError(CollectorError):
    """Raised when CLI or configuration input fails validation."""


class InvalidURLError(InvalidInputError):
    """Raised when a URL is malformed or does not match expected domain/path."""


class SessionSecurityError(CollectorError):
    """Raised when an operation violates session or credential security rules."""


class LoginRequiredError(CollectorError):
    """Raised when manual login or session setup is required before automation can proceed."""


class SessionExpiredError(CollectorError):
    """Raised when an existing browser session is expired or unauthenticated."""


class VerificationGateError(SessionExpiredError):
    """Raised when CAPTCHA, OTP, or platform verification gate is encountered (never bypassed)."""


class PlatformRestrictionError(CollectorError):
    """Raised when the platform blocks or restricts automated UI interaction."""


class SearchUnavailableError(CollectorError):
    """Raised when the product search UI input or trigger is unavailable on the page."""


class ProductNotFoundError(CollectorError):
    """Raised when no matching products can be found for a keyword."""


class DuplicateProductError(CollectorError):
    """Raised when attempting to insert a product that has already been collected."""


class ScreenshotError(CollectorError):
    """Raised when capturing or saving a product screenshot fails."""


class PopupNotFoundError(CollectorError):
    """Raised when the Shopee Affiliate link modal/popup does not appear."""


class AffiliateLinkUnavailableError(CollectorError):
    """Raised when an affiliate short link cannot be retrieved from the UI."""


class InvalidAffiliateLinkError(CollectorError):
    """Raised when a candidate affiliate short link fails URL or domain validation."""


class UnverifiedLinkAssociationError(CollectorError):
    """Raised when a popup short link cannot be verifiably matched 1-to-1 with a single product."""


class DatabaseOperationError(CollectorError):
    """Raised when a SQLite persistence operation fails."""


class GoogleIntegrationError(CollectorError):
    """Base exception for Google OAuth, Drive API, and Sheets API errors."""


class GoogleAuthError(GoogleIntegrationError):
    """Raised when Google OAuth 2.0 credentials or token authentication fails."""


class DriveUploadError(GoogleIntegrationError):
    """Raised when uploading a screenshot or querying Google Drive API fails."""


class SheetsWriteError(GoogleIntegrationError):
    """Raised when reading or appending rows via Google Sheets API fails."""


class CollectorTimeoutError(CollectorError):
    """Raised when a page navigation or UI interaction times out."""


class CollectorNetworkError(CollectorError):
    """Raised when network connectivity fails during browser operations."""
