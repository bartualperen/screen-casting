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
    "Devices show what plays on this computer with its controls and the volume, "
    "the clock with the weather, this computer's notifications and your notes.":
        "Cihazlar bu bilgisayarda çalanı kontrolleri ve ses seviyesiyle, saati ve hava durumunu, bu "
        "bilgisayarın bildirimlerini ve notlarını gösterir.",
    "Weather": "Hava durumu",
    "Show the live weather next to the date": "Tarihin yanında canlı hava durumunu göster",
    "Automatic: {city}": "Otomatik: {city}",
    "Place": "Konum",
    "Looking it up…": "Aranıyor…",
    "Notes (Nextcloud Deck)": "Notlar (Nextcloud Deck)",
    "Show the cards of a Deck board as notes on the devices": "Bir Deck panosunun kartlarını cihazlarda not olarak göster",
    "Server": "Sunucu",
    "Connect": "Bağlan",
    "Disconnect": "Bağlantıyı kes",
    "Cancel": "Vazgeç",
    "Opening the login page…": "Giriş sayfası açılıyor…",
    "Allow access in the browser that just opened…": "Açılan tarayıcı sayfasında erişime izin ver…",
    "Connected as {user}": "{user} olarak bağlı",
    "Timed out: try again.": "Süre doldu: yeniden dene.",
    "Not connected. Connect opens the Nextcloud login in the browser and asks for access; "
    "Screen Casting gets its own app password.":
        "Bağlı değil. Bağlan, Nextcloud girişini tarayıcıda açar ve erişim ister; Screen Casting "
        "kendi uygulama parolasını alır.",
    "board “{board}”, {n} cards (pick the board on the device)": "“{board}” panosu, {n} kart (pano cihazdan seçilir)",
    "Not a Nextcloud server (HTTP {status})": "Nextcloud sunucusu değil (HTTP {status})",
    "Nextcloud is not reachable: {error}": "Nextcloud'a ulaşılamıyor: {error}",
    "Nextcloud no longer accepts the login: connect again in the settings.":
        "Nextcloud girişi artık kabul etmiyor: ayarlardan yeniden bağlan.",
    "The Deck app is not installed on the Nextcloud server.": "Nextcloud sunucusunda Deck uygulaması kurulu değil.",
    "The note was changed elsewhere: try again.": "Not başka yerde değişmiş: yeniden dene.",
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
