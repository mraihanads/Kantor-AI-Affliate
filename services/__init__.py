"""Application service layer decoupling Desktop GUI from CLI and core automation engines."""

from services.collector_service import (
    CollectorCallbacks,
    CollectorRunResult,
    CollectorService,
    ManualLinkPromptPayload,
    ProductFilterCriteria,
    ProductQueryPage,
    get_item_selection_key,
)
from services.config_service import ConfigService, StorageUsageSummary
from services.google_service import GoogleService, GoogleValidationReport
from services.session_service import SessionService

__all__ = [
    "CollectorCallbacks",
    "CollectorRunResult",
    "CollectorService",
    "ConfigService",
    "GoogleService",
    "GoogleValidationReport",
    "ManualLinkPromptPayload",
    "ProductFilterCriteria",
    "ProductQueryPage",
    "SessionService",
    "StorageUsageSummary",
    "get_item_selection_key",
]
