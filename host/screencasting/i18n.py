"""Tiny translation table. English strings are the keys."""
import locale
import os

_TR = {
    "Screen Casting": "Screen Casting",
    "Waiting for a device": "Cihaz bekleniyor",
    "Settings": "Ayarlar",
    "Settings…": "Ayarlar…",
    "Quit": "Çıkış",
    "Devices show what plays on this computer with its controls and the volume, "
    "the clock, and this computer's notifications.":
        "Cihazlar bu bilgisayarda çalanı kontrolleri ve ses seviyesiyle, saati ve bu bilgisayarın "
        "bildirimlerini gösterir.",
    "Show this computer's notifications on the devices": "Bu bilgisayarın bildirimlerini cihazlarda göster",
    "Open the app when a device is plugged in (USB)": "Cihaz takılınca uygulamayı aç (USB)",
    "Allow devices over Wi-Fi (restart needed)": "Wi-Fi üzerinden cihazlara izin ver (yeniden başlatma gerekir)",
    "Start when I log in": "Oturum açılınca başlat",
    "Paired devices": "Eşleşmiş cihazlar",
    "Forget device": "Cihazı unut",
    "Clear notifications ({n})": "Bildirimleri temizle ({n})",
    "The Android app is not installed on {name}.": "{name} cihazında Android uygulaması kurulu değil.",
    "{name}: disconnected": "{name}: bağlantı yok",
    "battery {level}%": "pil %{level}",
    "Pairing request": "Eşleştirme isteği",
    "Allow {name} to connect to this computer?": "{name} bu bilgisayara bağlanabilsin mi?",
    "It will see what plays here and the notifications.": "Burada çalanı ve bildirimleri görebilecek.",
    "Check that the device shows the same code:": "Cihazda aynı kodun göründüğünü kontrol et:",
    "Allow": "İzin ver",
    "Deny": "Reddet",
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
