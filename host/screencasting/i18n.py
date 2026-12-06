"""Tiny translation table. English strings are the keys."""
import locale
import os

_TR = {
    "Screen Casting": "Screen Casting",
    "Waiting for a device": "Cihaz bekleniyor",
    "Starting virtual monitor…": "Sanal monitör açılıyor…",
    "Connected: {name}": "Bağlı: {name}",
    "{fps} fps · {e2e:.0f} ms on screen": "{fps} fps · ekranda {e2e:.0f} ms",
    "Send active window to device": "Etkin pencereyi cihaza gönder",
    "Sync test": "Senkron testi",
    "Start virtual monitor": "Sanal monitörü başlat",
    "Settings…": "Ayarlar…",
    "Quit": "Çıkış",
    "Settings": "Ayarlar",
    "Video delay": "Görüntü gecikmesi",
    "Audio offset": "Ses ince ayarı",
    "Bitrate": "Bit hızı",
    "Audio output": "Ses çıkışı",
    "Default output": "Varsayılan çıkış",
    "Route audio of apps on the device automatically": "Cihazdaki uygulamaların sesini otomatik yönlendir",
    "Open the app when a device is plugged in (USB)": "Cihaz takılınca uygulamayı aç (USB)",
    "Start when I log in": "Oturum açılınca başlat",
    "Touching the device moves the pointer on its monitor (on reconnect)":
        "Cihaza dokunmak monitöründeki imleci kontrol etsin (yeniden bağlanınca)",
    "Close": "Kapat",
    "Every frame appears on the device this long after it was captured. "
    "Audio is delayed by the same amount so they stay in sync.":
        "Her kare yakalandıktan bu kadar sonra cihazda görünür. "
        "Ses de aynı miktarda geciktirilir, böylece senkron kalır.",
    "Positive if sound comes before the picture, negative if after.":
        "Ses görüntüden önce geliyorsa artır, sonra geliyorsa azalt.",
    "Shortcut: {key} sends the active window to the device and back. "
    "Change it in System Settings → Shortcuts → KWin.":
        "Kısayol: {key} etkin pencereyi cihaza gönderir ve geri alır. "
        "Sistem Ayarları → Kısayollar → KWin'den değiştirilebilir.",
    "Not connected": "Bağlı değil",
    "network {net:.1f} · decode {dec:.1f} · on screen {e2e:.1f} ms (p95 {e2e95:.1f}) · late {late}":
        "ağ {net:.1f} · çözme {dec:.1f} · ekranda {e2e:.1f} ms (p95 {e2e95:.1f}) · geç {late}",
    "Virtual monitor could not be started: {err}": "Sanal monitör açılamadı: {err}",
    "The Android app is not installed on {name}.": "{name} cihazında Android uygulaması kurulu değil.",
    "Screen Casting – {name} (delayed)": "Screen Casting – {name} (gecikmeli)",
    "{name}: starting…": "{name}: başlatılıyor…",
    "{name}{via}: {fps} fps · {e2e:.0f} ms": "{name}{via}: {fps} fps · {e2e:.0f} ms",
    "{name}: disconnected": "{name}: bağlantı yok",
    "Allow {name} to use this computer as a screen?": "{name} bu bilgisayarı ekran olarak kullanabilsin mi?",
    "Check that the device shows the same code:": "Cihazda aynı kodun göründüğünü kontrol et:",
    "Allow": "İzin ver",
    "Deny": "Reddet",
    "Pairing request": "Eşleştirme isteği",
    "Device": "Cihaz",
    "Video delay (USB)": "Görüntü gecikmesi (USB)",
    "Video delay (Wi-Fi)": "Görüntü gecikmesi (Wi-Fi)",
    "All devices (defaults)": "Tüm cihazlar (varsayılan)",
    "Screen size": "Ekran boyutu",
    "Automatic": "Otomatik",
    "Scale": "Ölçek",
    "Forget device": "Cihazı unut",
    "Allow devices over Wi-Fi (restart needed)": "Wi-Fi üzerinden cihazlara izin ver (yeniden başlatma gerekir)",
    "Devices": "Cihazlar",
    "Cast link from clipboard": "Panodaki bağlantıyı yayınla",
    "Cast file…": "Dosya yayınla…",
    "The clipboard has no link.": "Panoda bağlantı yok.",
    "Media": "Medya",
    "Play / pause": "Oynat / duraklat",
    "Back 10 s": "10 sn geri",
    "Forward 30 s": "30 sn ileri",
    "Next": "Sonraki",
    "Stop": "Durdur",
    "Touch input is off for {name}: the pointer did not land on its monitor.":
        "{name} için dokunma kapatıldı: imleç cihazın monitörüne gitmedi.",
    "Could not play it on {name}: {err}. Links may need a newer yt-dlp; details in {log}.":
        "{name} üzerinde oynatılamadı: {err}. Bağlantılar için daha yeni bir yt-dlp gerekebilir; ayrıntılar: {log}.",
}


def _lang() -> str:
    for var in ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG"):
        v = os.environ.get(var)
        if v:
            return v.split(":")[0][:2].lower()
    try:
        return (locale.getlocale()[0] or "en")[:2].lower()
    except ValueError:
        return "en"


LANG = _lang()


def _(text: str, **kw) -> str:
    s = _TR.get(text, text) if LANG == "tr" else text
    return s.format(**kw) if kw else s
