"""Minimalist 'Collect Produk' page with QThread worker, Review Gate, Manual Link Gate, and concise progress."""

from __future__ import annotations

import time
from typing import Callable

from PySide6.QtCore import QObject, Qt, QThread, QTimer, Signal, Slot
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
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
            if collected_so_far == 0 or "Google" in safe_stage:
                self.progress_changed.emit(0, 0, collected_so_far, self._target_count)

        def _on_item_collected(
            current_idx: int, total_target: int, _item: CollectedProductItem
        ) -> None:
            nonlocal collected_so_far
            collected_so_far = current_idx
            self.status_changed.emit(
                f"Mengambil data produk & screenshot ({current_idx}/{total_target})..."
            )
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
                f"Membuat affiliate short link ({link_idx}/{link_total})..."
            )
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
    """Minimalist 'Collect Produk' page matching the Modern Minimalist Dashboard design."""

    runtime_activity_changed = Signal(str, str)
    collection_data_updated = Signal()
    navigate_requested = Signal(str)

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
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        outer.addWidget(scroll)

        page_body = QWidget()
        scroll.setWidget(page_body)

        body_row = QHBoxLayout(page_body)
        body_row.setContentsMargins(28, 22, 28, 26)

        center_wrap = QWidget()
        center_wrap.setMaximumWidth(780)
        root = QVBoxLayout(center_wrap)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(16)

        body_row.addWidget(center_wrap, stretch=1)
        body_row.addStretch(1)

        # 1. Input Form Card (Keyword + Target -/+ + Mulai Collect)
        form_card = QFrame()
        form_card.setProperty("card", True)
        form_layout = QVBoxLayout(form_card)
        form_layout.setContentsMargins(24, 22, 24, 22)
        form_layout.setSpacing(14)

        kw_label = QLabel("Keyword Produk")
        kw_label.setProperty("role", "cardLabel")
        self.keyword_input = QLineEdit()
        self.keyword_input.setPlaceholderText("🔍  Contoh: jam tangan pria, sepatu lari, tas kerja...")
        self.keyword_input.setMinimumHeight(42)
        self.keyword_input.returnPressed.connect(self.start_collection)

        target_label = QLabel("Target Jumlah Produk")
        target_label.setProperty("role", "cardLabel")

        spin_row = QHBoxLayout()
        spin_row.setSpacing(8)
        self.target_spin = QSpinBox()
        self.target_spin.setProperty("noSpinButtons", True)
        self.target_spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.target_spin.setMinimum(1)
        self.target_spin.setMaximum(500)
        self.target_spin.setValue(5)
        self.target_spin.setMinimumHeight(42)

        self.minus_target_btn = QPushButton("−")
        self.minus_target_btn.setProperty("variant", "secondary")
        self.minus_target_btn.setFixedSize(42, 42)
        self.minus_target_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.minus_target_btn.clicked.connect(self.target_spin.stepDown)

        self.plus_target_btn = QPushButton("+")
        self.plus_target_btn.setProperty("variant", "secondary")
        self.plus_target_btn.setFixedSize(42, 42)
        self.plus_target_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.plus_target_btn.clicked.connect(self.target_spin.stepUp)

        spin_row.addWidget(self.target_spin, stretch=1)
        spin_row.addWidget(self.minus_target_btn)
        spin_row.addWidget(self.plus_target_btn)

        # Inline Session Notice & Validation Error
        session_row = QHBoxLayout()
        session_row.setContentsMargins(0, 0, 0, 0)
        session_row.setSpacing(10)
        self.session_hint_label = QLabel(
            "Akun Shopee Affiliate belum terhubung. Silakan login terlebih dahulu sebelum mengumpulkan produk."
        )
        self.session_hint_label.setWordWrap(True)
        self.session_hint_label.setVisible(False)

        self.goto_session_btn = QPushButton("Login Shopee →")
        self.goto_session_btn.setProperty("variant", "secondary")
        self.goto_session_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.goto_session_btn.setVisible(False)
        self.goto_session_btn.clicked.connect(
            lambda: self.navigate_requested.emit("session")
        )
        session_row.addWidget(self.session_hint_label, stretch=1)
        session_row.addWidget(self.goto_session_btn)

        self.validation_error_label = QLabel("")
        self.validation_error_label.setWordWrap(True)
        self.validation_error_label.setVisible(False)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)

        self.start_btn = QPushButton("▶   Mulai Collect")
        self.start_btn.setProperty("variant", "primary")
        self.start_btn.setMinimumHeight(44)
        self.start_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.start_btn.clicked.connect(self.start_collection)

        self.cancel_btn = QPushButton("Batalkan")
        self.cancel_btn.setProperty("variant", "secondary")
        self.cancel_btn.setMinimumHeight(44)
        self.cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self.cancel_collection)

        btn_row.addWidget(self.start_btn, stretch=4)
        btn_row.addWidget(self.cancel_btn, stretch=1)

        form_layout.addWidget(kw_label)
        form_layout.addWidget(self.keyword_input)
        form_layout.addWidget(target_label)
        form_layout.addLayout(spin_row)
        form_layout.addLayout(session_row)
        form_layout.addWidget(self.validation_error_label)
        form_layout.addSpacing(4)
        form_layout.addLayout(btn_row)
        root.addWidget(form_card)

        # 2. Progress, Status & Result Summary Card
        status_card = QFrame()
        status_card.setProperty("card", True)
        status_layout = QVBoxLayout(status_card)
        status_layout.setContentsMargins(24, 20, 24, 20)
        status_layout.setSpacing(12)

        top_status_row = QHBoxLayout()
        top_status_row.setSpacing(10)
        self.progress_heading_label = QLabel("Status Pengumpulan")
        self.progress_heading_label.setProperty("role", "sectionTitle")

        self.counter_label = QLabel("0 / 0")
        self.counter_label.setStyleSheet("font-size: 14px; font-weight: 700;")

        self.state_badge = QLabel("Idle")
        self.state_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)

        top_status_row.addWidget(self.progress_heading_label)
        top_status_row.addStretch(1)
        top_status_row.addWidget(self.counter_label)
        top_status_row.addWidget(self.state_badge)
        status_layout.addLayout(top_status_row)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("0%")
        status_layout.addWidget(self.progress_bar)

        step_row = QHBoxLayout()
        step_row.setSpacing(8)
        self.current_status_label = QLabel(
            "Proses: Siap mengumpulkan produk dari Shopee Affiliate."
        )
        self.current_status_label.setProperty("role", "mutedText")
        self.current_status_label.setWordWrap(True)

        self.elapsed_label = QLabel("00:00")
        self.elapsed_label.setProperty("role", "mutedText")

        step_row.addWidget(self.current_status_label, stretch=1)
        step_row.addWidget(self.elapsed_label)
        status_layout.addLayout(step_row)

        # Concise Collection Result Summary Box
        self.summary_frame = QFrame()
        self.summary_frame.setProperty("cardAlt", True)
        summary_inner = QVBoxLayout(self.summary_frame)
        summary_inner.setContentsMargins(16, 14, 16, 14)
        summary_inner.setSpacing(6)

        sum_head = QHBoxLayout()
        self.summary_title_label = QLabel("Ringkasan Hasil")
        self.summary_title_label.setProperty("role", "cardLabel")

        self.view_products_btn = QPushButton("Lihat Data Produk →")
        self.view_products_btn.setProperty("variant", "ghost")
        self.view_products_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.view_products_btn.setVisible(False)
        self.view_products_btn.clicked.connect(
            lambda: self.navigate_requested.emit("products")
        )
        sum_head.addWidget(self.summary_title_label)
        sum_head.addStretch(1)
        sum_head.addWidget(self.view_products_btn)

        self.summary_body_label = QLabel(
            "Belum ada pengumpulan pada sesi ini. Masukkan keyword lalu klik 'Mulai Collect'."
        )
        self.summary_body_label.setProperty("role", "mutedText")
        self.summary_body_label.setWordWrap(True)

        summary_inner.addLayout(sum_head)
        summary_inner.addWidget(self.summary_body_label)
        status_layout.addWidget(self.summary_frame)

        # Optional Collapsed Log Drawer (hidden by default so UI stays minimalist)
        log_toggle_row = QHBoxLayout()
        self.toggle_log_btn = QPushButton("Tampilkan Detail Log ▾")
        self.toggle_log_btn.setProperty("variant", "ghost")
        self.toggle_log_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.toggle_log_btn.clicked.connect(self._toggle_log_drawer)

        self.clear_log_btn = QPushButton("Bersihkan Log")
        self.clear_log_btn.setProperty("variant", "secondary")
        self.clear_log_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clear_log_btn.setVisible(False)
        self.clear_log_btn.clicked.connect(self.clear_display_log)

        log_toggle_row.addWidget(self.toggle_log_btn)
        log_toggle_row.addStretch(1)
        log_toggle_row.addWidget(self.clear_log_btn)
        status_layout.addLayout(log_toggle_row)

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(1500)
        self.log_view.setPlaceholderText("Log aktivitas proses collector...")
        mono_font = QFont("Consolas", 10)
        mono_font.setStyleHint(QFont.StyleHint.Monospace)
        self.log_view.setFont(mono_font)
        self.log_view.setMinimumHeight(140)
        self.log_view.setVisible(False)
        status_layout.addWidget(self.log_view)

        root.addWidget(status_card)
        root.addStretch(1)

        self._apply_badge("Idle", "neutral")
        self._style_validation_label()

    @Slot()
    def _toggle_log_drawer(self) -> None:
        show_now = not self.log_view.isVisible()
        self.log_view.setVisible(show_now)
        self.clear_log_btn.setVisible(show_now)
        self.toggle_log_btn.setText(
            "Sembunyikan Detail Log ▴" if show_now else "Tampilkan Detail Log ▾"
        )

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
        self._session_busy_fn = guard

    def refresh_session_state(self) -> bool:
        """Show a friendly login prompt when no usable Shopee session exists."""
        usable = self._collector_service.has_usable_session()
        self.session_hint_label.setVisible(not usable)
        self.goto_session_btn.setVisible(not usable)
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
                "Proses pengumpulan sedang berjalan. Tunggu hingga selesai atau klik Batalkan."
            )
            return False

        try:
            keyword, target_count = self.validate_inputs()
        except InvalidInputError as exc:
            self._show_validation_error(str(exc))
            return False

        if self._session_busy_fn is not None and self._session_busy_fn():
            self._show_validation_error(
                "Koneksi Shopee sedang diperiksa/diperbarui. Mohon tunggu sebentar."
            )
            return False

        if not self.refresh_session_state():
            self._show_validation_error(
                "Sesi Shopee belum tersedia. Silakan login terlebih dahulu melalui tombol 'Login Shopee'."
            )
            return False

        self.validation_error_label.setVisible(False)
        self.view_products_btn.setVisible(False)
        self._active_target = target_count
        self._close_active_dialogs_silently()

        self.start_btn.setEnabled(False)
        self.cancel_btn.setEnabled(True)
        self.keyword_input.setEnabled(False)
        self.target_spin.setEnabled(False)
        self.minus_target_btn.setEnabled(False)
        self.plus_target_btn.setEnabled(False)

        self._apply_badge("Starting", "warn")
        self.progress_heading_label.setText("Mengumpulkan produk...")
        self.current_status_label.setText(
            f"● Proses: Membuka Shopee Affiliate untuk '{keyword}'..."
        )
        self.progress_bar.setRange(0, 0)
        self.counter_label.setText(f"0 / {target_count}")
        self.elapsed_label.setText("00:00")
        self.summary_title_label.setText("Sedang Berjalan")
        self.summary_body_label.setText(
            f"Mengumpulkan hingga {target_count} produk untuk kata kunci '{keyword}'..."
        )

        self._start_monotonic = time.monotonic()
        self._elapsed_timer.start()
        self.runtime_activity_changed.emit(f"Mengumpulkan '{keyword}'", "warn")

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
        if not self.is_collecting:
            return

        self.cancel_btn.setEnabled(False)
        self._apply_badge("Cancelling", "warn")
        self.current_status_label.setText(
            "● Proses: Menghentikan pengumpulan secara aman..."
        )
        self.runtime_activity_changed.emit("Membatalkan...", "warn")

        self._close_active_dialogs_silently()
        if self._worker is not None:
            self._worker.mark_cancel_requested()
        self._collector_service.request_cancel()

    def shutdown_worker_safely(self, wait_ms: int = 3000) -> None:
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
        self.elapsed_label.setText(f"{mins:02d}:{secs:02d}")

    @Slot(str)
    def _on_worker_status(self, message: str) -> None:
        if self._badge_state[0] not in ("Cancelling", "Waiting Review", "Manual Input"):
            self._apply_badge("Running", "ok")
        self.current_status_label.setText(f"● Proses: {message}")

    @Slot(int, int, int, int)
    def _on_worker_progress(
        self,
        step_done: int,
        step_total: int,
        collected_count: int,
        target_count: int,
    ) -> None:
        self.counter_label.setText(f"{collected_count} / {target_count}")
        if step_total <= 0:
            self.progress_bar.setRange(0, 0)
        else:
            self.progress_bar.setRange(0, step_total)
            self.progress_bar.setValue(min(step_done, step_total))
            pct = int(round((min(step_done, step_total) / step_total) * 100))
            self.progress_bar.setFormat(f"{pct}%")

    @Slot(object)
    def _on_worker_review_requested(self, items_obj: object) -> None:
        if not self.is_collecting or self._badge_state[0] == "Cancelling":
            self._collector_service.submit_review_decision(False)
            return

        items: list[CollectedProductItem] = list(items_obj)  # type: ignore[arg-type]
        count = len(items)
        self._apply_badge("Waiting Review", "warn")
        self.progress_bar.setRange(0, max(1, count))
        self.progress_bar.setValue(count)
        self.progress_bar.setFormat("Menunggu Konfirmasi")
        self.current_status_label.setText(
            f"● Proses: Menunggu konfirmasi review produk ({count} produk)..."
        )
        self.runtime_activity_changed.emit("Menunggu Review", "warn")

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
        self.progress_bar.setFormat("0%")
        self.current_status_label.setText(
            f"● Proses: Mengambil affiliate link untuk {len(selected_keys)} produk..."
        )
        self.runtime_activity_changed.emit("Membuat Link", "ok")
        self._collector_service.submit_review_decision(True, selected_keys)

    @Slot()
    def _on_review_dialog_cancelled(self) -> None:
        dlg = self.active_review_dialog
        self.active_review_dialog = None
        if dlg is not None:
            dlg.deleteLater()

        self._apply_badge("Cancelling", "warn")
        self.current_status_label.setText(
            "● Proses: Review dibatalkan, menutup browser dengan aman..."
        )
        self.runtime_activity_changed.emit("Dibatalkan", "warn")
        self._collector_service.submit_review_decision(False)

    @Slot(object)
    def _on_worker_manual_link_requested(self, payload_obj: object) -> None:
        if not self.is_collecting or self._badge_state[0] == "Cancelling":
            self._collector_service.submit_manual_link_decision(None)
            return

        payload: ManualLinkPromptPayload = payload_obj  # type: ignore[assignment]
        self._apply_badge("Manual Input", "warn")
        self.current_status_label.setText(
            f"● Proses: Menunggu input manual link ({payload.index}/{payload.total})..."
        )
        self.runtime_activity_changed.emit("Input Link Manual", "warn")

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
            self.runtime_activity_changed.emit("Membuat Link", "ok")
        self._collector_service.submit_manual_link_decision(valid_link)

    @Slot()
    def _on_manual_link_cancelled(self) -> None:
        dlg = self.active_manual_link_dialog
        self.active_manual_link_dialog = None
        if dlg is not None:
            dlg.deleteLater()

        if self._badge_state[0] != "Cancelling":
            self._apply_badge("Running", "ok")
            self.runtime_activity_changed.emit("Membuat Link", "ok")
        self._collector_service.submit_manual_link_decision(None)

    @Slot(object)
    def _on_worker_finished(self, result_obj: object) -> None:
        self._close_active_dialogs_silently()
        self._stop_timer_and_restore_controls()
        result: CollectorRunResult = result_obj  # type: ignore[assignment]

        self._apply_badge("Completed", "ok")
        self.progress_heading_label.setText("Pengumpulan Selesai")
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(100)
        self.progress_bar.setFormat("100%")
        self.counter_label.setText(f"{result.collected} / {result.target}")
        self.current_status_label.setText(
            f"✔ Selesai mengumpulkan produk untuk '{result.keyword}'."
        )

        self.summary_title_label.setText("Ringkasan Hasil Collection")
        self.summary_body_label.setText(self._format_result_summary(result))
        self.view_products_btn.setVisible(result.collected > 0)

        self.runtime_activity_changed.emit("Ready", "ok")
        self.collection_data_updated.emit()

    @Slot(object)
    def _on_worker_cancelled(self, result_obj: object) -> None:
        self._close_active_dialogs_silently()
        self._stop_timer_and_restore_controls()
        result: CollectorRunResult = result_obj  # type: ignore[assignment]

        self._apply_badge("Cancelled", "warn")
        self.progress_heading_label.setText("Pengumpulan Dibatalkan")
        self.progress_bar.setRange(0, max(1, result.target))
        self.progress_bar.setValue(min(result.collected, max(1, result.target)))
        self.progress_bar.setFormat("Dibatalkan")
        self.counter_label.setText(f"{result.collected} / {result.target}")
        self.current_status_label.setText(
            f"Pengumpulan untuk '{result.keyword}' telah dibatalkan."
        )

        self.summary_title_label.setText("Ringkasan Pembatalan")
        self.summary_body_label.setText(self._format_result_summary(result))

        self.runtime_activity_changed.emit("Ready", "ok")
        self.collection_data_updated.emit()

    @Slot(str)
    def _on_worker_failed(self, error_message: str) -> None:
        self._close_active_dialogs_silently()
        self._stop_timer_and_restore_controls()
        safe_err = sanitize_gui_log_text(error_message)

        self._apply_badge("Failed", "err")
        self.progress_heading_label.setText("Pengumpulan Terhenti")
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("Terhenti")
        self.current_status_label.setText("Proses berhenti karena kendala operasional.")

        self.summary_title_label.setText("Keterangan Kendala")
        self.summary_body_label.setText(safe_err)

        self.runtime_activity_changed.emit("Kendala", "err")
        self.collection_data_updated.emit()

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
        self.minus_target_btn.setEnabled(True)
        self.plus_target_btn.setEnabled(True)

    @staticmethod
    def _format_result_summary(res: CollectorRunResult) -> str:
        lines = [
            f"Kata Kunci: {res.keyword}   •   Produk Terkumpul: {res.collected} / {res.target}   •   Status: {res.review_status}",
            f"Screenshot Tersimpan: {res.screenshots_saved}   •   Link Affiliate Berhasil: {res.links_verified}",
        ]
        if res.deselected_count > 0:
            lines.append(
                f"Pilihan Review: {res.selected_for_links} disetujui   •   {res.deselected_count} dilewati"
            )
        if res.links_unavailable > 0 or res.duplicates_skipped > 0:
            lines.append(
                f"Tanpa Link: {res.links_unavailable}   •   Duplikat Dilewati: {res.duplicates_skipped}"
            )
        if res.google_sync is not None:
            gs = res.google_sync
            lines.append(
                f"Google Sync: {gs.drive_uploaded} screenshot ke Drive, {gs.sheets_written} baris ke Sheets"
            )
        elif res.google_sync_note:
            lines.append(f"Google Sync: {res.google_sync_note}")
        return "\n".join(lines)

    @Slot(str, str, str)
    def append_log_entry(self, timestamp: str, level: str, message: str) -> None:
        safe_line = f"{timestamp}  [{level:<7}]  {sanitize_gui_log_text(message)}"
        self.log_view.appendPlainText(safe_line)
        scrollbar = self.log_view.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    @Slot()
    def clear_display_log(self) -> None:
        self.log_view.clear()
