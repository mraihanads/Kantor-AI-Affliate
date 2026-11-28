"""Product Collector GUI page with QObject+QThread worker, Review Gate, Manual Link Gate, progress, and live log."""

from __future__ import annotations

import time
from typing import Callable
from PySide6.QtCore import QObject, Qt, QThread, QTimer, Signal, Slot
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from collector.product_normalizer import (
    CollectedProductItem,
    normalize_keyword_input,
)
from gui.dialogs.manual_affiliate_link_dialog import ManualAffiliateLinkDialog
from gui.dialogs.product_review_dialog import ProductReviewDialog
from gui.log_bridge import GuiLogBridgeHandler, sanitize_gui_log_text
from gui.theme import ThemeMode, format_pill_stylesheet
from services.collector_service import (
    CollectorCallbacks,
    CollectorRunResult,
    CollectorService,
    ManualLinkPromptPayload,
)
from services.config_service import ConfigService
from utils.exceptions import InvalidInputError
from utils.validator import validate_product_count


class CollectorWorker(QObject):
    """Background worker executing `CollectorService.run_collection` inside a dedicated QThread.

    Playwright Sync API objects (`Playwright`, `BrowserContext`, `Page`) are created, used,
    and closed strictly inside `run()` on the worker thread and never cross into the GUI thread.
    """

    status_changed = Signal(str)
    # (step_done, step_total, collected_count, target_count) -> step_total == 0 means indeterminate
    progress_changed = Signal(int, int, int, int)
    review_requested = Signal(object)       # list[CollectedProductItem]
    manual_link_requested = Signal(object)  # ManualLinkPromptPayload
    collection_finished = Signal(object)    # CollectorRunResult
    collection_cancelled = Signal(object)   # CollectorRunResult
    collection_failed = Signal(str)         # sanitized error text
    worker_done = Signal()

    def __init__(
        self,
        collector_service: CollectorService,
        keyword: str,
        target_count: int,
        auto_approve_review: bool = False,
        auto_sync_google: bool = True,
    ) -> None:
        super().__init__()
        self._collector_service = collector_service
        self._keyword = keyword
        self._target_count = target_count
        self._auto_approve_review = auto_approve_review
        self._auto_sync_google = auto_sync_google
        self._cancel_requested = False

    def mark_cancel_requested(self) -> None:
        self._cancel_requested = True

    @Slot()
    def run(self) -> None:
        """Entry slot invoked when the owning QThread starts."""
        collected_so_far = 0

        def _on_stage(stage_msg: str) -> None:
            safe_stage = sanitize_gui_log_text(stage_msg)
            self.status_changed.emit(safe_stage)
            # Indeterminate progress while initializing browser, searching, or syncing Google
            if collected_so_far == 0 or "Google" in safe_stage:
                self.progress_changed.emit(0, 0, collected_so_far, self._target_count)

        def _on_item_collected(
            current_idx: int, total_target: int, _item: CollectedProductItem
        ) -> None:
            nonlocal collected_so_far
            collected_so_far = current_idx
            self.status_changed.emit(
                f"Mengumpulkan produk & screenshot ({current_idx}/{total_target})..."
            )
            # Phase 1 determinate progress: 0 .. total_target
            self.progress_changed.emit(
                current_idx,
                total_target,
                current_idx,
                total_target,
            )

        def _on_review_required(items: list[CollectedProductItem]) -> None:
            self.review_requested.emit(items)

        def _on_manual_link_required(payload: ManualLinkPromptPayload) -> None:
            self.manual_link_requested.emit(payload)

        def _on_item_link_processed(
            link_idx: int, link_total: int, _item: CollectedProductItem
        ) -> None:
            self.status_changed.emit(
                f"Memproses affiliate short link ({link_idx}/{link_total})..."
            )
            # Phase 2 determinate progress: 0 .. link_total
            self.progress_changed.emit(
                link_idx,
                link_total,
                collected_so_far,
                self._target_count,
            )

        callbacks = CollectorCallbacks(
            on_stage_changed=_on_stage,
            on_item_collected=_on_item_collected,
            on_review_required=_on_review_required,
            on_manual_link_required=_on_manual_link_required,
            on_item_link_processed=_on_item_link_processed,
        )

        try:
            self.progress_changed.emit(0, 0, 0, self._target_count)
            result = self._collector_service.run_collection(
                raw_keyword=self._keyword,
                raw_target_count=self._target_count,
                callbacks=callbacks,
                auto_approve_review=self._auto_approve_review,
                auto_sync_google=self._auto_sync_google,
            )

            if self._cancel_requested or "Cancel" in result.review_status:
                self.collection_cancelled.emit(result)
            else:
                self.collection_finished.emit(result)

        except Exception as exc:
            safe_error = sanitize_gui_log_text(exc)
            self.collection_failed.emit(safe_error)
        finally:
            self.worker_done.emit()


class CollectorPage(QWidget):
    """Interactive Product Collector page with QThread execution, Review Gate, honest progress, and live log."""

    runtime_activity_changed = Signal(str, str)  # (label, badge_variant)
    collection_data_updated = Signal()

    def __init__(
        self,
        config_service: ConfigService,
        collector_service: CollectorService,
        log_bridge: GuiLogBridgeHandler | None = None,
        theme_mode: ThemeMode = "dark",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._config_service = config_service
        self._collector_service = collector_service
        self._log_bridge = log_bridge
        self._theme_mode: ThemeMode = theme_mode

        self._worker_thread: QThread | None = None
        self._worker: CollectorWorker | None = None
        self._start_monotonic: float | None = None
        self._active_target: int = 0
        self._badge_state: tuple[str, str] = ("Idle", "neutral")

        self.active_review_dialog: ProductReviewDialog | None = None
        self.active_manual_link_dialog: ManualAffiliateLinkDialog | None = None
        self._session_busy_fn: Callable[[], bool] | None = None
        self._applied_default_target: int | None = None

        self._elapsed_timer = QTimer(self)
        self._elapsed_timer.setInterval(1000)
        self._elapsed_timer.timeout.connect(self._update_elapsed_time)

        self._build_ui()
        self._sync_spinbox_limits()
        self.refresh_session_state()
        self._config_service.add_change_listener(lambda _cfg: self._sync_spinbox_limits())

        if self._log_bridge is not None:
            self._log_bridge.emitter.log_received.connect(self.append_log_entry)

    @property
    def is_collecting(self) -> bool:
        return self._worker_thread is not None or self._collector_service.is_running

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 22)
        root.setSpacing(16)

        # 1. Top Split Row: Collection Form (Left) + Collection Status & Summary (Right)
        top_grid = QGridLayout()
        top_grid.setSpacing(16)
        top_grid.setColumnStretch(0, 5)
        top_grid.setColumnStretch(1, 7)

        # --- A. Collection Form Card ---
        form_card = QFrame()
        form_card.setProperty("card", True)
        form_layout = QVBoxLayout(form_card)
        form_layout.setContentsMargins(20, 18, 20, 18)
        form_layout.setSpacing(12)

        form_title = QLabel("Collection Configuration")
        form_title.setProperty("role", "sectionTitle")
        form_sub = QLabel(
            "Masukkan kata kunci produk dan target jumlah produk yang ingin dikumpulkan."
        )
        form_sub.setProperty("role", "mutedText")
        form_sub.setWordWrap(True)

        kw_label = QLabel("Keyword Produk")
        kw_label.setProperty("role", "cardLabel")
        self.keyword_input = QLineEdit()
        self.keyword_input.setPlaceholderText("Contoh: sepatu pria, tas wanita, jaket boxy...")
        self.keyword_input.returnPressed.connect(self.start_collection)

        target_label = QLabel("Target Jumlah Produk")
        target_label.setProperty("role", "cardLabel")
        self.target_spin = QSpinBox()
        self.target_spin.setMinimum(1)
        self.target_spin.setMaximum(500)
        self.target_spin.setValue(5)

        self.validation_error_label = QLabel("")
        self.validation_error_label.setWordWrap(True)
        self.validation_error_label.setVisible(False)

        self.session_hint_label = QLabel(
            "Sesi Shopee belum tersedia. Impor sesi pada halaman Shopee Session sebelum mengumpulkan produk."
        )
        self.session_hint_label.setWordWrap(True)
        self.session_hint_label.setVisible(False)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)

        self.start_btn = QPushButton("Start Collect")
        self.start_btn.setProperty("variant", "primary")
        self.start_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.start_btn.clicked.connect(self.start_collection)

        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setProperty("variant", "secondary")
        self.cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self.cancel_collection)

        btn_row.addWidget(self.start_btn, stretch=2)
        btn_row.addWidget(self.cancel_btn, stretch=1)

        form_layout.addWidget(form_title)
        form_layout.addWidget(form_sub)
        form_layout.addSpacing(4)
        form_layout.addWidget(kw_label)
        form_layout.addWidget(self.keyword_input)
        form_layout.addWidget(target_label)
        form_layout.addWidget(self.target_spin)
        form_layout.addWidget(self.validation_error_label)
        form_layout.addWidget(self.session_hint_label)
        form_layout.addStretch(1)
        form_layout.addLayout(btn_row)

        # --- B. Collection Status & Summary Card ---
        status_card = QFrame()
        status_card.setProperty("card", True)
        status_layout = QVBoxLayout(status_card)
        status_layout.setContentsMargins(20, 18, 20, 18)
        status_layout.setSpacing(12)

        status_header = QHBoxLayout()
        status_title = QLabel("Collection Status & Progress")
        status_title.setProperty("role", "sectionTitle")
        self.state_badge = QLabel("Idle")
        self.state_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)

        status_header.addWidget(status_title)
        status_header.addStretch(1)
        status_header.addWidget(self.state_badge)

        self.current_status_label = QLabel(
            "Siap menjalankan pengumpulan produk. Pastikan sesi Shopee sudah aktif."
        )
        self.current_status_label.setProperty("role", "mutedText")
        self.current_status_label.setWordWrap(True)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("Idle")

        metrics_row = QHBoxLayout()
        self.counter_label = QLabel("Collected: 0 / 0")
        self.counter_label.setProperty("role", "cardLabel")
        self.elapsed_label = QLabel("Elapsed: 00:00")
        self.elapsed_label.setProperty("role", "cardLabel")
        metrics_row.addWidget(self.counter_label)
        metrics_row.addStretch(1)
        metrics_row.addWidget(self.elapsed_label)

        # Summary / Error / Empty state container
        self.summary_frame = QFrame()
        self.summary_frame.setProperty("cardAlt", True)
        summary_inner = QVBoxLayout(self.summary_frame)
        summary_inner.setContentsMargins(14, 12, 14, 12)
        summary_inner.setSpacing(4)

        self.summary_title_label = QLabel("Collection Result Summary")
        self.summary_title_label.setProperty("role", "cardLabel")

        self.summary_body_label = QLabel(
            "Belum ada hasil eksekusi pada sesi ini. Masukkan kata kunci produk lalu tekan 'Start Collect'."
        )
        self.summary_body_label.setProperty("role", "mutedText")
        self.summary_body_label.setWordWrap(True)

        summary_inner.addWidget(self.summary_title_label)
        summary_inner.addWidget(self.summary_body_label)

        status_layout.addLayout(status_header)
        status_layout.addWidget(self.current_status_label)
        status_layout.addWidget(self.progress_bar)
        status_layout.addLayout(metrics_row)
        status_layout.addWidget(self.summary_frame, stretch=1)

        top_grid.addWidget(form_card, 0, 0)
        top_grid.addWidget(status_card, 0, 1)
        root.addLayout(top_grid)

        # 2. Bottom Card: Live Activity Log
        log_card = QFrame()
        log_card.setProperty("card", True)
        log_layout = QVBoxLayout(log_card)
        log_layout.setContentsMargins(20, 16, 20, 18)
        log_layout.setSpacing(10)

        log_header = QHBoxLayout()
        log_title = QLabel("Live Activity Log")
        log_title.setProperty("role", "sectionTitle")

        self.clear_log_btn = QPushButton("Clear Display Log")
        self.clear_log_btn.setProperty("variant", "secondary")
        self.clear_log_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_log_btn.clicked.connect(self.clear_display_log)

        log_header.addWidget(log_title)
        log_header.addStretch(1)
        log_header.addWidget(self.clear_log_btn)

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(1500)
        self.log_view.setPlaceholderText(
            "Belum ada aktivitas log yang ditampilkan. Log proses collector akan muncul secara real-time di sini."
        )
        mono_font = QFont("Consolas", 10)
        mono_font.setStyleHint(QFont.StyleHint.Monospace)
        self.log_view.setFont(mono_font)
        self.log_view.setMinimumHeight(210)

        log_layout.addLayout(log_header)
        log_layout.addWidget(self.log_view, stretch=1)
        root.addWidget(log_card, stretch=1)

        self._apply_badge("Idle", "neutral")
        self._style_validation_label()

    def _sync_spinbox_limits(self) -> None:
        cfg = self._config_service.get_config()
        max_limit = max(1, cfg.max_products_per_keyword)
        self.target_spin.setMaximum(max_limit)
        desired_default = max(1, min(cfg.default_target_products, max_limit))
        if not self.is_collecting and self._applied_default_target != desired_default:
            self.target_spin.setValue(desired_default)
        self._applied_default_target = desired_default

    def _style_validation_label(self) -> None:
        self.validation_error_label.setStyleSheet(
            format_pill_stylesheet("err", self._theme_mode)
        )
        self.session_hint_label.setStyleSheet(
            format_pill_stylesheet("warn", self._theme_mode)
        )

    def set_session_busy_guard(self, guard: Callable[[], bool] | None) -> None:
        """Register a callable returning True while a Session operation (validate/remove) is running."""
        self._session_busy_fn = guard

    def refresh_session_state(self) -> bool:
        """Show a hint when no usable Shopee session exists; returns True when usable."""
        usable = self._collector_service.has_usable_session()
        self.session_hint_label.setVisible(not usable)
        return usable

    def _apply_badge(self, text: str, variant: str) -> None:
        self._badge_state = (text, variant)
        self.state_badge.setText(text)
        self.state_badge.setStyleSheet(format_pill_stylesheet(variant, self._theme_mode))

    def set_theme_mode(self, mode: ThemeMode) -> None:
        self._theme_mode = mode
        label, variant = self._badge_state
        self._apply_badge(label, variant)
        self._style_validation_label()
        if self.active_review_dialog is not None:
            self.active_review_dialog.set_theme_mode(mode)
        if self.active_manual_link_dialog is not None:
            self.active_manual_link_dialog.set_theme_mode(mode)

    def validate_inputs(
        self,
        raw_keyword: str | None = None,
        raw_target: int | str | None = None,
    ) -> tuple[str, int]:
        """Validate keyword and target count using the existing core validators."""
        kw_candidate = (
            self.keyword_input.text() if raw_keyword is None else str(raw_keyword)
        )
        target_candidate = (
            self.target_spin.value() if raw_target is None else raw_target
        )
        max_limit = self._config_service.get_config().max_products_per_keyword
        clean_kw = normalize_keyword_input(kw_candidate)
        clean_target = validate_product_count(target_candidate, max_limit=max_limit)
        return clean_kw, clean_target

    @Slot()
    def start_collection(self) -> bool:
        """Validate inputs and launch `CollectorWorker` inside a managed `QThread`."""
        if self.is_collecting:
            self._show_validation_error(
                "Proses Collector sedang berjalan. Tunggu hingga selesai atau tekan Cancel."
            )
            return False

        try:
            keyword, target_count = self.validate_inputs()
        except InvalidInputError as exc:
            self._show_validation_error(str(exc))
            return False

        if self._session_busy_fn is not None and self._session_busy_fn():
            self._show_validation_error(
                "Operasi Shopee Session (validasi/penghapusan) sedang berjalan. Tunggu hingga selesai."
            )
            return False

        if not self.refresh_session_state():
            self._show_validation_error(
                "Sesi Shopee belum tersedia. Impor sesi pada halaman Shopee Session terlebih dahulu."
            )
            return False

        self.validation_error_label.setVisible(False)
        self._active_target = target_count
        self._close_active_dialogs_silently()

        # Update UI to Starting state immediately without blocking
        self.start_btn.setEnabled(False)
        self.cancel_btn.setEnabled(True)
        self.keyword_input.setEnabled(False)
        self.target_spin.setEnabled(False)

        self._apply_badge("Starting", "warn")
        self.current_status_label.setText(
            f"Mempersiapkan sesi browser untuk keyword '{keyword}'..."
        )
        self.progress_bar.setRange(0, 0)  # Indeterminate while initializing browser
        self.counter_label.setText(f"Collected: 0 / {target_count}")
        self.elapsed_label.setText("Elapsed: 00:00")
        self.summary_title_label.setText("Collection In Progress")
        self.summary_body_label.setText(
            f"Sedang menjalankan pengumpulan untuk '{keyword}' (target: {target_count} produk)..."
        )

        self._start_monotonic = time.monotonic()
        self._elapsed_timer.start()
        self.runtime_activity_changed.emit(f"Collecting '{keyword}'", "warn")

        # Create worker + dedicated QThread with Review Gate enabled (auto_approve_review=False)
        thread = QThread(self)
        worker = CollectorWorker(
            collector_service=self._collector_service,
            keyword=keyword,
            target_count=target_count,
            auto_approve_review=False,
            auto_sync_google=self._config_service.get_config().auto_sync_google,
        )
        worker.moveToThread(thread)

        thread.started.connect(worker.run)
        worker.status_changed.connect(self._on_worker_status)
        worker.progress_changed.connect(self._on_worker_progress)
        worker.review_requested.connect(self._on_worker_review_requested)
        worker.manual_link_requested.connect(self._on_worker_manual_link_requested)
        worker.collection_finished.connect(self._on_worker_finished)
        worker.collection_cancelled.connect(self._on_worker_cancelled)
        worker.collection_failed.connect(self._on_worker_failed)

        worker.worker_done.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(self._on_thread_cleaned_up)

        self._worker = worker
        self._worker_thread = thread
        thread.start()
        return True

    def _close_active_dialogs_silently(self) -> None:
        if self.active_review_dialog is not None:
            dlg = self.active_review_dialog
            self.active_review_dialog = None
            dlg.close_silently()
            dlg.deleteLater()
        if self.active_manual_link_dialog is not None:
            mdlg = self.active_manual_link_dialog
            self.active_manual_link_dialog = None
            mdlg.close_silently()
            mdlg.deleteLater()

    @Slot()
    def cancel_collection(self) -> None:
        """Request cooperative cancellation and safely close any open Review/Manual dialog."""
        if not self.is_collecting:
            return

        self.cancel_btn.setEnabled(False)
        self._apply_badge("Cancelling", "warn")
        self.current_status_label.setText(
            "Meminta penghentian proses secara aman dan menutup sesi browser..."
        )
        self.runtime_activity_changed.emit("Cancelling...", "warn")

        self._close_active_dialogs_silently()
        if self._worker is not None:
            self._worker.mark_cancel_requested()
        self._collector_service.request_cancel()

    def shutdown_worker_safely(self, wait_ms: int = 3000) -> None:
        """Cooperatively stop an active worker and close modal gates when closing MainWindow."""
        self._close_active_dialogs_silently()
        thread = self._worker_thread
        if thread is not None and thread.isRunning():
            if self._worker is not None:
                self._worker.mark_cancel_requested()
            self._collector_service.request_cancel()
            thread.quit()
            thread.wait(wait_ms)

    def _show_validation_error(self, message: str) -> None:
        self.validation_error_label.setText(sanitize_gui_log_text(message))
        self.validation_error_label.setVisible(True)

    @Slot()
    def _update_elapsed_time(self) -> None:
        if self._start_monotonic is None:
            return
        elapsed_sec = max(0, int(time.monotonic() - self._start_monotonic))
        mins, secs = divmod(elapsed_sec, 60)
        self.elapsed_label.setText(f"Elapsed: {mins:02d}:{secs:02d}")

    @Slot(str)
    def _on_worker_status(self, message: str) -> None:
        if self._badge_state[0] not in ("Cancelling", "Waiting Review", "Manual Input"):
            self._apply_badge("Running", "ok")
        self.current_status_label.setText(message)

    @Slot(int, int, int, int)
    def _on_worker_progress(
        self,
        step_done: int,
        step_total: int,
        collected_count: int,
        target_count: int,
    ) -> None:
        self.counter_label.setText(f"Collected: {collected_count} / {target_count}")
        if step_total <= 0:
            # Honest indeterminate mode when exact step count is unknown
            self.progress_bar.setRange(0, 0)
        else:
            self.progress_bar.setRange(0, step_total)
            self.progress_bar.setValue(min(step_done, step_total))
            pct = int(round((min(step_done, step_total) / step_total) * 100))
            self.progress_bar.setFormat(f"{pct}% ({step_done}/{step_total})")

    @Slot(object)
    def _on_worker_review_requested(self, items_obj: object) -> None:
        """Open ProductReviewDialog non-blockingly via Qt signals while worker waits on gate."""
        if not self.is_collecting or self._badge_state[0] == "Cancelling":
            self._collector_service.submit_review_decision(False)
            return

        items: list[CollectedProductItem] = list(items_obj)  # type: ignore[arg-type]
        count = len(items)
        self._apply_badge("Waiting Review", "warn")
        self.progress_bar.setRange(0, max(1, count))
        self.progress_bar.setValue(count)
        self.progress_bar.setFormat(f"Waiting Review ({count} produk)")
        self.current_status_label.setText(
            f"Menunggu konfirmasi Product Review ({count} produk terkumpul)..."
        )
        self.runtime_activity_changed.emit("Waiting Review", "warn")

        parent_win = self.window() if isinstance(self.window(), QWidget) else self
        dialog = ProductReviewDialog(
            items=items,
            screenshot_resolver=self._collector_service.resolve_screenshot_path,
            theme_mode=self._theme_mode,
            parent=parent_win,
        )
        dialog.review_approved.connect(self._on_review_dialog_approved)
        dialog.review_cancelled.connect(self._on_review_dialog_cancelled)
        self.active_review_dialog = dialog
        dialog.open()

    @Slot(object)
    def _on_review_dialog_approved(self, selected_keys_obj: object) -> None:
        dlg = self.active_review_dialog
        self.active_review_dialog = None
        if dlg is not None:
            dlg.deleteLater()

        selected_keys = list(selected_keys_obj)  # type: ignore[arg-type]
        if not selected_keys:
            self._on_review_dialog_cancelled()
            return

        self._apply_badge("Running", "ok")
        self.progress_bar.setRange(0, len(selected_keys))
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat(f"0% (0/{len(selected_keys)})")
        self.current_status_label.setText(
            f"Review disetujui ({len(selected_keys)} produk dipilih). Mengambil affiliate short link..."
        )
        self.runtime_activity_changed.emit(f"Generating Links ({len(selected_keys)})", "ok")
        self._collector_service.submit_review_decision(True, selected_keys)

    @Slot()
    def _on_review_dialog_cancelled(self) -> None:
        dlg = self.active_review_dialog
        self.active_review_dialog = None
        if dlg is not None:
            dlg.deleteLater()

        self._apply_badge("Cancelling", "warn")
        self.current_status_label.setText(
            "Product Review dibatalkan. Menutup sesi browser tanpa membuat affiliate link..."
        )
        self.runtime_activity_changed.emit("Review Cancelled", "warn")
        self._collector_service.submit_review_decision(False)

    @Slot(object)
    def _on_worker_manual_link_requested(self, payload_obj: object) -> None:
        """Open ManualAffiliateLinkDialog non-blockingly when auto link capture fails."""
        if not self.is_collecting or self._badge_state[0] == "Cancelling":
            self._collector_service.submit_manual_link_decision(None)
            return

        payload: ManualLinkPromptPayload = payload_obj  # type: ignore[assignment]
        self._apply_badge("Manual Input", "warn")
        self.current_status_label.setText(
            f"Menunggu input manual affiliate link ({payload.index}/{payload.total}): "
            f"{sanitize_gui_log_text(payload.product_title)[:45]}..."
        )
        self.runtime_activity_changed.emit("Manual Link Input", "warn")

        parent_win = self.window() if isinstance(self.window(), QWidget) else self
        dialog = ManualAffiliateLinkDialog(
            payload=payload,
            validator_fn=self._collector_service.validate_manual_link_candidate,
            screenshot_resolver=self._collector_service.resolve_screenshot_path,
            theme_mode=self._theme_mode,
            parent=parent_win,
        )
        dialog.link_confirmed.connect(self._on_manual_link_confirmed)
        dialog.link_cancelled.connect(self._on_manual_link_cancelled)
        self.active_manual_link_dialog = dialog
        dialog.open()

    @Slot(str)
    def _on_manual_link_confirmed(self, valid_link: str) -> None:
        dlg = self.active_manual_link_dialog
        self.active_manual_link_dialog = None
        if dlg is not None:
            dlg.deleteLater()

        if self._badge_state[0] != "Cancelling":
            self._apply_badge("Running", "ok")
            self.runtime_activity_changed.emit("Generating Links", "ok")
        self._collector_service.submit_manual_link_decision(valid_link)

    @Slot()
    def _on_manual_link_cancelled(self) -> None:
        dlg = self.active_manual_link_dialog
        self.active_manual_link_dialog = None
        if dlg is not None:
            dlg.deleteLater()

        if self._badge_state[0] != "Cancelling":
            self._apply_badge("Running", "ok")
            self.runtime_activity_changed.emit("Generating Links", "ok")
        self._collector_service.submit_manual_link_decision(None)

    @Slot(object)
    def _on_worker_finished(self, result_obj: object) -> None:
        self._close_active_dialogs_silently()
        self._stop_timer_and_restore_controls()
        result: CollectorRunResult = result_obj  # type: ignore[assignment]

        self._apply_badge("Completed", "ok")
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(100)
        self.progress_bar.setFormat("100% — Completed")
        self.counter_label.setText(f"Collected: {result.collected} / {result.target}")
        self.current_status_label.setText(
            f"Pengumpulan selesai untuk keyword '{result.keyword}'."
        )

        self.summary_title_label.setText("Collection Result Summary")
        self.summary_body_label.setText(self._format_result_summary(result))

        self.runtime_activity_changed.emit("Idle", "neutral")
        self.collection_data_updated.emit()

    @Slot(object)
    def _on_worker_cancelled(self, result_obj: object) -> None:
        self._close_active_dialogs_silently()
        self._stop_timer_and_restore_controls()
        result: CollectorRunResult = result_obj  # type: ignore[assignment]

        self._apply_badge("Cancelled", "warn")
        self.progress_bar.setRange(0, max(1, result.target))
        self.progress_bar.setValue(min(result.collected, max(1, result.target)))
        self.progress_bar.setFormat("Cancelled")
        self.counter_label.setText(f"Collected: {result.collected} / {result.target}")
        self.current_status_label.setText(
            f"Pengumpulan untuk '{result.keyword}' telah dibatalkan secara aman."
        )

        self.summary_title_label.setText("Collection Cancelled")
        self.summary_body_label.setText(self._format_result_summary(result))

        self.runtime_activity_changed.emit("Cancelled", "warn")
        self.collection_data_updated.emit()

    @Slot(str)
    def _on_worker_failed(self, error_message: str) -> None:
        self._close_active_dialogs_silently()
        self._stop_timer_and_restore_controls()
        safe_err = sanitize_gui_log_text(error_message)

        self._apply_badge("Failed", "err")
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("Failed")
        self.current_status_label.setText("Proses berhenti karena kendala operasional.")

        self.summary_title_label.setText("Error Details")
        self.summary_body_label.setText(safe_err)

        self.runtime_activity_changed.emit("Error", "err")

    @Slot()
    def _on_thread_cleaned_up(self) -> None:
        self._close_active_dialogs_silently()
        self._worker = None
        self._worker_thread = None
        self._restore_form_enabled_state()

    def _stop_timer_and_restore_controls(self) -> None:
        self._elapsed_timer.stop()
        self._update_elapsed_time()
        self._restore_form_enabled_state()

    def _restore_form_enabled_state(self) -> None:
        self.start_btn.setEnabled(True)
        self.cancel_btn.setEnabled(False)
        self.keyword_input.setEnabled(True)
        self.target_spin.setEnabled(True)

    @staticmethod
    def _format_result_summary(res: CollectorRunResult) -> str:
        lines = [
            f"Keyword: {res.keyword}  |  Target: {res.target}  |  Status: {res.review_status}",
            f"Inspected: {res.inspected}  •  Collected: {res.collected}  •  "
            f"Screenshots: {res.screenshots_saved}  •  Duplicates Skipped: {res.duplicates_skipped}",
        ]
        if res.selected_for_links > 0 or res.deselected_count > 0:
            lines.append(
                f"Review Selection — Approved: {res.selected_for_links}  •  "
                f"Deselected: {res.deselected_count}"
            )
        lines.append(
            f"Affiliate Links Verified: {res.links_verified}  •  Links Unavailable: {res.links_unavailable}"
        )
        if res.google_sync is not None:
            gs = res.google_sync
            lines.append(
                f"Google Sync — Drive Uploaded: {gs.drive_uploaded} (Failed: {gs.drive_failed})  |  "
                f"Sheets Written: {gs.sheets_written} (Duplicates: {gs.sheets_duplicates_skipped}, Failed: {gs.sheets_failed})"
            )
        elif res.google_sync_note:
            lines.append(f"Google Sync — {res.google_sync_note}")
        return "\n".join(lines)

    @Slot(str, str, str)
    def append_log_entry(self, timestamp: str, level: str, message: str) -> None:
        """Append a sanitized log line and auto-scroll to the latest entry."""
        safe_line = f"{timestamp}  [{level:<7}]  {sanitize_gui_log_text(message)}"
        self.log_view.appendPlainText(safe_line)
        scrollbar = self.log_view.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    @Slot()
    def clear_display_log(self) -> None:
        """Clear the visual log buffer without deleting `logs/collector.log` on disk."""
        self.log_view.clear()
