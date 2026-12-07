"""A small stand-in for a Nextcloud server with the Deck app, for the tests and for trying the
notes on a device without a real server:

    python3 host/tests/deck_mock.py 8099      # user "test", password "secret"

It implements what screencasting/deck.py uses: Login Flow v2, the board list, stacks with their
cards (ETag / If-None-Match), and creating, updating, moving, archiving and deleting cards.
"""
import base64
import copy
import hashlib
import json
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

USER, PASSWORD = "test", "secret"
API = "/index.php/apps/deck/api/v1.0"


def sample_data() -> dict:
    def card(cid, title, desc="", order=0, due=None, labels=()):
        return {"id": cid, "title": title, "description": desc, "type": "plain", "owner": USER,
                "order": order, "duedate": due, "archived": False, "deletedAt": 0, "done": None,
                "labels": [{"id": i, "title": t, "color": c} for i, (t, c) in enumerate(labels)]}
    return {
        "boards": [
            {"id": 1, "title": "Kişisel", "color": "0082c9", "archived": False, "deletedAt": 0},
            {"id": 2, "title": "İş", "color": "e9322d", "archived": False, "deletedAt": 0},
            {"id": 3, "title": "Eski", "color": "999999", "archived": True, "deletedAt": 0},
        ],
        "stacks": {
            1: [
                {"id": 10, "title": "Yapılacaklar", "order": 0, "deletedAt": 0, "cards": [
                    card(100, "Market alışverişi", "- [ ] süt\n- [x] ekmek\n- [ ] yumurta", 0,
                         labels=[("Ev", "31CC7C")]),
                    card(101, "Faturayı öde", "Elektrik faturası", 1, due="2026-12-01T09:00:00+00:00",
                         labels=[("Acil", "FF5470")]),
                    card(102, "Kitap: Dune bitir", "", 2),
                    card(103, "Arşivlenmiş", "", 3),
                ]},
                {"id": 11, "title": "Yapılıyor", "order": 1, "deletedAt": 0, "cards": [
                    card(110, "Screen Casting 0.3", "Deck notları ve hava durumu", 0, labels=[("Proje", "317CCC")]),
                ]},
                {"id": 12, "title": "Bitti", "order": 2, "deletedAt": 0},
            ],
            2: [
                {"id": 20, "title": "Gelen", "order": 0, "deletedAt": 0, "cards": [
                    card(200, "Toplantı notları", "Pazartesi 10:00", 0, due="2030-01-06T10:00:00+03:00"),
                ]},
            ],
        },
    }


class DeckMock:
    def __init__(self, port: int = 0, polls_before_login: int = 1):
        self.data = sample_data()
        self.data["stacks"][1][0]["cards"][3]["archived"] = True
        self.lock = threading.Lock()
        self.next_id = 1000
        self.requests: list[tuple[str, str, dict | None]] = []
        self.polls = 0
        self.polls_before_login = polls_before_login
        mock = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def _body(self):
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b""
                if self.headers.get("Content-Type", "").startswith("application/x-www-form-urlencoded"):
                    from urllib.parse import parse_qs
                    return {k: v[0] for k, v in parse_qs(raw.decode()).items()}
                return json.loads(raw) if raw else None

            def _send(self, status, obj=None, headers=None):
                raw = json.dumps(obj).encode() if obj is not None else b""
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(raw)

            def _authed(self):
                want = "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
                return self.headers.get("Authorization") == want and self.headers.get("OCS-APIRequest") == "true"

            def _handle(self, method):
                body = self._body() if method in ("POST", "PUT", "DELETE") else None
                path = self.path.split("?")[0]
                mock.requests.append((method, path, body))
                base = f"http://127.0.0.1:{mock.port}"
                if path == "/index.php/login/v2" and method == "POST":
                    return self._send(200, {"poll": {"token": "tok", "endpoint": base + "/login/v2/poll"},
                                            "login": base + "/login/v2/flow/abc"})
                if path == "/login/v2/poll" and method == "POST":
                    mock.polls += 1
                    if (body or {}).get("token") != "tok" or mock.polls <= mock.polls_before_login:
                        return self._send(404, [])
                    return self._send(200, {"server": "http://wrong.example", "loginName": USER, "appPassword": PASSWORD})
                if path == "/ocs/v2.php/core/apppassword" and method == "DELETE":
                    return self._send(200 if self._authed() else 401, {})
                if not path.startswith(API):
                    return self._send(404, {"message": "not found"})
                if not self._authed():
                    return self._send(401, {"message": "unauthorized"})
                with mock.lock:
                    status, obj, headers = mock.route(method, path[len(API):], body, self.headers)
                return self._send(status, obj, headers)

            def do_GET(self):
                self._handle("GET")

            def do_POST(self):
                self._handle("POST")

            def do_PUT(self):
                self._handle("PUT")

            def do_DELETE(self):
                self._handle("DELETE")

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"

    def start(self):
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def stop(self):
        self.server.shutdown()
        self.server.server_close()

    # -- the API --------------------------------------------------------------------
    def _find(self, cid):
        for b, stacks in self.data["stacks"].items():
            for st in stacks:
                for c in st.get("cards") or []:
                    if c["id"] == cid:
                        return b, st, c
        return None, None, None

    def _stack(self, b, sid):
        return next((s for s in self.data["stacks"].get(b, []) if s["id"] == sid), None)

    def route(self, method, path, body, headers):
        if path == "/boards" and method == "GET":
            return 200, copy.deepcopy(self.data["boards"]), {}
        m = re.fullmatch(r"/boards/(\d+)", path)
        if m and method == "GET":
            # like Deck: the board's ETag changes with any card on it
            b = next((b for b in self.data["boards"] if b["id"] == int(m[1])), None)
            if b is None:
                return 404, {"message": "board not found"}, {}
            etag = '"' + hashlib.md5(json.dumps([b, self.data["stacks"].get(b["id"])], sort_keys=True).encode()).hexdigest() + '"'
            if headers.get("If-None-Match") == etag:
                return 304, None, {"ETag": etag}
            return 200, dict(b, ETag=etag.strip('"')), {"ETag": etag}
        m = re.fullmatch(r"/boards/(\d+)/stacks", path)
        if m and method == "GET":
            stacks = copy.deepcopy(self.data["stacks"].get(int(m[1]), []))
            for st in stacks:  # like Deck: archived cards are not listed
                st["cards"] = [c for c in st.get("cards") or [] if not c["archived"]]
                if not st["cards"]:
                    st.pop("cards")
            # (the Deck of Nextcloud 32 sends no ETag here: the board's one tells about changes)
            return 200, stacks, {}
        m = re.fullmatch(r"/boards/(\d+)/stacks/(\d+)/cards", path)
        if m and method == "POST":
            st = self._stack(int(m[1]), int(m[2]))
            if st is None or not (body or {}).get("title"):
                return 400, {"message": "bad request"}, {}
            self.next_id += 1
            card = {"id": self.next_id, "title": body["title"], "description": body.get("description", ""),
                    "type": body.get("type", "plain"), "owner": USER, "order": body.get("order", 999),
                    "duedate": None, "archived": False, "deletedAt": 0, "done": None, "labels": []}
            st.setdefault("cards", []).append(card)
            return 200, card, {}
        m = re.fullmatch(r"/boards/(\d+)/stacks/(\d+)/cards/(\d+)(/\w+)?", path)
        if not m:
            return 404, {"message": "no route"}, {}
        b, sid, cid, verb = int(m[1]), int(m[2]), int(m[3]), m[4]
        cb, st, card = self._find(cid)
        if card is None or cb != b:
            return 404, {"message": "card not found"}, {}
        if verb is None and method == "PUT":
            if not body or not body.get("title") or not body.get("owner") or not body.get("type"):
                return 400, {"message": "title, type and owner are required"}, {}
            card.update(title=body["title"], description=body.get("description", ""), order=body.get("order", 0),
                        duedate=body.get("duedate"))
            return 200, card, {}
        if verb is None and method == "DELETE":
            st["cards"].remove(card)
            return 200, card, {}
        if verb == "/archive" and method == "PUT":
            card["archived"] = True
            return 200, card, {}
        if verb == "/reorder" and method == "PUT":
            # like Nextcloud: the route's stackId wins over the body's
            target = self._stack(b, sid)
            if target is None:
                return 400, {"message": "bad stack"}, {}
            st["cards"].remove(card)
            cards = sorted(target.setdefault("cards", []), key=lambda c: (c["order"], c["id"]))
            cards.insert(max(0, int(body.get("order", 0))), card)
            for i, c in enumerate(cards):
                c["order"] = i
            target["cards"] = cards
            return 200, cards, {}
        return 405, {"message": "method"}, {}


if __name__ == "__main__":
    mock = DeckMock(int(sys.argv[1]) if len(sys.argv) > 1 else 8099)
    print(f"Deck mock on {mock.url} (user {USER}, password {PASSWORD})", flush=True)
    mock.server.serve_forever()
