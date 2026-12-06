"""System tray icon and settings window (PyQt6)."""
import signal

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QAction, QIcon
from PyQt6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                             QFormLayout, QHBoxLayout, QLabel, QMenu, QPushButton, QSlider,
                             QSpinBox, QSystemTrayIcon, QVBoxLayout, QWidget)

from . import audio, desktop
from .controller import Controller
from .i18n import _


def _slider_row(lo, hi, step, value, suffix, on_change) -> QWidget:
    w = QWidget()
    lay = QHBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    sl = QSlider(Qt.Orientation.Horizontal)
    sl.setRange(lo, hi)
    sl.setSingleStep(step)
    sl.setPageStep(step * 4)
    sp = QSpinBox()
    sp.setRange(lo, hi)
    sp.setSingleStep(step)
    sp.setSuffix(suffix)
    sl.setValue(value)
    sp.setValue(value)
    sl.valueChanged.connect(sp.setValue)
    sp.valueChanged.connect(sl.setValue)
    sp.valueChanged.connect(on_change)
    lay.addWidget(sl, 1)
    lay.addWidget(sp)
    return w


class SettingsDialog(QDialog):
    def __init__(self, ctl: Controller):
        super().__init__()
        self.ctl = ctl
        cfg = ctl.cfg
        self.setWindowTitle(f"Screen Casting — {_('Settings')}")
        self.setWindowIcon(QIcon(desktop.icon_path()))
        self.setMinimumWidth(520)
        self._save = QTimer(self, singleShot=True, interval=800, timeout=ctl.save)

        root = QVBoxLayout(self)
        self.status = QLabel()
        self.status.setStyleSheet("font-weight: bold")
        self.detail = QLabel()
        self.detail.setStyleSheet("color: gray")
        root.addWidget(self.status)
        root.addWidget(self.detail)

        form = QFormLayout()
        form.addRow(_("Video delay"), _slider_row(0, 300, 5, cfg.video_delay_ms, " ms",
                                                  self._live(ctl.set_video_delay)))
        hint = QLabel(_("Every frame appears on the device this long after it was captured. "
                        "Audio is delayed by the same amount so they stay in sync."))
        hint.setWordWrap(True)
        hint.setStyleSheet("color: gray")
        form.addRow("", hint)
        form.addRow(_("Audio offset"), _slider_row(-200, 200, 5, cfg.audio_offset_ms, " ms",
                                                   self._live(ctl.set_audio_offset)))
        hint2 = QLabel(_("Positive if sound comes before the picture, negative if after."))
        hint2.setStyleSheet("color: gray")
        form.addRow("", hint2)
        form.addRow(_("Bitrate"), _slider_row(2000, 40000, 1000, cfg.bitrate_kbps, " kbps",
                                              self._live(ctl.set_bitrate)))

        self.sinks = QComboBox()
        self.sinks.addItem(_("Default output"), "")
        for name, desc in audio.list_sinks():
            self.sinks.addItem(desc, name)
        i = self.sinks.findData(cfg.audio_target)
        self.sinks.setCurrentIndex(max(0, i))
        self.sinks.currentIndexChanged.connect(
            lambda _i: self._live(ctl.set_audio_target)(self.sinks.currentData()))
        form.addRow(_("Audio output"), self.sinks)
        root.addLayout(form)

        route = QCheckBox(_("Route audio of apps on the device automatically"))
        route.setChecked(cfg.auto_route_audio)
        route.toggled.connect(self._live(ctl.set_auto_route))
        launch = QCheckBox(_("Open the app when a device is plugged in (USB)"))
        launch.setChecked(cfg.launch_on_plug)
        launch.toggled.connect(self._live(lambda v: setattr(cfg, "launch_on_plug", v)))
        auto = QCheckBox(_("Start when I log in"))
        auto.setChecked(desktop.autostart_enabled())
        auto.toggled.connect(desktop.set_autostart)
        for cb in (route, launch, auto):
            root.addWidget(cb)

        sc = QLabel(_("Shortcut: {key} sends the active window to the device and back. "
                      "Change it in System Settings → Shortcuts → KWin.", key=cfg.shortcut))
        sc.setWordWrap(True)
        root.addWidget(sc)

        buttons = QDialogButtonBox()
        self.sync = QPushButton(_("Sync test"))
        self.sync.setCheckable(True)
        self.sync.toggled.connect(lambda on: ctl.start_sync_test() if on else ctl.stop_sync_test())
        buttons.addButton(self.sync, QDialogButtonBox.ButtonRole.ActionRole)
        buttons.addButton(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.close)
        root.addWidget(buttons)

        ctl.listeners.append(self.refresh)
        self.refresh()

    def _live(self, fn):
        def apply(v):
            fn(v)
            self._save.start()
        return apply

    def refresh(self):
        self.status.setText(self.ctl.status_text())
        s = self.ctl.stats
        self.detail.setText(
            _("network {net:.1f} · decode {dec:.1f} · on screen {e2e:.1f} ms (p95 {e2e95:.1f}) · late {late}",
              net=s.get("net", 0), dec=s.get("dec", 0), e2e=s.get("e2e", 0),
              e2e95=s.get("e2e95", 0), late=s.get("late", 0)) if s else _("Not connected"))
        if self.sync.isChecked() and not self.ctl.sync_test_running:
            self.sync.setChecked(False)

    def closeEvent(self, e):
        self.ctl.stop_sync_test()
        self.sync.setChecked(False)
        self.ctl.save()
        super().closeEvent(e)


class Tray:
    def __init__(self, ctl: Controller):
        self.ctl = ctl
        self.dialog = None
        self.icon = QSystemTrayIcon(QIcon(desktop.icon_path()))
        menu = QMenu()
        self.status = QAction("", menu, enabled=False)
        self.detail = QAction("", menu, enabled=False)
        menu.addAction(self.status)
        menu.addAction(self.detail)
        self.retry = QAction(_("Start virtual monitor"), menu)
        self.retry.triggered.connect(ctl.retry)
        menu.addAction(self.retry)
        menu.addSeparator()
        send = menu.addAction(f"{_('Send active window to device')}\t{ctl.cfg.shortcut}")
        send.triggered.connect(ctl.send_active_window)
        menu.addAction(_("Settings…")).triggered.connect(self.show_settings)
        menu.addSeparator()
        menu.addAction(_("Quit")).triggered.connect(QApplication.quit)
        self.menu = menu
        self.icon.setContextMenu(menu)
        self.icon.activated.connect(self._activated)
        ctl.notify = lambda title, text: self.icon.showMessage(title, text, QIcon(desktop.icon_path()))
        ctl.listeners.append(self.refresh)
        self.refresh()
        self.icon.show()

    def _activated(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.show_settings()

    def show_settings(self):
        if self.dialog is None:
            self.dialog = SettingsDialog(self.ctl)
        self.dialog.show()
        self.dialog.raise_()
        self.dialog.activateWindow()

    def refresh(self):
        text = self.ctl.status_text()
        s = self.ctl.stats
        detail = _("{fps} fps · {e2e:.0f} ms on screen", fps=s.get("fps", 0), e2e=s.get("e2e", 0)) if s else ""
        self.status.setText(text)
        self.detail.setText(detail)
        self.detail.setVisible(bool(detail))
        self.retry.setVisible(self.ctl.can_retry)
        self.icon.setToolTip(f"Screen Casting\n{text}" + (f"\n{detail}" if detail else ""))


def run(ctl: Controller) -> int:
    app = QApplication([])
    app.setApplicationName("screen-casting")
    app.setDesktopFileName("screen-casting")
    app.setQuitOnLastWindowClosed(False)
    signal.signal(signal.SIGINT, lambda *_: app.quit())
    signal.signal(signal.SIGTERM, lambda *_: app.quit())
    tick = QTimer(interval=500, timeout=lambda: None)  # lets Python handle signals
    tick.start()
    ctl.start()
    tray = Tray(ctl)  # noqa: F841 - keep a reference
    try:
        return app.exec()
    finally:
        ctl.shutdown()
        ctl.save()
