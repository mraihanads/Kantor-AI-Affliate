"""Re-export AffiliateLinkCollector for backward compatibility with initial directory layout."""

from collector.affiliate_link_collector import (
    AffiliateLinkCollector,
    AffiliateLinkResult,
)

__all__ = ["AffiliateLinkCollector", "AffiliateLinkResult"]
