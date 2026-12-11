#!/usr/bin/env python3
"""Stemsite 'Leukste foto van het Pivo weekend'.

Two ways to run it, both with only the Python standard library:

Local (laptop on the same wifi as the phones):
    python3 server.py   (or double-click 'Start stemsite.command')
    The beamer page is http://127.0.0.1:8000/beamer; only the laptop itself can
    see the ranking.

Online (e.g. in Kubernetes behind a reverse proxy):
    python3 server.py --publieke-url https://stem.example.nl --fotos /data/fotos --data /data
    The beamer opens with the admin link https://.../beheer/<code>, printed at
    startup, or after logging in on /admin.

Getting in (both modes): on first start two random codes are saved in
<data>/codes.json. The QR code on the beamer carries the access code
(.../k/<code>), so scanning it is enough. Whoever types the plain address gets a
login page and needs the password from <data>/wachtwoord.txt (or --wachtwoord);
case and spaces are ignored. Without a password file the plain address is open
locally and closed online.

Admin page /admin (both modes): put a second password in
<data>/admin-wachtwoord.txt (or pass --admin-wachtwoord). It shows the status and
resets the vote; the old votes are kept as stemmen-<date>-<time>.csv. Logging in
there also unlocks the beamer and the quiz, from any device.

Quiz 'Wie is dat?' on /quiz/, for the admin only: quiz.html with its pictures
NN-s.webp (silhouette), NN.webp (in colour) and NN-f.webp (photo) from
<data>/quiz (or --quiz).

Votes are appended to <data>/stemmen.csv, so a restart loses nothing; delete
that file to start over. Photos are the *.jpg files in the photo folder (plus an
optional fotos.json with labels); the folder is re-read when it changes.
"""
import argparse
import csv
import hashlib
import hmac
import json
import os
import random
import re
import secrets
import socket
import sys
import threading
import time
import webbrowser
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.stdout.reconfigure(line_buffering=True)
sys.path.insert(0, HERE)
import qr  # noqa: E402  (our own qr.py next to this file)

ap = argparse.ArgumentParser()
ap.add_argument("--port", type=int, default=8000)
ap.add_argument("--fotos", default=os.path.join(HERE, "fotos"), help="map met de foto's")
ap.add_argument("--data", default=HERE, help="map voor stemmen.csv, uitslag.csv en codes.json")
ap.add_argument("--stemmen", help="pad naar stemmen.csv (standaard in --data)")
ap.add_argument("--publieke-url", help="online modus: het publieke adres, bijv. https://stem.example.nl")
ap.add_argument("--wachtwoord", help="wachtwoord voor de stempagina (of zet het in <data>/wachtwoord.txt)")
ap.add_argument("--admin-wachtwoord", help="wachtwoord voor /admin (of zet het in <data>/admin-wachtwoord.txt)")
ap.add_argument("--quiz", help="map met de foto's van de quiz 'Wie is dat?' (standaard <data>/quiz)")
ap.add_argument("--geen-browser", action="store_true", help="open de beamer-pagina niet automatisch")
args = ap.parse_args()

FOTOS = args.fotos
QUIZ = args.quiz or os.path.join(args.data, "quiz")
QUIZ_RE = re.compile(r"/quiz/fotos/(\d{2}(?:-s|-f)?\.(png|jpg|webp))")
QUIZ_TYPES = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp"}
STEMMEN = args.stemmen or os.path.join(args.data, "stemmen.csv")
ONLINE = bool(args.publieke_url)
PUBLIC = (args.publieke_url or "").rstrip("/")

# ---------------------------------------------------------------- codes
_codes_path = os.path.join(args.data, "codes.json")
if os.path.exists(_codes_path):
    CODES = json.load(open(_codes_path, encoding="utf-8"))
else:
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
    CODES = {k: "".join(secrets.choice(alphabet) for _ in range(8)) for k in ("toegang", "beheer")}
    with open(_codes_path, "w", encoding="utf-8") as fh:
        json.dump(CODES, fh)

# ---------------------------------------------------------------- password
PW_FILE = os.path.join(args.data, "wachtwoord.txt")
ADMIN_PW_FILE = os.path.join(args.data, "admin-wachtwoord.txt")
_pw_cache = {}    # path -> (mtime, value)
_fails = {}       # client -> timestamps of failed logins
MAX_FAILS, FAIL_WINDOW = 10, 600


def norm_pw(s):
    return re.sub(r"\s+", "", s).lower()


def _read_pw(arg, path):
    """A password from the command line or a file ('' = none). Files are re-read when they change."""
    if arg:
        return norm_pw(arg)
    try:
        mtime = os.stat(path).st_mtime_ns
    except OSError:
        return ""
    cached = _pw_cache.get(path)
    if not cached or cached[0] != mtime:
        with open(path, encoding="utf-8") as fh:
            cached = _pw_cache[path] = (mtime, norm_pw(fh.read()))
    return cached[1]


def password():
    return _read_pw(args.wachtwoord, PW_FILE)


def admin_password():
    return _read_pw(args.admin_wachtwoord, ADMIN_PW_FILE)


def pw_token(pw, purpose=b"pivo-stem"):
    # The cookie holds a token derived from the password, never the password itself.
    return hmac.new(pw.encode("utf-8"), purpose, hashlib.sha256).hexdigest()[:32]


# ---------------------------------------------------------------- photo pool
lock = threading.Lock()
POOL, POOLSET, META = [], set(), {}
_pool_stamp = {"mtime": None}


def load_pool():
    """(Re)read the photo folder when it changed. Call with the lock held."""
    global POOL, POOLSET, META
    try:
        mtime = os.stat(FOTOS).st_mtime_ns
    except OSError:
        mtime = None
    meta_file = os.path.join(FOTOS, "fotos.json")
    if os.path.exists(meta_file):
        mtime = (mtime, os.stat(meta_file).st_mtime_ns)
    if mtime == _pool_stamp["mtime"]:
        return
    _pool_stamp["mtime"] = mtime
    names = os.listdir(FOTOS) if os.path.isdir(FOTOS) else []
    POOL = sorted(f[:-4] for f in names if re.fullmatch(r"[\w-]+\.jpg", f))
    POOLSET = set(POOL)
    try:
        META = json.load(open(meta_file, encoding="utf-8")) if os.path.exists(meta_file) else {}
    except (OSError, ValueError):
        META = {}
    _rank_cache["n"] = -1


votes = []        # (voter, a, b, winner)
issued = {}       # voter -> (a, b) the pair they are looking at now
seen = {}         # voter -> set of frozenset pairs this voter already judged
state = {"open": True}
_rank_cache = {"n": -1, "rank": []}

with lock:
    load_pool()
if not ONLINE and len(POOL) < 2:
    sys.exit(f"Er moeten minstens 2 foto's in {FOTOS} staan.")

if os.path.exists(STEMMEN):
    with open(STEMMEN, newline="", encoding="utf-8") as fh:
        for row in csv.reader(fh, delimiter=";"):
            if len(row) == 5 and row[0] != "tijd" and row[4] in (row[2], row[3]):
                votes.append((row[1], row[2], row[3], row[4]))
                seen.setdefault(row[1], set()).add(frozenset((row[2], row[3])))


def pool_votes():
    """Votes between photos that are still in the pool."""
    return [v for v in votes if v[1] in POOLSET and v[2] in POOLSET]


def ranking():
    """Bradley-Terry strengths (MM algorithm), with one virtual win and loss per photo as prior."""
    if _rank_cache["n"] == len(votes):
        return _rank_cache["rank"]
    if not POOL:
        return []
    wins = {p: 1.0 for p in POOL}
    games = {p: 0 for p in POOL}
    real_wins = {p: 0 for p in POOL}
    pairs = {}
    for _, a, b, w in pool_votes():
        wins[w] += 1
        real_wins[w] += 1
        games[a] += 1
        games[b] += 1
        key = (a, b) if a < b else (b, a)
        pairs[key] = pairs.get(key, 0) + 1
    opp = {p: [] for p in POOL}
    for (a, b), n in pairs.items():
        opp[a].append((b, n))
        opp[b].append((a, n))
    s = {p: 1.0 for p in POOL}
    for _ in range(200):
        new = {}
        for p in POOL:
            denom = 2.0 / (s[p] + 1.0) + sum(n / (s[p] + s[q]) for q, n in opp[p])
            new[p] = wins[p] / denom
        g = 1.0
        for v in new.values():
            g *= v ** (1.0 / len(new))
        s = {p: v / g for p, v in new.items()}
    rank = sorted(POOL, key=lambda p: (-s[p], -real_wins[p], p))
    result = [{
        "id": p, "score": round(s[p], 3), "gewonnen": real_wins[p], "duels": games[p],
        "label": META.get(p, {}).get("label", ""), "set": META.get(p, {}).get("set"),
    } for p in rank]
    _rank_cache.update(n=len(votes), rank=result)
    return result


def next_pair(voter):
    if len(POOL) < 2:
        return {"leeg": True}
    games = {p: 0 for p in POOL}
    for _, a, b, _w in pool_votes():
        games[a] += 1
        games[b] += 1
    mine = seen.setdefault(voter, set())
    avoid = set(issued.get(voter, ()))
    pair = None
    # Once every photo has had a few duels, half of the pairs are duels between the top 8.
    if len(votes) >= 3 * len(POOL) and random.random() < 0.5:
        top = [r["id"] for r in ranking()[:8]]
        h2h = {}
        for _, a, b, _w in pool_votes():
            h2h[frozenset((a, b))] = h2h.get(frozenset((a, b)), 0) + 1
        cands = [(h2h.get(frozenset((x, y)), 0) + random.random(), x, y)
                 for i, x in enumerate(top) for y in top[i + 1:] if frozenset((x, y)) not in mine]
        if cands:
            _, x, y = min(cands)
            pair = (x, y)
    if pair is None:
        order = sorted(POOL, key=lambda p: games[p] + random.random() * 2)
        a = next((p for p in order if p not in avoid), order[0])
        b = next((p for p in order if p != a and p not in avoid and frozenset((a, p)) not in mine), None)
        if b is None:
            b = random.choice([p for p in POOL if p != a])
        pair = (a, b)
    pair = tuple(random.sample(pair, 2))
    issued[voter] = pair
    return {"a": pair[0], "b": pair[1]}


def reset_votes():
    """Start a new vote. Call with the lock held. Returns the archive file name ('' if none)."""
    archief = ""
    if os.path.exists(STEMMEN):
        if votes:
            archief = os.path.join(os.path.dirname(STEMMEN) or ".", time.strftime("stemmen-%Y%m%d-%H%M%S.csv"))
            os.replace(STEMMEN, archief)
        else:
            os.remove(STEMMEN)
    votes.clear()
    issued.clear()
    seen.clear()
    state["open"] = True
    _rank_cache["n"] = -1
    return os.path.basename(archief)


def write_uitslag():
    with open(os.path.join(args.data, "uitslag.csv"), "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh, delimiter=";")
        w.writerow(["plek", "foto", "moment", "set", "printbestand", "origineel", "gewonnen", "duels", "score"])
        for i, r in enumerate(ranking(), 1):
            m = META.get(r["id"], {})
            w.writerow([i, r["id"], r["label"], m.get("set", ""), m.get("print", ""), m.get("origineel", ""),
                        r["gewonnen"], r["duels"], r["score"]])


def quiz_count():
    try:
        return sum(1 for f in os.listdir(QUIZ) if re.fullmatch(r"\d{2}-s\.(png|webp)", f))
    except OSError:
        return 0


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))  # no packet is sent; this only picks the outgoing interface
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


PAGES = {"/": "stem.html", "/beamer": "beamer.html"}
VOTER_RE = re.compile(r"[A-Za-z0-9-]{8,64}")
NO_ACCESS = """<!DOCTYPE html><html lang="nl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Leukste foto</title>
<style>body{margin:0;min-height:100vh;display:grid;place-items:center;background:#0b0b0c;color:#f4f1ea;
font-family:system-ui,-apple-system,sans-serif;text-align:center;padding:24px;box-sizing:border-box}
h1{font-size:26px;margin:0 0 10px}p{color:#a9a49a;font-size:17px;margin:0}</style></head>
<body><div><h1>Scan de QR-code op de beamer</h1><p>Dan kun je stemmen op de leukste foto.</p></div></body></html>"""


class Handler(BaseHTTPRequestHandler):
    server_version = "Stemsite"

    def log_message(self, *a):
        pass

    def cookie(self, name):
        c = SimpleCookie()
        try:
            c.load(self.headers.get("Cookie", ""))
        except Exception:
            return ""
        return c[name].value if name in c else ""

    def is_admin(self):
        apw = admin_password()
        if apw and secrets.compare_digest(self.cookie("pivo_a"), pw_token(apw, b"pivo-admin")):
            return True
        if ONLINE:
            return secrets.compare_digest(self.cookie("pivo_b"), CODES["beheer"])
        return self.client_address[0] in ("127.0.0.1", "::1", "::ffff:127.0.0.1")

    def is_voter(self):
        # In through the QR code (access code), the password, or as admin.
        if self.is_admin() or secrets.compare_digest(self.cookie("pivo_t"), CODES["toegang"]):
            return True
        pw = password()
        if pw:
            return secrets.compare_digest(self.cookie("pivo_w"), pw_token(pw))
        return not ONLINE

    def client(self):
        if ONLINE:  # behind the proxy: the first X-Forwarded-For entry is the visitor
            fwd = self.headers.get("X-Forwarded-For", "").split(",")[0].strip()
            if fwd:
                return fwd
        return self.client_address[0]

    def send(self, code, body, ctype="application/json; charset=utf-8", cache="no-store", headers=()):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False)
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def login(self, name, code, target):
        secure = "; Secure" if PUBLIC.startswith("https://") else ""
        cookie = f"{name}={code}; Path=/; Max-Age=172800; HttpOnly; SameSite=Lax{secure}"
        self.send(303, "", "text/plain", headers=(("Set-Cookie", cookie), ("Location", target)))

    def page(self, name, code=200):
        with open(os.path.join(HERE, name), encoding="utf-8") as fh:
            return self.send(code, fh.read(), "text/html; charset=utf-8")

    def do_GET(self):
        u = urlparse(self.path)
        path, q = u.path, parse_qs(u.query)
        if path == "/healthz":
            return self.send(200, "ok", "text/plain")
        if path == "/favicon.ico":
            return self.send(204, b"", "image/x-icon")
        m = re.fullmatch(r"/(k|beheer)/([a-z0-9]{1,32})", path)
        if m and (ONLINE or m.group(1) == "k"):
            kind, code = m.groups()
            key, name, target = ("toegang", "pivo_t", "/") if kind == "k" else ("beheer", "pivo_b", "/beamer")
            if secrets.compare_digest(code, CODES[key]):
                return self.login(name, code, target)
            if password():  # an old or mistyped QR link: offer the password instead
                return self.send(303, "", "text/plain", headers=(("Location", "/"),))
            return self.send(403, NO_ACCESS, "text/html; charset=utf-8")
        if path == "/admin":  # the page itself holds no data; it logs in and calls /api/admin/*
            return self.page("admin.html")
        admin = self.is_admin()
        if path in ("/quiz", "/quiz/"):  # the quiz "Wie is dat?" is for the beamer only
            if not admin:
                return self.send(303, "", "text/plain", headers=(("Location", "/admin"),))
            if path == "/quiz":  # the page loads its pictures from fotos/, relative to /quiz/
                return self.send(301, "", "text/plain", headers=(("Location", "/quiz/"),))
            return self.page("quiz.html")
        m = QUIZ_RE.fullmatch(path)
        if m:
            if not admin:
                return self.send(403, {"fout": "geen toegang"})
            try:
                with open(os.path.join(QUIZ, m.group(1)), "rb") as fh:
                    data = fh.read()
            except OSError:
                return self.send(404, {"fout": "niet gevonden"})
            return self.send(200, data, QUIZ_TYPES[m.group(2)], "private, max-age=86400")
        if path == "/beamer" and ONLINE and not admin:
            return self.send(403, NO_ACCESS, "text/html; charset=utf-8")
        if path in PAGES:
            if not self.is_voter():
                if password():
                    return self.page("login.html")
                return self.send(403, NO_ACCESS, "text/html; charset=utf-8")
            return self.page(PAGES[path])
        if path in ("/qr.svg", "/api/info") and not admin:  # the QR link carries the access code
            return self.send(403, {"fout": "geen toegang"})
        if path == "/qr.svg":
            return self.send(200, qr.svg(phone_url()), "image/svg+xml")
        if path == "/api/info":
            with lock:
                load_pool()
                return self.send(200, {"url": phone_url(), "site": site_url(), "fotos": len(POOL), "beheer": admin,
                                       "wachtwoord": bool(password())})
        if path == "/api/stand":
            if ONLINE and not admin:
                return self.send(403, {"fout": "geen toegang"})
            with lock:
                load_pool()
                out = {"stemmen": len(votes), "stemmers": len({v[0] for v in votes}), "open": state["open"]}
                if admin:  # only the beamer gets to see the ranking
                    out["ranking"] = ranking()
            return self.send(200, out)
        if path == "/api/admin/status":
            if not admin:
                return self.send(403, {"fout": "geen toegang", "ingesteld": bool(admin_password())})
            with lock:
                load_pool()
                return self.send(200, {"stemmen": len(votes), "stemmers": len({v[0] for v in votes}),
                                       "open": state["open"], "fotos": len(POOL),
                                       "wachtwoord": bool(password()), "quiz": quiz_count()})
        if not self.is_voter():
            return self.send(403, {"fout": "geen toegang"})
        m = re.fullmatch(r"/fotos/([\w-]+)\.jpg", path)
        if m:
            with lock:
                load_pool()
                ok = m.group(1) in POOLSET
            if ok:
                with open(os.path.join(FOTOS, m.group(1) + ".jpg"), "rb") as fh:
                    return self.send(200, fh.read(), "image/jpeg", "private, max-age=86400")
        if path == "/api/pair":
            voter = (q.get("v") or [""])[0]
            if not VOTER_RE.fullmatch(voter):
                return self.send(400, {"fout": "ongeldige stemmer"})
            with lock:
                load_pool()
                if not state["open"]:
                    return self.send(200, {"gesloten": True})
                return self.send(200, next_pair(voter))
        self.send(404, {"fout": "niet gevonden"})

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/login":
            return self.do_login(password(), "pivo_w", b"pivo-stem", "/", "/")
        if path == "/admin/login":
            return self.do_login(admin_password(), "pivo_a", b"pivo-admin", "/admin", "/admin")
        if path in ("/api/sluit", "/api/open", "/api/admin/reset"):
            # The custom header forces a CORS preflight, which this server never grants,
            # so another website cannot make a visitor's browser send these.
            if not self.is_admin() or self.headers.get("X-Stemsite") != "1":
                return self.send(403, {"fout": "alleen voor beheer"})
        if path == "/api/admin/reset":
            with lock:
                archief = reset_votes()
            return self.send(200, {"ok": True, "archief": archief})
        if path in ("/api/sluit", "/api/open"):
            with lock:
                load_pool()
                state["open"] = path == "/api/open"
                if not state["open"]:
                    write_uitslag()
            return self.send(200, {"open": state["open"]})
        if path != "/api/vote":
            return self.send(404, {"fout": "niet gevonden"})
        if not self.is_voter():
            return self.send(403, {"fout": "geen toegang"})
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if n > 2000:
                raise ValueError
            body = json.loads(self.rfile.read(n) or b"{}")
            voter, a, b, w = (str(body.get(k, "")) for k in ("v", "a", "b", "w"))
        except (ValueError, json.JSONDecodeError):
            return self.send(400, {"fout": "ongeldig verzoek"})
        if not VOTER_RE.fullmatch(voter):
            return self.send(400, {"fout": "ongeldige stemmer"})
        with lock:
            load_pool()
            if not state["open"]:
                return self.send(200, {"gesloten": True})
            if set(issued.get(voter, ())) != {a, b} or w not in (a, b):
                # stale or duplicate tap: ignore it and just hand out a fresh pair
                return self.send(200, {"ok": False, "next": next_pair(voter)})
            votes.append((voter, a, b, w))
            seen.setdefault(voter, set()).add(frozenset((a, b)))
            new_file = not os.path.exists(STEMMEN)
            with open(STEMMEN, "a", newline="", encoding="utf-8") as fh:
                wr = csv.writer(fh, delimiter=";")
                if new_file:
                    wr.writerow(["tijd", "stemmer", "a", "b", "winnaar"])
                wr.writerow([time.strftime("%H:%M:%S"), voter, a, b, w])
            return self.send(200, {"ok": True, "next": next_pair(voter)})


def _do_login(self, pw, cookie, purpose, ok_target, fail_target):
    if not pw:
        return self.send(303, "", "text/plain", headers=(("Location", ok_target),))
    who, now = cookie + ":" + self.client(), time.time()
    with lock:
        recent = [t for t in _fails.get(who, []) if now - t < FAIL_WINDOW]
        _fails[who] = recent
    if len(recent) >= MAX_FAILS:
        return self.send(303, "", "text/plain", headers=(("Location", fail_target + "?fout=wacht"),))
    try:
        n = int(self.headers.get("Content-Length", "0"))
        if n > 1000:
            raise ValueError
        given = (parse_qs(self.rfile.read(n).decode("utf-8", "replace")).get("wachtwoord") or [""])[0]
    except ValueError:
        given = ""
    if secrets.compare_digest(norm_pw(given).encode("utf-8"), pw.encode("utf-8")):
        with lock:
            _fails.pop(who, None)
        return self.login(cookie, pw_token(pw, purpose), ok_target)
    with lock:
        _fails.setdefault(who, []).append(now)
    time.sleep(0.7)  # slows down guessing
    return self.send(303, "", "text/plain", headers=(("Location", fail_target + "?fout=1"),))


Handler.do_login = _do_login


def port_taken(port):
    # Another program may already listen on 127.0.0.1 only; then binding 0.0.0.0 still works,
    # but the beamer (localhost) would end up at that other program. So check explicitly.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


server = None
for port in range(args.port, args.port + 10):
    if port_taken(port):
        continue
    try:
        server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
        break
    except OSError:
        continue
if server is None:
    sys.exit(f"Geen vrije poort gevonden tussen {args.port} en {args.port + 9}.")
server.daemon_threads = True

print()
print("  Stemsite 'Leukste foto' draait!")
print(f"  {len(POOL)} foto's, {len(votes)} stemmen al binnen.")
print()
LAN_URL = "" if ONLINE else f"http://{lan_ip()}:{port}/"


def site_url():
    """The plain address, to type in (then the password is needed)."""
    return LAN_URL if not ONLINE else f"{PUBLIC}/"


def phone_url():
    """What the QR code points at: the access link, which needs no password."""
    return f"{site_url()}k/{CODES['toegang']}"


pw_note = "aan" if password() else "uit (zet het in " + PW_FILE + ")"
admin_note = "/admin, wachtwoord aan" if admin_password() else "uit (zet het in " + ADMIN_PW_FILE + ")"
if ONLINE:
    BEAMER_URL = f"{PUBLIC}/beheer/{CODES['beheer']}"
    print(f"  Beamer:      {BEAMER_URL}")
    print(f"  Telefoons:   {phone_url()}  (QR-code, geen wachtwoord nodig)")
    print(f"               {site_url()}  (met wachtwoord)")
    print(f"  Wachtwoord:  {pw_note}")
    print(f"  Beheer:      {admin_note}")
    print(f"  Luistert op poort {port}.\n")
else:
    ip = LAN_URL.split("//")[1].split(":")[0]
    BEAMER_URL = f"http://127.0.0.1:{port}/beamer"
    print(f"  Beamer (op deze laptop):  {BEAMER_URL}")
    print(f"  Telefoons:                {phone_url()}  (QR-code, geen wachtwoord nodig)")
    print(f"                            {site_url()}  (met wachtwoord)")
    print(f"  Wachtwoord:               {pw_note}")
    print(f"  Beheer:                   {admin_note}")
    if ip == "127.0.0.1":
        print("\n  LET OP: geen netwerk gevonden. Verbind de laptop met de wifi en herstart.")
    print("\n  Telefoons moeten op dezelfde wifi zitten als deze laptop.")
    print("  Vraagt macOS of Python inkomende verbindingen mag accepteren: klik 'Sta toe'.")
    print("  Stoppen: sluit dit venster of druk op Ctrl+C.\n")
    if not args.geen_browser:
        threading.Timer(0.8, lambda: webbrowser.open(BEAMER_URL)).start()
try:
    server.serve_forever()
except KeyboardInterrupt:
    print("\n  Gestopt.")
