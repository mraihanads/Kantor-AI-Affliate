"""Stage 3 Shopee Affiliate Product Collector package."""

from collector.affiliate_link_collector import (
    AffiliateLinkCollector,
    AffiliateLinkResult,
)
from collector.product_collector import CollectionRunOutcome, ProductCollector
from collector.product_normalizer import (
    CollectedProductItem,
    clean_product_title,
    derive_product_id,
    normalize_keyword_input,
    validate_affiliate_short_link,
)
from collector.screenshot_manager import ScreenshotManager, ScreenshotResult

__all__ = [
    "AffiliateLinkCollector",
    "AffiliateLinkResult",
    "CollectedProductItem",
    "CollectionRunOutcome",
    "ProductCollector",
    "ScreenshotManager",
    "ScreenshotResult",
    "clean_product_title",
    "derive_product_id",
    "normalize_keyword_input",
    "validate_affiliate_short_link",
]
