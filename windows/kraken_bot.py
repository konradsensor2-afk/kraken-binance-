# -*- coding: utf-8 -*-
"""
KRAKEN BOT 3D
Automatyczny bot do gieldy Kraken + panel 3D w przegladarce.

Start:  kliknij START.bat   (albo w konsoli:  python kraken_bot.py)
Panel:  http://127.0.0.1:8765   (otwiera sie sam)

Dziala na czystym Pythonie 3.8+ (rowniez 3.14 32-bit) - nic nie trzeba instalowac.
"""

import base64
import hashlib
import hmac
import json
import math
import os
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from collections import deque
from datetime import datetime
from decimal import Decimal, ROUND_DOWN
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# ======================= USTAWIENIA =======================
PORT = 8765
API_URL = "https://api.kraken.com"
UA = "KrakenBot3D/1.0"
CYCLE_SEC = 15            # co ile sekund bot sprawdza caly rynek
MAX_POS = {"HOSSA": 8, "BOKI": 6, "BESSA": 4}   # ile monet naraz - zalezy od rynku
REVIEW_SEC = 30 * 60      # po ilu minutach bot sprawdza czy jego decyzja byla dobra
MIN_HISTORY = 8           # ile odczytow potrzebuje zanim zacznie kupowac
MIN_LIQUIDITY = 150000.0  # minimalny obrot 24h (w walucie rozliczeniowej)
MAX_SPREAD = 0.6          # max roznica kupno/sprzedaz w %
MAX_HOLD_SEC = 4 * 3600   # po tylu godzinach sprzedaje, jesli jest na plusie
DEMO_START = 1000.0       # wirtualna gotowka w trybie DEMO

QUOTES = ["ZEUR", "ZUSD", "USDT", "USDC", "ZGBP", "ZCHF", "ZCAD", "ZAUD"]
STABLE = {"USD", "EUR", "GBP", "CHF", "CAD", "AUD", "JPY", "PLN", "USDT", "USDC",
          "DAI", "PYUSD", "EURT", "TUSD", "USDG", "RLUSD", "EURC", "EURR", "USDE",
          "USDS", "UST", "FDUSD", "USDD", "USDQ", "EUROP", "USD1", "ZUSD", "ZEUR"}
NICE = {"XBT": "BTC", "XDG": "DOGE"}
APP_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = APP_DIR        # na Androidzie: katalog danych aplikacji

try:                      # certyfikaty SSL (wazne na Androidzie)
    import ssl
    import certifi
    SSL_CTX = ssl.create_default_context(cafile=certifi.where())
except Exception:
    SSL_CTX = None

STRATS = ["momentum", "wybicie", "odbicie"]
STRAT_PL = {"momentum": "Momentum (jazda z trendem)", "wybicie": "Wybicie (nowy szczyt)",
            "odbicie": "Odbicie (kupno po spadku)"}
FIT = {"HOSSA": {"momentum": 1.3, "wybicie": 1.1, "odbicie": 0.6},
       "BOKI": {"momentum": 0.9, "wybicie": 1.2, "odbicie": 1.0},
       "BESSA": {"momentum": 0.5, "wybicie": 0.7, "odbicie": 1.3}}

DEF_BRAIN = {"min_score": 0.6, "k_tp": 2.5, "k_trail": 0.4, "k_risk": 3.0, "ext": 1.5,
             "trades": 0, "wins": 0, "losses": 0, "pnl": 0.0,
             "coins": {}, "hours": {}, "peaks": [],
             "strat": {s: {"w": 1.0, "wins": 0, "losses": 0, "pnl": 0.0, "sumwin": 0.0, "sumloss": 0.0}
                       for s in STRATS},
             "fit": {r: dict(v) for r, v in FIT.items()}}

LOG = deque(maxlen=200)


# ======================= POMOCNICZE =======================
def log(msg):
    line = "[%s] %s" % (datetime.now().strftime("%H:%M:%S"), msg)
    LOG.append(line)
    try:
        print(line)
    except Exception:
        pass


def fpath(name):
    return os.path.join(DATA_DIR, name)


def panel_bytes():
    try:
        with open(os.path.join(APP_DIR, "panel.html"), "rb") as f:
            return f.read()
    except Exception:
        import panel_html          # wersja wbudowana (Android)
        return panel_html.HTML.encode("utf-8")


def load_json(name, default):
    try:
        with open(fpath(name), "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(name, data):
    try:
        tmp = fpath(name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, fpath(name))
    except Exception as e:
        log("Nie zapisano %s: %s" % (name, e))


def fnum(x, d=0.0):
    try:
        v = float(x)
        return v if math.isfinite(v) else d
    except Exception:
        return d


def pct(a, b):
    return (a - b) / b * 100.0 if b else 0.0


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


def dec_str(v, decimals):
    """Zaokragla w dol do liczby miejsc wymaganej przez Kraken."""
    try:
        q = Decimal(1).scaleb(-int(decimals))
        return format(Decimal(repr(float(v))).quantize(q, rounding=ROUND_DOWN), "f")
    except Exception:
        return "0"


def amt(v):
    v = fnum(v)
    if v >= 1000:
        return "%.2f" % v
    if v >= 1:
        return "%.4f" % v
    return ("%.8f" % v).rstrip("0").rstrip(".") or "0"


def clean(o):
    """Usuwa NaN/inf zeby przegladarka zawsze dostala poprawny JSON."""
    if isinstance(o, float):
        return o if math.isfinite(o) else 0.0
    if isinstance(o, dict):
        return {str(k): clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple, deque)):
        return [clean(v) for v in o]
    return o


# ======================= KRAKEN API =======================
PL_ERR = {
    "EAPI:Invalid key": "Zły API key (sprawdź czy wkleiłeś cały)",
    "EAPI:Invalid signature": "Zły Private key (secret) – skopiuj go jeszcze raz",
    "EAPI:Invalid nonce": "Błąd nonce – zrób osobny klucz API tylko dla bota",
    "EGeneral:Permission denied": "Klucz nie ma uprawnień – zaznacz Query Funds, Query Orders i Create & Modify Orders",
    "EOrder:Insufficient funds": "Za mało środków na koncie",
    "EAPI:Rate limit exceeded": "Za dużo zapytań – zwalniam",
    "EService:Unavailable": "Kraken chwilowo niedostępny",
    "EService:Busy": "Kraken przeciążony",
    "EOrder:Order minimum not met": "Za mała kwota zlecenia",
}


class KrakenError(Exception):
    pass


def kraken_sign(path, nonce, postdata, secret):
    sha = hashlib.sha256((str(nonce) + postdata).encode("utf-8")).digest()
    mac = hmac.new(base64.b64decode(secret), path.encode("utf-8") + sha, hashlib.sha512)
    return base64.b64encode(mac.digest()).decode("ascii")


class Kraken:
    def __init__(self):
        self.key = ""
        self.secret = ""
        self._nonce = 0
        self._plock = threading.Lock()
        self._publock = threading.Lock()
        self._last_public = 0.0

    def _open(self, req):
        try:
            with urllib.request.urlopen(req, timeout=15, context=SSL_CTX) as r:
                raw = r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            raise KrakenError("HTTP %s od Kraken" % e.code)
        except urllib.error.URLError as e:
            why = str(getattr(e, "reason", e))
            if "CERTIFICATE" in why.upper() or "SSL" in why.upper():
                raise KrakenError("Problem z certyfikatem SSL w Pythonie – zaktualizuj Pythona lub uruchom "
                                  "'Install Certificates' (%s)" % why)
            raise KrakenError("Brak internetu / Kraken nieosiągalny (%s)" % why)
        except Exception as e:
            raise KrakenError("Błąd sieci: %s" % e)
        try:
            data = json.loads(raw)
        except Exception:
            raise KrakenError("Dziwna odpowiedź z Kraken")
        errs = data.get("error") or []
        if errs:
            txt = []
            for e in errs:
                e = str(e)
                txt.append(next((v for k, v in PL_ERR.items() if e.startswith(k)), e))
            raise KrakenError(", ".join(txt))
        return data.get("result", {}) or {}

    def public(self, method, params=None):
        with self._publock:
            wait = 0.6 - (time.time() - self._last_public)
            if wait > 0:
                time.sleep(wait)
            self._last_public = time.time()
        url = API_URL + "/0/public/" + method
        if params:
            url += "?" + urllib.parse.urlencode(params)
        return self._open(urllib.request.Request(url, headers={"User-Agent": UA}))

    def private(self, method, params=None):
        if not self.key or not self.secret:
            raise KrakenError("Brak kluczy API")
        with self._plock:
            nonce = max(int(time.time() * 1000000), self._nonce + 1)   # mikrosekundy - zawsze rosnie
            self._nonce = nonce
            p = dict(params or {})
            p["nonce"] = str(nonce)
            post = urllib.parse.urlencode(p)
            path = "/0/private/" + method
            try:
                sig = kraken_sign(path, nonce, post, self.secret)
            except Exception:
                raise KrakenError("Private key (secret) jest niepoprawny")
            req = urllib.request.Request(API_URL + path, data=post.encode("utf-8"), headers={
                "API-Key": self.key, "API-Sign": sig, "User-Agent": UA,
                "Content-Type": "application/x-www-form-urlencoded; charset=utf-8"})
            return self._open(req)


def parse_ticker(t):
    try:
        return {"last": fnum(t["c"][0]), "bid": fnum(t["b"][0]), "ask": fnum(t["a"][0]),
                "open": fnum(t.get("o")), "vol": fnum(t["v"][1]), "vwap": fnum(t["p"][1])}
    except Exception:
        return None


# ======================= BOT =======================
def indicators(h):
    """Wskazniki z historii cen (odczyt co ~15 s)."""
    ps = [p for _, p in h]
    n = len(ps)
    last = ps[-1]

    def ema(span):
        start = max(0, n - span * 3)
        a = 2.0 / (span + 1)
        e = ps[start]
        for p in ps[start:]:
            e = a * p + (1 - a) * e
        return e

    rets = [pct(ps[i], ps[i - 1]) for i in range(max(1, n - 40), n)]
    if len(rets) > 1:
        m = sum(rets) / len(rets)
        sd = math.sqrt(sum((r - m) ** 2 for r in rets) / len(rets))
    else:
        sd = 0.05
    vol5 = max(0.25, sd * math.sqrt(20))                 # zmiennosc na ~5 min w %
    up = dn = 0.0
    for r in rets[-14:]:
        if r > 0:
            up += r
        else:
            dn -= r
    rsi = 100.0 if dn == 0 else 100 - 100 / (1 + up / dn)
    ef, es = ema(8), ema(30)
    hi = max(ps[max(0, n - 21):-1]) if n > 2 else last
    return {"last": last, "ms": pct(last, ps[max(0, n - 4)]), "mm": pct(last, ps[max(0, n - 20)]),
            "ef": ef, "es": es, "vol5": vol5, "rsi": rsi, "brk": pct(last, hi) if n >= 21 else 0.0,
            "ext": pct(last, ef) / vol5}


class Bot:
    def __init__(self):
        self.k = Kraken()
        self.lock = threading.RLock()
        cfg = load_json("klucze.json", {})
        if not isinstance(cfg, dict):
            cfg = {}
        self.k.key = str(cfg.get("key", "")).strip()
        self.k.secret = str(cfg.get("secret", "")).strip()

        st = load_json("stan.json", {})
        if not isinstance(st, dict):
            st = {}
        self.mode = st.get("mode") if st.get("mode") in ("demo", "real") else "demo"
        self.quote = st.get("quote") if st.get("quote") in QUOTES else "ZEUR"
        pos = st.get("pos") if isinstance(st.get("pos"), dict) else {}
        self.pos = {"demo": pos.get("demo") or {}, "real": pos.get("real") or {}}
        self.demo_cash = fnum(st.get("demo_cash"), DEMO_START)
        self.running = bool(st.get("running", False))
        self.reviews = st.get("reviews") if isinstance(st.get("reviews"), list) else []
        if self.mode == "real" and not (self.k.key and self.k.secret):
            self.mode = "demo"

        self.journal = load_json("dziennik.json", [])
        if not isinstance(self.journal, list):
            self.journal = []
        self.mistakes = load_json("bledy.json", [])
        if not isinstance(self.mistakes, list):
            self.mistakes = []
        self.brain = self._load_brain()

        self.connected = False
        self.status = "Uruchamianie…"
        self.last_err = ""
        self.key_status = "Klucze wczytane z pliku – łączę…" if (self.k.key and self.k.secret) else "Brak kluczy"
        self.allpairs, self.base_index, self.alt2asset, self.assets = {}, {}, {}, {}
        self.prices, self.hist, self.radar, self.balance = {}, {}, [], {}
        self.inds = {}
        self.regime, self.breadth, self.tech = "BOKI", 0.5, "—"
        self.bad_pairs, self.cooldown = set(), {}
        self.equity = deque(maxlen=720)
        self.markets_at = 0.0
        self.scanned = 0
        self.cycles = 0
        self._cache = {}
        self._force = threading.Event()

    # ---------- pamiec ----------
    def _load_brain(self):
        b = load_json("mozg.json", {})
        if not isinstance(b, dict):
            b = {}
        for k, v in DEF_BRAIN.items():
            if k not in b or not isinstance(b[k], (dict, list)) and isinstance(v, (dict, list)):
                b[k] = json.loads(json.dumps(v))
            elif isinstance(v, (int, float)):
                b[k] = fnum(b[k], v)
        for s in STRATS:
            d = b["strat"].setdefault(s, {})
            for k, v in DEF_BRAIN["strat"][s].items():
                d[k] = fnum(d.get(k), v)
        for r in FIT:
            d = b["fit"].setdefault(r, {})
            for s in STRATS:
                d[s] = fnum(d.get(s), FIT[r][s])
        return b

    def save_state(self):
        save_json("stan.json", {"mode": self.mode, "quote": self.quote, "pos": self.pos,
                                "demo_cash": self.demo_cash, "running": self.running,
                                "reviews": self.reviews[-200:]})

    def err(self, where, e):
        msg = "%s: %s" % (where, e)
        self.last_err = msg
        log("⚠ " + msg)
        if not isinstance(e, KrakenError):
            try:
                log(traceback.format_exc().strip().splitlines()[-1])
            except Exception:
                pass

    def safe(self, where, fn, *a):
        try:
            return fn(*a)
        except Exception as e:
            self.err(where, e)
            return None

    def nice(self, code):
        code = str(code).split(".")[0]
        n = self.assets.get(code) or code
        return NICE.get(n, n)

    def qname(self):
        return self.nice(self.quote)

    def mistake(self, name, kind, txt, lesson, strat=""):
        n = datetime.now()
        self.mistakes.append({"d": n.strftime("%Y-%m-%d"), "t": n.strftime("%H:%M:%S"), "mode": self.mode,
                              "name": name, "kind": kind, "txt": txt, "lesson": lesson,
                              "strat": strat, "regime": self.regime})
        self.mistakes = self.mistakes[-800:]
        save_json("bledy.json", self.mistakes)
        log("✎ Błąd: %s – %s → %s" % (kind, txt, lesson))

    # ---------- rynek ----------
    def load_markets(self):
        assets = self.k.public("Assets")
        ap = self.k.public("AssetPairs")
        a2n, alt2 = {}, {}
        for code, a in assets.items():
            alt = str((a or {}).get("altname", code))
            a2n[code] = NICE.get(alt, alt)
            alt2[alt] = code
        allp, idx = {}, {}
        for key, p in ap.items():
            try:
                alt = str(p.get("altname", key))
                if key.endswith(".d") or alt.endswith(".d"):
                    continue
                if str(p.get("status", "online")) != "online":
                    continue
                base, quote = p.get("base"), p.get("quote")
                fees = p.get("fees") or [[0, 0.4]]
                allp[key] = {
                    "key": key, "alt": alt, "base": base, "quote": quote,
                    "name": NICE.get(a2n.get(base, base), a2n.get(base, base)),
                    "qname": NICE.get(a2n.get(quote, quote), a2n.get(quote, quote)),
                    "ordermin": fnum(p.get("ordermin")), "costmin": fnum(p.get("costmin")),
                    "lot": int(p.get("lot_decimals", 8)), "dec": int(p.get("pair_decimals", 5)),
                    "fee": fnum(fees[0][1], 0.4)}
                idx[(base, quote)] = key
            except Exception:
                continue
        with self.lock:
            self.assets, self.alt2asset = a2n, alt2
            self.allpairs, self.base_index = allp, idx
            self.markets_at = time.time()
        log("Wczytano giełdę Kraken: %d par" % len(allp))

    def refresh_balance(self):
        r = self.k.private("Balance")
        bal = {k: fnum(v) for k, v in r.items()}
        with self.lock:
            self.balance = bal
            self.key_status = "Połączono ✓ – portfel odczytany %s" % datetime.now().strftime("%H:%M:%S")
            if not self.connected:
                log("Połączono z kontem Kraken ✓ (klucze zapamiętane)")
            self.connected = True
            if not self.pos["real"] and not self.pos["demo"]:
                best = max(QUOTES, key=lambda q: bal.get(q, 0.0))
                if bal.get(best, 0) > 0 and best != self.quote:
                    self.quote = best
                    log("Waluta rozliczeniowa: %s" % self.nice(best))

    def _ticker_chunk(self, chunk, out, depth=0):
        try:
            out.update(self.k.public("Ticker", {"pair": ",".join(chunk)}))
        except KrakenError:
            if len(chunk) == 1 or depth > 6:
                self.bad_pairs.update(chunk)
                return
            h = len(chunk) // 2
            self._ticker_chunk(chunk[:h], out, depth + 1)
            self._ticker_chunk(chunk[h:], out, depth + 1)

    def fetch_tickers(self, want):
        out = {}
        try:
            out.update(self.k.public("Ticker"))       # cala gielda jednym zapytaniem
        except KrakenError:
            pass
        if sum(1 for k in want if k in out) >= len(want) * 0.5:
            return out
        missing = [k for k in want if k not in out]
        for i in range(0, len(missing), 80):
            self._ticker_chunk(missing[i:i + 80], out)
        return out

    def update_prices(self):
        with self.lock:
            q = self.quote
            held = set(self.pos["demo"]) | set(self.pos["real"])
            want = [k for k, p in self.allpairs.items()
                    if (p["quote"] == q or p["base"] == q or k in held) and k not in self.bad_pairs]
        res = self.fetch_tickers(want)
        if not res:
            raise KrakenError("Brak cen z Kraken")
        t = time.time()
        with self.lock:
            n = 0
            for k, v in res.items():
                p = self.allpairs.get(k)
                if not p:
                    continue
                pr = parse_ticker(v)
                if not pr or pr["last"] <= 0:
                    continue
                self.prices[k] = pr
                if p["quote"] == q or k in held:
                    h = self.hist.get(k)
                    if h is None:
                        h = self.hist[k] = deque(maxlen=480)
                    h.append((t, pr["last"]))
                    n += 1
            self.scanned = n

    # ---------- analiza rynku ----------
    def coin(self, name):
        return self.brain["coins"].get(name, {"w": 1.0, "wins": 0, "losses": 0, "pnl": 0.0})

    def hour_factor(self):
        h = self.brain["hours"].get(str(datetime.now().hour), {"w": 0, "l": 0})
        w, l = fnum(h.get("w")), fnum(h.get("l"))
        return 1.0 + (w - l) / (w + l + 5.0) * 0.5

    def analyse(self):
        """Liczy wskazniki, rozpoznaje rynek, wybiera technike i ocenia kazda monete."""
        b = self.brain
        self.inds = {}
        liquid = []
        for key, p in self.allpairs.items():
            h = self.hist.get(key)
            if not h or len(h) < MIN_HISTORY:
                continue
            ind = indicators(h)
            self.inds[key] = ind
            pr = self.prices.get(key)
            if p["quote"] != self.quote or p["name"] in STABLE or not pr:
                continue
            liq = pr["vol"] * (pr["vwap"] or pr["last"])
            if liq < MIN_LIQUIDITY or pr["bid"] <= 0 or pct(pr["ask"], pr["bid"]) > MAX_SPREAD:
                continue
            liquid.append((key, p, pr, ind, liq))

        # 1) jaki jest rynek
        if len(liquid) >= 5:
            self.breadth = sum(1 for x in liquid if x[3]["mm"] > 0) / float(len(liquid))
            avg = sum(x[3]["mm"] for x in liquid) / len(liquid)
            if self.breadth >= 0.6 and avg > 0:
                self.regime = "HOSSA"
            elif self.breadth <= 0.35 and avg < 0:
                self.regime = "BESSA"
            else:
                self.regime = "BOKI"
        fit = b["fit"][self.regime]

        # 2) ocena kazdej monety kazda technika
        out = []
        hf = self.hour_factor()
        for key, p, pr, ind, liq in liquid:
            ch24 = pct(pr["last"], pr["open"])
            cand = {}
            if ind["ms"] > 0 and ind["mm"] > 0 and ind["ef"] > ind["es"] and 0 < ch24 < 60:
                cand["momentum"] = ind["ms"] * 3 + ind["mm"] * 1.5 + clamp(ch24, 0, 25) * 0.1
            if ind["brk"] > 0 and ind["ms"] > 0 and ch24 < 80:
                cand["wybicie"] = ind["brk"] * 4 + ind["ms"] * 2
            if ind["mm"] < -1.2 * ind["vol5"] and ind["ms"] > 0 and ind["rsi"] < 45:
                cand["odbicie"] = -ind["mm"] * 0.6 + ind["ms"] * 3
            c = self.coin(p["name"])
            best, bs, feel = None, 0.0, ""
            for s, raw in cand.items():
                sc = raw * fit[s] * b["strat"][s]["w"] * fnum(c.get("w"), 1) * hf
                lim = b["ext"] * (1.6 if s == "wybicie" else 1.0)
                f = ""
                if s != "odbicie" and ind["ext"] > lim:      # za wysoko nad srednia = kupno na szczycie
                    sc *= 0.35
                    f = "czeka na cofnięcie"
                if sc > bs:
                    best, bs, feel = s, sc, f
            conf = clamp(1 - math.exp(-(bs - b["min_score"]) / (b["min_score"] + 1.0)), 0.0, 1.0) if best else 0.0
            out.append({"key": key, "name": p["name"], "price": pr["last"], "ch24": ch24,
                        "ms": ind["ms"], "mm": ind["mm"], "vol5": ind["vol5"], "score": bs,
                        "strat": best, "conf": conf, "go": bool(best) and bs >= b["min_score"],
                        "feel": feel or ("wchodzę" if best and bs >= b["min_score"] else "obserwuje"),
                        "w": fnum(c.get("w"), 1)})
        out.sort(key=lambda x: -x["score"])
        self.radar = out[:15]
        cnt = {}
        for x in out:
            if x["go"]:
                cnt[x["strat"]] = cnt.get(x["strat"], 0) + 1
        self.tech = max(STRATS, key=lambda s: fit[s] * b["strat"][s]["w"]) if not cnt else max(cnt, key=cnt.get)
        return out

    # ---------- ile kupic ----------
    def stake_fraction(self, strat, conf):
        s = self.brain["strat"][strat]
        w, l = s["wins"], s["losses"]
        p = (w + 2) / (w + l + 4.0)                     # skutecznosc z "rozsadkiem" na start
        aw = (s["sumwin"] + 3.0) / (w + 2)              # sredni zysk %
        al = (s["sumloss"] + 3.0) / (l + 2)             # srednia strata %
        kelly = p - (1 - p) / (aw / al if al > 0 else 1)
        f = clamp(kelly * 0.5, 0.06, 0.35) if kelly > 0 else 0.06
        f *= 0.6 + 0.8 * conf
        if self.regime == "BESSA":
            f *= 0.7
        return clamp(f, 0.05, 0.45)

    # ---------- handel ----------
    def free_cash(self):
        if self.mode == "demo":
            return self.demo_cash
        return fnum(self.balance.get(self.quote))

    def fill(self, txid):
        for _ in range(8):
            time.sleep(1.0)
            try:
                r = self.k.private("QueryOrders", {"txid": txid})
            except KrakenError:
                continue
            o = r.get(txid) or {}
            stt = o.get("status")
            ve = fnum(o.get("vol_exec"))
            if stt == "closed" or (stt in ("canceled", "expired") and ve > 0):
                return {"vol": ve, "cost": fnum(o.get("cost")), "fee": fnum(o.get("fee")),
                        "price": fnum(o.get("price"))}
            if stt in ("canceled", "expired"):
                return {"vol": 0.0, "cost": 0.0, "fee": 0.0, "price": 0.0}
        return None

    def add_journal(self, typ, name, txt, amount=0.0, pnl=0.0, pc=0.0):
        n = datetime.now()
        self.journal.append({"d": n.strftime("%Y-%m-%d"), "t": n.strftime("%H:%M:%S"),
                             "mode": self.mode, "type": typ, "name": name, "txt": txt,
                             "amount": round(amount, 8), "pnl": round(pnl, 8),
                             "pct": round(pc, 3), "q": self.qname()})
        self.journal = self.journal[-3000:]
        save_json("dziennik.json", self.journal)
        log(("[DEMO] " if self.mode == "demo" else "") + txt)

    def try_buy(self, ranked):
        pos = self.pos[self.mode]
        cap = MAX_POS[self.regime]
        now = time.time()
        free = self.free_cash()
        for c in ranked:
            if not c["go"]:
                break
            if c["key"] in pos or self.cooldown.get(c["key"], 0) > now:
                continue
            if len(pos) >= cap:
                self.status = "Gram – rynek %s, trzymam %d monet (max %d), pilnuję" % (self.regime, len(pos), cap)
                if c["conf"] >= 0.7:
                    self.rotate(c)
                return
            p, pr = self.allpairs[c["key"]], self.prices[c["key"]]
            ask = pr["ask"] or pr["last"]
            need = max(p["costmin"], p["ordermin"] * ask) * 1.06
            spend = min(max(need, free * self.stake_fraction(c["strat"], c["conf"])), free * 0.97)
            if free < need or spend < need:
                self.status = "Brak wolnych środków – gram dalej: pilnuję monet i sprzedaję"
                if c["conf"] >= 0.7:
                    self.rotate(c)
                return
            self.buy(c, p, ask, spend)
            return  # jeden zakup na cykl

    def rotate(self, cand):
        """Gdy brak miejsca/pieniedzy a jest swietna okazja - zwalnia najslabsza 'martwa' monete."""
        worst, wk = None, None
        for k, ps in self.pos[self.mode].items():
            ind = self.inds.get(k)
            age = time.time() - fnum(ps.get("t"), time.time())
            if age < 7200 or not ind or ind["mm"] > 0 or fnum(ps.get("pnl_pct")) < -1.0:
                continue
            if worst is None or fnum(ps.get("pnl_pct")) < fnum(worst.get("pnl_pct")):
                worst, wk = ps, k
        if wk:
            log("Rotacja: zwalniam %s dla lepszej okazji %s" % (worst.get("name"), cand["name"]))
            self.sell(wk, "rotacja – lepsza okazja (%s)" % cand["name"])

    def buy(self, c, p, ask, spend):
        key = p["key"]
        vs = dec_str(spend / ask, p["lot"])
        vol = fnum(vs)
        if vol <= 0 or vol < p["ordermin"]:
            return
        if self.mode == "demo":
            cost = vol * ask
            fee = cost * p["fee"] / 100.0
            price = ask
            self.demo_cash -= cost + fee
        else:
            try:
                r = self.k.private("AddOrder", {"pair": key, "type": "buy",
                                                "ordertype": "market", "volume": vs})
            except KrakenError as e:
                self.err("Kupno %s" % p["name"], e)
                self.mistake(p["name"], "Giełda odrzuciła zakup", str(e),
                             "Pomijam %s na 5 min" % p["name"], c["strat"])
                self.cooldown[key] = time.time() + 300
                return
            txid = (r.get("txid") or [""])[0]
            f = self.fill(txid) if txid else None
            if f and f["vol"] <= 0:
                log("Zlecenie kupna %s anulowane przez giełdę" % p["name"])
                return
            if f:
                vol, cost, fee, price = f["vol"], f["cost"], f["fee"], f["price"] or ask
            else:
                cost, fee, price = vol * ask, vol * ask * p["fee"] / 100.0, ask
        total = cost + fee
        b = self.brain
        tp = round(clamp(c["vol5"] * b["k_tp"], 0.8, 12.0), 2)    # take profit liczy sam z zmiennosci
        self.pos[self.mode][key] = {"key": key, "name": p["name"], "vol": vol, "cost": total,
                                    "price": price, "t": time.time(),
                                    "ts": datetime.now().strftime("%Y-%m-%d %H:%M"),
                                    "max_pnl": 0.0, "pnl_pct": 0.0, "now": price, "value": total,
                                    "score": round(c["score"], 3), "conf": round(c["conf"], 3),
                                    "strat": c["strat"], "regime": self.regime, "vol5": c["vol5"],
                                    "tp": tp}
        self.add_journal("KUPNO", p["name"],
                         "Kupiłem %s %s za %.2f %s" % (amt(vol), p["name"], total, p["qname"]),
                         amount=total)
        log("   technika: %s · wyczucie %d%% · cel zysku +%.2f%%" % (STRAT_PL[c["strat"]], c["conf"] * 100, tp))
        self.save_state()

    def manage(self):
        b = self.brain
        for key, ps in list(self.pos[self.mode].items()):
            pr, p = self.prices.get(key), self.allpairs.get(key)
            if not pr or not p or pr["bid"] <= 0 or fnum(ps.get("cost")) <= 0:
                continue
            val = ps["vol"] * pr["bid"] * (1 - p["fee"] / 100.0)
            pnl = pct(val, ps["cost"])
            ps["now"], ps["value"], ps["pnl_pct"] = pr["bid"], val, pnl
            ps["max_pnl"] = max(fnum(ps.get("max_pnl")), pnl)
            ind = self.inds.get(key)
            if ind:
                ps["vol5"] = ind["vol5"] * 0.2 + fnum(ps.get("vol5"), ind["vol5"]) * 0.8
            tp = fnum(ps.get("tp"), 2.0)
            trail = max(0.3, tp * b["k_trail"])
            risk = max(1.0, fnum(ps.get("vol5"), 1.0) * b["k_risk"])
            ps["risk"] = round(risk, 2)
            age = time.time() - fnum(ps.get("t"), time.time())
            reason = None
            if ps["max_pnl"] >= tp and pnl <= ps["max_pnl"] - trail:
                reason = "zysk – trend się odwraca"
            elif pnl >= tp * 2.5 and ind and ind["ms"] < 0:
                reason = "duży zysk – zabieram"
            elif (pnl < 0 and ind and age > 600 and pnl <= -risk
                  and ind["ef"] < ind["es"] and ind["mm"] < 0 and ind["ms"] <= 0):
                reason = "ryzyko – trend załamany, wyliczyłem że nie wróci szybko"
            elif age > MAX_HOLD_SEC and pnl > 0.3:
                reason = "długo stoi – biorę zysk"
            if reason:
                self.sell(key, reason)

    def sell(self, key, reason):
        pos = self.pos[self.mode]
        ps, p, pr = pos.get(key), self.allpairs.get(key), self.prices.get(key)
        if not ps:
            return False, "Nie ma takiej pozycji"
        if not p or not pr or pr["bid"] <= 0:
            return False, "Brak ceny dla %s – spróbuję za chwilę" % ps.get("name")
        vol = fnum(ps["vol"])
        if self.mode == "demo":
            proceeds = vol * pr["bid"] * (1 - p["fee"] / 100.0)
            self.demo_cash += proceeds
        else:
            try:
                self.refresh_balance()
            except KrakenError as e:
                self.err("Portfel przed sprzedażą", e)
                return False, str(e)
            vol = min(vol, fnum(self.balance.get(p["base"])))
            vs = dec_str(vol, p["lot"])
            vol = fnum(vs)
            if vol <= 0 or vol < p["ordermin"]:
                del pos[key]
                self.save_state()
                log("%s: na koncie za mało do sprzedaży (sprzedane ręcznie?) – usuwam z listy" % p["name"])
                return True, "Pozycja usunięta (brak monet na koncie)"
            try:
                r = self.k.private("AddOrder", {"pair": key, "type": "sell",
                                                "ordertype": "market", "volume": vs})
            except KrakenError as e:
                self.err("Sprzedaż %s" % p["name"], e)
                self.mistake(p["name"], "Giełda odrzuciła sprzedaż", str(e), "Ponowię w następnym cyklu",
                             ps.get("strat", ""))
                return False, str(e)
            txid = (r.get("txid") or [""])[0]
            f = self.fill(txid) if txid else None
            if f and f["vol"] > 0:
                proceeds = f["cost"] - f["fee"]
                vol = f["vol"]
            else:
                proceeds = vol * pr["bid"] * (1 - p["fee"] / 100.0)
        part = ps["cost"] * min(1.0, vol / ps["vol"]) if ps["vol"] > 0 else ps["cost"]
        pnl = proceeds - part
        pc = pct(proceeds, part)
        q = p["qname"]
        if pnl >= 0:
            self.add_journal("ZYSK", p["name"], "Sprzedałem %s z zyskiem +%.2f %s (+%.2f%%)"
                             % (p["name"], pnl, q, pc), amount=proceeds, pnl=pnl, pc=pc)
            self.cooldown[key] = time.time() + 180
        else:
            self.add_journal("STRATA", p["name"], "Straciłem %.2f %s na %s (%.2f%%)"
                             % (-pnl, q, p["name"], pc), amount=proceeds, pnl=pnl, pc=pc)
            self.cooldown[key] = time.time() + 1800
        log("   powód: %s" % reason)
        self.learn(p["name"], pnl, pc, ps, reason)
        self.reviews.append({"key": key, "name": p["name"], "sell": pr["bid"], "buy": fnum(ps.get("price")),
                             "t": time.time(), "win": pnl >= 0, "risk": reason.startswith("ryzyko"),
                             "tp": fnum(ps.get("tp"), 2), "strat": ps.get("strat", ""), "mode": self.mode})
        pos.pop(key, None)
        self.save_state()
        return True, "Sprzedano %s" % p["name"]

    # ---------- uczenie + zapisywanie bledow ----------
    def learn(self, name, pnl, pc, ps, reason):
        b = self.brain
        strat = ps.get("strat") if ps.get("strat") in STRATS else "momentum"
        reg = ps.get("regime") if ps.get("regime") in FIT else self.regime
        c = b["coins"].setdefault(name, {"w": 1.0, "wins": 0, "losses": 0, "pnl": 0.0})
        hr = b["hours"].setdefault(str(datetime.now().hour), {"w": 0, "l": 0})
        st = b["strat"][strat]
        b["trades"] += 1
        win = pnl >= 0
        if win:
            b["wins"] += 1
            c["wins"] += 1
            hr["w"] += 1
            st["wins"] += 1
            st["sumwin"] += abs(pc)
            c["w"] = round(clamp(fnum(c["w"], 1) * 1.12 + 0.03, 0.15, 2.5), 4)
            st["w"] = round(clamp(st["w"] * 1.05, 0.3, 2.0), 4)
            b["fit"][reg][strat] = round(clamp(b["fit"][reg][strat] * 1.04, 0.2, 2.0), 4)
            b["min_score"] = round(clamp(b["min_score"] * 0.97, 0.3, 4.0), 4)
        else:
            b["losses"] += 1
            c["losses"] += 1
            hr["l"] += 1
            st["losses"] += 1
            st["sumloss"] += abs(pc)
            c["w"] = round(clamp(fnum(c["w"], 1) * 0.75, 0.15, 2.5), 4)
            st["w"] = round(clamp(st["w"] * 0.92, 0.3, 2.0), 4)
            b["fit"][reg][strat] = round(clamp(b["fit"][reg][strat] * 0.9, 0.2, 2.0), 4)
            b["min_score"] = round(clamp(b["min_score"] * 1.06, 0.3, 4.0), 4)
            # --- analiza wlasnego bledu ---
            mx, tp = fnum(ps.get("max_pnl")), fnum(ps.get("tp"), 2)
            if mx < 0.3:
                b["ext"] = round(clamp(b["ext"] * 0.9, 0.5, 3.0), 3)
                self.mistake(name, "Kupiłem na szczycie", "%s od razu spadało (najwyżej +%.2f%%)" % (name, mx),
                             "Czekam na większe cofnięcie przed zakupem (próg %.2f)" % b["ext"], strat)
            elif mx >= tp * 0.6:
                b["k_trail"] = round(clamp(b["k_trail"] * 0.9, 0.2, 0.7), 3)
                self.mistake(name, "Oddałem zysk", "%s było +%.2f%%, skończyło %.2f%%" % (name, mx, pc),
                             "Szybciej zabezpieczam zysk", strat)
            elif reg != self.regime:
                self.mistake(name, "Rynek się zmienił", "kupione przy %s, sprzedane przy %s" % (reg, self.regime),
                             "Mniej ufam technice %s przy rynku %s" % (strat, reg), strat)
            else:
                self.mistake(name, "Zły wybór monety", "%s: %.2f%% (%s)" % (name, pc, reason),
                             "Mniejsza waga dla %s (%.2f)" % (name, c["w"]), strat)
        c["pnl"] = fnum(c.get("pnl")) + pnl
        st["pnl"] += pnl
        b["pnl"] = fnum(b.get("pnl")) + pnl
        v5 = max(0.25, fnum(ps.get("vol5"), 1.0))
        b["peaks"] = (list(b.get("peaks", [])) + [round(fnum(ps.get("max_pnl")) / v5, 3)])[-40:]
        if len(b["peaks"]) >= 5:
            s = sorted(b["peaks"])
            target = clamp(s[len(s) // 2] * 0.75, 1.0, 6.0)
            b["k_tp"] = round(clamp(b["k_tp"] * 0.8 + target * 0.2, 1.0, 6.0), 3)
        save_json("mozg.json", b)

    def check_reviews(self):
        """Po 30 min sprawdza czy decyzja sprzedazy byla dobra."""
        b, keep, now = self.brain, [], time.time()
        for r in self.reviews:
            if now - fnum(r.get("t")) < REVIEW_SEC:
                keep.append(r)
                continue
            pr = self.prices.get(r.get("key"))
            if not pr or r.get("mode") != self.mode:
                continue
            cur, sell = pr["last"], fnum(r.get("sell"))
            if sell <= 0:
                continue
            if r.get("win") and cur > sell * (1 + fnum(r.get("tp"), 2) / 100.0):
                b["k_trail"] = round(clamp(b["k_trail"] * 1.08, 0.2, 0.7), 3)
                b["k_tp"] = round(clamp(b["k_tp"] * 1.05, 1.0, 6.0), 3)
                self.mistake(r["name"], "Sprzedałem za wcześnie",
                             "po 30 min %s było %+.2f%% wyżej" % (r["name"], pct(cur, sell)),
                             "Dłużej trzymam zyskowne monety", r.get("strat", ""))
            elif r.get("risk"):
                if cur > fnum(r.get("buy")):
                    b["k_risk"] = round(clamp(b["k_risk"] * 1.15, 1.5, 8.0), 3)
                    self.mistake(r["name"], "Za szybko uciąłem",
                                 "%s wróciło nad cenę zakupu" % r["name"],
                                 "Daję monetom więcej miejsca (ryzyko ×%.2f)" % b["k_risk"], r.get("strat", ""))
                elif cur < sell * 0.99:
                    b["k_risk"] = round(clamp(b["k_risk"] * 0.97, 1.5, 8.0), 3)
                    log("✓ Dobra decyzja: %s spadało dalej po sprzedaży" % r["name"])
        self.reviews = keep
        save_json("mozg.json", b)

    # ---------- petla ----------
    def total_value(self):
        if self.mode == "demo":
            return self.demo_cash + sum(fnum(p.get("value", p.get("cost"))) for p in self.pos["demo"].values())
        tot = 0.0
        for a, v in self.balance.items():
            tot += self.asset_value(a, v) or 0.0
        return tot

    def asset_value(self, asset, amount):
        a = str(asset).split(".")[0]
        if a not in self.assets:
            a = self.alt2asset.get(a, a)
        if a == self.quote:
            return amount
        k = self.base_index.get((a, self.quote))
        if k and k in self.prices:
            return amount * self.prices[k]["bid"]
        k = self.base_index.get((self.quote, a))
        if k and k in self.prices and self.prices[k]["ask"] > 0:
            return amount / self.prices[k]["ask"]
        return None

    def cycle(self):
        self.cycles += 1
        if not self.allpairs or time.time() - self.markets_at > 6 * 3600:
            try:
                self.load_markets()
            except Exception as e:
                self.err("Wczytywanie giełdy", e)
                self.status = "Brak połączenia z Kraken – ponawiam…"
                return
        if self.k.key and self.k.secret and (self.mode == "real" or (not self.connected and self.cycles % 4 == 1)):
            try:
                self.refresh_balance()
            except Exception as e:
                self.err("Portfel", e)
                self.connected = False
                self.key_status = "Nie łączy: %s" % e
        try:
            self.update_prices()
        except Exception as e:
            self.err("Ceny", e)
            self.status = "Problem z cenami – ponawiam…"
            return
        with self.lock:
            ranked = self.safe("Analiza", self.analyse) or []
            warm = max((len(h) for h in self.hist.values()), default=0)
            if not self.running:
                self.status = "Zatrzymany – naciśnij START"
            elif self.mode == "real" and not self.connected:
                self.status = "Brak połączenia z kontem – sprawdź klucze API"
            else:
                self.status = ("Rozgrzewka – czytam rynek (%d/%d)" % (warm, MIN_HISTORY)
                               if warm < MIN_HISTORY else
                               "Gram – rynek %s, technika: %s, skanuję %d monet"
                               % (self.regime, self.tech, self.scanned))
                self.safe("Sprzedaż", self.manage)
                self.safe("Zakupy", self.try_buy, ranked)
            self.safe("Przegląd decyzji", self.check_reviews)
            self.equity.append((time.time(), self.total_value()))
            self.save_state()

    def loop(self):
        log("Bot wystartował")
        while True:
            t0 = time.time()
            try:
                if LIC is not None and not LIC.ok:
                    self.running = False
                self.cycle()
            except Exception as e:
                self.err("Cykl", e)
            self._force.wait(max(2.0, CYCLE_SEC - (time.time() - t0)))
            self._force.clear()

    # ---------- panel ----------
    def state(self):
        if LIC is not None and not LIC.ok and self.running:
            self.running = False
        if self.lock.acquire(timeout=1.5):     # panel nigdy nie czeka dlugo – najwyzej pokaze poprzedni stan
            try:
                self._cache = clean(self._state())
            except Exception as e:
                self.err("Panel", e)
            finally:
                self.lock.release()
        return self._cache

    def _state(self):
        m, qn, b = self.mode, self.qname(), self.brain
        positions = []
        for k, ps in self.pos[m].items():
            h = self.hist.get(k) or []
            t0 = fnum(ps.get("t")) - 120
            chart = [[round(t), p] for t, p in h if t >= t0][-240:]
            cost = fnum(ps.get("cost"))
            val = fnum(ps.get("value"), cost)
            positions.append({"key": k, "name": ps.get("name"), "vol": ps.get("vol"), "cost": cost,
                              "price": ps.get("price"), "now": ps.get("now", ps.get("price")),
                              "value": val, "pnl": val - cost, "pnl_pct": ps.get("pnl_pct", 0),
                              "max_pnl": ps.get("max_pnl", 0), "ts": ps.get("ts"),
                              "tp": ps.get("tp", 0), "risk": ps.get("risk", 0),
                              "strat": STRAT_PL.get(ps.get("strat"), "—"), "conf": ps.get("conf", 0),
                              "age": time.time() - fnum(ps.get("t"), time.time()), "chart": chart,
                              "q": self.allpairs.get(k, {}).get("qname", qn)})
        positions.sort(key=lambda x: -fnum(x["pnl_pct"]))

        if m == "demo":
            free = self.demo_cash
            assets = [{"name": qn + " (gotówka)", "amount": free, "value": free}]
            assets += [{"name": p["name"], "amount": p["vol"], "value": p["value"]} for p in positions]
            total = free + sum(p["value"] for p in positions)
        else:
            free = fnum(self.balance.get(self.quote))
            assets, total = [], 0.0
            for a, v in self.balance.items():
                if v <= 1e-10:
                    continue
                val = self.asset_value(a, v)
                total += val or 0.0
                assets.append({"name": self.nice(a) + (" (earn)" if "." in a else ""),
                               "amount": v, "value": val})
            assets.sort(key=lambda x: -(x["value"] or 0))

        jm = [j for j in self.journal if j.get("mode") == m]
        d = datetime.now().strftime("%Y-%m-%d")
        items = {}
        for j in jm:
            if j.get("d") == d and j.get("type") in ("ZYSK", "STRATA"):
                it = items.setdefault(j["name"], {"name": j["name"], "count": 0, "pnl": 0.0, "q": j.get("q")})
                it["count"] += 1
                it["pnl"] += fnum(j.get("pnl"))
        today = sorted(items.values(), key=lambda x: -x["pnl"])
        tj = [j for j in jm if j.get("d") == d]
        mm = [x for x in self.mistakes if x.get("mode") == m]
        kinds = {}
        for x in mm:
            kinds[x["kind"]] = kinds.get(x["kind"], 0) + 1

        top = sorted(b["coins"].items(), key=lambda kv: -fnum(kv[1].get("w"), 1))
        strats = []
        for s in STRATS:
            v = b["strat"][s]
            n = v["wins"] + v["losses"]
            strats.append({"id": s, "name": STRAT_PL[s], "w": v["w"], "fit": b["fit"][self.regime][s],
                           "wins": v["wins"], "losses": v["losses"], "pnl": v["pnl"],
                           "wr": (v["wins"] / n * 100.0) if n else None, "active": s == self.tech})
        rad = []
        for r in self.radar[:12]:
            r = dict(r)
            r["strat_pl"] = STRAT_PL.get(r["strat"], "—") if r["strat"] else "—"
            rad.append(r)
        return {
            "mode": m, "running": self.running, "status": self.status, "connected": self.connected,
            "has_keys": bool(self.k.key and self.k.secret),
            "key_mask": ("…" + self.k.key[-5:]) if self.k.key else "", "key_status": self.key_status,
            "q": qn, "scanned": self.scanned, "pairs": len(self.allpairs),
            "regime": self.regime, "breadth": self.breadth, "tech": STRAT_PL.get(self.tech, self.tech),
            "warm": max((len(h) for h in self.hist.values()), default=0), "min_hist": MIN_HISTORY,
            "wallet": {"total": total, "free": free, "assets": assets[:25]},
            "positions": positions, "max_pos": MAX_POS[self.regime],
            "radar": rad,
            "journal": jm[-250:],
            "mistakes": mm[-60:], "mistake_kinds": kinds,
            "today": {"items": today, "total": sum(i["pnl"] for i in today),
                      "wins": sum(1 for j in tj if j.get("type") == "ZYSK"),
                      "losses": sum(1 for j in tj if j.get("type") == "STRATA"),
                      "buys": sum(1 for j in tj if j.get("type") == "KUPNO")},
            "brain": {"k_tp": b["k_tp"], "k_trail": b["k_trail"], "k_risk": b["k_risk"], "ext": b["ext"],
                      "min_score": b["min_score"], "trades": b["trades"], "wins": b["wins"],
                      "losses": b["losses"], "pnl": b["pnl"], "hour": round(self.hour_factor(), 3),
                      "strats": strats, "best": [{"name": k, **v} for k, v in top[:5]]},
            "equity": [[round(t), v] for t, v in list(self.equity)[-360:]],
            "log": list(LOG)[-40:], "err": self.last_err,
            "lic": LIC.stan() if LIC else {"ok": False},
        }

    def action(self, path, d):
        if path == "/api/aktywuj":
            return LIC.aktywuj(d.get("klucz", ""))
        if not (LIC and LIC.ok) and path not in ("/api/testkeys", "/api/keys", "/api/stop"):
            return {"ok": False, "error": "Program nie jest aktywowany – wpisz klucz licencji."}
        if path == "/api/testkeys":
            return self.test_keys()
        if path == "/api/keys":
            return self.set_keys(d.get("key", ""), d.get("secret", ""))
        if path in ("/api/start", "/api/stop"):
            with self.lock:
                self.running = path == "/api/start"
                self.status = "Startuję – analizuję rynek…" if self.running else "Zatrzymany – naciśnij START"
                self.save_state()
            log("▶ START – bot sam analizuje rynek i handluje" if self.running else "■ STOP – bot zatrzymany")
            self._force.set()
            return {"ok": True}
        if path == "/api/mode":
            m = d.get("mode")
            if m not in ("demo", "real"):
                return {"ok": False, "error": "Zły tryb"}
            if m == "real" and not (self.k.key and self.k.secret and self.connected):
                return {"ok": False, "error": "Najpierw wklej klucze API i zapisz – połączenie z kontem musi się udać."}
            with self.lock:
                self.mode = m
                self.save_state()
            log("Tryb: %s" % ("LIVE (prawdziwe pieniądze)" if m == "real" else "DEMO"))
            self._force.set()
            return {"ok": True}
        if path == "/api/sell":
            with self.lock:
                ok, msg = self.sell(str(d.get("key", "")), "ręcznie z panelu")
            return {"ok": ok, "msg": msg, "error": None if ok else msg}
        if path == "/api/sellall":
            with self.lock:
                for k in list(self.pos[self.mode]):
                    self.sell(k, "sprzedaj wszystko")
            return {"ok": True, "msg": "Sprzedaję wszystko"}
        if path == "/api/refresh":
            if d.get("scan"):
                self.markets_at = 0.0
                self.bad_pairs.clear()
            if self.k.key and self.k.secret:
                self.safe("Portfel", self.refresh_balance)
            self._force.set()
            return {"ok": True, "msg": "Odczytuję portfel i giełdę…"}
        if path == "/api/demo_reset":
            with self.lock:
                self.pos["demo"] = {}
                self.demo_cash = DEMO_START
                self.save_state()
            log("Demo zresetowane – %.0f %s" % (DEMO_START, self.qname()))
            return {"ok": True}
        return {"ok": False, "error": "Nieznana akcja"}

    @staticmethod
    def split_keys(key, secret):
        """Przyjmuje klucze w kazdej postaci: dwa pola, oba w jednym polu albo tekst z pliku."""
        k1, s1 = "".join(str(key).split()), "".join(str(secret).split())
        if len(k1) >= 40 and len(s1) >= 40 and ":" not in k1 + s1:
            return k1, s1                                 # normalnie: dwa pola
        txt = (str(key) + "\n" + str(secret))
        toks = []
        for w in txt.replace(":", " ").replace(",", " ").replace('"', " ").replace("'", " ").split():
            if len(w) >= 40 and all(ch.isalnum() or ch in "+/=" for ch in w) and w not in toks:
                toks.append(w)
        if len(toks) >= 2:
            # Private key Krakena jest dluzszy (88 znakow), API key krotszy (56)
            toks.sort(key=len)
            return toks[0], toks[-1]
        return "".join(str(key).split()), "".join(str(secret).split())

    def set_keys(self, key, secret):
        key, secret = self.split_keys(key, secret)
        if not key or not secret:
            return {"ok": False, "error": "Wklej oba klucze: API key i Private key."}
        try:
            base64.b64decode(secret, validate=True)
        except Exception:
            return {"ok": False, "error": "Private key wygląda na niepełny – skopiuj go jeszcze raz w całości."}
        self.k.key, self.k.secret = key, secret
        save_json("klucze.json", {"key": key, "secret": secret})     # zapamietane na stale
        self.key_status = "Klucze zapisane – łączę…"
        r = self.test_keys()
        if r["ok"]:
            r["msg"] = "Połączono i zapamiętano klucze! Portfel wczytany."
        else:
            r["error"] = "Klucze zapamiętane, ale: " + r["error"]
        return r

    def test_keys(self):
        """Krok po kroku: internet -> klucze -> portfel. Mowi dokladnie co nie dziala."""
        try:
            self.k.public("Time")
        except Exception as e:
            self.key_status = "Krok 1 ✗ brak połączenia z Kraken: %s" % e
            return {"ok": False, "error": self.key_status}
        if not (self.k.key and self.k.secret):
            self.key_status = "Internet OK, ale brak kluczy – wklej je"
            return {"ok": False, "error": self.key_status}
        try:
            self.refresh_balance()
        except Exception as e:
            self.connected = False
            self.key_status = "Krok 2 ✗ Kraken odrzucił klucze: %s" % e
            return {"ok": False, "error": self.key_status}
        self._force.set()
        return {"ok": True, "msg": "Internet ✓ · klucze ✓ · portfel ✓"}


# ======================= LICENCJA (CD-Key: Szewc Konrad, tel. 731 263 588) =======================
LIC_URL = "https://asuczudczefjjrubjxzh.supabase.co/rest/v1/rpc/cd_sprawdz"
LIC_KEY = "sb_publishable_qb0NHn3POt1PHyFkCdxOkA_J8zOPK85"
LIC_PRODUKT = "KRAKEN_3D"
LIC_ALF = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
LIC_DNI = 3                      # co ile dni sprawdzac, czy licencja nie zostala wylaczona


class Licencja:
    def __init__(self):
        self.kod = self._kod()
        d = load_json("licencja.json", {})
        self.klucz = d.get("klucz", "") if d.get("kod") == self.kod else ""
        self.spr = float(d.get("spr", 0) or 0)
        self.ok = bool(self.klucz)
        self.blad = ""
        if self.ok and time.time() - self.spr > LIC_DNI * 86400:
            threading.Thread(target=self.odswiez, daemon=True).start()

    def _kod(self):
        zrodlo = ""
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography", 0,
                                winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0)) as k:
                zrodlo = winreg.QueryValueEx(k, "MachineGuid")[0]
        except Exception:
            d = load_json("urzadzenie.json", {})
            if not d.get("id"):
                d = {"id": os.urandom(16).hex()}
                save_json("urzadzenie.json", d)
            zrodlo = d["id"]
        h = hashlib.sha256(("CDKEY-PC|" + zrodlo).encode()).digest()
        k = "".join(LIC_ALF[h[i] % 32] for i in range(12))
        return "-".join(k[i:i + 4] for i in range(0, 12, 4))

    def _sprawdz(self, klucz):
        dane = json.dumps({"p_produkt": LIC_PRODUKT, "p_kod": self.kod, "p_klucz": klucz}).encode()
        req = urllib.request.Request(LIC_URL, data=dane, method="POST",
                                     headers={"apikey": LIC_KEY, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=20, context=SSL_CTX) as r:
            return json.loads(r.read().decode("utf-8"))

    def aktywuj(self, klucz):
        k = "".join(ch for ch in str(klucz).upper() if ch.isalnum())
        if len(k) != 20:
            return {"ok": False, "error": "Klucz ma 20 znaków (4 grupy po 5)."}
        try:
            j = self._sprawdz(k)
        except Exception:
            return {"ok": False, "error": "Brak połączenia z internetem – spróbuj ponownie."}
        if not j.get("ok"):
            return {"ok": False, "error": j.get("blad") or "Nieprawidłowy klucz"}
        self.klucz, self.spr, self.ok, self.blad = k, time.time(), True, ""
        save_json("licencja.json", {"kod": self.kod, "klucz": k, "spr": self.spr})
        log("🔑 Licencja aktywna – dziękuję!")
        return {"ok": True, "msg": "Program aktywowany"}

    def odswiez(self):
        try:
            j = self._sprawdz(self.klucz)
        except Exception:
            return                       # brak internetu – dziala dalej
        if j.get("ok"):
            self.spr = time.time()
            save_json("licencja.json", {"kod": self.kod, "klucz": self.klucz, "spr": self.spr})
        else:
            self.ok, self.klucz, self.blad = False, "", j.get("blad") or "Licencja wyłączona"
            save_json("licencja.json", {})
            if BOT is not None:
                BOT.running = False
            log("🔒 " + self.blad)

    def stan(self):
        return {"ok": self.ok, "kod": self.kod, "blad": self.blad, "kontakt": "Szewc Konrad, tel. 731 263 588"}


LIC = None


# ======================= SERWER PANELU =======================
BOT = None


class Handler(BaseHTTPRequestHandler):
    server_version = "KrakenBot3D"

    def log_message(self, *a):
        pass

    def _ok_host(self):
        return (self.headers.get("Host") or "").split(":")[0] in ("127.0.0.1", "localhost")

    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def do_GET(self):
        try:
            if not self._ok_host():
                return self._send(403, b"forbidden", "text/plain")
            p = self.path.split("?")[0]
            if p in ("/", "/index.html", "/panel.html"):
                return self._send(200, panel_bytes(), "text/html; charset=utf-8")
            if p == "/api/state":
                return self._json(BOT.state())
            self._send(404, b"404", "text/plain")
        except Exception as e:
            try:
                self._json({"ok": False, "error": str(e)}, 500)
            except Exception:
                pass

    def do_POST(self):
        try:
            if not self._ok_host() or self.headers.get("X-Bot") != "1":
                return self._json({"ok": False, "error": "forbidden"}, 403)
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) if n > 0 else b"{}"
            try:
                data = json.loads(raw.decode("utf-8") or "{}")
            except Exception:
                data = {}
            self._json(clean(BOT.action(self.path.split("?")[0], data if isinstance(data, dict) else {})))
        except Exception as e:
            try:
                self._json({"ok": False, "error": str(e)}, 500)
            except Exception:
                pass


def main():
    global BOT
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass
    url = "http://127.0.0.1:%d" % PORT
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError:
        print("Bot już działa – otwieram panel: " + url)
        webbrowser.open(url)
        return
    global LIC
    LIC = Licencja()
    BOT = Bot()
    threading.Thread(target=BOT.loop, daemon=True).start()
    log("Panel: " + url + "  (nie zamykaj tego okna – bot działa dopóki jest otwarte)")
    threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


def start_android(data_dir):
    """Start z aplikacji Android: bot + panel w tle, bez otwierania przegladarki."""
    global BOT, DATA_DIR
    if BOT is not None:
        return "ok"
    DATA_DIR = str(data_dir)
    os.makedirs(DATA_DIR, exist_ok=True)
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    global LIC
    LIC = Licencja()
    BOT = Bot()
    threading.Thread(target=BOT.loop, daemon=True).start()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log("Kraken Bot 3D działa na telefonie")
    return "ok"


if __name__ == "__main__":
    main()
