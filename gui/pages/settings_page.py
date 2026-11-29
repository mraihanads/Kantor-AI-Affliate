"""Minimalist 'Pengaturan' page exposing only essential user-friendly preferences."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import Qt, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from gui.log_bridge import sanitize_gui_log_text
from gui.theme import ThemeMode, ToggleSwitch, format_pill_stylesheet
from integrations.google_auth import sanitize_google_error
from services.config_service import ConfigService
from services.google_service import GoogleService
from services.session_service import SessionService
from utils.exceptions import InvalidInputError


def _sanitize_settings_text(raw: object) -> str:
    return sanitize_gui_log_text(sanitize_google_error(raw))


class SettingsPage(QWidget):
    """Minimalist 'Pengaturan' page matching the Modern Minimalist Dashboard reference."""

    navigate_requested = Signal(str)
    theme_change_requested = Signal(str)
    settings_saved = Signal()

    def __init__(
        self,
        config_service: ConfigService,
        session_service: SessionService,
        google_service: GoogleService,
        theme_mode: ThemeMode = "dark",
        collector_busy_fn: Callable[[], bool] | None = None,
        folder_opener: Callable[[Path], bool] | None = None,
        confirm_fn: Callable[[str, str], bool] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._config_service = config_service
        self._session_service = session_service
        self._google_service = google_service
        self._theme_mode: ThemeMode = theme_mode
        self._collector_busy_fn = collector_busy_fn
        self._folder_opener = folder_opener or self._default_open_folder
        self._confirm_fn = confirm_fn

        self._loading_form = False
        self._dirty = False
        self._badge_state: tuple[str, str] = ("Tersimpan", "ok")
        self._feedback_variant = "neutral"

        self._build_ui()
        self.load_from_config()

    @property
    def has_unsaved_changes(self) -> bool:
        return self._dirty

    @property
    def is_maintenance_busy(self) -> bool:
        return False

    def _default_open_folder(self, directory: Path) -> bool:
        return bool(QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory))))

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
        center_wrap.setMaximumWidth(740)
        root = QVBoxLayout(center_wrap)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(16)

        body_row.addWidget(center_wrap, stretch=1)
        body_row.addStretch(1)

        card = QFrame()
        card.setProperty("card", True)
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(24, 22, 24, 24)
        card_layout.setSpacing(14)

        head_row = QHBoxLayout()
        head_title = QLabel("Preferensi Utama")
        head_title.setProperty("role", "sectionTitle")
        self.status_badge = QLabel("Tersimpan")
        head_row.addWidget(head_title)
        head_row.addStretch(1)
        head_row.addWidget(self.status_badge)
        card_layout.addLayout(head_row)

        # 1. Auto Sync ke Google Sheets & Drive
        self.auto_sync_google_checkbox = ToggleSwitch(theme_mode=self._theme_mode)
        self.auto_sync_google_checkbox.toggled.connect(self._mark_dirty)
        card_layout.addWidget(
            self._make_toggle_row(
                "Auto Sync ke Google Sheets & Drive",
                "Unggah screenshot ke Google Drive dan catat data produk ke Spreadsheet secara otomatis setelah selesai collect.",
                self.auto_sync_google_checkbox,
            )
        )

        # 2. Hapus Screenshot Lokal Setelah Upload
        self.cleanup_screenshots_checkbox = ToggleSwitch(theme_mode=self._theme_mode)
        self.cleanup_screenshots_checkbox.toggled.connect(self._mark_dirty)
        card_layout.addWidget(
            self._make_toggle_row(
                "Hapus Screenshot Lokal Setelah Upload ke Google Drive",
                "Hemat ruang disk komputer dengan membersihkan gambar lokal hanya setelah terverifikasi aman di Google Drive.",
                self.cleanup_screenshots_checkbox,
            )
        )

        # 3. Mode Tampilan Gelap (Dark Theme)
        self.dark_mode_toggle = ToggleSwitch(theme_mode=self._theme_mode)
        self.dark_mode_toggle.toggled.connect(self._mark_dirty)
        card_layout.addWidget(
            self._make_toggle_row(
                "Tampilan Mode Gelap (Dark Theme)",
                "Gunakan warna gelap modern yang nyaman di mata.",
                self.dark_mode_toggle,
            )
        )

        # 4. Default Target Produk
        target_row_frame = QFrame()
        target_row_frame.setProperty("cardAlt", True)
        target_row_layout = QHBoxLayout(target_row_frame)
        target_row_layout.setContentsMargins(16, 14, 16, 14)
        target_row_layout.setSpacing(12)

        target_txt_col = QVBoxLayout()
        target_txt_col.setSpacing(2)
        t_lbl = QLabel("Target Jumlah Produk Default")
        t_lbl.setStyleSheet("font-size: 13px; font-weight: 700;")
        t_sub = QLabel("Angka awal target produk saat membuka halaman Collect Produk.")
        t_sub.setProperty("role", "mutedText")
        t_sub.setWordWrap(True)
        target_txt_col.addWidget(t_lbl)
        target_txt_col.addWidget(t_sub)

        self.default_target_spin = QSpinBox()
        self.default_target_spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.UpDownArrows)
        self.default_target_spin.setRange(1, 500)
        self.default_target_spin.setFixedWidth(96)
        self.default_target_spin.valueChanged.connect(self._mark_dirty)

        target_row_layout.addLayout(target_txt_col, stretch=1)
        target_row_layout.addWidget(self.default_target_spin)
        card_layout.addWidget(target_row_frame)

        # 5. Lokasi Penyimpanan Data
        loc_label = QLabel("Lokasi Penyimpanan Data")
        loc_label.setProperty("role", "cardLabel")
        card_layout.addWidget(loc_label)

        loc_row = QHBoxLayout()
        loc_row.setSpacing(8)
        self.user_data_path_value = QLineEdit()
        self.user_data_path_value.setReadOnly(True)
        self.user_data_path_value.setMinimumHeight(40)

        self.open_data_folder_btn = QPushButton("📁  Buka Folder")
        self.open_data_folder_btn.setProperty("variant", "secondary")
        self.open_data_folder_btn.setMinimumHeight(40)
        self.open_data_folder_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open_data_folder_btn.clicked.connect(self.open_user_data_folder)

        loc_row.addWidget(self.user_data_path_value, stretch=1)
        loc_row.addWidget(self.open_data_folder_btn)
        card_layout.addLayout(loc_row)

        self.feedback_label = QLabel("")
        self.feedback_label.setWordWrap(True)
        self.feedback_label.setVisible(False)
        card_layout.addWidget(self.feedback_label)

        card_layout.addSpacing(4)

        # 6. Action Buttons (Simpan Pengaturan + Reset)
        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)

        self.save_btn = QPushButton("Simpan Pengaturan")
        self.save_btn.setProperty("variant", "primary")
        self.save_btn.setMinimumHeight(44)
        self.save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.save_btn.clicked.connect(lambda _c=False: self.save_settings())

        self.reset_changes_btn = QPushButton("Kembalikan")
        self.reset_changes_btn.setProperty("variant", "secondary")
        self.reset_changes_btn.setMinimumHeight(44)
        self.reset_changes_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reset_changes_btn.setEnabled(False)
        self.reset_changes_btn.setVisible(False)
        self.reset_changes_btn.clicked.connect(self.reset_unsaved_changes)

        btn_row.addWidget(self.save_btn, stretch=4)
        btn_row.addWidget(self.reset_changes_btn, stretch=1)
        card_layout.addLayout(btn_row)

        root.addWidget(card)
        root.addStretch(1)

        self._apply_badge("Tersimpan", "ok")

    @staticmethod
    def _make_toggle_row(
        title: str,
        description: str,
        toggle_widget: ToggleSwitch,
    ) -> QFrame:
        frame = QFrame()
        frame.setProperty("cardAlt", True)
        row = QHBoxLayout(frame)
        row.setContentsMargins(16, 14, 16, 14)
        row.setSpacing(14)

        txt_col = QVBoxLayout()
        txt_col.setSpacing(2)
        lbl = QLabel(title)
        lbl.setStyleSheet("font-size: 13px; font-weight: 700;")
        sub = QLabel(description)
        sub.setProperty("role", "mutedText")
        sub.setWordWrap(True)
        txt_col.addWidget(lbl)
        txt_col.addWidget(sub)

        row.addLayout(txt_col, stretch=1)
        row.addWidget(toggle_widget, alignment=Qt.AlignmentFlag.AlignVCenter)
        return frame

    def _apply_badge(self, text: str, variant: str) -> None:
        self._badge_state = (text, variant)
        self.status_badge.setText(text)
        self.status_badge.setStyleSheet(
            format_pill_stylesheet(variant, self._theme_mode)
        )

    def _set_feedback(self, message: str, variant: str = "ok") -> None:
        self._feedback_variant = variant
        if not message:
            self.feedback_label.setText("")
            self.feedback_label.setVisible(False)
            return
        self.feedback_label.setText(_sanitize_settings_text(message))
        self.feedback_label.setStyleSheet(
            format_pill_stylesheet(variant, self._theme_mode)
        )
        self.feedback_label.setVisible(True)

    def set_theme_mode(self, mode: ThemeMode) -> None:
        self._theme_mode = mode
        for sw in (
            self.auto_sync_google_checkbox,
            self.cleanup_screenshots_checkbox,
            self.dark_mode_toggle,
        ):
            sw.set_theme_mode(mode)
        lbl, var = self._badge_state
        self._apply_badge(lbl, var)
        self._set_feedback(self.feedback_label.text(), self._feedback_variant)

    def sync_theme_selection(self, mode: ThemeMode) -> None:
        was_loading = self._loading_form
        self._loading_form = True
        try:
            self.dark_mode_toggle.setChecked(mode == "dark")
        finally:
            self._loading_form = was_loading

    @Slot()
    def _mark_dirty(self) -> None:
        if self._loading_form:
            return
        self._dirty = True
        self._apply_badge("Belum Disimpan", "warn")
        self.reset_changes_btn.setEnabled(True)
        self.reset_changes_btn.setVisible(True)

    def refresh_from_services(self) -> None:
        if not self._dirty:
            self.load_from_config()
        else:
            self.user_data_path_value.setText(str(self._config_service.user_data_dir))

    def load_from_config(self) -> None:
        cfg = self._config_service.get_config()
        self._loading_form = True
        try:
            self.user_data_path_value.setText(str(self._config_service.user_data_dir))
            self.default_target_spin.setMaximum(max(1, cfg.max_products_per_keyword))
            self.default_target_spin.setValue(cfg.default_target_products)
            self.auto_sync_google_checkbox.setChecked(cfg.auto_sync_google)
            self.cleanup_screenshots_checkbox.setChecked(cfg.cleanup_local_screenshots)
            self.dark_mode_toggle.setChecked(cfg.theme_mode == "dark")
        finally:
            self._loading_form = False

        self._dirty = False
        self.reset_changes_btn.setEnabled(False)
        self.reset_changes_btn.setVisible(False)
        self._apply_badge("Tersimpan", "ok")

    def collect_form_payload(self) -> dict[str, Any]:
        return {
            "default_target_products": int(self.default_target_spin.value()),
            "theme_mode": "dark" if self.dark_mode_toggle.isChecked() else "light",
            "auto_sync_google": bool(self.auto_sync_google_checkbox.isChecked()),
            "cleanup_local_screenshots": bool(
                self.cleanup_screenshots_checkbox.isChecked()
            ),
        }

    @Slot()
    def save_settings(self, **overrides: Any) -> bool:
        if self._collector_busy_fn is not None and self._collector_busy_fn():
            self._set_feedback(
                "Proses Collect Produk sedang berjalan. Tunggu hingga selesai sebelum menyimpan pengaturan.",
                "warn",
            )
            return False

        payload = self.collect_form_payload()
        payload.update(overrides)

        try:
            updated_cfg = self._config_service.update_settings(**payload)
        except InvalidInputError as exc:
            safe = _sanitize_settings_text(exc)
            self._apply_badge("Input Tidak Valid", "err")
            self._set_feedback(safe, "err")
            return False
        except OSError:
            self._apply_badge("Gagal Menyimpan", "err")
            self._set_feedback(
                "Gagal menyimpan pengaturan ke disk lokal (akses ditolak atau ruang penuh).",
                "err",
            )
            return False
        except Exception as exc:  # noqa: BLE001
            safe = _sanitize_settings_text(exc)
            self._apply_badge("Gagal Menyimpan", "err")
            self._set_feedback(f"Gagal menyimpan pengaturan: {safe}", "err")
            return False

        self.load_from_config()
        if updated_cfg.theme_mode != self._theme_mode:
            self.theme_change_requested.emit(updated_cfg.theme_mode)
        self._set_feedback("✔ Pengaturan berhasil disimpan.", "ok")
        self.settings_saved.emit()
        return True

    @Slot()
    def reset_unsaved_changes(self) -> None:
        self.load_from_config()
        self._set_feedback(
            "Perubahan dikembalikan ke pengaturan tersimpan.", "neutral"
        )

    def _open_directory_safely(self, target_dir: Path, label: str) -> bool:
        try:
            resolved = Path(target_dir).resolve()
            resolved.mkdir(parents=True, exist_ok=True)
        except OSError:
            self._set_feedback(
                f"Direktori {label} tidak dapat diakses pada sistem berkas lokal.",
                "err",
            )
            return False

        try:
            opened = bool(self._folder_opener(resolved))
        except Exception as exc:  # noqa: BLE001
            self._set_feedback(
                f"Gagal membuka {label}: {_sanitize_settings_text(exc)}",
                "err",
            )
            return False

        if opened:
            self._set_feedback(f"Membuka {label} di File Explorer.", "ok")
        else:
            self._set_feedback(f"Sistem gagal membuka {label}.", "warn")
        return opened

    @Slot()
    def open_user_data_folder(self) -> bool:
        return self._open_directory_safely(
            self._config_service.user_data_dir, "Folder Data Aplikasi"
        )

    @Slot()
    def open_database_folder(self) -> bool:
        return self._open_directory_safely(
            self._config_service.get_config().db_path.parent, "Folder Database"
        )

    @Slot()
    def open_screenshot_folder(self) -> bool:
        return self._open_directory_safely(
            self._config_service.get_config().screenshot_dir, "Folder Screenshot"
        )

    @Slot()
    def open_log_folder(self) -> bool:
        return self._open_directory_safely(
            self._config_service.get_config().log_dir, "Folder Log"
        )

    def shutdown_worker_safely(self, wait_ms: int = 1500) -> None:
        _ = wait_ms
