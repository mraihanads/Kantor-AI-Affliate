"""Browser session and local authentication management package."""

from browser.session import BrowserSession
from browser.session_manager import (
    AuthCheckResult,
    SessionManager,
    SessionStatusReport,
    assert_not_session_artifact,
)

__all__ = [
    "AuthCheckResult",
    "BrowserSession",
    "SessionManager",
    "SessionStatusReport",
    "assert_not_session_artifact",
]
