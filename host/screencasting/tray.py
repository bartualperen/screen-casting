"""System tray icon, pairing prompt and settings window (PyQt6)."""
import signal

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QAction, QIcon
from PyQt6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                             QFileDialog, QFormLayout, QHBoxLayout, QLabel, QMenu, QMessageBox,
                             QPushButton, QSlider, QSpinBox, QSystemTrayIcon, QVBoxLayout, QWidget)

from . import __version__, audio, desktop
from .controller import Controller
from .i18n import _


class SliderRow(QWidget):
    def __init__(self, lo, hi, step, suffix, on_change):
        super().__init__()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(lo, hi)
        self.slider.setSingleStep(step)
        self.slider.setPageStep(step * 4)
        self.spin = QSpinBox()
        self.spin.setRange(lo, hi)
        self.spin.setSingleStep(step)
        self.spin.setSuffix(suffix)
        self.slider.valueChanged.connect(self.spin.setValue)
        self.spin.valueChanged.connect(self.slider.setValue)
        self.spin.valueChanged.connect(lambda v: None if self._loading else on_change(v))
        self._loading = False
        lay.addWidget(self.slider, 1)
        lay.addWidget(self.spin)

    def load(self, value):
        self._loading = True
        self.spin.setValue(int(value))
        self._loading = False


def _hint(text):
    label = QLabel(text)
    label.setWordWrap(True)
    label.setStyleSheet("color: gray")
    return label


class SettingsDialog(QDialog):
    def __init__(self, ctl: Controller):
        super().__init__()
        self.ctl = ctl
        self.device = None  # None = defaults for all devices
        self.setWindowTitle(f"Screen Casting {__version__} — {_('Settings')}")
        self.setWindowIcon(QIcon(desktop.icon_path()))
        self.setMinimumWidth(560)
        self._save = QTimer(self, singleShot=True, interval=800, timeout=ctl.save)
        self._loading = False

        root = QVBoxLayout(self)
        self.status = QLabel()
        self.status.setStyleSheet("font-weight: bold")
        self.detail = QLabel()
        self.detail.setStyleSheet("color: gray")
        root.addWidget(self.status)
        root.addWidget(self.detail)

        form = QFormLayout()
        self.devices = QComboBox()
        self.devices.currentIndexChanged.connect(self._device_changed)
        form.addRow(_("Device"), self.devices)
        self.delay = SliderRow(0, 300, 5, " ms", lambda v: self._set("video_delay_ms", v))
        form.addRow(_("Video delay (USB)"), self.delay)
        self.wifi_delay = SliderRow(0, 400, 5, " ms", lambda v: self._set("wifi_video_delay_ms", v))
        form.addRow(_("Video delay (Wi-Fi)"), self.wifi_delay)
        form.addRow("", _hint(_("Every frame appears on the device this long after it was captured. "
                                "Audio is delayed by the same amount so they stay in sync.")))
        self.offset = SliderRow(-200, 200, 5, " ms", lambda v: self._set("audio_offset_ms", v))
        form.addRow(_("Audio offset"), self.offset)
        form.addRow("", _hint(_("Positive if sound comes before the picture, negative if after.")))
        self.bitrate = SliderRow(2000, 40000, 1000, " kbps", lambda v: self._set("bitrate_kbps", v))
        form.addRow(_("Bitrate"), self.bitrate)

        self.resolution = QComboBox()
        self.resolution.setEditable(True)
        self.resolution.addItem(_("Automatic"), "auto")
        for r in ("1920x1080", "1920x1200", "2560x1600", "1280x720"):
            self.resolution.addItem(r, r)
        self.resolution.activated.connect(lambda _i: self._set("resolution", self._res_value()))
        self.resolution.lineEdit().editingFinished.connect(lambda: self._set("resolution", self._res_value()))
        form.addRow(_("Screen size"), self.resolution)
        self.scale = QComboBox()
        self.scale.addItem(_("Automatic"), 0.0)
        for v in (1.0, 1.25, 1.5, 1.75, 2.0, 2.5, 3.0):
            self.scale.addItem(f"{v:g}×", v)
        self.scale.activated.connect(lambda _i: self._set("scale", self.scale.currentData()))
        form.addRow(_("Scale"), self.scale)

        self.sinks = QComboBox()
        self.sinks.addItem(_("Default output"), "")
        for name, desc in audio.list_sinks():
            self.sinks.addItem(desc, name)
        self.sinks.setCurrentIndex(max(0, self.sinks.findData(ctl.cfg.audio_target)))
        self.sinks.activated.connect(lambda _i: self._set_global("audio_target", self.sinks.currentData()))
        form.addRow(_("Audio output"), self.sinks)
        root.addLayout(form)

        route = QCheckBox(_("Route audio of apps on the device automatically"))
        route.setChecked(ctl.cfg.auto_route_audio)
        route.toggled.connect(lambda v: self._set_global("auto_route_audio", v))
        launch = QCheckBox(_("Open the app when a device is plugged in (USB)"))
        launch.setChecked(ctl.cfg.launch_on_plug)
        launch.toggled.connect(lambda v: self._set_global("launch_on_plug", v))
        touch = QCheckBox(_("Touching the device moves the pointer on its monitor (on reconnect)"))
        touch.setChecked(ctl.cfg.touch_input)
        touch.toggled.connect(lambda v: self._set_global("touch_input", v))
        wifi = QCheckBox(_("Allow devices over Wi-Fi (restart needed)"))
        wifi.setChecked(ctl.cfg.wifi_enabled)
        wifi.toggled.connect(lambda v: self._set_global("wifi_enabled", v))
        auto = QCheckBox(_("Start when I log in"))
        auto.setChecked(desktop.autostart_enabled())
        auto.toggled.connect(desktop.set_autostart)
        for cb in (route, launch, touch, wifi, auto):
            root.addWidget(cb)
        root.addWidget(_hint(_("Shortcut: {key} sends the active window to the device and back. "
                               "Change it in System Settings → Shortcuts → KWin.", key=ctl.cfg.shortcut)))

        buttons = QDialogButtonBox()
        self.sync = QPushButton(_("Sync test"))
        self.sync.setCheckable(True)
        self.sync.toggled.connect(self._sync_toggled)
        self.forget = QPushButton(_("Forget device"))
        self.forget.clicked.connect(self._forget)
        buttons.addButton(self.sync, QDialogButtonBox.ButtonRole.ActionRole)
        buttons.addButton(self.forget, QDialogButtonBox.ButtonRole.ActionRole)
        buttons.addButton(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.close)
        root.addWidget(buttons)

        ctl.listeners.append(self.refresh)
        self._fill_devices()
        self.refresh()

    # -- device selection -----------------------------------------------------
    def _fill_devices(self):
        current = self.device
        self._loading = True
        self.devices.clear()
        self.devices.addItem(_("All devices (defaults)"), None)
        known = dict(self.ctl.store.paired())
        for did, s in self.ctl.sessions.items():
            known.setdefault(did, {"name": s.name})
        for did, d in known.items():
            self.devices.addItem(d.get("name", did), did)
        i = self.devices.findData(current)
        if i < 0 and self.ctl.sessions:  # pick the first connected device by default
            i = self.devices.findData(next(iter(self.ctl.sessions)))
        self.devices.setCurrentIndex(max(0, i))
        self._loading = False
        self._device_changed()

    def _device_changed(self, *_args):
        if self._loading:
            return
        self.device = self.devices.currentData()
        g = lambda k: self.ctl.get_setting(self.device, k)  # noqa: E731
        self.delay.load(g("video_delay_ms"))
        self.wifi_delay.load(g("wifi_video_delay_ms"))
        self.offset.load(g("audio_offset_ms"))
        self.bitrate.load(g("bitrate_kbps"))
        res = str(g("resolution"))
        i = self.resolution.findData(res)
        if i >= 0:
            self.resolution.setCurrentIndex(i)
        else:
            self.resolution.setEditText(res)
        self.scale.setCurrentIndex(max(0, self.scale.findData(float(g("scale") or 0))))
        self.forget.setEnabled(self.device is not None)
        self.sync.setEnabled(self.device in self.ctl.sessions or (self.device is None and bool(self.ctl.sessions)))

    def _res_value(self) -> str:
        text = self.resolution.currentText().strip().lower().replace("×", "x").replace(" ", "")
        parts = text.split("x")
        return text if len(parts) == 2 and all(p.isdigit() for p in parts) else "auto"

    # -- changes ----------------------------------------------------------------
    def _set(self, key, value):
        self.ctl.set_setting(self.device, key, value)
        self._save.start()

    def _set_global(self, key, value):
        self.ctl.set_setting(None, key, value)
        self._save.start()

    def _sync_toggled(self, on):
        if on:
            self.ctl.start_sync_test(self.device)
        else:
            self.ctl.stop_sync_test()

    def _forget(self):
        if self.device:
            self.ctl.forget_device(self.device)
            self.device = None
            self._fill_devices()

    def refresh(self):
        self.status.setText(self.ctl.status_text())
        s = self.ctl.sessions.get(self.device) if self.device else next(iter(self.ctl.sessions.values()), None)
        st = s.stats if s else {}
        self.detail.setText(
            _("network {net:.1f} · decode {dec:.1f} · on screen {e2e:.1f} ms (p95 {e2e95:.1f}) · late {late}",
              net=st.get("net", 0), dec=st.get("dec", 0), e2e=st.get("e2e", 0),
              e2e95=st.get("e2e95", 0), late=st.get("late", 0)) if st else _("Not connected"))
        known = {self.devices.itemData(i) for i in range(self.devices.count())}
        if any(did not in known for did in self.ctl.sessions):
            self._fill_devices()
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
        streaming = [s for s in self.ctl.sessions.values() if s.state == "streaming" and s.conn]
        if self.ctl.sessions:
            for s in self.ctl.sessions.values():
                a = QAction(s.status_text(), m)
                a.setEnabled(False)
                m.addAction(a)
                if s.cast.active:
                    self._add_player(m, s)
        else:
            a = QAction(_("Waiting for a device"), m)
            a.setEnabled(False)
            m.addAction(a)
        if self.ctl.can_retry:
            m.addAction(_("Start virtual monitor")).triggered.connect(self.ctl.retry)
        if streaming:
            m.addSeparator()
            self._add_cast_entry(m, _("Cast link from clipboard"), streaming, self._cast_clipboard)
            self._add_cast_entry(m, _("Cast file…"), streaming, self._cast_file)
        m.addSeparator()
        m.addAction(f"{_('Send active window to device')}\t{self.ctl.cfg.shortcut}").triggered.connect(
            self.ctl.send_active_window)
        m.addAction(_("Settings…")).triggered.connect(self.show_settings)
        m.addSeparator()
        m.addAction(_("Quit")).triggered.connect(QApplication.quit)

    def _add_player(self, m, s):
        title = s.cast.title or "…"
        sub = m.addMenu(("⏸ " if s.cast.paused else "▶ ") + (title if len(title) < 48 else title[:45] + "…"))
        sub.addAction(_("Play / pause")).triggered.connect(lambda: s.cast.control("pause"))
        sub.addAction(_("Back 10 s")).triggered.connect(lambda: s.cast.control("seek", -10))
        sub.addAction(_("Forward 30 s")).triggered.connect(lambda: s.cast.control("seek", 30))
        sub.addAction(_("Next")).triggered.connect(lambda: s.cast.control("next"))
        sub.addAction(_("Stop")).triggered.connect(lambda: s.cast.control("stop"))

    @staticmethod
    def _add_cast_entry(m, label, sessions, fn):
        if len(sessions) == 1:
            m.addAction(label).triggered.connect(lambda: fn(sessions[0].id))
            return
        sub = m.addMenu(label)
        for s in sessions:
            sub.addAction(s.name).triggered.connect(lambda _c=False, sid=s.id: fn(sid))

    def _cast_clipboard(self, device_id):
        text = (QApplication.clipboard().text() or "").strip()
        if "://" not in text:
            self.icon.showMessage("Screen Casting", _("The clipboard has no link."), QIcon(desktop.icon_path()))
            return
        self._report(self.ctl.cast([text.split()[0]], device_id))

    def _cast_file(self, device_id):
        files, _f = QFileDialog.getOpenFileNames(None, _("Cast file…"), "",
                                                 _("Media") + " (*.mp4 *.mkv *.webm *.avi *.mov *.mp3 *.flac "
                                                 "*.ogg *.m4a *.wav *.jpg *.jpeg *.png);;* (*)")
        if files:
            self._report(self.ctl.cast(files, device_id))

    def _report(self, result):
        if result != "ok":
            self.icon.showMessage("Screen Casting", result, QIcon(desktop.icon_path()))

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
                          _("Allow {name} to use this computer as a screen?", name=name))
        box.setWindowIcon(QIcon(desktop.icon_path()))
        box.setInformativeText(f"{_('Check that the device shows the same code:')}\n\n"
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
