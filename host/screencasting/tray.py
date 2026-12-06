"""System tray icon, pairing prompt and settings window (PyQt6)."""
import signal

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QAction, QIcon
from PyQt6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout,
                             QLabel, QMenu, QMessageBox, QPushButton, QSystemTrayIcon, QVBoxLayout)

from . import __version__, desktop
from .controller import Controller
from .i18n import _


def _hint(text):
    label = QLabel(text)
    label.setWordWrap(True)
    label.setStyleSheet("color: gray")
    return label


class SettingsDialog(QDialog):
    def __init__(self, ctl: Controller):
        super().__init__()
        self.ctl = ctl
        self.setWindowTitle(f"Screen Casting {__version__} — {_('Settings')}")
        self.setWindowIcon(QIcon(desktop.icon_path()))
        self.setMinimumWidth(480)
        self._save = QTimer(self, singleShot=True, interval=800, timeout=ctl.save)

        root = QVBoxLayout(self)
        self.status = QLabel()
        self.status.setStyleSheet("font-weight: bold")
        root.addWidget(self.status)
        root.addWidget(_hint(_("Devices show what plays on this computer with its controls and the volume, "
                               "the clock, and this computer's notifications.")))

        notes = QCheckBox(_("Show this computer's notifications on the devices"))
        notes.setChecked(ctl.cfg.notifications)
        notes.toggled.connect(lambda v: self._set("notifications", v))
        launch = QCheckBox(_("Open the app when a device is plugged in (USB)"))
        launch.setChecked(ctl.cfg.launch_on_plug)
        launch.toggled.connect(lambda v: self._set("launch_on_plug", v))
        wifi = QCheckBox(_("Allow devices over Wi-Fi (restart needed)"))
        wifi.setChecked(ctl.cfg.wifi_enabled)
        wifi.toggled.connect(lambda v: self._set("wifi_enabled", v))
        auto = QCheckBox(_("Start when I log in"))
        auto.setChecked(desktop.autostart_enabled())
        auto.toggled.connect(desktop.set_autostart)
        for cb in (notes, launch, wifi, auto):
            root.addWidget(cb)

        form = QFormLayout()
        self.devices = QComboBox()
        self.devices.currentIndexChanged.connect(self._device_changed)
        self.forget = QPushButton(_("Forget device"))
        self.forget.clicked.connect(self._forget)
        form.addRow(_("Paired devices"), self.devices)
        form.addRow("", self.forget)
        root.addLayout(form)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.close)
        root.addWidget(buttons)

        ctl.listeners.append(self.refresh)
        self._fill_devices()
        self.refresh()

    def _fill_devices(self):
        current = self.devices.currentData()
        self.devices.blockSignals(True)
        self.devices.clear()
        for did, d in self.ctl.store.paired().items():
            self.devices.addItem(d.get("name", did), did)
        self.devices.setCurrentIndex(max(0, self.devices.findData(current)))
        self.devices.blockSignals(False)
        self._device_changed()

    def _device_changed(self, *_args):
        self.forget.setEnabled(self.devices.currentData() is not None)

    def _set(self, key, value):
        self.ctl.set_setting(key, value)
        self._save.start()

    def _forget(self):
        did = self.devices.currentData()
        if did:
            self.ctl.forget_device(did)
            self._fill_devices()

    def refresh(self):
        self.status.setText(self.ctl.status_text())
        known = {self.devices.itemData(i) for i in range(self.devices.count())}
        if known != set(self.ctl.store.paired()):
            self._fill_devices()

    def closeEvent(self, e):
        self.ctl.save()
        super().closeEvent(e)


class Tray:
    def __init__(self, ctl: Controller):
        self.ctl = ctl
        self.dialog = None
        self.icon = QSystemTrayIcon(QIcon(desktop.icon_path()))
        self.menu = QMenu()
        self.menu.aboutToShow.connect(self._build_menu)
        self._build_menu()
        self.icon.setContextMenu(self.menu)
        self.icon.activated.connect(self._activated)
        ctl.notify = lambda title, text: self.icon.showMessage(title, text, QIcon(desktop.icon_path()))
        ctl.pair_prompt = self._pair_prompt
        ctl.listeners.append(self.refresh)
        self.refresh()
        self.icon.show()

    def _build_menu(self):
        m = self.menu
        m.clear()
        lines = [s.status_text() for s in self.ctl.sessions.values()] or [_("Waiting for a device")]
        for line in lines:
            a = QAction(line, m)
            a.setEnabled(False)
            m.addAction(a)
        if self.ctl.notes.items and self.ctl.sessions:
            m.addSeparator()
            m.addAction(_("Clear notifications ({n})", n=len(self.ctl.notes.items))).triggered.connect(
                self.ctl.clear_notifications)
        m.addSeparator()
        m.addAction(_("Settings…")).triggered.connect(self.show_settings)
        m.addSeparator()
        m.addAction(_("Quit")).triggered.connect(QApplication.quit)

    def _activated(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.show_settings()

    def show_settings(self):
        if self.dialog is None:
            self.dialog = SettingsDialog(self.ctl)
        self.dialog.show()
        self.dialog.raise_()
        self.dialog.activateWindow()

    def _pair_prompt(self, name, code, answer):
        box = QMessageBox(QMessageBox.Icon.Question, _("Pairing request"),
                          _("Allow {name} to connect to this computer?", name=name))
        box.setWindowIcon(QIcon(desktop.icon_path()))
        box.setInformativeText(f"{_('It will see what plays here and the notifications.')}<br><br>"
                               f"{_('Check that the device shows the same code:')}<br><br>"
                               f"<b style='font-size:20pt'>{code[:3]} {code[3:]}</b>")
        box.setTextFormat(Qt.TextFormat.RichText)
        allow = box.addButton(_("Allow"), QMessageBox.ButtonRole.AcceptRole)
        box.addButton(_("Deny"), QMessageBox.ButtonRole.RejectRole)
        box.setWindowModality(Qt.WindowModality.NonModal)
        box.finished.connect(lambda _r: answer(box.clickedButton() is allow))
        box.show()
        box.raise_()
        self._box = box  # keep a reference while it is open
        self.icon.showMessage(_("Pairing request"), f"{name}: {code[:3]} {code[3:]}", QIcon(desktop.icon_path()))

    def refresh(self):
        self.icon.setToolTip(f"Screen Casting\n{self.ctl.status_text()}")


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
