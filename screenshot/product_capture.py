"""Re-export ScreenshotManager for backward compatibility with initial directory layout."""

from collector.screenshot_manager import ScreenshotManager, ScreenshotResult

__all__ = ["ScreenshotManager", "ScreenshotResult"]
