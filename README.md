# Screen Casting

Turn a spare Android phone or tablet into a **media dashboard for your Linux PC**: what's playing
on the PC with its cover and controls, the PC's volume, the PC's notifications, your notes from
Nextcloud Deck, the live weather, the device's own battery, and a big neon clock. The colours
follow the cover art of whatever is playing.

<p align="center">
  <img src="docs/dashboard-tablet.jpg" width="49%" alt="The dashboard on a tablet: clock with the weather, Deck notes beside it, now playing in the colours of a green cover">
  <img src="docs/dashboard-phone.jpg" width="49%" alt="The dashboard on a phone: clock with the weather, Deck notes beside it, now playing in the colours of a violet cover">
</p>

```
[PC: KDE Plasma]                                            [Android device]
 MPRIS players, volume (wpctl)  ┐                     ┌→ now playing, controls, volume
 notifications (D-Bus monitor)  ┤                     ├→ notifications: look, clear
 Nextcloud Deck (REST API)      ┼──USB / Wi-Fi (TLS)──┼→ notes: look, write, edit, finish
 weather (Open-Meteo)           ┘                     └→ weather next to the date
                                ←── buttons, notes ────── battery level
```

## Status

**v0.3.0**: notes from Nextcloud Deck, live weather, more reliable covers. (0.2.0 made it a media
dashboard; versions up to 0.1.2 also mirrored a virtual monitor to the device.)
Works over USB and Wi-Fi (encrypted, paired, found automatically), with several devices at once.
Made for KDE Plasma 6; the media part works with any desktop that has MPRIS players and PipeWire.

Tested with a Redmi Note 11 (Android 13) and a Galaxy Tab A7 Lite (Android 14) over USB.

## The dashboard

- **Now playing**: any MPRIS player on the PC (browsers, Spotify, music players, mpv…) with its
  cover (the app's icon when there is none), play/pause, previous/next, 10-second skips, seeking.
  Tap the player name to switch players.
  Firefox and its forks (Zen…) send the cover for a fraction of a second and drop it with the next
  update: it is caught as it comes, or read from the file the browser wrote for the track. For
  YouTube without a cover the video's thumbnail is used.
- **Volume** of the PC's default output, and mute.
- **Notifications**: the bell at the top left shows how many there are and the newest one; a new
  one pops up for a few seconds. Tap the bell for the list. Clear one with ✕ or by swiping it
  sideways, or all of them with *Clear all*: they are closed on the PC too. Notifications you close
  on the PC disappear from the device. Popups that merely time out on the PC stay listed: they are
  still unread in Plasma's history.
- **Battery** of the device, as a small battery with the percentage inside (a bolt while it is
  plugged in): the app runs full screen, so the status bar is hidden. The PC's tray shows it too.
- **Clock**: big digits that glow like neon tubes, seconds, a line that fills up over the minute,
  and the date.
- **Weather** next to the date (under it when the line would be too long): an icon for sunny,
  cloudy, rain, snow, fog or thunder, the temperature and the words, the wind and the chance of
  rain. From [Open-Meteo](https://open-meteo.com) (no account needed), every 10 minutes, for the
  place in the settings or else the city of the PC's time zone.
- **Notes** (Nextcloud Deck): the cards of a Deck board as small notes beside the clock (under it
  in portrait), coloured by their first label, with their due date (red when overdue). The board's
  stacks are tabs; tap the board's name to pick another board. **+** writes a new note (it goes on
  top of the stack; Enter saves), tapping a note opens it to change the text or move it to another
  stack, **✓** finishes it (archived in Deck), and *Delete* deletes it (tap twice). Changes show at
  once and are in Deck within a second; changes made in Deck show up within 30 seconds.
- **Theme**: the two neon colours and the background are taken from the cover (or the player's
  icon) and fade over when the track changes; the blurred cover lies behind everything. Nothing
  playing: cyan and magenta.
- The screen stays on while connected and everything shifts a little every minute (OLED burn-in).

## Requirements

**PC**
- Python 3.10+, PyGObject (GLib/Gio, GdkPixbuf), PyQt6 (tray icon), `openssl` (TLS identity)
- PipeWire with WirePlumber (`wpctl`, for the volume)
- KDE Plasma recommended (notifications are read from the session bus, as Plasma shows them)
- `adb` for USB plug-and-play (optional), `avahi-daemon` for Wi-Fi discovery (optional)
- For the notes: a Nextcloud server with the Deck app. For the weather: internet access.

```bash
sudo apt install python3-gi gir1.2-gdkpixbuf-2.0 python3-pyqt6 wireplumber openssl adb avahi-daemon
```

**Device**: Android 6.0+.

## Install

From the [releases](https://github.com/bartualperen/screen-casting/releases):

- **PC (Debian/Ubuntu/Kubuntu)**: `sudo apt install ./screen-casting_<version>_all.deb`, then start
  *Screen Casting* from the menu (*Settings → Start when I log in* if you like).
- **PC (other distributions)**: unpack `screen-casting-<version>.tar.gz` and run
  `./install.sh --autostart` (it checks the dependencies and installs for your user).
- **Android**: install `screen-casting-<version>.apk` on the phone/tablet, e.g.
  `adb install screen-casting-<version>.apk` (on Xiaomi/HyperOS enable *Developer options →
  Install via USB* first), or copy it over and open it.

Update both sides together. A 0.3 app with a 0.2 PC app (or the other way round) still shows the
media and the notifications, without the notes and the weather; 0.1.x and 0.2+ don't talk to each
other (the device's screen says which side to update).

From source:

```bash
./install.sh --autostart                        # PC
cd android && ./gradlew assembleDebug           # Android, needs JDK 17–24
adb install -r app/build/outputs/apk/debug/app-debug.apk
packaging/build-release.sh                      # everything for a release into dist/
```

## Use

1. Start **Screen Casting** (tray icon) and plug the device in with USB debugging enabled.
   The app opens on the device by itself.
2. **Wi-Fi**: a device that was connected over USB once is already paired and connects over Wi-Fi
   by itself (it finds the computer with mDNS). Otherwise tap *Pair with …* on the device; both
   screens show a 6-digit code — allow on the PC if they match.
3. Put the device on a stand. Long-press the connection box (while it waits for the computer) to
   type the computer's address when mDNS doesn't work on the network.
4. **Notes**: *Settings → Notes (Nextcloud Deck)*: check the server (taken from the Nextcloud
   desktop client when there is one) and press *Connect*. The browser opens Nextcloud's login; allow
   the access there. Screen Casting gets an app password of its own (you can revoke it in
   Nextcloud under *Settings → Security*); *Disconnect* deletes it.
5. **Weather**: set *Settings → Weather → Place* if the city of the time zone is not right.

Without mDNS, start the app with an address:
`adb shell am start -n dev.screencasting.client/.MainActivity --es host <PC IP>`.

Console mode for debugging: `screen-casting --no-tray -v` (commands: `s` status, `c` clear
notifications, `y`/`n` answer a pairing request, `q` quit).

## Troubleshooting

| Problem | Try |
|---|---|
| The device stays on "Waiting for the computer" over USB | USB debugging on and the computer allowed; `adb devices` must list it as `device`. A flaky cable or front-panel port shows up as `error -71` in `journalctl -k`. |
| Not found on Wi-Fi | Same network; `avahi-daemon` running; port 27184/TCP open in the firewall. Long-press the connection box to type the computer's address. |
| "Update Screen Casting on the computer too" | The PC still runs 0.1.x (screen mirroring). Install 0.2 on the PC. |
| No notifications | *Settings → Show this computer's notifications on the devices*. The app reads them from the session bus as a monitor (like `dbus-monitor`); `screen-casting --no-tray -v` logs "watching notifications". |
| No cover | Some players send no cover art; then the player's icon is shown (for YouTube, the video's thumbnail). Covers that a sandboxed browser (Snap/Flatpak) writes into its private `/tmp` are read through the sandbox. A cover that fails to load is tried again after 2, 5 and 15 seconds, then every minute. |
| Notes: "Nextcloud is not connected" | *Settings → Notes → Connect* on the PC. "No longer accepts the login": the app password was revoked; connect again. |
| No weather | It needs internet on the PC; `screen-casting --no-tray -v` logs "weather: …" errors. Check the place in the settings. |
| The app stops on the device when the screen turns off (Xiaomi, Samsung…) | Disable battery optimization for Screen Casting and allow autostart in the phone's settings. |
| Something else | `~/.cache/screen-casting/host.log` and `screen-casting --no-tray -v`. |

## Settings

`~/.config/screen-casting/config.json` (also in the settings window).

| key | default | |
|---|---|---|
| `notifications` | true | show the PC's notifications on the devices (and let them clear them) |
| `launch_on_plug` | true | open the app over adb when a device is plugged in |
| `wifi_enabled` | true | accept paired devices over Wi-Fi (port 27184, TLS) and announce with mDNS |
| `port` / `wifi_port` | 27183 / 27184 | USB (localhost, through `adb reverse`) and Wi-Fi ports |
| `weather` | true | show the weather next to the date |
| `weather_location` | "" | the place for the weather (empty: the city of the time zone) |
| `deck` | true | show the notes from Nextcloud Deck (once connected) |
| `deck_board` | 0 | the Deck board shown (picked on the device; 0: the first one) |

The Nextcloud login (server, user name, app password) is in `~/.config/screen-casting/nextcloud.json`,
readable only by you.

## How it works

- **host/** (Python): `controller.py` ties the devices together and pairs them; `server.py`
  (asyncio) talks to them — plain TCP on localhost:27183 for USB, TLS on :27184 for Wi-Fi — and
  drops a device that stops sending its keepalive; `security.py` keeps the TLS identity and paired
  devices, `mdns.py` announces the service; `remote.py` follows MPRIS players and the default
  output's volume (`wpctl`) and scales album art; `notifications.py` becomes a monitor on the
  session bus to see `Notify` calls, the server's replies (the ids) and `NotificationClosed`, and
  calls `CloseNotification` when a device clears one; `deck.py` signs in to Nextcloud (Login Flow
  v2), polls the chosen Deck board (the board's ETag first, so a quiet board costs a 304) and
  applies the devices' changes; `weather.py` fetches the weather from Open-Meteo; `icons.py` finds icons in the icon theme and
  turns them into small PNGs; `adb.py` does `adb reverse` and starts the app when a device is
  plugged in; `tray.py` is the tray icon and settings window.
- **android/** (Kotlin, no dependencies): `Link.kt` (TCP/TLS with certificate pinning, keepalive),
  `Discovery.kt` (mDNS), `Hosts.kt` (paired computers), `Dashboard.kt` (the screen),
  `NowPlaying.kt` (cover, controls, volume), `NotificationViews.kt` (bell, popup, list with swipe to
  clear), `Notes.kt` (the Deck notes, the note editor, the board list), `Weather.kt` (weather
  icons drawn as neon lines), `NeonViews.kt` (clock, battery, glowing frames, blurred backdrop), `Theme.kt` (colours from
  the cover: the strongest saturated hues, made bright enough to glow on a dark background),
  `MainActivity.kt` (connecting, pairing, battery).

Protocol: `[type u8][length u32][payload]`, see `host/screencasting/protocol.py`.

## Security

- USB: only reachable through `adb reverse` (localhost), so only a device you authorized for
  USB debugging can connect; it is paired automatically.
- Wi-Fi: TLS 1.2+ with the computer's self-signed certificate. A new device must be approved on
  the PC; both sides show a code derived from the certificate the device actually received, so a
  man in the middle shows a different code. After pairing the device pins the certificate and
  authenticates with a token (the PC stores only its SHA-256).
- Notifications go only to paired devices; turn them off in the settings if a device is somewhere
  others can read it. *Forget device* in the settings removes a pairing. The same goes for the
  notes: a paired device can read and change the chosen Deck board.
- Nextcloud: Screen Casting never sees your password; it gets an app password through Nextcloud's
  login page. Use an `https://` server address when the server is not on your own network.
- Weather: Open-Meteo gets the coordinates of the place (a city), nothing else.

## Known limitations

- Notifications are seen from the moment Screen Casting runs; older ones in Plasma's history are not
  listed. Clearing Plasma's history on the PC doesn't clear the device (use *Clear all* there).
- Notification actions (reply, buttons) are not offered on the device.
- Android 16 ignores the landscape request on large screens: tablets show the portrait layout
  when held upright.

## Roadmap

- ~~Phase 2~~: Wi-Fi (TLS, pairing, mDNS), multiple devices.
- ~~Phase 4~~: remote — now playing (MPRIS), controls, PC volume.
- ~~Phase 5~~: polish, .deb package, signed release APK, CI.
- ~~0.2~~: media dashboard only — notifications, battery, cover-coloured neon theme.
- ~~0.3~~: notes from Nextcloud Deck, live weather, more reliable covers.
- Ideas: notification actions, due dates and labels from the device, a dimmer night mode.

## Türkçe özet

Eski bir Android telefon/tableti bilgisayarın **medya paneline** çevirir: bilgisayarda çalan
(tüm MPRIS oynatıcıları: tarayıcı, Spotify, müzik çalarlar) kapağıyla birlikte, oynat/duraklat,
önceki/sonraki, 10 sn ileri/geri, sarma ve bilgisayarın ses seviyesi. Sol üstteki zil bilgisayara
gelen bildirimlerin sayısını ve en yenisini gösterir; yeni bildirim birkaç saniye açılır. Zile
dokununca liste açılır: ✕ ya da yana kaydırarak tek tek, *Tümünü temizle* ile hepsini temizlersin —
bilgisayarda da kapanırlar. Sağ üstte cihazın şarjı, yüzdesi pil simgesinin içinde (şarjdayken
şimşek). Ortada neon tüp gibi parlayan büyük saat, saniyeler ve dakika boyunca dolan çizgi. Renkler
çalan şarkının kapağından alınır ve şarkı değişince yumuşakça geçer. 0.1.x sürümlerindeki ekran
yansıtma (sanal monitör, dosya yayınlama) kaldırıldı; iki tarafı birlikte güncelle. Kurulum:
`./install.sh --autostart`, Android uygulaması için `android/` klasöründe `./gradlew assembleDebug`.
Wi-Fi: bir kez USB ile bağlanan cihaz sonra Wi-Fi'dan kendiliğinden bağlanır; yeni cihazda iki
ekrandaki 6 haneli kodu karşılaştırıp bilgisayarda onaylarsın.

**0.3 ile gelenler:** Saatin yanında (dikeyde altında) **Nextcloud Deck notları**: bir panonun
kartları küçük yapışkan notlar olarak görünür, ilk etiketinin rengini alır, son tarihi geçenler
kırmızıdır. Sütunlar (stack) sekmelerdir, pano adına dokunup başka panoya geçersin. **+** ile hızlıca
not yazarsın (Enter kaydeder, not sütunun en üstüne eklenir), nota dokunup metnini değiştirir ya da
başka sütuna taşırsın, **✓** ile tamamlarsın (Deck'te arşivlenir), *Sil* ile (iki dokunuşla)
silersin. Bağlamak için bilgisayarda *Ayarlar → Notlar (Nextcloud Deck) → Bağlan*: tarayıcıda
Nextcloud girişi açılır, erişime izin verirsin; uygulama kendi uygulama parolasını alır.
Tarihin yanında **canlı hava durumu**: güneşli/bulutlu/yağmurlu vb. simgesi ve yazısı, sıcaklık,
rüzgâr ve yağmur olasılığı (Open-Meteo, 10 dakikada bir; konum ayarlardan, boşsa saat diliminin
şehri). **Kapaklar**: Firefox ve türevleri (Zen) kapağı saniyenin küçük bir bölümünde gönderip bir
sonraki güncellemede düşürüyor; artık geldiği anda yakalanıyor ya da tarayıcının o parça için
yazdığı dosyadan okunuyor. Kapaksız YouTube videolarında videonun küçük resmi gösterilir; Snap/Flatpak tarayıcıların kendi `/tmp`'sine
yazdığı kapaklar okunur; yüklenemeyen kapak 2, 5, 15 sn sonra yeniden denenir; yeni kapak gelene
kadar eskisi ekranda kalır.

## License

[MIT](LICENSE)
