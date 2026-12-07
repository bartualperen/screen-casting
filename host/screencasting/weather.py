"""Live weather for the devices (next to the date): Open-Meteo, no account or key needed.

The place is the one set in the settings, or else the city of this computer's time zone
(Europe/Istanbul -> Istanbul). Its coordinates are looked up once (Open-Meteo's geocoding) and
the weather every 10 minutes. Devices get a small JSON state (see Weather.state).
"""
import json
import logging
import os
import threading
import time
import urllib.parse
import urllib.request

from gi.repository import GLib

from .config import cache_dir
from .i18n import LANG

log = logging.getLogger(__name__)

GEOCODE = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST = "https://api.open-meteo.com/v1/forecast"
REFRESH_S = 600
RETRY_S = 90
_CURRENT = ("temperature_2m,apparent_temperature,weather_code,is_day,wind_speed_10m,wind_direction_10m,"
            "wind_gusts_10m,precipitation,precipitation_probability")
_DAILY = "temperature_2m_max,temperature_2m_min,precipitation_probability_max"


def _get_json(url: str, params: dict, timeout: float = 10) -> dict:
    req = urllib.request.Request(f"{url}?{urllib.parse.urlencode(params)}",
                                 headers={"User-Agent": "screen-casting"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read(1 << 20))


def timezone_city() -> str:
    """The city in this computer's time zone name ("Europe/Istanbul" -> "Istanbul")."""
    tz = os.environ.get("TZ", "").lstrip(":")
    if "/" not in tz:
        try:
            tz = os.path.realpath("/etc/localtime").split("zoneinfo/", 1)[1]
        except (OSError, IndexError):
            try:
                with open("/etc/timezone", encoding="utf-8") as f:
                    tz = f.read().strip()
            except OSError:
                tz = ""
    city = tz.rsplit("/", 1)[-1] if "/" in tz else ""
    return city.replace("_", " ")


def geocode(name: str) -> dict | None:
    """{"name", "lat", "lon", "country"} of the best match, None if nothing matches."""
    if not name.strip():
        return None
    data = _get_json(GEOCODE, {"name": name.strip(), "count": 1, "language": LANG, "format": "json"})
    hits = data.get("results") or []
    if not hits:
        return None
    h = hits[0]
    return {"name": h.get("name") or name, "lat": float(h["latitude"]), "lon": float(h["longitude"]),
            "country": h.get("country_code", "")}


def parse_forecast(data: dict, place: str) -> dict:
    """Open-Meteo's answer -> the device's weather state."""
    cur = data.get("current") or {}
    daily = data.get("daily") or {}

    def first(key):
        v = daily.get(key) or []
        return v[0] if v else None

    def num(v, digits=1):
        return round(float(v), digits) if isinstance(v, (int, float)) else None
    return {
        "enabled": True,
        "place": place,
        "temp": num(cur.get("temperature_2m")),
        "feels": num(cur.get("apparent_temperature")),
        "code": int(cur.get("weather_code") or 0),
        "day": bool(cur.get("is_day", 1)),
        "wind": num(cur.get("wind_speed_10m")),
        "wind_dir": num(cur.get("wind_direction_10m"), 0),
        "gust": num(cur.get("wind_gusts_10m")),
        "precip": num(cur.get("precipitation")),
        "rain": int(cur.get("precipitation_probability") or 0),
        "rain_today": int(first("precipitation_probability_max") or 0),
        "high": num(first("temperature_2m_max")),
        "low": num(first("temperature_2m_min")),
        "time": int(time.time()),
    }


class Weather:
    """Fetches in a background thread; on_change() runs on the main loop when the state changes."""

    def __init__(self, cfg, on_change):
        self.cfg = cfg
        self.on_change = on_change
        self.current: dict | None = None
        self.place: dict | None = None   # geocoded place for self._query
        self._query = None
        self._wake = threading.Event()
        self._thread = None
        self._stop = False
        self.error = ""
        self._load_place()

    # -- main loop ------------------------------------------------------------
    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="weather", daemon=True)
            self._thread.start()
        self._wake.set()

    def stop(self):
        self._stop = True
        self._wake.set()

    def refresh(self):
        """Look the place up again (the setting changed) and fetch now."""
        self._wake.set()

    def query(self) -> str:
        return self.cfg.weather_location.strip() or timezone_city()

    def state(self) -> dict:
        if not self.cfg.weather:
            return {"enabled": False}
        return self.current or {"enabled": True}

    def place_text(self) -> str:
        if self.place and self._query == self.query():
            return self.place["name"] + (f", {self.place['country']}" if self.place.get("country") else "")
        return ""

    # -- worker -----------------------------------------------------------------
    def _run(self):
        while not self._stop:
            self._wake.clear()
            wait = REFRESH_S
            if self.cfg.weather:
                try:
                    self._fetch()
                    self.error = ""
                except Exception as e:  # noqa: BLE001 - network, bad answers: try again later
                    log.info("weather: %s", e)
                    self.error = str(e)
                    wait = RETRY_S
            self._wake.wait(wait)

    def _fetch(self):
        q = self.query()
        if not q:
            raise ValueError("no place set")
        if self.place is None or self._query != q:
            place = geocode(q)
            if place is None:
                self.place, self._query = None, q
                raise ValueError(f"place not found: {q}")
            self.place, self._query = place, q
            self._save_place()
        p = self.place
        data = _get_json(FORECAST, {"latitude": f"{p['lat']:.3f}", "longitude": f"{p['lon']:.3f}",
                                    "current": _CURRENT, "daily": _DAILY, "timezone": "auto",
                                    "forecast_days": 1})
        state = parse_forecast(data, p["name"])
        GLib.idle_add(self._set, state)

    def _set(self, state):
        old = dict(self.current or {}, time=0)
        self.current = state
        if old != dict(state, time=0):
            self.on_change()
        return False

    # the coordinates of the place, so a restart doesn't geocode again
    def _load_place(self):
        try:
            d = json.loads((cache_dir() / "weather-place.json").read_text())
            self.place, self._query = d["place"], d["query"]
        except (OSError, ValueError, KeyError, TypeError):
            pass

    def _save_place(self):
        try:
            cache_dir().mkdir(parents=True, exist_ok=True)
            (cache_dir() / "weather-place.json").write_text(json.dumps({"query": self._query, "place": self.place}))
        except OSError:
            pass
