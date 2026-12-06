# Screen Casting

Use a spare Android phone or tablet as a **second screen for your Linux PC, with the sound
staying on the PC**. Drop a video player on the device and keep listening on your speakers,
in sync.

```
[PC: KDE Plasma, Wayland]                                     [Android device]
 virtual monitor (xdg-desktop-portal) → GPU H.264 (VAAPI) ──USB / Wi-Fi──→ hardware decoder → screen
 app audio → "Screen Casting (delayed)" output → your speakers
```

**Key idea: fixed latency, not minimal latency.** The device shows every frame exactly *D* ms
after the PC captured it (clocks are synced over the link), and the PC delays the audio of
apps on the device by the same *D*. Picture and sound stay in sync on separate devices.

## Status

Phase 1 — usable over USB on KDE Plasma 6 (Wayland). Wi-Fi works manually; discovery,
tablet layouts and multiple devices are next (see [Roadmap](#roadmap)).

Measured on a Redmi Note 11 over USB, 1080p60, 12 Mbps:

| | |
|---|---|
| Frame rate | 58–60 fps |
| Capture → encoded | ~7 ms |
| Capture → arrives on device | ~9 ms |
| Hardware decode | ~14 ms |
| Capture → on screen (as fast as possible) | ~40 ms avg, 45–50 ms p95 |
| Fixed mode, D = 80 ms | 77–88 ms, ±2–5 ms jitter, ~0 late frames |
| A/V sync | video 80 ms + audio 80 ms: flash and beep confirmed together by ear |

## Requirements

**PC**
- KDE Plasma 6 on Wayland (uses the ScreenCast portal's *virtual monitor* and a KWin script)
- PipeWire, WirePlumber, a VAAPI-capable GPU (AMD/Intel; `vainfo` should list H.264 encode)
- Python 3.10+, PyGObject, GStreamer 1.24+ (`pipewiresrc`, `vapostproc`, `vah264enc`), PyQt6
- `adb` for USB plug-and-play (optional), `ffmpeg`/`ffplay` for the sync test (optional)

```bash
sudo apt install python3-gi gir1.2-gstreamer-1.0 python3-pyqt6 gstreamer1.0-pipewire \
  gstreamer1.0-plugins-bad gstreamer1.0-plugins-good pipewire-bin pulseaudio-utils adb ffmpeg
```

**Device**: Android 6.0+ with a hardware H.264 decoder.

## Install

```bash
./install.sh --autostart     # host: menu entry + `screen-casting` command, start at login
```

Android app (JDK 17–24 for Gradle 8.14):

```bash
cd android && ./gradlew assembleDebug
adb install -r app/build/outputs/apk/debug/app-debug.apk
```

On Xiaomi/HyperOS enable *Developer options → Install via USB* first.

## Use

1. Start **Screen Casting** (tray icon) and plug the device in with USB debugging enabled.
   The app opens on the device by itself and KDE asks once to allow the virtual monitor.
2. A new monitor appears in KDE. Press **Meta+Shift+C** to send the active window to the
   device (full screen) and again to bring it back — or just drag windows onto that monitor.
3. Audio of apps whose windows are on the device moves to *Screen Casting (delayed)* automatically
   and goes back when the window leaves.
4. Unplug the device: after 15 s the virtual monitor goes away and windows return.

**Calibrate once**: *Settings → Sync test* shows a flash with a beep on the device. If the beep
comes first, raise *Audio offset*; if it comes late, lower it. Changes apply live.

Wi-Fi (manual for now): set `"bind": "0.0.0.0"` in `~/.config/screen-casting/config.json`, then
`adb shell am start -n dev.screencasting.client/.MainActivity --es host <PC IP>`.

Console mode for debugging: `screen-casting --no-tray -v` (commands: `d <ms>`, `a <ms>`, `b <kbps>`, `s`, `w`, `q`).

## Settings

`~/.config/screen-casting/config.json` (also in the settings window):

| key | default | |
|---|---|---|
| `video_delay_ms` | 80 | fixed picture latency *D* |
| `audio_offset_ms` | 0 | audio delay = *D* + offset |
| `bitrate_kbps` | 12000 | |
| `audio_target` | `""` | sink for delayed audio (`""` = default output) |
| `auto_route_audio` | true | move audio of apps on the device to the delayed output |
| `launch_on_plug` | true | open the app over adb when a device is plugged in |
| `keep_monitor_s` | 15 | keep the virtual monitor after the device disconnects |
| `shortcut` | `Meta+Shift+C` | default for the KWin shortcut (rebind in System Settings) |

## How it works

- **host/** (Python): `portal.py` asks xdg-desktop-portal for a virtual monitor; `encoder.py`
  streams it with GStreamer (`pipewiresrc → vapostproc → vah264enc`, CBR, no B-frames);
  `server.py` sends access units with their capture timestamps over TCP (port 27183) and
  answers clock-sync pings; `audio.py` runs a PipeWire filter-chain `delay` (changed live with
  `pw-cli set-param`) and routes streams by `target.object` metadata; `kwin_helper.js` reports
  which windows are on the device and provides the shortcut; `adb.py` does `adb reverse` and
  starts the app when a device is plugged in.
- **android/** (Kotlin, no dependencies): `Link.kt` (TCP + NTP-style clock sync),
  `VideoPlayer.kt` (MediaCodec; compressed frames wait in a jitter buffer and decoded frames are
  scheduled with `releaseOutputBuffer(index, timestamp)`), `MainActivity.kt` (full screen,
  OLED-friendly idle screen, picks a 60 Hz display mode).

Protocol: `[type u8][length u32][payload]`, see `host/screencasting/protocol.py`.

## Known limitations

- KDE Plasma only (KWin script + KDE's virtual monitor). The portal creates a fixed
  1920×1080 virtual monitor; other sizes need KWin's screencast protocol.
- Audio routing follows window PIDs: an app with windows both on the PC and on the device
  (e.g. one browser, two windows) has all its audio delayed. Flatpak apps may not match.
- WirePlumber may remember the delayed output for an app; it falls back to the default output
  when Screen Casting isn't running.
- One device at a time.

## Roadmap

- **Phase 2**: Wi-Fi discovery (mDNS) and low-latency Wi-Fi lock, tablet support, multiple devices
  with one virtual monitor each.
- **Phase 3**: casting mode — "send to device" for files/URLs (mpv + yt-dlp), Dolphin service menu.
- **Phase 4**: remote mode — now playing (MPRIS), volume, touch as mouse.
- **Phase 5**: polish, packaging, release builds.

## Türkçe özet

Eski bir Android telefon/tableti, sesi bilgisayarda bırakarak ikinci ekran olarak kullanmanı
sağlar. Cihaz her kareyi yakalandıktan tam *D* ms sonra gösterir, bilgisayar da o pencerelerin
sesini aynı *D* kadar geciktirir; görüntü ve ses senkron kalır. Kurulum: `./install.sh --autostart`,
Android uygulaması için `android/` klasöründe `./gradlew assembleDebug`. Kısayol: **Meta+Shift+C**
etkin pencereyi cihaza gönderir/geri alır. Senkron ayarı: *Ayarlar → Senkron testi*.

## License

[MIT](LICENSE)
