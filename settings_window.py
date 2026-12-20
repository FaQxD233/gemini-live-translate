"""Settings dialog (port of SettingsView.swift, MVP subset)."""
from __future__ import annotations

import asyncio
import inspect
import json
import threading

import websockets
from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSlider,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from gemini_client import GEMINI_WS_PATH, build_setup
from i18n import tr
from settings import (
    DEFAULT_API_BASE,
    DEFAULT_GEMINI_MODEL,
    KNOWN_TRANSLATE_MODELS,
    LANGUAGES,
    AppSettings,
    normalize_api_base,
)
from theme import (
    ACCENT,
    ACCENT_BRIGHT as ACCENT_HOVER,
    ACCENT_PRESSED,
    ACCENT_TEXT,
    COLOR_ERROR,
    COLOR_SUCCESS,
    FONT_FAMILY_QSS,
    RADIUS_CARD_SETTINGS,
    RADIUS_INPUT,
    SETTINGS_BG,
    SETTINGS_CARD_BG,
    SETTINGS_CARD_BORDER,
    SETTINGS_INPUT_BORDER,
    SETTINGS_TEXT_PRIMARY,
    SETTINGS_TEXT_SECONDARY,
)
from wasapi_process_loopback import get_process_loopback_capability

# Global QSS applied to the dialog so all child widgets share the same theme.
DIALOG_QSS = f"""
QDialog {{
    background-color: {SETTINGS_BG};
    font-family: {FONT_FAMILY_QSS};
}}
QLabel {{
    color: {SETTINGS_TEXT_PRIMARY};
    font-size: 13px;
}}
QLabel#sectionTitle {{
    color: {ACCENT};
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 1px;
    padding: 2px 0 6px 0;
}}
QFrame#card {{
    background: {SETTINGS_CARD_BG};
    border: 1px solid {SETTINGS_CARD_BORDER};
    border-radius: {RADIUS_CARD_SETTINGS}px;
}}
QLineEdit, QComboBox, QTextEdit {{
    background: {SETTINGS_CARD_BG};
    color: {SETTINGS_TEXT_PRIMARY};
    border: 1px solid {SETTINGS_INPUT_BORDER};
    border-radius: {RADIUS_INPUT}px;
    padding: 6px 10px;
    selection-background-color: {ACCENT};
    selection-color: {ACCENT_TEXT};
    font-size: 13px;
}}
QLineEdit:focus, QComboBox:focus, QTextEdit:focus {{
    border: 1px solid {ACCENT};
}}
QComboBox::drop-down {{
    border: none;
    width: 22px;
}}
QComboBox::down-arrow {{
    image: none;
    width: 0; height: 0;
    border-left: 4px solid transparent;
    border-right: 4px solid transparent;
    border-top: 5px solid {SETTINGS_TEXT_SECONDARY};
    margin-right: 8px;
}}
QComboBox QAbstractItemView {{
    background: {SETTINGS_CARD_BG};
    color: {SETTINGS_TEXT_PRIMARY};
    border: 1px solid {SETTINGS_INPUT_BORDER};
    border-radius: 6px;
    selection-background-color: {ACCENT};
    selection-color: {ACCENT_TEXT};
    outline: none;
    padding: 4px;
}}
QCheckBox {{
    spacing: 8px;
    color: {SETTINGS_TEXT_PRIMARY};
    font-size: 13px;
}}
QCheckBox::indicator {{
    width: 16px; height: 16px;
    border: 1px solid #C3C8D2;
    border-radius: 4px;
    background: {SETTINGS_CARD_BG};
}}
QCheckBox::indicator:hover {{
    border: 1px solid {ACCENT};
}}
QCheckBox::indicator:checked {{
    background: {ACCENT};
    border: 1px solid {ACCENT};
    image: none;
}}
QSlider::groove:horizontal {{
    height: 6px;
    background: {SETTINGS_CARD_BORDER};
    border-radius: 3px;
}}
QSlider::sub-page:horizontal {{
    background: {ACCENT};
    border-radius: 3px;
}}
QSlider::handle:horizontal {{
    background: {SETTINGS_CARD_BG};
    border: 2px solid {ACCENT};
    width: 14px;
    height: 14px;
    margin: -5px 0;
    border-radius: 9px;
}}
QSlider::handle:horizontal:hover {{
    background: {ACCENT_HOVER};
    border: 2px solid {ACCENT_HOVER};
}}
QPushButton {{
    background: {SETTINGS_CARD_BG};
    color: {SETTINGS_TEXT_PRIMARY};
    border: 1px solid {SETTINGS_INPUT_BORDER};
    border-radius: {RADIUS_INPUT}px;
    padding: 7px 16px;
    font-size: 13px;
    font-weight: 500;
}}
QPushButton:hover {{
    border: 1px solid {ACCENT};
    color: {ACCENT};
}}
QPushButton:pressed {{
    background: #EEF0F4;
    padding: 8px 16px 6px 16px;
}}
QPushButton#primary {{
    background: {ACCENT};
    border: 1px solid {ACCENT};
    color: white;
    font-weight: 600;
}}
QPushButton#primary:hover {{
    background: {ACCENT_HOVER};
    border: 1px solid {ACCENT_HOVER};
    color: white;
}}
QPushButton#primary:pressed {{
    background: {ACCENT_PRESSED};
    border: 1px solid {ACCENT_PRESSED};
    padding: 8px 16px 6px 16px;
}}
QPushButton#testBtn {{
    background: {SETTINGS_CARD_BG};
    border: 1px solid {ACCENT};
    color: {ACCENT};
    font-weight: 600;
}}
QPushButton#testBtn:hover {{
    background: {ACCENT};
    color: white;
}}
QPushButton#testBtn:disabled {{
    color: #9AA0AB;
    border-color: {SETTINGS_INPUT_BORDER};
}}
QLabel#testResultOk   {{ color: {COLOR_SUCCESS}; font-size: 12px; }}
QLabel#testResultFail {{ color: {COLOR_ERROR}; font-size: 12px; }}
QScrollArea {{
    background: transparent;
    border: none;
}}
QScrollArea > QWidget > QWidget {{
    background: transparent;
}}
"""

WEBSOCKETS_SUPPORTS_PROXY = "proxy" in inspect.signature(websockets.connect).parameters


def _build_ws_url(api_base: str, api_key: str) -> str:
    """Mirror GeminiClient._build_ws_url for the connection test."""
    base = normalize_api_base(api_base)
    if base.startswith("https://"):
        ws = "wss://" + base[len("https://"):]
    elif base.startswith("http://"):
        ws = "ws://" + base[len("http://"):]
    else:
        ws = base
    return f"{ws}{GEMINI_WS_PATH}?key={api_key}"


async def _do_test_connection(api_key: str, api_base: str, model: str) -> tuple[bool, str]:
    """Open a one-shot Gemini Live setup handshake and report whether it
    succeeded. Runs inside the worker thread's event loop."""
    url = _build_ws_url(api_base, api_key)
    # Same payload builder as the live session, so a passing test means the
    # real setup is accepted too.
    setup = build_setup(model or DEFAULT_GEMINI_MODEL, "en", False)
    connect_kwargs = {
        "max_size": 2 ** 22,
        "open_timeout": 8,
        "close_timeout": 2,
    }
    if WEBSOCKETS_SUPPORTS_PROXY:
        connect_kwargs["proxy"] = True
    async with websockets.connect(url, **connect_kwargs) as ws_conn:
        await ws_conn.send(json.dumps({"setup": setup}))
        deadline = asyncio.get_running_loop().time() + 8.0
        while True:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                return False, "Setup timed out"
            try:
                raw = await asyncio.wait_for(ws_conn.recv(), timeout=remaining)
            except asyncio.TimeoutError:
                return False, "Setup timed out"
            try:
                root = json.loads(raw)
            except Exception:
                return False, "Invalid response"
            if not isinstance(root, dict):
                continue
            err = root.get("error")
            if isinstance(err, dict):
                return False, err.get("message", "Unknown error")
            if "setupComplete" in root:
                return True, "OK"
            go_away = root.get("goAway")
            if isinstance(go_away, dict):
                return False, go_away.get("reason", "Server asked client to leave")


def _run_test(api_key: str, api_base: str, model: str) -> tuple[bool, str]:
    try:
        return asyncio.run(_do_test_connection(api_key, api_base, model))
    except websockets.InvalidStatusCode as e:
        return False, f"HTTP {e.status_code}"
    except Exception as e:
        return False, str(e)


class _ConnectionTester(QObject):
    """Runs the connection test off the UI thread and emits the result.

    Lives as a child of the dialog so its signal is delivered on the GUI
    thread via Qt's queued connections.
    """
    result = Signal(bool, str)

    def run(self, api_key: str, api_base: str, model: str) -> None:
        threading.Thread(
            target=self._worker,
            args=(api_key, api_base, model),
            daemon=True,
        ).start()

    def _worker(self, api_key: str, api_base: str, model: str) -> None:
        ok, msg = _run_test(api_key, api_base, model)
        self.result.emit(ok, msg)


class SettingsDialog(QDialog):
    def __init__(self, settings: AppSettings, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("settings.title"))
        self.setMinimumWidth(520)
        self._settings = settings
        self._process_loopback_capability = get_process_loopback_capability()

        # UI-7: connection tester (child of dialog → signal delivered on GUI thread)
        self._tester = _ConnectionTester(self)
        self._tester.result.connect(self._on_test_result)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 20, 20, 20)
        outer.setSpacing(12)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll_content = QWidget()
        scroll.setWidget(scroll_content)
        content = QVBoxLayout(scroll_content)
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(12)

        # ---------- Header ----------
        title = QLabel(tr("settings.title"))
        title.setStyleSheet(
            f"font-size: 18px; font-weight: 700; color: {SETTINGS_TEXT_PRIMARY}; padding: 0 0 4px 0;"
        )
        content.addWidget(title)
        subtitle = QLabel(tr("settings.subtitle"))
        subtitle.setStyleSheet(f"color: {SETTINGS_TEXT_SECONDARY}; font-size: 11px;")
        content.addWidget(subtitle)

        # ---------- Connection card ----------
        content.addWidget(self._section_title(tr("settings.section.connection")))
        conn_card, conn_form = self._make_card()
        self.api_key_edit = QLineEdit(settings.api_key)
        self.api_key_edit.setEchoMode(QLineEdit.Password)
        self.api_key_edit.setPlaceholderText(tr("settings.api_key_placeholder"))
        key_row = QHBoxLayout()
        key_row.setContentsMargins(0, 0, 0, 0)
        key_row.addWidget(self.api_key_edit, 1)
        self.show_key_btn = QPushButton(tr("settings.show"))
        self.show_key_btn.setCheckable(True)
        self.show_key_btn.setFixedWidth(72)
        self.show_key_btn.toggled.connect(self._toggle_key_visibility)
        key_row.addWidget(self.show_key_btn)
        conn_form.addRow(tr("settings.api_key"), self._wrap(key_row))

        # Optional: override the API base URL for a self-hosted proxy or a
        # regional mirror. Empty falls back to the Google official endpoint.
        self.api_base_edit = QLineEdit(settings.api_base)
        self.api_base_edit.setPlaceholderText(DEFAULT_API_BASE)
        conn_form.addRow(tr("settings.api_base"), self.api_base_edit)

        self.lang_combo = QComboBox()
        for code, name in LANGUAGES:
            self.lang_combo.addItem(name, code)
        idx = self.lang_combo.findData(settings.target_language)
        if idx >= 0:
            self.lang_combo.setCurrentIndex(idx)
        conn_form.addRow(tr("settings.translate_to"), self.lang_combo)

        # UI-7: Test Connection button + result label.
        self.test_btn = QPushButton(tr("settings.test_connection"))
        self.test_btn.setObjectName("testBtn")
        self.test_btn.setCursor(Qt.PointingHandCursor)
        self.test_btn.clicked.connect(self._on_test_connection)
        self.test_result_label = QLabel()
        self.test_result_label.setObjectName("testResultOk")
        test_row = QHBoxLayout()
        test_row.setContentsMargins(0, 0, 0, 0)
        test_row.addWidget(self.test_btn)
        test_row.addWidget(self.test_result_label, 1)
        conn_form.addRow("", self._wrap(test_row))
        content.addWidget(conn_card)

        # ---------- Audio card ----------
        content.addWidget(self._section_title(tr("settings.section.audio")))
        audio_card, audio_form = self._make_card()
        self.source_combo = QComboBox()
        self.source_combo.addItem(tr("settings.source_system"), "system")
        self.source_combo.addItem(tr("settings.source_mic"), "mic")
        idx = self.source_combo.findData(settings.audio_source)
        if idx >= 0:
            self.source_combo.setCurrentIndex(idx)
        audio_form.addRow(tr("settings.audio_source"), self.source_combo)

        self.volume_slider, self.volume_label = self._make_slider(
            int(settings.playback_volume * 100), lambda v: f"{v}%"
        )
        audio_form.addRow(tr("settings.playback_volume"), self._wrap_slider(self.volume_slider, self.volume_label))

        self.echo_check = QCheckBox(tr("settings.echo"))
        self.echo_check.setChecked(settings.echo_target_language)
        audio_form.addRow("", self.echo_check)
        self.source_combo.currentIndexChanged.connect(self._sync_echo_hint)
        self._sync_echo_hint()
        content.addWidget(audio_card)

        # ---------- Appearance card ----------
        content.addWidget(self._section_title(tr("settings.section.appearance")))
        app_card, app_form = self._make_card()
        self.font_slider, self.font_label = self._make_slider(
            settings.font_size, lambda v: f"{v} pt"
        )
        self.font_slider.setRange(14, 60)
        app_form.addRow(tr("settings.font_size"), self._wrap_slider(self.font_slider, self.font_label))

        self.opacity_slider, self.opacity_label = self._make_slider(
            int(settings.bg_opacity * 100), lambda v: f"{v}%"
        )
        self.opacity_slider.setRange(20, 95)
        app_form.addRow(tr("settings.bg_opacity"), self._wrap_slider(self.opacity_slider, self.opacity_label))

        self.show_original_check = QCheckBox(tr("settings.show_original"))
        self.show_original_check.setChecked(settings.show_original)
        app_form.addRow("", self.show_original_check)

        self.show_latest_check = QCheckBox(tr("settings.show_latest_sentences"))
        self.show_latest_check.setChecked(settings.show_latest_sentences)
        app_form.addRow("", self.show_latest_check)
        self.latest_count_combo = QComboBox()
        for n in range(1, 11):
            self.latest_count_combo.addItem(str(n), n)
        idx = self.latest_count_combo.findData(settings.latest_sentence_count)
        if idx >= 0:
            self.latest_count_combo.setCurrentIndex(idx)
        self.latest_count_combo.setEnabled(settings.show_latest_sentences)
        self.show_latest_check.toggled.connect(self.latest_count_combo.setEnabled)
        app_form.addRow(tr("settings.latest_sentence_count"), self.latest_count_combo)
        content.addWidget(app_card)

        # ---------- Advanced card ----------
        content.addWidget(self._section_title(tr("settings.section.advanced")))
        adv_card, adv_form = self._make_card()
        # Editable: pick a known Live Translate model or type any model ID.
        self.model_combo = QComboBox()
        self.model_combo.setEditable(True)
        self.model_combo.setInsertPolicy(QComboBox.NoInsert)
        self.model_combo.addItems(list(KNOWN_TRANSLATE_MODELS))
        self.model_combo.setCurrentText(settings.gemini_model)
        self.model_combo.lineEdit().setPlaceholderText(DEFAULT_GEMINI_MODEL)
        self.model_combo.setToolTip(tr("settings.model_hint"))
        adv_form.addRow(tr("settings.model_id"), self.model_combo)
        self.prompt_edit = QTextEdit()
        self.prompt_edit.setPlainText(settings.system_prompt)
        self.prompt_edit.setMaximumHeight(90)
        self.prompt_edit.setPlaceholderText(tr("settings.prompt_placeholder"))
        adv_form.addRow(tr("settings.system_prompt"), self.prompt_edit)
        content.addWidget(adv_card)

        content.addStretch(1)
        outer.addWidget(scroll, 1)

        # ---------- Buttons ----------
        btns = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        btns.button(QDialogButtonBox.Save).setObjectName("primary")
        btns.button(QDialogButtonBox.Save).setText(tr("settings.save"))
        btns.button(QDialogButtonBox.Cancel).setText(tr("settings.cancel"))
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        outer.addWidget(btns)

        self.setStyleSheet(DIALOG_QSS)
        self._fit_to_screen()

    # ---------- helpers ----------

    def _section_title(self, text: str, icon: str = "") -> QLabel:
        lbl = QLabel(f"{icon}  {text}" if icon else text)
        lbl.setObjectName("sectionTitle")
        return lbl

    def _make_card(self) -> tuple[QFrame, QFormLayout]:
        card = QFrame()
        card.setObjectName("card")
        # Design polish: subtle elevation on each card.
        shadow = QGraphicsDropShadowEffect(card)
        shadow.setBlurRadius(18)
        shadow.setColor(QColor(0, 0, 0, 28))
        shadow.setOffset(0, 2)
        card.setGraphicsEffect(shadow)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 12, 16, 12)
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(10)
        form.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(form)
        return card, form

    def _fit_to_screen(self) -> None:
        screen = self.screen() or QGuiApplication.primaryScreen()
        if screen is None:
            return
        available = screen.availableGeometry()
        self.resize(min(620, available.width() - 80), min(760, available.height() - 80))

    def _make_slider(self, value: int, fmt) -> tuple[QSlider, QLabel]:
        s = QSlider(Qt.Horizontal)
        s.setRange(0, 100)
        s.setValue(value)
        lbl = QLabel(fmt(value))
        lbl.setMinimumWidth(48)
        lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        s.valueChanged.connect(lambda v: lbl.setText(fmt(v)))
        return s, lbl

    def _wrap(self, layout: QHBoxLayout) -> QWidget:
        w = QWidget()
        w.setLayout(layout)
        layout.setContentsMargins(0, 0, 0, 0)
        return w

    def _wrap_slider(self, slider: QSlider, label: QLabel) -> QWidget:
        h = QHBoxLayout()
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(slider, 1)
        h.addWidget(label)
        w = QWidget()
        w.setLayout(h)
        return w

    def _toggle_key_visibility(self, checked: bool) -> None:
        self.api_key_edit.setEchoMode(QLineEdit.Normal if checked else QLineEdit.Password)
        self.show_key_btn.setText(tr("settings.hide") if checked else tr("settings.show"))

    def _sync_echo_hint(self) -> None:
        uses_system_loopback = self.source_combo.currentData() == "system"
        native_available = self._process_loopback_capability.available
        self.echo_check.setEnabled(not uses_system_loopback or native_available)
        if not uses_system_loopback:
            tooltip = ""
        elif native_available:
            tooltip = tr("settings.echo_system_exclusion")
        else:
            tooltip = tr("settings.echo_system_unavailable")
        self.echo_check.setToolTip(tooltip)

    # ---------- UI-7: connection test ----------

    def _on_test_connection(self) -> None:
        api_key = self.api_key_edit.text().strip()
        if not api_key:
            self._show_test_result(False, "API key is empty")
            return
        api_base = self.api_base_edit.text().strip() or DEFAULT_API_BASE
        model = self._model_id()
        self.test_btn.setEnabled(False)
        self.test_btn.setText(tr("settings.testing"))
        self.test_result_label.setText("")
        self.test_result_label.setObjectName("testResultOk")
        self._tester.run(api_key, api_base, model)

    def _on_test_result(self, ok: bool, message: str) -> None:
        self.test_btn.setEnabled(True)
        self.test_btn.setText(tr("settings.test_connection"))
        self._show_test_result(ok, message)

    def _show_test_result(self, ok: bool, message: str) -> None:
        if ok:
            self.test_result_label.setObjectName("testResultOk")
            self.test_result_label.setText(tr("settings.test_success"))
        else:
            self.test_result_label.setObjectName("testResultFail")
            self.test_result_label.setText(tr("settings.test_failed", error=message))
        # Re-apply QSS for the objectName-based color to take effect.
        self.test_result_label.style().unpolish(self.test_result_label)
        self.test_result_label.style().polish(self.test_result_label)

    def apply_to(self, settings: AppSettings) -> None:
        settings.api_key = self.api_key_edit.text().strip()
        # Empty api_base → use official Google endpoint (handled by client).
        settings.api_base = normalize_api_base(self.api_base_edit.text())
        settings.target_language = self.lang_combo.currentData() or "zh-CN"
        settings.audio_source = self.source_combo.currentData() or "system"
        settings.font_size = self.font_slider.value()
        settings.bg_opacity = self.opacity_slider.value() / 100.0
        settings.playback_volume = self.volume_slider.value() / 100.0
        settings.echo_target_language = self.echo_check.isChecked()
        settings.system_prompt = self.prompt_edit.toPlainText().strip()
        settings.show_original = self.show_original_check.isChecked()
        settings.show_latest_sentences = self.show_latest_check.isChecked()
        settings.latest_sentence_count = self.latest_count_combo.currentData() or 1
        settings.gemini_model = self._model_id()

    def _model_id(self) -> str:
        return self.model_combo.currentText().strip() or DEFAULT_GEMINI_MODEL
