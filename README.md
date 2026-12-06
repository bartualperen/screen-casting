# Screen Casting

Use a spare Android phone or tablet as a **second screen for your Linux PC, with the sound
staying on the PC**. Drop a video player on the device and keep listening on your speakers,
in sync.

```
[PC: KDE Plasma, Wayland]                                     [Android device]
 virtual monitor (xdg-desktop-portal) → GPU H.264 (VAAPI) ──USB / Wi-Fi──→ hardware decoder → screen
 app audio → "Screen Casting (delayed)" output → your speakers
```

<p align="center">
  <img src="docs/tablet-cast.jpg" width="49%" alt="A file cast to a tablet">
  <img src="docs/tablet-remote.jpg" width="49%" alt="The remote page">
</p>

**Key idea: fixed latency, not minimal latency.** The device shows every frame exactly *D* ms
after the PC captured it (clocks are synced over the link), and the PC delays the audio of
apps on the device by the same *D*. Picture and sound stay in sync on separate devices.

## Status

**v0.1.2**. Phase 4 — USB and Wi-Fi (encrypted, paired, found automatically), one virtual monitor per
device sized to its screen, several devices at once, casting (files and links from Dolphin,
the tray or the command line), and a remote: what plays on the PC, its controls and the PC's
volume, plus touch input on the device's monitor. KDE Plasma 6 (Wayland) only.

Tested with a Redmi Note 11 (Android 13) and a Galaxy Tab A7 Lite (Android 14).

Measured on a Redmi Note 11 (1080p60, 12 Mbps):

| | |
|---|---|
| Frame rate | 58–60 fps |
| Capture → encoded | ~7 ms |
| Capture → arrives on device | ~9 ms |
| Hardware decode | ~14 ms |
| Capture → on screen (as fast as possible) | ~40 ms avg, 45–50 ms p95 |
| Fixed mode, D = 80 ms | 77–88 ms, ±2–5 ms jitter, ~0 late frames |
| A/V sync | video 80 ms + audio 80 ms: flash and beep confirmed together by ear |
| Wi-Fi 5 GHz, TLS: network | 10–30 ms (USB: ~2 ms) |
| Wi-Fi, fixed mode D = 130 ms | 132–146 ms, p95 ≤ 175 ms, ~0 late frames |

## Requirements

**PC**
- KDE Plasma 6 on Wayland (uses the ScreenCast portal's *virtual monitor* and a KWin script)
- PipeWire, WirePlumber, a VAAPI-capable GPU (AMD/Intel; `vainfo` should list H.264 encode)
- Python 3.10+, PyGObject, GStreamer 1.24+ (`pipewiresrc`, `vapostproc`, `vah264enc`), PyQt6
- `openssl` (TLS identity), `avahi-daemon` for Wi-Fi discovery (optional)
- `adb` for USB plug-and-play (optional), `ffmpeg`/`ffplay` for the sync test (optional)
- `mpv` for casting; links (YouTube etc.) need a **recent** `yt-dlp` — distribution packages
  are often too old for YouTube (`pipx install yt-dlp` keeps it current)

```bash
sudo apt install python3-gi gir1.2-gstreamer-1.0 python3-pyqt6 gstreamer1.0-pipewire \
  gstreamer1.0-plugins-bad gstreamer1.0-plugins-good pipewire-bin pulseaudio-utils adb ffmpeg mpv
```

**Device**: Android 6.0+ with a hardware H.264 decoder.

## Install

From the [releases](https://github.com/bartualperen/screen-casting/releases):

- **PC (Debian/Ubuntu/Kubuntu)**: `sudo apt install ./screen-casting_<version>_all.deb`, then start
  *Screen Casting* from the menu (*Settings → Start when I log in* if you like).
- **PC (other distributions)**: unpack `screen-casting-<version>.tar.gz` and run
  `./install.sh --autostart` (it checks the dependencies and installs for your user).
- **Android**: install `screen-casting-<version>.apk` on the phone/tablet, e.g.
  `adb install screen-casting-<version>.apk` (on Xiaomi/HyperOS enable *Developer options →
  Install via USB* first), or copy it over and open it.

From source:

```bash
./install.sh --autostart                        # PC
cd android && ./gradlew assembleDebug           # Android, needs JDK 17–24
adb install -r app/build/outputs/apk/debug/app-debug.apk
packaging/build-release.sh                      # everything for a release into dist/
```

## Use

1. Start **Screen Casting** (tray icon) and plug the device in with USB debugging enabled.
   The app opens on the device by itself and KDE asks once to allow the virtual monitor.
2. A new monitor appears in KDE. Press **Meta+Shift+C** to send the active window to the
   device (full screen) and again to bring it back — or just drag windows onto that monitor.
3. Audio of apps whose windows are on the device moves to *Screen Casting (delayed)* automatically
   and goes back when the window leaves.
4. Unplug the device: after 15 s the virtual monitor goes away and windows return.

**Wi-Fi**: a device that was connected over USB once is already paired and connects over
Wi-Fi by itself (it finds the computer with mDNS). Otherwise tap *Pair with …* on the device;
both screens show a 6-digit code — allow on the PC if they match. With several devices, each
gets its own monitor and delayed output, and the shortcut cycles PC → device 1 → device 2 → PC.

**Cast** a file or a link instead of moving a window: right-click media in Dolphin →
*Cast to device*, or *Cast link from clipboard* / *Cast file…* in the tray, or

```bash
screen-casting cast movie.mkv                      # the device you cast to last / the newest one
screen-casting cast --device tab "https://youtu.be/…"
screen-casting cast --append next.mkv              # queue
screen-casting pause | stop | next | prev | seek -10 | status
```

It plays in mpv, full screen on that device, with its sound on the device's delayed output.
Links are limited to the device's screen height (e.g. 800p on an 800-pixel tablet).

**Remote**: the device has two pages — swipe left/right to switch (with touch input on, start
the swipe at the left or right edge of the picture). The remote page shows the time and date
and what plays on the PC (any MPRIS player — browsers, music players — and casts) with its
cover (the app's icon when there is none, a frame of the video for casts), play/pause,
previous/next, 10-second skips, seeking, the PC's volume and mute; tap the player name to
switch players. The device opens the remote page when nothing is on its monitor and the
picture when a window arrives; on the picture, **⋯** (top right) shows the controls as a bar.

**Touch**: with `touch_input` on (default), one finger works as a mouse on that monitor (tap =
click, drag = drag) and two fingers scroll. KDE asks once to allow remote control.

**Calibrate once**: *Settings → Sync test* shows a flash with a beep on the device. If the beep
comes first, raise *Audio offset*; if it comes late, lower it. Changes apply live.

Without mDNS, start the app with an address:
`adb shell am start -n dev.screencasting.client/.MainActivity --es host <PC IP>`.

Console mode for debugging: `screen-casting --no-tray -v` (commands: `d <ms>`, `a <ms>`, `b <kbps>`, `s`, `w`, `q`).

## Troubleshooting

| Problem | Try |
|---|---|
| The device stays on "Waiting for the computer" over USB | USB debugging on and the computer allowed; `adb devices` must list it as `device`. A flaky cable or front-panel port shows up as `error -71` in `journalctl -k`. |
| Not found on Wi-Fi | Same network; `avahi-daemon` running; port 27184/TCP open in the firewall. Long-press the waiting screen to type the computer's address. |
| KDE asks for permission every time | Normal the first time per device; after that the permission is remembered. *System Settings → Privacy* can revoke it. |
| Low frame rate | Compare device fps with *source* fps in `screen-casting --no-tray -v`: if the source is low, KWin draws the virtual monitor less often — usually when the PC is under heavy load. |
| Sound before/after the picture | *Settings → Sync test*, then move *Audio offset*. Over Wi-Fi the *Video delay (Wi-Fi)* may need more headroom. |
| YouTube links don't play | Update yt-dlp (`pipx install yt-dlp`); distribution packages are often too old. Details in `~/.cache/screen-casting/mpv-*.log`. |
| The app stops on the device when the screen turns off (Xiaomi, Samsung…) | Disable battery optimization for Screen Casting and allow autostart in the phone's settings. |
| Something else | `~/.cache/screen-casting/host.log` and `screen-casting --no-tray -v`. |

## Settings

`~/.config/screen-casting/config.json` (also in the settings window). Delays, bitrate, size
and scale can be overridden per device (`devices.json`, or pick the device in the settings window).

| key | default | |
|---|---|---|
| `video_delay_ms` | 80 | fixed picture latency *D* over USB |
| `wifi_video_delay_ms` | 130 | *D* over Wi-Fi |
| `audio_offset_ms` | 0 | audio delay = *D* + offset |
| `bitrate_kbps` | 12000 | |
| `audio_target` | `""` | sink for delayed audio (`""` = default output) |
| `auto_route_audio` | true | move audio of apps on the device to the delayed output |
| `launch_on_plug` | true | open the app over adb when a device is plugged in |
| `keep_monitor_s` | 15 | keep the virtual monitor after the device disconnects |
| `resolution` | `auto` | monitor size; `auto` = the device's aspect ratio, as large as its decoder plays at 60 fps (≤ 1920×1200) |
| `scale` | 0 | KDE scale of the monitor; 0 = auto (readable at handheld distance) |
| `wifi_enabled` | true | accept paired devices over Wi-Fi (port 27184, TLS) and announce with mDNS |
| `shortcut` | `Meta+Shift+C` | default for the KWin shortcut (rebind in System Settings) |
| `touch_input` | true | touches on the device control the pointer on its monitor |

## How it works

- **host/** (Python): `session.py` runs one device (monitor, encoder, delayed output), `controller.py`
  the set of devices and pairing; `portal.py` asks xdg-desktop-portal for a virtual monitor and
  `display.py` resizes/scales it with `kscreen-doctor`; `encoder.py`
  streams it with GStreamer (`pipewiresrc → vapostproc → vah264enc`, CBR, no B-frames);
  `server.py` (asyncio) sends access units with their capture timestamps — plain TCP on
  localhost:27183 for USB, TLS on :27184 for Wi-Fi — and answers clock-sync pings;
  `security.py` keeps the TLS identity and paired devices, `mdns.py` announces the service;
  `remote.py` follows MPRIS players and the default output's volume (`wpctl`) and scales album
  art; `touchmouse.py` turns touches into pointer events through the RemoteDesktop portal;
  `cast.py` runs one mpv per device (JSON IPC), `service.py` is the app's D-Bus API used by
  the KWin script and by `cli.py` (`screen-casting cast …`, Dolphin's service menu); `audio.py` runs a PipeWire filter-chain `delay` (changed live with
  `pw-cli set-param`) and routes streams by `target.object` metadata; `kwin_helper.js` reports
  which windows are on the device and provides the shortcut; `adb.py` does `adb reverse` and
  starts the app when a device is plugged in.
- **android/** (Kotlin, no dependencies): `Link.kt` (TCP/TLS with certificate pinning,
  NTP-style clock sync), `Discovery.kt` (mDNS), `Hosts.kt` (paired computers),
  `RemotePanel.kt` (now playing, controls, volume),
  `VideoPlayer.kt` (MediaCodec; compressed frames wait in a jitter buffer and decoded frames are
  scheduled with `releaseOutputBuffer(index, timestamp)`), `MainActivity.kt` (full screen,
  OLED-friendly idle screen, picks a 60 Hz display mode).

Protocol: `[type u8][length u32][payload]`, see `host/screencasting/protocol.py`.

## Security

- USB: only reachable through `adb reverse` (localhost), so only a device you authorized for
  USB debugging can connect; it is paired automatically.
- Wi-Fi: TLS 1.2+ with the computer's self-signed certificate. A new device must be approved on
  the PC; both sides show a code derived from the certificate the device actually received, so a
  man in the middle shows a different code. After pairing the device pins the certificate and
  authenticates with a token (the PC stores only its SHA-256).
- *Forget device* in the settings removes a pairing.

## Known limitations

- KDE Plasma only (KWin script + KDE's virtual monitor and custom modes).
- Touch is emulated as a mouse: KDE's RemoteDesktop portal ignores the stream for touch events
  (they land at workspace coordinates) but maps absolute pointer motion to the stream's monitor.
  A click is only sent after KWin reports the cursor exactly where it was moved on the device's
  monitor; otherwise touch input switches itself off.
- With two devices at once, touch input on the second one can miss its monitor: KDE's portal
  maps the pointer to where the monitor was created, before Screen Casting moves it next to the
  first one. The interlock then turns touch off for that device (no clicks), but the pointer may
  already have moved — onto a screen corner it can open KDE's Overview.
- KWin draws virtual monitors less often when the system is heavily loaded (seen: 60 → 30/15 fps
  with swap pressure); the stats show the source fps next to the device fps.
- Audio routing follows window PIDs: an app with windows both on the PC and on the device
  (e.g. one browser, two windows) has all its audio delayed. Flatpak apps may not match.
- WirePlumber may remember the delayed output for an app; it falls back to the default output
  when Screen Casting isn't running.

## Roadmap

- ~~Phase 2~~: Wi-Fi (TLS, pairing, mDNS), per-device monitor size/scale, multiple devices.
- ~~Phase 3~~: casting — files and links (mpv + yt-dlp), Dolphin menu, tray and CLI controls.
- ~~Phase 4~~: remote — now playing (MPRIS + casts), controls, PC volume; touch as mouse.
- ~~Phase 5~~: polish, .deb package, signed release APK, CI.
- Ideas: adapt the bitrate to Wi-Fi conditions, HEVC, GNOME support, real touch events once
  KDE's portal maps them to the stream.

## Türkçe özet

Eski bir Android telefon/tableti, sesi bilgisayarda bırakarak ikinci ekran olarak kullanmanı
sağlar. Cihaz her kareyi yakalandıktan tam *D* ms sonra gösterir, bilgisayar da o pencerelerin
sesini aynı *D* kadar geciktirir; görüntü ve ses senkron kalır. Kurulum: `./install.sh --autostart`,
Android uygulaması için `android/` klasöründe `./gradlew assembleDebug`. Kısayol: **Meta+Shift+C**
etkin pencereyi cihaza gönderir/geri alır. Senkron ayarı: *Ayarlar → Senkron testi*. Wi-Fi: bir kez
USB ile bağlanan cihaz sonra Wi-Fi'dan kendiliğinden bağlanır; yeni cihazda iki ekrandaki 6 haneli
kodu karşılaştırıp bilgisayarda onaylarsın. Birden fazla cihaz desteklenir. Yayın: Dolphin'de
sağ tık → *Cihaza yayınla*, tepsiden *Panodaki bağlantıyı yayınla* ya da
`screen-casting cast dosya.mkv`; oynatma cihazda tam ekran, ses bilgisayarda senkron. Kumanda:
sağa/sola kaydırarak kumanda sayfası ile masaüstü arasında geçilir (dokunma açıkken kaydırmayı
kenardan başlat). Kumanda sayfasında saat, tarih, kapak, oynat/duraklat, 10 sn ileri/geri,
sarma ve ses seviyesi var; sağ üstteki **⋯** aynı kontrolleri görüntünün üstünde açar. Dokunma: tek parmak
fare gibi (dokun = tıkla, sürükle), iki parmak kaydırır.

## License

[MIT](LICENSE)
