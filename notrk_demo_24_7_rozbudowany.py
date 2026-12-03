"""Trading 212 AutoBot v8 - automatyczne pilnowanie i handel akcjami (konto LIVE lub TESTOWE).
Tylko biblioteka standardowa. Po wpisaniu kluczy dziala sam.

STRATEGIA (prosta, BEZ gwarancji zysku):
  - pilnuje obserwowanych akcji (domyslnie NVDA, AAPL, MSFT),
  - sprzedaje cala pozycje po zysku >= TAKE_PROFIT%+prowizja FX albo stracie <= -STOP_LOSS%,
  - dokupuje transze po spadku o DIP% od sredniej ceny, tylko gdy cena >= SMA50 (filtr trendu),
  - z kazdego zysku odklada RESERVE% do "skarbca" (licznik w programie; gotowka
    zostaje na koncie T212, ale bot jej nie uzywa),
  - zlecenia sklada tylko w oknie czasowym (domyslnie 08:00-23:59),
  - po dziennej stracie >= DAILY_LOSS_LIMIT% wstrzymuje kupowanie do jutra,
  - po spadku konta >= MAX_DRAWDOWN% od historycznego szczytu wstrzymuje kupowanie do odbicia,
  - kazda zamknieta transakcja trafia do transakcje.csv i do statystyk (win rate, zysk netto).
TRYB TESTOWY: symuluje konto na prawdziwych cenach na zywo, bez ryzykowania pieniedzy.
BACKTEST: sprawdza te sama logike na danych historycznych (wymaga internetu na Twoim komputerze).
Ceny na zywo: Yahoo Finance (nieoficjalne, moze miec opoznienie).
"""
import base64, copy, datetime, hashlib, hmac, json, math, os, queue, random, sys, threading, time
import tkinter as tk
import tkinter.font as tkfont
import urllib.error, urllib.parse, urllib.request
from tkinter import messagebox, simpledialog, ttk

BASE = "https://live.trading212.com/api/v0"
APP_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "Trading212AutoBot")
os.makedirs(APP_DIR, exist_ok=True)
P = lambda n: os.path.join(APP_DIR, n)

MAX_WATCH = 6
DEFAULT_WATCH = {
    "NVIDIA": {"t": "NVDA_US_EQ", "y": "NVDA", "entry": False},
    "Apple": {"t": "AAPL_US_EQ", "y": "AAPL", "entry": False},
    "Microsoft": {"t": "MSFT_US_EQ", "y": "MSFT", "entry": False},
}
# Popularne, szeroko zdywersyfikowane ETF-y (nie oznacza to gwarancji zysku - to tylko
# znane, plynne fundusze indeksowe z dluga historia). Tickery T212 to najlepsze przyblizenie
# z mojej strony - PRZED pierwszym zakupem zweryfikuj je w T212 (nazwa instrumentu musi sie
# zgadzac), bo zly ticker moze oznaczac kupno czegos innego niz myslisz.
POPULAR_ETFS = {
    "Vanguard S&P 500 (VUAA, akum.)": {"t": "VUAAl_EQ", "y": "VUAA.L"},
    "Vanguard FTSE All-World (VWCE, akum.)": {"t": "VWCEd_EQ", "y": "VWCE.DE"},
    "iShares Core MSCI World (SWDA, akum.)": {"t": "SWDAl_EQ", "y": "SWDA.L"},
    "iShares Core S&P 500 (CSPX, akum.)": {"t": "CSPXl_EQ", "y": "CSPX.L"},
    "Invesco QQQ (Nasdaq-100, USA)": {"t": "QQQ_US_EQ", "y": "QQQ"},
    "iShares Core MSCI EM IMI (EIMI, akum.)": {"t": "EIMIl_EQ", "y": "EIMI.L"},
}
# Ostrożniejsze ustawienia startowe. Nadal nie gwarantują ochrony kapitału ani zysku.
DEFAULT_SET = dict(tranche=100.0, take_profit=8.0, stop_loss=4.0, dip=5.0, max_invested=60.0,
                   reserve=20.0, daily_loss_limit=2.0, interval=60, entry_dip_pct=0.0, win_start="08:00", win_end="23:59",
                   sell_offhours=0, cooldown_h=12.0, buy_cooldown_min=240.0, qty_decimals=4, account_ccy="PLN",
                   fx_fee_pct=0.3, max_drawdown=8.0, trend_filter=1, paper_mode=1,
                   paper_cash=1000.0, dd_cooldown_h=72.0, auto_entry=1, buy_without_signal=1, demo_vol=6.0, demo_drift=0.0, demo_market="Niestabilna (szybki zysk / strata)")

# Gotowe profile strategii. Wartości są punktami startowymi, nie prognozą wyników.
# Profile dotyczą wyłącznie akcji/ETF obsługiwanych przez obecny silnik.
STRATEGY_PROFILES = {
    "Zrównoważona": dict(tranche=100.0, take_profit=8.0, stop_loss=4.0, dip=5.0, max_invested=40.0,
                         reserve=20.0, daily_loss_limit=2.0, interval=60, cooldown_h=12.0,
                         buy_cooldown_min=240.0, max_drawdown=6.0, trend_filter=1),
    "Agresywna": dict(tranche=125.0, take_profit=5.0, stop_loss=3.0, dip=2.5, max_invested=60.0,
                      reserve=10.0, daily_loss_limit=2.0, interval=30, cooldown_h=3.0,
                      buy_cooldown_min=60.0, max_drawdown=7.0, trend_filter=0),
    "Pasywna": dict(tranche=50.0, take_profit=12.0, stop_loss=6.0, dip=7.0, max_invested=30.0,
                    reserve=25.0, daily_loss_limit=1.5, interval=300, cooldown_h=24.0,
                    buy_cooldown_min=720.0, max_drawdown=5.0, trend_filter=1),
    "Konserwatywna": dict(tranche=30.0, take_profit=6.0, stop_loss=2.5, dip=6.0, max_invested=20.0,
                          reserve=30.0, daily_loss_limit=1.0, interval=300, cooldown_h=48.0,
                          buy_cooldown_min=1440.0, max_drawdown=3.0, trend_filter=1),
    "Krótkoterminowa": dict(tranche=40.0, take_profit=2.5, stop_loss=1.5, dip=2.0, max_invested=25.0,
                            reserve=15.0, daily_loss_limit=1.0, interval=30, cooldown_h=1.0,
                            buy_cooldown_min=30.0, max_drawdown=3.0, trend_filter=1),
    "Szybki handel": dict(tranche=20.0, take_profit=0.8, stop_loss=1.2, dip=0.7, entry_dip_pct=0.6,
                          max_invested=20.0, reserve=10.0, daily_loss_limit=1.0, interval=30,
                          cooldown_h=0.08, buy_cooldown_min=5.0, max_drawdown=2.5, trend_filter=0),
}
PROFILE_DESCRIPTIONS = {
    "Zrównoważona": "Umiarkowane tempo i limity ryzyka. Dobry profil startowy do testów DEMO.",
    "Agresywna": "Większe transze i częstsze sygnały. Wyższa ekspozycja i możliwość szybszych strat.",
    "Pasywna": "Rzadsze sprawdzanie, mniejsze transze i dłuższe odstępy między zakupami.",
    "Konserwatywna": "Najmniejsze zaangażowanie i ciaśniejsze limity. Nadal możliwa jest utrata kapitału.",
    "Krótkoterminowa": "Krótsze cele i częstsza kontrola. To nie jest giełdowy scalping ani gwarancja szybkiego zysku.",
    "Szybki handel": "Czeka na spadek ok. 0,6% od lokalnego maksimum i próbę odbicia; sprzedaje po celu 0,8% lub stopie 1,2%. Częste transakcje zwiększają wpływ spreadu, opłat i poślizgu.",
}


# Rodzaje rynku DEMO: (mnoznik zmiennosci, trend na krok 5 s). Sztuczne ceny, tylko do testow.
DEMO_MARKETS = {
    "Spokojna": (1.0, 0.0),
    "Niestabilna (szybki zysk / strata)": (6.0, 0.0),
    "Hossa (trend w gore)": (3.0, 0.0002),
    "Bessa (trend w dol)": (3.0, -0.0002),
    "Szalona (bardzo duze skoki)": (12.0, 0.0),
}

# Kraken / Binance: rynki kontraktów (futures/perpetual) – odpowiednik "CFD" na tych giełdach.
FUTURES_IDS = {"binance": "binanceusdm", "kraken": "krakenfutures"}
ETF_TICKERS = {"SPY", "QQQ", "GLD", "IVV", "VOO", "VTI", "TQQQ", "SQQQ", "SLV", "IWM", "DIA", "TLT", "IEMG", "EEM",
               "XLK", "XLF", "XLE", "SMH", "SOXX", "ARKK", "IBIT", "GDX", "USO", "TBLL", "VEA", "VWO", "SCHD", "EFA",
               "HYG", "LQD", "AGG", "BND", "GOVT", "VUG", "VTV", "QQQM", "SPLG", "URA", "COPX", "SIL"}
TRADFI_BASES = {"XAU", "XAG", "XPT", "XPD", "PAXG", "XAUT", "GOLD", "SILVER", "COPPER", "HG", "CL", "BZ", "WTI", "BRENT",
                "NATGAS", "NG", "OIL", "USOIL", "UKOIL", "SPX", "NDX", "US500", "US100", "US30", "DJI", "DAX", "GER40",
                "NAS100", "SPX500", "AAPL", "NVDA", "TSLA", "MSFT", "GOOGL", "AMZN", "META", "MSTR", "COIN", "HOOD", "CRCL", "PLTR", "AMD", "NFLX"}



# ======================= GIEŁDY KRYPTO BEZ DODATKOWYCH BIBLIOTEK =======================
# Własny, lekki klient Binance / Kraken (spot i kontrakty) – tylko biblioteka standardowa,
# więc działa na każdym Pythonie, także 32-bitowym 3.14. Interfejs zgodny z tym, czego
# używa program: load_markets, market, fetch_ticker, amount_to_precision, create_order, set_leverage.
class ExchangeError(RuntimeError):
    pass


def _http(method, url, data=None, headers=None, timeout=20):
    body = data.encode() if isinstance(data, str) else data
    req = urllib.request.Request(url, data=body, method=method,
                                 headers={"User-Agent": "NORSOK/1.0", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        txt = e.read().decode("utf-8", "replace")
        try:
            j = json.loads(txt)
            txt = j.get("msg") or j.get("error") or j.get("errors") or txt
        except Exception:
            pass
        raise ExchangeError(f"HTTP {e.code}: {str(txt)[:200]}")
    except urllib.error.URLError as e:
        raise ExchangeError(f"brak połączenia: {e.reason}")
    try:
        return json.loads(raw)
    except ValueError:
        raise ExchangeError("nieprawidłowa odpowiedź giełdy: " + raw[:120])


def _decimals_of(step):
    s = ("%.12f" % float(step)).rstrip("0")
    return len(s.split(".")[1]) if "." in s else 0


class MiniExchange:
    BASE = ""

    def __init__(self, params=None):
        p = params or {}
        self.apiKey, self.secret = p.get("apiKey", ""), p.get("secret", "")
        self.markets, self._last_call, self._nonce = None, 0.0, 0
        self.lock = threading.Lock()

    def _throttle(self):
        with self.lock:
            wait = self._last_call + 0.25 - time.time()
            if wait > 0:
                time.sleep(wait)
            self._last_call = time.time()

    def _need_keys(self):
        if not (self.apiKey and self.secret):
            raise ExchangeError("Brak kluczy API – wpisz API Key i API Secret.")

    def nonce(self):
        n = int(time.time() * 1000)
        self._nonce = max(n, self._nonce + 1)
        return self._nonce

    def load_markets(self, reload=False):
        if self.markets is None or reload:
            self._throttle()
            self.markets = self._fetch_markets()
        return self.markets

    def market(self, symbol):
        m = self.load_markets().get(symbol)
        if not m:
            raise ExchangeError(f"Nieznany instrument: {symbol}")
        return m

    def amount_to_precision(self, symbol, amount):
        m = self.market(symbol)
        step = float(m.get("step") or 0)
        if step > 0:
            amount = math.floor(amount / step + 1e-9) * step
            amount = round(amount, _decimals_of(step))
        if amount < float(m.get("min_qty") or 0):
            raise ExchangeError(f"Ilość {amount:g} jest poniżej minimum giełdy ({m.get('min_qty')}). Zwiększ kwotę.")
        return ("%.12f" % amount).rstrip("0").rstrip(".")

    def set_leverage(self, leverage, symbol):
        return None


class binance(MiniExchange):
    BASE, PREFIX, CONTRACT = "https://api.binance.com", "/api/v3", False

    def _fetch_markets(self):
        data = _http("GET", self.BASE + self.PREFIX + "/exchangeInfo")
        out = {}
        for s in data.get("symbols", []):
            if s.get("status") != "TRADING":
                continue
            if self.CONTRACT and "PERPETUAL" not in str(s.get("contractType", "")):
                continue
            base, quote = s.get("baseAsset", ""), s.get("quoteAsset", "")
            f = {x.get("filterType"): x for x in s.get("filters", [])}
            lot = f.get("MARKET_LOT_SIZE") or f.get("LOT_SIZE") or {}
            if float(lot.get("stepSize") or 0) <= 0:
                lot = f.get("LOT_SIZE") or {}
            sym = f"{base}/{quote}:{s.get('marginAsset', quote)}" if self.CONTRACT else f"{base}/{quote}"
            out[sym] = {"symbol": sym, "id": s["symbol"], "base": base, "quote": quote, "active": True,
                        "spot": not self.CONTRACT, "swap": self.CONTRACT, "future": False, "contract": self.CONTRACT,
                        "contractSize": 1.0, "step": lot.get("stepSize"), "min_qty": lot.get("minQty"), "info": s}
        return out

    def fetch_ticker(self, symbol):
        mid = self.market(symbol)["id"]
        self._throttle()
        t = _http("GET", f"{self.BASE}{self.PREFIX}/ticker/24hr?symbol={mid}")
        last = float(t.get("lastPrice") or 0)
        bid, ask = t.get("bidPrice"), t.get("askPrice")
        if bid is None:
            try:
                b = _http("GET", f"{self.BASE}{self.PREFIX}/ticker/bookTicker?symbol={mid}")
                bid, ask = b.get("bidPrice"), b.get("askPrice")
            except ExchangeError:
                pass
        return {"symbol": symbol, "last": last, "bid": float(bid) if bid else None, "ask": float(ask) if ask else None}

    def _signed(self, method, path, params):
        self._need_keys()
        params = dict(params, timestamp=int(time.time() * 1000), recvWindow=10000)
        q = urllib.parse.urlencode(params)
        sig = hmac.new(self.secret.encode(), q.encode(), hashlib.sha256).hexdigest()
        self._throttle()
        return _http(method, f"{self.BASE}{path}?{q}&signature={sig}", data=b"" if method != "GET" else None,
                     headers={"X-MBX-APIKEY": self.apiKey})

    def create_order(self, symbol, type_, side, amount, price=None, params=None):
        m = self.market(symbol)
        p = {"symbol": m["id"], "side": side.upper(), "type": "MARKET", "quantity": self.amount_to_precision(symbol, amount)}
        if (params or {}).get("reduceOnly") and self.CONTRACT:
            p["reduceOnly"] = "true"
        r = self._signed("POST", self.PREFIX + "/order", p)
        return {"id": r.get("orderId"), "status": r.get("status"), "info": r}


class binanceusdm(binance):
    BASE, PREFIX, CONTRACT = "https://fapi.binance.com", "/fapi/v1", True

    def set_leverage(self, leverage, symbol):
        return self._signed("POST", self.PREFIX + "/leverage", {"symbol": self.market(symbol)["id"], "leverage": int(leverage)})


KRAKEN_ASSETS = {"XBT": "BTC", "XDG": "DOGE", "XXBT": "BTC", "XETH": "ETH", "ZUSD": "USD", "ZEUR": "EUR"}


class kraken(MiniExchange):
    BASE = "https://api.kraken.com"

    def _fetch_markets(self):
        data = _http("GET", self.BASE + "/0/public/AssetPairs")
        if data.get("error"):
            raise ExchangeError(", ".join(data["error"]))
        out = {}
        for pid, p in (data.get("result") or {}).items():
            if pid.endswith(".d") or p.get("status", "online") != "online" or "/" not in str(p.get("wsname", "")):
                continue
            b, q = p["wsname"].split("/", 1)
            b, q = KRAKEN_ASSETS.get(b, b), KRAKEN_ASSETS.get(q, q)
            sym = f"{b}/{q}"
            dec = int(p.get("lot_decimals", 8))
            out[sym] = {"symbol": sym, "id": p.get("altname") or pid, "base": b, "quote": q, "active": True,
                        "spot": True, "swap": False, "future": False, "contract": False, "contractSize": 1.0,
                        "step": 10 ** -dec, "min_qty": p.get("ordermin"), "info": p}
        return out

    def fetch_ticker(self, symbol):
        mid = self.market(symbol)["id"]
        self._throttle()
        data = _http("GET", f"{self.BASE}/0/public/Ticker?pair={urllib.parse.quote(mid)}")
        if data.get("error"):
            raise ExchangeError(", ".join(data["error"]))
        t = next(iter(data["result"].values()))
        return {"symbol": symbol, "last": float(t["c"][0]), "bid": float(t["b"][0]), "ask": float(t["a"][0])}

    def sign(self, path, postdata, nonce):
        sha = hashlib.sha256((str(nonce) + postdata).encode()).digest()
        mac = hmac.new(base64.b64decode(self.secret), path.encode() + sha, hashlib.sha512)
        return base64.b64encode(mac.digest()).decode()

    def _private(self, method, params):
        self._need_keys()
        path = "/0/private/" + method
        nonce = self.nonce()
        post = urllib.parse.urlencode(dict(params, nonce=nonce))
        self._throttle()
        data = _http("POST", self.BASE + path, data=post, headers={
            "API-Key": self.apiKey, "API-Sign": self.sign(path, post, nonce),
            "Content-Type": "application/x-www-form-urlencoded; charset=utf-8"})
        if data.get("error"):
            raise ExchangeError(", ".join(data["error"]))
        return data.get("result") or {}

    def create_order(self, symbol, type_, side, amount, price=None, params=None):
        m = self.market(symbol)
        r = self._private("AddOrder", {"ordertype": "market", "type": side.lower(), "pair": m["id"],
                                       "volume": self.amount_to_precision(symbol, amount)})
        txid = (r.get("txid") or ["—"])[0]
        return {"id": txid, "status": "open", "info": r}


class krakenfutures(MiniExchange):
    BASE = "https://futures.kraken.com/derivatives"

    def _fetch_markets(self):
        data = _http("GET", self.BASE + "/api/v3/instruments")
        out = {}
        for i in data.get("instruments", []):
            sid = str(i.get("symbol", ""))
            if not i.get("tradeable") or not sid.upper().startswith("PF_"):
                continue
            body = sid[3:].upper()
            quote = "USD" if body.endswith("USD") else body[-3:]
            base = body[: -len(quote)]
            base = {"XBT": "BTC"}.get(base, base)
            sym = f"{base}/{quote}:{quote}"
            prec = i.get("contractValueTradePrecision")
            step = 10 ** -int(prec) if prec is not None and int(prec) >= 0 else 1.0
            out[sym] = {"symbol": sym, "id": sid, "base": base, "quote": quote, "active": True, "spot": False,
                        "swap": True, "future": False, "contract": True, "contractSize": float(i.get("contractSize") or 1),
                        "step": step, "min_qty": step, "info": i}
        return out

    def fetch_ticker(self, symbol):
        mid = self.market(symbol)["id"]
        self._throttle()
        data = _http("GET", self.BASE + "/api/v3/tickers")
        for t in data.get("tickers", []):
            if str(t.get("symbol", "")).upper() == mid.upper():
                return {"symbol": symbol, "last": float(t.get("last") or t.get("markPrice") or 0),
                        "bid": t.get("bid"), "ask": t.get("ask")}
        raise ExchangeError(f"Brak kursu dla {symbol}")

    def sign(self, endpoint, postdata, nonce):
        sha = hashlib.sha256((postdata + str(nonce) + endpoint).encode()).digest()
        return base64.b64encode(hmac.new(base64.b64decode(self.secret), sha, hashlib.sha512).digest()).decode()

    def _private(self, method, endpoint, params):
        self._need_keys()
        nonce = str(self.nonce())
        post = urllib.parse.urlencode(params)
        self._throttle()
        data = _http(method, self.BASE + endpoint + ("?" + post if method == "PUT" else ""),
                     data=post if method == "POST" else (b"" if method == "PUT" else None),
                     headers={"APIKey": self.apiKey, "Nonce": nonce, "Authent": self.sign(endpoint, post, nonce),
                              "Content-Type": "application/x-www-form-urlencoded"})
        if data.get("result") == "error" or data.get("error"):
            raise ExchangeError(str(data.get("error") or data)[:200])
        return data

    def set_leverage(self, leverage, symbol):
        return self._private("PUT", "/api/v3/leveragepreferences",
                             {"symbol": self.market(symbol)["id"], "maxLeverage": int(leverage)})

    def create_order(self, symbol, type_, side, amount, price=None, params=None):
        m = self.market(symbol)
        p = {"orderType": "mkt", "symbol": m["id"], "side": side.lower(), "size": self.amount_to_precision(symbol, amount)}
        if (params or {}).get("reduceOnly"):
            p["reduceOnly"] = "true"
        r = self._private("POST", "/api/v3/sendorder", p)
        st = r.get("sendStatus") or {}
        if st.get("status") and st.get("status") not in ("placed", "filled", "partiallyFilled"):
            raise ExchangeError("Kraken Futures odrzucił zlecenie: " + str(st.get("status")))
        return {"id": st.get("order_id", "—"), "status": st.get("status"), "info": r}


MINI_EXCHANGES = {"binance": binance, "binanceusdm": binanceusdm, "kraken": kraken, "krakenfutures": krakenfutures}


def crypto_err(exc):
    """Czytelny komunikat błędu dla zakładek Kraken/Binance."""
    if isinstance(exc, ImportError):
        return "Brak wymaganego modułu Pythona: " + str(exc)
    return str(exc)


def is_etf_base(base):
    u = (base or "").upper()
    return u in ETF_TICKERS or (u.endswith("X") and u[:-1] in ETF_TICKERS)


def is_tokenized_stock(base):
    """xStocks (np. AAPLx) – tokeny akcji; nie pokazujemy ich w zakładce CRYPTO."""
    b = base or ""
    return len(b) > 2 and b.endswith("x") and b[:-1].isupper()


def is_tradfi_market(m):
    base = (m.get("base") or "").upper()
    info = m.get("info") or {}
    ut = str(info.get("underlyingType", "")).upper()
    sub = str(info.get("underlyingSubType", "")).upper()
    return (base in TRADFI_BASES or is_etf_base(base) or (base.endswith("X") and base[:-1] in TRADFI_BASES)
            or ut in ("COMMODITY", "EQUITY", "STOCK", "ETF", "TRADFI") or "TRADFI" in sub)


def state_file(paper):
    """Osobny stan dla trybu papierowego i LIVE - zeby szczyt konta, skarbiec i statystyki sie nie mieszaly."""
    return "state_paper.json" if paper else "state_live.json"


def apply_withdrawal(st, amt):
    """Wyplata ze skarbca: obniza skarbiec, start dnia ORAZ szczyt konta (inaczej bot widzialby fikcyjne obsuniecie)."""
    st["reserve"] = max(0.0, st.get("reserve", 0.0) - amt)
    st["day_start"] = max(0.0, st.get("day_start", 0.0) - amt)
    if st.get("equity_peak"):
        st["equity_peak"] = max(0.0, st["equity_peak"] - amt)

BG, PANEL, PANEL2, FG, MUTED = "#08111b", "#111d29", "#192a38", "#edf5fb", "#91a4b5"
ACCENT, GREEN, RED, BORDER = "#20d6c2", "#35d68a", "#ff6474", "#263b4b"
GREEN_BG, RED_BG = "#103b35", "#421f2a"


def jload(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def jsave(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def fmt(x, d=2):
    return f"{x:,.{d}f}".replace(",", " ").replace(".", ",")


def parse_hhmm(s, default):
    try:
        h, m = str(s).strip().split(":")
        h, m = int(h), int(m)
        if 0 <= h <= 23 and 0 <= m <= 59:
            return h * 60 + m
    except Exception:
        pass
    return default


# ======================= API TRADING 212 =======================
class Api:
    def __init__(self, key, secret):
        t = base64.b64encode(f"{key}:{secret}".encode()).decode()
        self.h = {"Authorization": f"Basic {t}", "Content-Type": "application/json"}

    def call(self, method, path, body=None):
        req = urllib.request.Request(BASE + path, method=method, headers=self.h,
                                     data=json.dumps(body).encode() if body is not None else None)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                raw = r.read().decode()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            hint = {401: " (nieprawidlowy API Key lub Secret)", 403: " (klucz API nie ma uprawnien do tej funkcji)",
                    429: " (za duzo zapytan - odczekaj chwile)"}.get(e.code, "")
            raise RuntimeError(f"{path} -> HTTP {e.code}{hint}: {e.read().decode(errors='ignore')[:200]}")
        except urllib.error.URLError as e:
            raise RuntimeError(f"Brak polaczenia: {e.reason}")

    def account(self):
        """(wartosc konta, wolna gotowka, waluta konta lub None)"""
        try:
            s = self.call("GET", "/equity/account/summary")
            return float(s.get("totalValue", 0)), float((s.get("cash") or {}).get("availableToTrade", 0)), s.get("currency")
        except RuntimeError as e:
            if "HTTP 401" in str(e) or "HTTP 403" in str(e):
                raise  # zly klucz/uprawnienia - zapasowy endpoint nic nie zmieni
            c = self.call("GET", "/equity/account/cash")
            return float(c.get("total", 0)), float(c.get("free", 0)), None

    def positions(self):
        """Pozycje w jednolitym formacie (ticker, quantity, averagePrice, currentPrice, ppl, currency).
        Obsluguje nowy format T212 (instrument.ticker, averagePricePaid, walletImpact) i stary (ticker, averagePrice, ppl)."""
        out = []
        for p in self.call("GET", "/equity/positions") or []:
            inst = p.get("instrument") or {}
            wi = p.get("walletImpact") or {}
            qty = p.get("quantity")
            avail = p.get("quantityAvailableForTrading")
            out.append({
                "ticker": p.get("ticker") or inst.get("ticker"),
                "quantity": qty,
                # do sprzedazy tylko akcje dostepne (bez tych w Pie)
                "sellQuantity": avail if avail is not None else qty,
                "averagePrice": p.get("averagePrice", p.get("averagePricePaid")),
                "currentPrice": p.get("currentPrice"),
                "ppl": p.get("ppl", wi.get("unrealizedProfitLoss")),
                "currency": inst.get("currency"),
            })
        return out

    def order(self, ticker, qty):  # qty < 0 = sprzedaz
        return self.call("POST", "/equity/orders/market", {"ticker": ticker, "quantity": qty})

    def instruments(self):
        return self.call("GET", "/equity/metadata/instruments")


# ======================= POWIADOMIENIA SMS (Twilio) =======================
NOTIFY_KEYWORDS = ("KUPNO:", "DOKUP:", "TAKE PROFIT", "STOP LOSS", "STOP CALKOWITY", "LIMIT DZIENNEJ", "BLAD")


def valid_phone(s):
    s = str(s).strip()
    return s.startswith("+") and s[1:].isdigit() and 8 <= len(s) - 1 <= 15


class Notifier:
    """Powiadomienia SMS (Twilio) i WhatsApp (CallMeBot – darmowe, albo Twilio WhatsApp) w osobnym wątku.
    Limit: 10 wiadomości/godz., ta sama wiadomość max co 10 min.
    SID i token Twilio trzymane tylko w pamięci (nie trafiają do config.json)."""
    CALLMEBOT_URL = "https://api.callmebot.com/whatsapp.php"

    def __init__(self, log):
        self.cfg, self.log = {}, log
        self.q, self.sent, self.last = queue.Queue(), [], {}
        threading.Thread(target=self._run, daemon=True).start()

    # --- co jest skonfigurowane ---
    def sms_ok(self):
        c = self.cfg
        return bool(c.get("enabled") and c.get("sid") and c.get("token") and c.get("from_") and valid_phone(c.get("to", "")))

    def wa_ok(self):
        c = self.cfg
        if not (c.get("wa_enabled") and valid_phone(c.get("wa_phone", ""))):
            return False
        if c.get("wa_method", "callmebot") == "twilio":
            return bool(c.get("sid") and c.get("token") and valid_phone(c.get("wa_from", "")))
        return bool(str(c.get("wa_key", "")).strip())

    def configured(self):
        return self.sms_ok() or self.wa_ok()

    def push(self, text):
        if not self.configured():
            return
        now, key = time.time(), text[:60]
        self.sent = [t for t in self.sent if now - t < 3600]
        if len(self.sent) >= 10 or now - self.last.get(key, 0) < 600:
            return
        self.sent.append(now)
        self.last[key] = now
        self.q.put(text)

    # --- wysyłka ---
    def _twilio(self, to, from_, body):
        c = self.cfg
        url = f"https://api.twilio.com/2010-04-01/Accounts/{c['sid']}/Messages.json"
        data = urllib.parse.urlencode({"To": to, "From": from_, "Body": body}).encode()
        auth = base64.b64encode(f"{c['sid']}:{c['token']}".encode()).decode()
        req = urllib.request.Request(url, data=data, method="POST", headers={"Authorization": f"Basic {auth}"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"Twilio HTTP {e.code}: {e.read().decode(errors='ignore')[:150]}")
        except urllib.error.URLError as e:
            raise RuntimeError(f"brak polaczenia: {e.reason}")

    def send_now(self, text):
        """SMS przez Twilio."""
        c = self.cfg
        return self._twilio(c["to"], c["from_"], text[:300])

    def send_whatsapp(self, text):
        c = self.cfg
        phone = c.get("wa_phone", "")
        if c.get("wa_method", "callmebot") == "twilio":
            return self._twilio("whatsapp:" + phone, "whatsapp:" + c.get("wa_from", ""), text[:1000])
        q = urllib.parse.urlencode({"phone": phone, "text": text[:1000], "apikey": str(c.get("wa_key", "")).strip()})
        req = urllib.request.Request(f"{self.CALLMEBOT_URL}?{q}", headers={"User-Agent": "NORSOK/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=25) as r:
                body = r.read().decode(errors="ignore")
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"CallMeBot HTTP {e.code}: {e.read().decode(errors='ignore')[:150]}")
        except urllib.error.URLError as e:
            raise RuntimeError(f"brak polaczenia: {e.reason}")
        low = body.lower()
        if "apikey is invalid" in low or "error" in low and "queued" not in low and "sent" not in low:
            raise RuntimeError("CallMeBot odrzucił wiadomość – sprawdź numer i klucz API.")
        return body

    def _run(self):
        while True:
            text = self.q.get()
            if self.sms_ok():
                try:
                    self.send_now(text)
                except Exception as e:
                    self.log(f"SMS: nie wyslano ({e})")  # celowo bez slowa kluczowego, zeby nie wywolac petli
            if self.wa_ok():
                try:
                    self.send_whatsapp(text)
                except Exception as e:
                    self.log(f"WhatsApp: nie wyslano ({e})")


# ======================= KONTO PAPIEROWE (symulacja, bez prawdziwych zlecen) =======================
class PaperApi:
    """Udaje Api: ceny bierze z Feed (prawdziwe, na zywo), ale pieniadze i pozycje sa wirtualne.
    Jak w T212: averagePrice/currentPrice w walucie instrumentu, ppl w walucie konta.
    Symuluje oplate za przewalutowanie (fee_pct na kazdej stronie transakcji w innej walucie)."""
    def __init__(self, feed, watch, state, start_cash=1000.0, ccy="PLN", fee_pct=0.15):
        self.feed, self.watch, self.ccy, self.fee = feed, watch, ccy, fee_pct / 100
        state.setdefault("paper2", {"cash": start_cash, "pos": {}})
        self.pst = state["paper2"]

    def _quote(self, ticker):
        """(cena w walucie instrumentu, waluta instrumentu, kurs na walute konta) albo None."""
        for w in self.watch.values():
            if w["t"] == ticker:
                q = self.feed.get(w["y"])
                if q and q["px"] > 0:
                    rate = self.feed.fx(q["ccy"], self.ccy)
                    if rate:
                        return q["px"], q["ccy"], rate
        return None

    def account(self):
        val = self.pst["cash"]
        for t, p in self.pst["pos"].items():
            q = self._quote(t)
            val += p["qty"] * q[0] * q[2] if q else p["cost"]
        return val, self.pst["cash"], self.ccy

    def positions(self):
        out = []
        for t, p in self.pst["pos"].items():
            q = self._quote(t)
            cur, val = (q[0], p["qty"] * q[0] * q[2]) if q else (p["avg"], p["cost"])
            out.append({"ticker": t, "quantity": p["qty"], "averagePrice": p["avg"], "currentPrice": cur, "ppl": val - p["cost"]})
        return out

    def order(self, ticker, qty):
        q = self._quote(ticker)
        if q is None:
            raise RuntimeError(f"PAPER: brak ceny lub kursu dla {ticker}")
        px, ccy, rate = q
        fee = self.fee if ccy != self.ccy else 0.0
        if qty > 0:
            cost = qty * px * rate * (1 + fee)
            if cost > self.pst["cash"] + 1e-9:
                raise RuntimeError(f"PAPER: za malo wirtualnej gotowki (potrzeba {cost:.2f}, jest {self.pst['cash']:.2f})")
            p = self.pst["pos"].setdefault(ticker, {"qty": 0.0, "avg": px, "cost": 0.0})
            p["avg"] = (p["avg"] * p["qty"] + px * qty) / (p["qty"] + qty)
            p["qty"] += qty
            p["cost"] += cost
            self.pst["cash"] -= cost
        else:
            p = self.pst["pos"].get(ticker)
            if not p or -qty > p["qty"] + 1e-9:
                raise RuntimeError("PAPER: sprzedaż przekracza posiadaną ilość")
            frac = min(1.0, -qty / p["qty"])
            self.pst["cash"] += -qty * px * rate * (1 - fee)
            p["cost"] -= p["cost"] * frac
            p["qty"] += qty  # qty ujemne
            if p["qty"] <= 1e-9:
                del self.pst["pos"][ticker]
        return {"status": "PAPER_OK"}


# ======================= CENY NA ZYWO (Yahoo) =======================
class Feed:
    def __init__(self):
        self.q, self.fxc, self.lock = {}, {}, threading.Lock()

    @staticmethod
    def _get(sym, rng="1d", interval="1m"):
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range={rng}&interval={interval}"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read().decode())["chart"]["result"][0]

    def quote(self, sym):
        res = self._get(sym)
        m = res["meta"]
        px, ccy = float(m["regularMarketPrice"]), m.get("currency", "USD")
        closes = [c for c in ((res.get("indicators", {}).get("quote") or [{}])[0].get("close") or []) if c is not None][-60:]
        if ccy == "GBp":
            px, closes, ccy = px / 100, [c / 100 for c in closes], "GBP"
        prev = float(m.get("chartPreviousClose") or m.get("previousClose") or px)
        reg = (m.get("currentTradingPeriod") or {}).get("regular") or {}
        now = time.time()
        d = dict(px=px, ccy=ccy, prev=prev, chg=(px / prev - 1) * 100 if prev else 0.0, closes=closes,
                 open=bool(reg) and reg.get("start", 0) <= now <= reg.get("end", 0), t=now)
        with self.lock:
            self.q[sym] = d
        return d

    def get(self, sym):
        with self.lock:
            return self.q.get(sym)

    def sma(self, sym, days=50):
        """Srednia krocząca z dziennych zamkniec (do filtra trendu); None gdy brak danych."""
        c = self._dcache.get(sym) if hasattr(self, "_dcache") else None
        if not c or time.time() - c[1] > 6 * 3600:
            try:
                res = self._get(sym, f"{days + 10}d", "1d")
                closes = [x for x in (res.get("indicators", {}).get("quote") or [{}])[0].get("close") or [] if x is not None]
                if not hasattr(self, "_dcache"):
                    self._dcache = {}
                self._dcache[sym] = (closes, time.time())
                c = self._dcache[sym]
            except Exception:
                return None
        closes = c[0]
        return sum(closes[-days:]) / days if len(closes) >= days else None

    def daily_closes(self, sym, days=400):
        """Dzienne zamkniecia do backtestu. Wymaga internetu (dziala na komputerze uzytkownika)."""
        res = self._get(sym, f"{days}d", "1d")
        ts = res.get("timestamp") or []
        closes = (res.get("indicators", {}).get("quote") or [{}])[0].get("close") or []
        return [(datetime.date.fromtimestamp(t), c) for t, c in zip(ts, closes) if c is not None]

    def fx(self, frm, to):
        if frm == to:
            return 1.0
        key = frm + to
        c = self.fxc.get(key)
        if c and time.time() - c[1] < 300:
            return c[0]
        try:
            rate = float(self._get(f"{frm}{to}=X", "1d", "5m")["meta"]["regularMarketPrice"])
            self.fxc[key] = (rate, time.time())
            return rate
        except Exception:
            return c[0] if c else None  # stary kurs lepszy niz brak


class DemoMarket(Feed):
    """Sztuczny rynek DEMO 24/7: ceny generowane lokalnie, bez Yahoo i bez prawdziwych zlecen."""
    def __init__(self, account_ccy="PLN", settings=None):
        super().__init__()
        self.account_ccy = account_ccy or "PLN"
        self.settings = settings if settings is not None else {}
        self._rngs, self._prices, self._history, self._last = {}, {}, {}, {}
        self._market_lock = threading.Lock()

    def _init_symbol(self, sym):
        seed = int.from_bytes(hashlib.sha256(sym.encode("utf-8")).digest()[:8], "big")
        rng = random.Random(seed)
        base = 35.0 + (seed % 46500) / 100.0
        self._rngs[sym] = rng
        self._prices[sym] = base
        self._last[sym] = time.time()
        hist, p = [], base * 0.94
        for _ in range(60):
            p *= 1.0 + rng.gauss(0.00015, 0.003)
            hist.append(p)
        self._history[sym] = hist

    def quote(self, sym):
        now = time.time()
        with self._market_lock:
            if sym not in self._prices:
                self._init_symbol(sym)
            elapsed = max(0.1, min(now - self._last[sym], 60.0))
            vol = max(0.1, min(float(self.settings.get("demo_vol", 1.0) or 1.0), 30.0))  # mnoznik zmiennosci
            rng = self._rngs[sym]
            step = 0.0009 * vol * math.sqrt(elapsed / 5.0)
            drift = float(self.settings.get("demo_drift", 0.0) or 0.0)
            move = rng.gauss((0.00001 + drift) * elapsed / 5.0, step)
            if vol > 1.5 and rng.random() < 0.03 * min(elapsed / 5.0, 3.0):  # nagly skok (wiadomosc / panika)
                move += rng.choice((-1, 1)) * rng.uniform(0.01, 0.03) * min(vol, 10.0) / 3.0
            self._prices[sym] = max(0.01, self._prices[sym] * math.exp(move))
            self._last[sym] = now
            px = self._prices[sym]
            hist = self._history[sym]
            hist.append(px)
            del hist[:-60]
            prev = hist[-2] if len(hist) > 1 else px
            data = dict(px=px, ccy=self.account_ccy, prev=prev,
                        chg=(px / prev - 1.0) * 100 if prev else 0.0,
                        closes=list(hist), open=True, t=now)
            with self.lock:
                self.q[sym] = data
            return data

    def sma(self, sym, days=50):
        with self._market_lock:
            hist = self._history.get(sym)
            if not hist or len(hist) < min(days, 2):
                return None
            return sum(hist[-days:]) / min(days, len(hist))

    def fx(self, frm, to):
        return 1.0

    def daily_closes(self, sym, days=400):
        raise RuntimeError("Backtest historyczny korzysta z danych Yahoo; rynek DEMO 24/7 jest symulacją na żywo.")


# ======================= SILNIK (bez GUI) =======================
class Engine:
    def __init__(self, api, feed, S, watch, st, lock, emit, save, ui, clock=time.time):
        self.api, self.feed, self.S, self.watch, self.st = api, feed, S, watch, st
        self.lock, self.emit, self.save, self.ui, self.clock = lock, emit, save, ui, clock
        self.warned, self.last_err = set(), None

    # --- pomocnicze ---
    def warn_once(self, key, msg):
        if key not in self.warned:
            self.warned.add(key)
            self.emit("event", "UWAGA: " + msg)

    def in_window(self, now):
        m = now.hour * 60 + now.minute
        a, b = parse_hhmm(self.S["win_start"], 480), parse_hhmm(self.S["win_end"], 1439)
        return a <= m <= b

    def market_open(self, now):
        fresh = [q for q in (self.feed.get(w["y"]) for w in list(self.watch.values())) if q and self.clock() - q["t"] < 180]
        if fresh:
            return any(q["open"] for q in fresh)
        return now.weekday() < 5 and 15 * 60 + 30 <= now.hour * 60 + now.minute < 22 * 60  # zapasowo

    def ccy_of(self, ticker, acc):
        for w in self.watch.values():
            if w["t"] == ticker:
                q = self.feed.get(w["y"])
                if q:
                    return q["ccy"]
        return "USD" if ticker.endswith("_US_EQ") else acc

    def qty_for(self, price_acc):
        d = int(self.S["qty_decimals"])
        return math.floor(self.S["tranche"] / price_acc * 10 ** d) / 10 ** d

    def ok_cd(self, key, ticker, seconds):
        return self.clock() - self.st.get(key, {}).get(ticker, 0) >= seconds

    def mark(self, key, ticker):
        with self.lock:
            self.st.setdefault(key, {})[ticker] = self.clock()
            self.save()

    def error(self, msg):
        if msg != self.last_err:
            self.last_err = msg
            self.emit("event", "BLAD: " + msg)

    def ok(self):
        if self.last_err:
            self.last_err = None
            self.emit("event", "Polaczenie przywrocone.")

    def trend_ok(self, y):
        """True = kupowanie zgodne z trendem, False = ponizej sredniej 50-dniowej, None = brak danych (nie blokuje)."""
        q = self.feed.get(y)
        if not q or q["px"] <= 0 or self.clock() - q["t"] > 180:
            self.warn_once("stale" + y, f"brak swiezej ceny {y} (starsza niz 3 min) - zakupy wstrzymane do czasu odswiezenia")
            return False
        if not self.S.get("trend_filter") or self.S.get("buy_without_signal"):
            return True  # bez filtra trendu / bez czekania na sygnal
        sma = self.feed.sma(y)
        if sma is None:
            self.warn_once("trend" + y, f"brak kompletnych danych SMA50 dla {y} - zakup zablokowany do czasu uzyskania danych")
            return False
        return q["px"] >= sma

    def record_trade(self, t, name, qty, avg, cur, profit, ccy, why):
        row = [datetime.datetime.now().isoformat(timespec="seconds"), t, name, f"{qty}", f"{avg:.4f}", f"{cur:.4f}", f"{profit:.2f}", ccy, why]
        try:
            fname = "transakcje_paper.csv" if self.S.get("paper_mode") else "transakcje.csv"
            new = not os.path.exists(P(fname))
            with open(P(fname), "a", encoding="utf-8", newline="") as f:
                if new:
                    f.write("data;ticker;nazwa;ilosc;srednia;cena_sprzedazy;zysk;waluta;powod\n")
                f.write(";".join(row) + "\n")
        except Exception:
            pass
        with self.lock:
            s = self.st.setdefault("stats", {"n": 0, "wins": 0, "gross_win": 0.0, "gross_loss": 0.0})
            s["n"] += 1
            if profit >= 0:
                s["wins"] += 1
                s["gross_win"] += profit
            else:
                s["gross_loss"] += -profit
            self.save()

    # --- jeden cykl ---
    def cycle(self, now=None):
        now, S = now or datetime.datetime.now(), self.S
        total, free, ccy = self.api.account()
        ccy = ccy or S.get("account_ccy", "PLN")
        today = str(now.date())
        with self.lock:
            if self.st.get("day") != today:
                self.st.update(day=today, day_start=total, paused_day="")
                self.emit("event", f"Nowy dzien. Start: {fmt(total)} {ccy}")
                self.save()
            if total > self.st.get("equity_peak", 0):
                self.st["equity_peak"] = total
                self.save()
            reserve, day_start, peak = self.st["reserve"], self.st["day_start"], self.st.get("equity_peak", total)
        day_pl = total - day_start
        drawdown = (peak - total) / peak * 100 if peak > 0 else 0.0
        raw = self.api.positions()
        self.ok()

        held = {}
        for p in raw:
            try:
                t, q = p["ticker"], float(p["quantity"])
                avg, cur = float(p["averagePrice"]), float(p["currentPrice"])
            except (KeyError, TypeError, ValueError):
                self.warn_once("badpos" + str(p.get("ticker")), f"pominieto pozycje z niepelnymi danymi: {p.get('ticker')}")
                continue
            if q <= 0 or avg <= 0:
                continue
            rate = self.feed.fx(p.get("currency") or self.ccy_of(t, ccy), ccy)
            if rate is None:
                self.warn_once("nofx" + t, f"brak kursu walut dla {t} - pomijam")
                continue
            ppl = p.get("ppl")
            try:
                sq = float(p.get("sellQuantity", q))
            except (TypeError, ValueError):
                sq = q
            held[t] = dict(t=t, q=q, sq=min(sq, q), avg=avg, cur=cur, rate=rate, chg=(cur / avg - 1) * 100,
                           profit=float(ppl) if ppl is not None else (cur - avg) * q * rate)
        if raw and not held:
            self.warn_once("noread", "Trading 212 zwrocil pozycje, ale bot nie umie ich odczytac - zakupy wstrzymane (sprawdz wersje programu).")
        self.ui("acct", dict(total=total, free=free, day=day_pl, reserve=reserve, ccy=ccy))
        self.ui("positions", list(held.values()))

        window, mopen = self.in_window(now), self.market_open(now)
        daily_paused = day_start > 0 and day_pl / day_start * 100 <= -S["daily_loss_limit"]
        if daily_paused and self.st.get("paused_day") != today:
            with self.lock:
                self.st["paused_day"] = today
                self.save()
            self.emit("event", f"LIMIT DZIENNEJ STRATY ({S['daily_loss_limit']}%) - kupowanie wstrzymane do jutra.")
        dd_paused = drawdown >= S["max_drawdown"]
        if dd_paused:
            self.warn_once("dd" + today, f"STOP CALKOWITY: konto {drawdown:.1f}% ponizej szczytu ({fmt(peak)} {ccy}) - kupowanie wstrzymane.")
            with self.lock:
                since = self.st.setdefault("dd_since", self.clock())
            # Bez pozycji konto samo nie odbije - po przerwie ustawiamy nowy szczyt, inaczej bot stoi na zawsze.
            if not held and self.clock() - since >= S["dd_cooldown_h"] * 3600:
                with self.lock:
                    self.st["equity_peak"] = total
                    self.st.pop("dd_since", None)
                    self.save()
                self.emit("event", f"Stop calkowity zdjety po {S['dd_cooldown_h']:.0f} h bez pozycji - nowy szczyt konta {fmt(total)} {ccy}.")
                dd_paused, drawdown = False, 0.0
        elif "dd_since" in self.st:
            with self.lock:
                self.st.pop("dd_since", None)

        action = self.act(held, total, free, reserve, ccy, window, mopen, daily_paused, dd_paused)
        self.emit("status", self.summary(action, total, day_pl, reserve, ccy, mopen, window, drawdown))

    def act(self, held, total, free, reserve, ccy, window, mopen, daily_paused, dd_paused):
        S = self.S
        mine = {w["t"]: n for n, w in self.watch.items()}
        # 1) sprzedaz (stop loss / drawdown dzialaja zawsze - tylko kupowanie bywa wstrzymane)
        for t, p in held.items():
            if t not in mine:
                continue
            cross_ccy = self.ccy_of(t, ccy) != ccy
            eff_tp = S["take_profit"] + (S["fx_fee_pct"] if cross_ccy else 0.0)  # prog z zapasem na przewalutowanie
            if not (p["chg"] >= eff_tp or p["chg"] <= -S["stop_loss"]):
                continue
            why = "TAKE PROFIT" if p["chg"] > 0 else "STOP LOSS"
            if not window:
                return f"sygnal {why} {mine[t]}, ale poza oknem zlecen"
            if not mopen and not S["sell_offhours"]:
                return f"sygnal {why} {mine[t]}, czekam na sesje"
            if p.get("sq", p["q"]) <= 0:
                self.warn_once("pie" + t, f"{mine[t]}: akcje sa w Pie - bot nie moze ich sprzedac")
                continue
            r = self.api.order(t, -p.get("sq", p["q"]))
            if p["profit"] > 0:
                add = p["profit"] * S["reserve"] / 100
                with self.lock:
                    self.st["reserve"] += add
                self.emit("event", f"Do skarbca odlozono {fmt(add)} {ccy}")
            self.mark("last_sell", t)
            self.record_trade(t, mine[t], p["q"], p["avg"], p["cur"], p["profit"], ccy, why)
            q_txt = "" if mopen else " (zlecenie w kolejce do otwarcia sesji)"
            self.emit("event", f"{why}: sprzedaz {p.get('sq', p['q'])} x {t} ({p['chg']:+.2f}%, ~{p['profit']:+.2f} {ccy}). status={r.get('status')}{q_txt}")
            return f"{why}: sprzedano {mine[t]}"
        # 2) zakup
        if dd_paused:
            return "STOP CALKOWITY (zbyt duza strata od szczytu konta)"
        if daily_paused:
            return "kupowanie wstrzymane (limit dziennej straty)"
        if not window:
            return "poza oknem zlecen"
        if not mopen:
            return "czekam na otwarcie sesji"
        if "noread" in self.warned and not held:
            return "nie moge odczytac pozycji - zakupy wstrzymane"
        usable = free - reserve
        if usable < S["tranche"]:
            return "za malo wolnej gotowki"
        if total > 0 and ((total - free) + S["tranche"]) / total * 100 > S["max_invested"]:
            return "limit zainwestowania konta"
        for name, w in self.watch.items():
            t, p = w["t"], held.get(w["t"])
            if not self.ok_cd("last_sell", t, S["cooldown_h"] * 3600):
                continue
            if not self.trend_ok(w["y"]):
                continue
            if p:
                if p["chg"] > -S["dip"] or not self.ok_cd("last_buy", t, S["buy_cooldown_min"] * 60):
                    continue
                price_acc, kind = p["cur"] * p["rate"], "DOKUP"
            elif S.get("auto_entry"):  # jawny przelacznik automatycznego otwierania pozycji (DEMO i LIVE)
                q = self.feed.get(w["y"])
                rate = self.feed.fx(q["ccy"], ccy) if q else None
                if not q or rate is None or q["px"] <= 0:
                    continue
                # Opcjonalny filtr szybkiego wejscia: lokalny spadek od maksimum + pierwsza oznaka odbicia.
                entry_dip = float(S.get("entry_dip_pct", 0.0) or 0.0)
                if entry_dip > 0 and not S.get("buy_without_signal"):
                    closes = [float(x) for x in (q.get("closes") or []) if x is not None]
                    if len(closes) < 3:
                        continue  # brak wystarczajacych danych - nie zgaduj wejscia
                    local_high = max(closes[-20:])
                    previous = closes[-2]
                    dipped = q["px"] <= local_high * (1.0 - entry_dip / 100.0)
                    bounce = q["px"] > previous
                    if not (dipped and bounce):
                        continue
                if not self.ok_cd("last_buy", t, S["buy_cooldown_min"] * 60):
                    continue  # zabezpieczenie: nie kupuj tej samej spolki drugi raz zaraz po zakupie
                price_acc, kind = q["px"] * rate, "KUPNO PO SPADKU"
            else:
                continue
            qty = self.qty_for(price_acc)
            cost = qty * price_acc
            if qty <= 0 or cost > usable:
                self.warn_once("small" + t, f"kwota {S['tranche']} {ccy} za mala/duza na zakup {name} (cena {fmt(price_acc)} {ccy})")
                continue
            r = self.api.order(t, qty)
            self.mark("last_buy", t)
            self.emit("event", f"{kind}: {qty} x {t} (~{fmt(cost)} {ccy}). status={r.get('status')}")
            return f"{kind}: kupiono {name}"
        return "czekam, brak sygnalu"

    def summary(self, action, total, day_pl, reserve, ccy, mopen, window, drawdown=0.0):
        parts = ["Sesja USA otwarta" if mopen else "Sesja USA zamknieta"]
        for n, w in self.watch.items():
            q = self.feed.get(w["y"])
            parts.append(f"{w['y']} {fmt(q['px'])} ({q['chg']:+.1f}%)" if q else f"{w['y']} --")
        parts += [f"Konto {fmt(total)} {ccy}", f"Dzis {day_pl:+.2f}", f"Skarbiec {fmt(reserve)}", f"Obsuniecie {drawdown:.1f}%", action]
        return " | ".join(parts)


class DemoEngine(Engine):
    """Silnik DEMO: giełda i okno zleceń są dostępne przez całą dobę."""
    def market_open(self, now):
        return True

    def in_window(self, now):
        return True


def run_backtest(watch, S, feed, days=365):
    """Uproszczony backtest na dziennych zamknieciach (bez prowizji FX, bez dziennego/globalnego stopa -
    sprawdza tylko logike kupna/sprzedazy/trendu). Wymaga internetu (dziala na komputerze uzytkownika)."""
    start_cash = S["tranche"] * len(watch) * 2
    cash, pos, trades, last_sell = start_cash, {}, [], {}
    series, sma_map = {}, {}
    for name, w in watch.items():
        data = feed.daily_closes(w["y"], days)
        if len(data) < 10:
            raise RuntimeError(f"Za malo danych historycznych dla {w['y']}")
        data.sort()
        series[w["t"]] = dict(data)
        closes = [c for _, c in data]
        dates = [d for d, _ in data]
        sma_map[w["t"]] = {dates[i]: sum(closes[i - 49:i + 1]) / 50 for i in range(49, len(closes))}
    mine = {w["t"]: n for n, w in watch.items()}
    all_dates = sorted(set(d for s in series.values() for d in s))
    equity_curve = []
    for d in all_dates:
        for t, name in mine.items():
            px = series[t].get(d)
            if px is None:
                continue
            p = pos.get(t)
            if p:
                chg = (px / p["avg"] - 1) * 100
                if chg >= S["take_profit"] or chg <= -S["stop_loss"]:
                    profit = (px - p["avg"]) * p["qty"]
                    cash += p["qty"] * px
                    trades.append((d, t, chg, profit))
                    last_sell[t] = d
                    del pos[t]
                    continue
            cd_ok = t not in last_sell or (d - last_sell[t]).days >= S["cooldown_h"] / 24
            tr_ok = (not S["trend_filter"]) or sma_map[t].get(d) is None or px >= sma_map[t][d]
            if not (cd_ok and tr_ok):
                continue
            if p:
                chg = (px / p["avg"] - 1) * 100
                if chg <= -S["dip"]:
                    qty = S["tranche"] / px
                    cost = qty * px
                    if cost <= cash:
                        p["avg"] = (p["avg"] * p["qty"] + px * qty) / (p["qty"] + qty)
                        p["qty"] += qty
                        cash -= cost
            else:
                qty = S["tranche"] / px
                cost = qty * px
                if cost <= cash:
                    pos[t] = {"qty": qty, "avg": px}
                    cash -= cost
        equity = cash + sum(pos[t]["qty"] * series[t].get(d, pos[t]["avg"]) for t in pos)
        equity_curve.append((d, equity))
    final = equity_curve[-1][1] if equity_curve else start_cash
    peak, maxdd = start_cash, 0.0
    for _, e in equity_curve:
        peak = max(peak, e)
        maxdd = max(maxdd, (peak - e) / peak * 100 if peak > 0 else 0)
    wins = sum(1 for tr in trades if tr[3] > 0)
    n = len(trades)
    return dict(start=start_cash, final=final, ret_pct=(final / start_cash - 1) * 100 if start_cash else 0,
               max_dd=maxdd, trades=n, win_rate=(wins / n * 100 if n else 0), days=len(all_dates))


# ======================= OKNO =======================
class CodeRain:
    """Animowany 'deszcz kodu' (spadające zielone znaki) na Canvasie. Animuje tylko widoczny Canvas."""
    COLORS = ["#063018", "#0a4a24", "#0d6431", "#118040", "#17a052", "#22c266", "#5ee08f", "#d8ffe6"]

    def __init__(self, canvas, app, step=16, delay=75):
        self.c, self.app, self.step, self.delay = canvas, app, step, delay
        self.cols, self.w, self.h = [], 0, 0
        self.font, self.chars = app.rain_font, app.rain_chars
        canvas.bind("<Configure>", self._resize, add="+")
        self.c.after(self.delay, self._tick)

    def _resize(self, e):
        if self.cols and abs(e.width - self.w) < 24 and abs(e.height - self.h) < 24:
            return
        self.w, self.h = e.width, e.height
        self.c.delete("rain")
        self.cols = []
        for i, x in enumerate(range(8, max(self.w, 1), self.step)):
            n = random.randint(7, 20)
            tag = f"rc{i}"
            y0 = random.randint(-self.h - n * self.step, self.h)
            items = []
            for j in range(n):
                col = self.COLORS[min(len(self.COLORS) - 1, int(j / max(1, n - 1) * (len(self.COLORS) - 1)))]
                items.append(self.c.create_text(x, y0 + j * self.step, text=random.choice(self.chars), fill=col,
                                                font=self.font, anchor="n", tags=("rain", tag)))
            self.cols.append([tag, y0, n, self.step * random.uniform(0.35, 1.0), items])
        self.c.tag_lower("rain")
        self.c.itemconfigure("rain", state="normal" if self.app.rain_on else "hidden")

    def _tick(self):
        try:
            if self.app.rain_on and self.cols and self.c.winfo_ismapped():
                for col in self.cols:
                    tag, y0, n, spd, items = col
                    if y0 > self.h:
                        shift = -(y0 + n * self.step) - random.randint(0, max(1, self.h // 2))
                        col[3] = self.step * random.uniform(0.35, 1.0)
                    else:
                        shift = spd
                    self.c.move(tag, 0, shift)
                    col[1] = y0 + shift
                    self.c.itemconfigure(items[-1], text=random.choice(self.chars))
                    if random.random() < 0.25:
                        self.c.itemconfigure(random.choice(items), text=random.choice(self.chars))
            self.c.after(self.delay, self._tick)
        except tk.TclError:
            pass  # okno zamknięte

    def set_visible(self, on):
        try:
            self.c.itemconfigure("rain", state="normal" if on else "hidden")
        except tk.TclError:
            pass


class App(tk.Tk):
    def __init__(self):
        if os.name == "nt":  # własna ikona na pasku zadań Windows (zamiast ikony Pythona)
            try:
                import ctypes
                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("NORSOK.TradingTerminal")
            except Exception:
                pass
        super().__init__()
        self.title("NORSOK • Kraken • Binance • Trading 212")
        # W wersji .exe (PyInstaller) pliki ikon są w sys._MEIPASS, w wersji .py obok skryptu.
        here = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
        self.logo_img = None
        try:
            ico = os.path.join(here, "norsok.ico")
            if os.name == "nt" and os.path.exists(ico):
                self.iconbitmap(default=ico)
            png = os.path.join(here, "norsok.png")
            if os.path.exists(png):
                self._icon_big = tk.PhotoImage(file=png)
                self.iconphoto(True, self._icon_big)
            small = os.path.join(here, "norsok_48.png")
            if os.path.exists(small):
                self.logo_img = tk.PhotoImage(file=small)
        except Exception:
            pass
        fams = set(tkfont.families(self))
        jp = next((f for f in ("MS Gothic", "Yu Gothic", "Meiryo", "MS UI Gothic", "Noto Sans CJK JP") if f in fams), None)
        self.rain_font = (jp or "Consolas", 11, "bold")
        self.rain_chars = ("01234789Zｱｲｳｴｵｶｷｸｹｺｻｼｽｾｿﾀﾁﾂﾃﾅﾆﾇﾈﾊﾋﾌﾍﾎﾏﾐﾑﾒﾓﾔﾕﾗﾘﾜ:<>*+=" if jp
                           else "0123456789ABCDEFXZ$#@%&*+=<>:")
        self.rain_on = True
        self.rains = []
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        # Większy, proporcjonalny pulpit; ograniczenie do dostępnego ekranu.
        width, height = min(1180, max(760, sw - 40)), min(820, max(560, sh - 80))
        self.geometry(f"{width}x{height}+10+10")
        # Nie wymuszaj rozmiaru większego niż ekran; na mniejszych ekranach
        # elementy pozostają dostępne bez wychodzenia poza okno.
        self.minsize(min(760, sw - 20), min(560, sh - 40))
        self.configure(bg=BG)
        self.cfg = jload(P("config.json"), {})
        # Migracja: usuń jawnie zapisane klucze ze starszej wersji konfiguracji.
        if "key" in self.cfg or "secret" in self.cfg:
            self.cfg.pop("key", None)
            self.cfg.pop("secret", None)
            jsave(P("config.json"), self.cfg)
        self.S = {**DEFAULT_SET, **self.cfg.get("settings", {})}
        # Każde uruchomienie zaczyna w PAPER, nawet jeśli stary config zawierał paper_mode=0.
        self.S["paper_mode"] = 1
        self.rain_on = bool(self.cfg.get("code_rain", 1))
        self.notifier = Notifier(lambda t: self.q.put(("event", t)))
        self.notifier.cfg.update(self.cfg.get("notify", {}))
        self.watch = self.cfg.get("watch") or copy.deepcopy(DEFAULT_WATCH)
        self.st = {}
        self.load_state(True)  # program zawsze startuje w trybie papierowym
        self.lock, self.q = threading.Lock(), queue.Queue()
        self.feed = DemoMarket(self.S.get("account_ccy", "PLN"), self.S) if self.S.get("paper_mode") else Feed()
        self.api, self.engine, self.running = None, None, False
        self.stop_ev, self.next_check, self.last_price_t, self.err_price = threading.Event(), 0, 0, None
        self.tiles, self.pos_pct, self.prev_px, self.pulse = {}, {}, {}, False
        self._style()
        self._build()
        self.rebuild_tiles()
        self.emit_local("event", "Program uruchomiony. Rynek DEMO 24/7 generuje sztuczne ceny lokalnie.")
        threading.Thread(target=self.price_loop, daemon=True).start()
        self.after(150, self.pump)
        self.after(1000, self.tick)
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        # Nigdy nie uruchamiaj automatycznie handlu po otwarciu aplikacji.
        # Klucze API są wpisywane tylko na czas sesji i nie są zapisywane w config.json.

    def load_state(self, paper):
        """Wczytuje stan wlasciwy dla trybu (ten sam obiekt self.st, bo trzymaja go Engine i PaperApi)."""
        self.st.clear()
        self.st.update({"reserve": 0.0, "day": "", "day_start": 0.0, "paused_day": "", "last_sell": {}, "last_buy": {}})
        self.state_path = P(state_file(paper))
        data = jload(self.state_path, None)
        if data is None and not paper:  # migracja ze starszych wersji (jeden wspolny state.json)
            data = jload(P("state.json"), {})
            for k in ("paper", "paper2", "equity_peak"):
                data.pop(k, None)
        self.st.update(data or {})

    # ---------- styl ----------
    def _style(self):
        s = ttk.Style(self)
        s.theme_use("clam")
        s.configure("Treeview", background="#101820", fieldbackground="#101820",
                    foreground=FG, borderwidth=0, rowheight=30,
                    font=("Segoe UI", 10), relief="flat")
        s.configure("Treeview.Heading", background="#1b2935", foreground="#9fb4c5",
                    borderwidth=0, padding=(9, 8), font=("Segoe UI", 9, "bold"))
        s.map("Treeview", background=[("selected", "#174b50")],
              foreground=[("selected", "#ffffff")])
        s.configure("TNotebook", background=BG, borderwidth=0)
        s.configure("TNotebook.Tab", background="#18232d", foreground=FG,
                    padding=(14, 8), font=("Segoe UI", 10, "bold"))
        s.map("TNotebook.Tab", background=[("selected", "#087f78")],
              foreground=[("selected", "#ffffff")])
        s.configure("TCombobox", fieldbackground="#101820", background="#1b2935",
                    foreground=FG, arrowcolor=ACCENT, padding=6)

    def lbl(self, parent, text="", fg=FG, bg=PANEL, size=10, bold=False, **kw):
        return tk.Label(parent, text=text, fg=fg, bg=bg, font=("Segoe UI", size, "bold" if bold else "normal"), **kw)

    def btn(self, parent, text, cmd, bg=PANEL2, fg=FG, bold=False):
        b = tk.Button(parent, text=text, command=cmd, bg=bg, fg=fg,
                      activebackground="#245064", activeforeground="#ffffff",
                      relief="flat", bd=0, padx=13, pady=8, cursor="hand2",
                      font=("Segoe UI", 9, "bold" if bold else "normal"),
                      highlightthickness=1, highlightbackground=BORDER,
                      highlightcolor=ACCENT)
        return b

    def panel(self, parent, **kw):
        return tk.Frame(parent, bg=PANEL, highlightbackground=BORDER, highlightthickness=1, **kw)

    # ---------- budowa ----------
    def _build(self):
        # ---- TŁO: deszcz kodu pod całym oknem (widoczny w odstępach między panelami) ----
        back = tk.Canvas(self, bg="#020806", highlightthickness=0, bd=0)
        back.place(x=0, y=0, relwidth=1, relheight=1)
        tk.Misc.lower(back)  # Canvas.lower() dotyczy rysunków, nie widżetu
        self.rains.append(CodeRain(back, self))
        # ---- BANER NORSOK z logo na tle deszczu kodu ----
        self.banner = tk.Canvas(self, height=64, bg="#020806", highlightthickness=1,
                                highlightbackground=BORDER, bd=0)
        self.banner.pack(fill="x", padx=14, pady=(8, 0))
        self.rains.append(CodeRain(self.banner, self, step=14, delay=65))
        def draw_logo(e=None):
            b = self.banner
            b.delete("logo")
            x = 14
            if self.logo_img:
                b.create_image(x, 32, image=self.logo_img, anchor="w", tags="logo")
                x += 58
            for dx, dy, col in ((2, 2, "#000000"), (0, 0, "#20d6c2")):
                b.create_text(x + dx, 25 + dy, text="NORSOK", fill=col, anchor="w",
                              font=("Segoe UI", 22, "bold"), tags="logo")
            for dx, dy, col in ((1, 1, "#000000"), (0, 0, "#d8ffe6")):
                b.create_text(x + 2 + dx, 50 + dy, text="KRAKEN  •  BINANCE  •  TRADING 212", fill=col,
                              anchor="w", font=("Segoe UI", 9, "bold"), tags="logo")
            w = max(b.winfo_width(), 300)
            b.create_rectangle(w - 108, 20, w - 12, 46, fill="#0b2a20", outline="#20d6c2", tags=("logo", "rainbtn"))
            b.create_text(w - 60, 33, text="TŁO: " + ("WŁ" if self.rain_on else "WYŁ"), fill="#d8ffe6",
                          font=("Segoe UI", 9, "bold"), tags=("logo", "rainbtn", "raintxt"))
            b.tag_raise("logo")
        self.banner.bind("<Configure>", lambda e: self.after_idle(draw_logo), add="+")
        self.banner.tag_bind("rainbtn", "<Button-1>", lambda e: (self.toggle_rain(), draw_logo()))
        self.banner.tag_bind("rainbtn", "<Enter>", lambda e: self.banner.config(cursor="hand2"))
        self.banner.tag_bind("rainbtn", "<Leave>", lambda e: self.banner.config(cursor=""))
        # ---- ZAKŁADKI GIEŁD: Kraken (lewo) • Binance (środek) • Trading 212 (prawo) ----
        self.tabbar = tk.Frame(self, bg=BG)
        self.tabbar.pack(fill="x", padx=14, pady=(6, 0))
        self.views, self.tab_btns = {}, {}
        for col, (key, text) in enumerate((("kraken", "KRAKEN"), ("binance", "BINANCE"), ("t212", "TRADING 212"))):
            b = tk.Button(self.tabbar, text=text, command=lambda k=key: self.show_tab(k),
                          bg="#18232d", fg=FG, activebackground="#245064", activeforeground="#ffffff",
                          relief="flat", bd=0, pady=9, cursor="hand2", font=("Segoe UI", 11, "bold"),
                          highlightthickness=1, highlightbackground=BORDER)
            b.grid(row=0, column=col, sticky="we", padx=(0 if col == 0 else 6, 0))
            self.tabbar.columnconfigure(col, weight=1, uniform="tab")
            self.tab_btns[key] = b
        tk.Frame(self, bg=ACCENT, height=2).pack(fill="x", padx=14, pady=(0, 2))
        for key in ("kraken", "binance"):
            self.views[key] = tk.Frame(self, bg=BG)
        def view_rain(frame):
            cv = tk.Canvas(frame, bg="#020806", highlightthickness=0, bd=0)
            cv.place(x=0, y=0, relwidth=1, relheight=1)
            tk.Misc.lower(cv)
            self.rains.append(CodeRain(cv, self))
        for key in ("kraken", "binance"):
            view_rain(self.views[key])
        self.build_exchange_page(self.views["kraken"], "kraken", "KRAKEN • HANDEL SPOT")
        self.build_exchange_page(self.views["binance"], "binance", "BINANCE • HANDEL SPOT")
        # Widok Trading 212 – dotychczasowe okno programu bez zmian.
        root = self.views["t212"] = tk.Frame(self, bg=BG)
        view_rain(root)
        px = {"padx": 14}
        top = tk.Frame(root, bg=BG)
        top.pack(fill="x", pady=(7, 3), **px)
        tk.Label(top, text="◆", fg=ACCENT, bg=BG, font=("Segoe UI", 22, "bold")).pack(side="left", padx=(0, 8))
        tk.Label(top, text="TRADING 212", fg=FG, bg=BG, font=("Segoe UI", 17, "bold")).pack(side="left")
        tk.Label(top, text="  AUTOBOT", fg=ACCENT, bg=BG, font=("Segoe UI", 17, "bold")).pack(side="left")
        tk.Label(top, text="  SMART TRADING TERMINAL", fg=MUTED, bg=BG,
                 font=("Segoe UI", 9, "bold")).pack(side="left", padx=(12, 0), pady=(6, 0))
        live = tk.Frame(top, bg=PANEL2, padx=8, pady=3)
        live.pack(side="right")
        self.mode_badge = tk.Label(top, text=" DEMO ", fg="#000", bg=ACCENT, font=("Segoe UI", 10, "bold"), padx=8, pady=4)
        self.mode_badge.pack(side="right", padx=(0, 10))
        self.dot = tk.Label(live, text="●", fg=GREEN, bg=PANEL2, font=("Segoe UI", 12))
        self.dot.pack(side="left")
        self.live_lbl = tk.Label(live, text=" CENY • czekam na dane", fg=FG, bg=PANEL2, font=("Segoe UI", 10))
        self.live_lbl.pack(side="left")
        self.market_lbl = tk.Label(root, text="", fg=MUTED, bg=BG, font=("Segoe UI", 10), anchor="w")
        self.market_lbl.pack(fill="x", **px)

        self.keybox = self.panel(root)
        self.keybox.pack(fill="x", pady=(3, 0), **px)
        inner = tk.Frame(self.keybox, bg=PANEL)
        inner.pack(fill="x", padx=10, pady=6)
        self.lbl(inner, "API Key", MUTED, size=9).grid(row=0, column=0, sticky="w")
        self.lbl(inner, "API Secret", MUTED, size=9).grid(row=0, column=1, sticky="w", padx=(10, 0))
        ek = dict(bg="#0f0f12", fg=FG, insertbackground=FG, relief="flat", show="•", font=("Consolas", 10))
        self.key, self.secret = tk.Entry(inner, **ek), tk.Entry(inner, **ek)
        self.key.grid(row=1, column=0, sticky="we", ipady=3)
        self.secret.grid(row=1, column=1, sticky="we", padx=(10, 0), ipady=3)
        # Celowo nie wczytujemy kluczy z pliku konfiguracyjnego.
        self.wallet_key = None
        self.connect_btn = self.btn(inner, "ODCZYTAJ PORTFEL", self.connect_wallet, PANEL2, FG, True)
        self.connect_btn.grid(row=1, column=2, padx=(10, 0))
        self.main_btn = self.btn(inner, "URUCHOM BOTA", self.toggle, ACCENT, "#000", True)
        self.main_btn.grid(row=1, column=3, padx=(10, 0))
        for e in (self.key, self.secret):
            e.bind("<Return>", lambda ev: self.connect_wallet())
        self.paper_var = tk.BooleanVar(value=bool(self.S.get("paper_mode")))
        modes = tk.Frame(inner, bg=PANEL)
        modes.grid(row=2, column=0, columnspan=4, sticky="w", pady=(6, 0))
        self.lbl(modes, "TRYB", MUTED, size=9).pack(side="left", padx=(0, 8))
        self.demo_btn = self.btn(modes, "DEMO  (symulacja, bez ryzyka)", lambda: self.set_mode(True), ACCENT, "#000", True)
        self.demo_btn.pack(side="left")
        self.live_btn = self.btn(modes, "LIVE  (prawdziwe pieniądze)", lambda: self.set_mode(False), PANEL2, FG, False)
        self.live_btn.pack(side="left", padx=6)
        self.reset_btn = self.btn(modes, "↺ Resetuj konto DEMO", self.reset_demo)
        self.reset_btn.pack(side="left", padx=(14, 0))
        self.lbl(modes, "RYNEK DEMO", MUTED, size=9).pack(side="left", padx=(14, 4))
        self.market_var = tk.StringVar(value=self.S.get("demo_market") if self.S.get("demo_market") in DEMO_MARKETS else "Niestabilna (szybki zysk / strata)")
        self.market_combo = ttk.Combobox(modes, textvariable=self.market_var, values=list(DEMO_MARKETS), state="readonly", width=32)
        self.market_combo.pack(side="left")
        self.market_combo.bind("<<ComboboxSelected>>", lambda e: self.apply_demo_market(self.market_var.get()))
        self.credentials_visible = False
        self.show_keys_btn = self.btn(modes, "Pokaż API", self.toggle_api_visibility, PANEL2, FG)
        self.show_keys_btn.pack(side="left", padx=(8, 0))
        self.wallet_lbl = self.lbl(inner, "Portfel: wpisz API Key i Secret, potem kliknij „Odczytaj portfel”.", MUTED, size=9, anchor="w")
        self.wallet_lbl.grid(row=3, column=0, columnspan=4, sticky="w", pady=(4, 0))
        inner.columnconfigure((0, 1), weight=1)

        cards = tk.Frame(root, bg=BG)
        cards.pack(fill="x", pady=(6, 4), **px)
        self.cv = {}
        for i, (k, t) in enumerate([("total", "WARTOŚĆ KONTA"), ("day", "ZYSK DZISIAJ"), ("reserve", "SKARBIEC"), ("next", "NASTĘPNE SPRAWDZENIE")]):
            c = self.panel(cards)
            c.configure(highlightbackground="#294456", highlightthickness=1)
            c.grid(row=0, column=i, sticky="we", padx=(0 if i == 0 else 10, 0), ipady=5)
            cards.columnconfigure(i, weight=1, uniform="c")
            self.lbl(c, t, MUTED, size=8).pack(anchor="w", padx=8, pady=(4, 0))
            v = self.lbl(c, "—", FG, size=12, bold=True)
            v.pack(anchor="w", padx=10)
            sub = self.lbl(c, " ", MUTED, size=8)
            sub.pack(anchor="w", padx=8, pady=(0, 4))
            self.cv[k] = (v, sub)

        self.lbl(root, "RYNEK NA ŻYWO  /  OBSERWOWANE INSTRUMENTY", ACCENT, BG, size=9, bold=True, anchor="w").pack(fill="x", pady=(4, 2), **px)
        self.tile_box = tk.Frame(root, bg=BG)
        self.tile_box.pack(fill="x", **px)

        self.lbl(root, "OTWARTE POZYCJE", ACCENT, BG, size=9, bold=True, anchor="w").pack(fill="x", pady=(5, 2), **px)
        cols = ("t", "q", "avg", "cur", "res", "st")
        self.tree = ttk.Treeview(root, columns=cols, show="headings", height=3)
        for c, (h, w) in zip(cols, [("SPÓŁKA", 160), ("ILOŚĆ", 90), ("ŚR. CENA", 100), ("CENA", 100), ("WYNIK", 100), ("STATUS", 140)]):
            self.tree.heading(c, text=h)
            self.tree.column(c, width=w, anchor="w")
        self.tree.tag_configure("up", foreground=GREEN)
        self.tree.tag_configure("down", foreground=RED)
        self.tree.pack(fill="x", **px)

        row = tk.Frame(root, bg=BG)
        row.pack(fill="x", pady=3, **px)
        self.btn(row, "⚡ Handel / Auto / CFD", self.trading_dialog, ACCENT, "#000", True).pack(side="left")
        self.btn(row, "🎯 Gotowe strategie", self.profiles_dialog, ACCENT, "#000", True).pack(side="left", padx=5)
        self.btn(row, "⚙  Ustawienia strategii", self.settings_dialog).pack(side="left", padx=5)
        self.btn(row, "+  Wybierz akcje", self.picker).pack(side="left", padx=5)
        self.btn(row, "Wypłaciłem ze skarbca", self.withdraw).pack(side="left")
        self.btn(row, "📊 Statystyki", self.stats_dialog).pack(side="left", padx=5)
        self.btn(row, "Backtest (rok wstecz)", self.backtest_dialog).pack(side="left")
        self.btn(row, "📱 SMS / WhatsApp", self.notify_dialog).pack(side="left", padx=5)
        tools_row = tk.Frame(root, bg=BG)
        tools_row.pack(fill="x", pady=(0, 2), **px)
        self.btn(tools_row, "🤖 POMOCNIK AI", self.ai_dialog, ACCENT, "#000", True).pack(side="left")
        self.btn(tools_row, "📖 CZYTELNY DZIENNIK ZDARZEŃ", self.journal_dialog, PANEL2, FG, True).pack(side="left", padx=7)

        # Dziennik pakowany od dolu i "przed" reszta - przy malym oknie zawsze zostaje widoczny.
        self.logbox = tk.Text(root, bg="#0d1822", fg=FG, relief="flat", height=5, wrap="word", font=("Consolas", 9),
                              state="disabled", padx=8, pady=4, highlightbackground=BORDER, highlightthickness=1)
        self.logbox.pack(side="bottom", fill="both", expand=True, pady=(1, 4), before=top, **px)
        self.lbl(root, "DZIENNIK  (podsumowanie co minutę)", MUTED, BG, size=8, bold=True, anchor="w").pack(
            side="bottom", fill="x", before=top, **px)
        row.pack_configure(side="bottom", before=top)  # przyciski tez zawsze widoczne (nad dziennikiem)
        for tag, col in (("status", MUTED), ("event", FG), ("good", GREEN), ("bad", RED), ("accent", ACCENT)):
            self.logbox.tag_configure(tag, foreground=col)
        self.show_tab("t212")

    def toggle_rain(self):
        self.rain_on = not self.rain_on
        for r in self.rains:
            r.set_visible(self.rain_on)
        self.save_cfg()

    def show_tab(self, key):
        """Przełącza widok między giełdami; pozostałe widoki są tylko ukrywane (nic się nie resetuje)."""
        for k, v in self.views.items():
            if k != key:
                v.pack_forget()
        self.views[key].pack(fill="both", expand=True)
        for k, b in self.tab_btns.items():
            b.config(bg="#087f78" if k == key else "#18232d", fg="#ffffff" if k == key else FG)
        self.current_tab = key

    def rebuild_tiles(self):
        for w in self.tile_box.winfo_children():
            w.destroy()
        self.tiles = {}
        names = list(self.watch)
        for i, n in enumerate(names):
            w = self.watch[n]
            f = self.panel(self.tile_box)
            f.grid(row=i // 3, column=i % 3, sticky="we", padx=(0 if i % 3 == 0 else 10, 0), pady=(0 if i < 3 else 6, 0))
            self.tile_box.columnconfigure(i % 3, weight=1, uniform="t")
            head = tk.Frame(f, bg=PANEL)
            head.pack(fill="x", padx=8, pady=(4, 0))
            self.lbl(head, w["y"], FG, size=10, bold=True).pack(side="left")
            chg = self.lbl(head, "—", MUTED, size=10, bold=True)
            chg.pack(side="right")
            sub = tk.Frame(f, bg=PANEL)
            sub.pack(fill="x", padx=10)
            self.lbl(sub, n, MUTED, size=8).pack(side="left")
            posl = self.lbl(sub, "", MUTED, size=8)
            posl.pack(side="right")
            price = self.lbl(f, "—", FG, size=12, bold=True)
            price.pack(anchor="w", padx=10)
            cv = tk.Canvas(f, height=22, bg=PANEL, highlightthickness=0)
            cv.pack(fill="x", padx=8, pady=(0, 4))
            self.tiles[w["t"]] = dict(y=w["y"], chg=chg, pos=posl, price=price, cv=cv, closes=[], up=True)
            cv.bind("<Configure>", lambda e, t=w["t"]: self.draw_spark(t))

    def draw_spark(self, t):
        tile = self.tiles.get(t)
        if not tile:
            return
        cv, pts = tile["cv"], tile["closes"]
        cv.delete("all")
        W, H = cv.winfo_width(), cv.winfo_height()
        if len(pts) < 2 or W < 10:
            return
        lo, hi = min(pts), max(pts)
        span = (hi - lo) or 1
        xy = [((W - 8) * i / (len(pts) - 1) + 2, H - 4 - (H - 10) * (p - lo) / span) for i, p in enumerate(pts)]
        col, bgc = (GREEN, GREEN_BG) if tile["up"] else (RED, RED_BG)
        cv.create_polygon(xy + [(xy[-1][0], H), (xy[0][0], H)], fill=bgc, outline="")
        cv.create_line(*[c for pt in xy for c in pt], fill=col, width=2, smooth=True)
        x, y = xy[-1]
        cv.create_oval(x - 4, y - 4, x + 4, y + 4, fill=col, outline="")

    # ---------- komunikacja miedzy watkami ----------
    def emit_local(self, kind, text):
        self.q.put((kind, text))
        up = text.upper() if kind == "event" else ""
        if up and "BLAD CEN" not in up and any(k in up for k in NOTIFY_KEYWORDS):
            self.notifier.push(("[PAPER] " if self.S.get("paper_mode") else "[LIVE] ") + text)

    def crypto_notify(self, msg):
        """Zdarzenie z Kraken/Binance: wpis do dziennika + SMS/WhatsApp (jeśli włączone)."""
        self.q.put(("event", msg))
        self.notifier.push("NORSOK • " + msg)

    def post(self, kind, payload):
        self.q.put((kind, payload))

    def pump(self):
        try:
            while True:
                kind, data = self.q.get_nowait()
                if kind in ("event", "status"):
                    self.add_log(kind, data)
                elif kind == "prices":
                    self.update_prices(data)
                elif kind == "acct":
                    self.update_acct(data)
                elif kind == "positions":
                    self.update_positions(data)
                elif kind == "next":
                    self.next_check = data
                elif kind == "call":
                    data()
        except queue.Empty:
            pass
        self.after(150, self.pump)

    def add_log(self, kind, text):
        line = f"[{datetime.datetime.now():%H:%M:%S}] {text}\n"
        tag = "status" if kind == "status" else "event"
        if kind == "event":
            up = text.upper()
            tag = "good" if ("TAKE PROFIT" in up or "SKARBCA" in up and "ODLOZONO" in up) else \
                  "bad" if ("BLAD" in up or "STOP LOSS" in up or "LIMIT" in up) else "event"
            try:
                with open(P("dziennik.log"), "a", encoding="utf-8") as f:
                    f.write(f"[{datetime.datetime.now():%Y-%m-%d %H:%M:%S}] {text}\n")
            except Exception:
                pass
        self.logbox.config(state="normal")
        self.logbox.insert("end", line, tag)
        if int(self.logbox.index("end-1c").split(".")[0]) > 500:
            self.logbox.delete("1.0", "50.0")
        self.logbox.see("end")
        self.logbox.config(state="disabled")

    def update_prices(self, data):
        self.last_price_t = time.time()
        for t, tile in self.tiles.items():
            q = data.get(tile["y"])
            if not q:
                continue
            tile["closes"], tile["up"] = q["closes"], q["chg"] >= 0
            tile["price"].config(text=f"{fmt(q['px'])}  {q['ccy']}")
            tile["chg"].config(text=f"{q['chg']:+.2f}%".replace(".", ","), fg=GREEN if q["chg"] >= 0 else RED)
            old = self.prev_px.get(t)
            if old is not None and old != q["px"]:
                tile["price"].config(fg=GREEN if q["px"] > old else RED)
                tile["price"].after(600, lambda lb=tile["price"]: lb.config(fg=FG))
            self.prev_px[t] = q["px"]
            self.draw_spark(t)

    def update_acct(self, a):
        v, sub = self.cv["total"]
        v.config(text=f"{fmt(a['total'])} {a['ccy']}")
        sub.config(text=f"wolna gotówka {fmt(a['free'])}")
        v, sub = self.cv["day"]
        base = a["total"] - a["day"]
        v.config(text=f"{a['day']:+,.2f} {a['ccy']}".replace(",", " ").replace(".", ","), fg=GREEN if a["day"] >= 0 else RED)
        sub.config(text=f"{(a['day'] / base * 100 if base else 0):+.2f}%".replace(".", ","))
        v, sub = self.cv["reserve"]
        v.config(text=f"{fmt(a['reserve'])} {a['ccy']}", fg=ACCENT)
        sub.config(text=f"{self.S['reserve']:.0f}% zysku odkładane")

    def update_positions(self, rows):
        self.tree.delete(*self.tree.get_children())
        self.pos_pct = {}
        for p in rows:
            self.pos_pct[p["t"]] = p["chg"]
            cd = " (po sprzedaży)" if self.engine and not self.engine.ok_cd("last_sell", p["t"], self.S["cooldown_h"] * 3600) else ""
            self.tree.insert("", "end", tags=("up" if p["chg"] >= 0 else "down",),
                             values=(p["t"], p["q"], f"{p['avg']:.2f}", f"{p['cur']:.2f}", f"{p['chg']:+.2f}%", ("● pilnuję" if self.running else "○ odczyt") + cd))
        for t, tile in self.tiles.items():
            c = self.pos_pct.get(t)
            tile["pos"].config(text="" if c is None else f"twoja pozycja {c:+.1f}%".replace(".", ","),
                               fg=MUTED if c is None else (GREEN if c >= 0 else RED))

    # ---------- watki ----------
    def price_loop(self):
        while True:
            data, errs = {}, []
            for w in list(self.watch.values()):
                try:
                    data[w["y"]] = self.feed.quote(w["y"])
                except Exception as e:
                    errs.append(f"{w['y']}: {e}")
            if data:
                self.post("prices", data)
            msg = "; ".join(errs) or None
            if msg != self.err_price:
                self.err_price = msg
                self.emit_local("event", ("BLAD cen na zywo: " + msg) if msg else "Ceny na zywo dzialaja.")
            time.sleep(5)

    def loop(self):
        eng = self.engine
        while not self.stop_ev.is_set():
            try:
                eng.cycle()
            except Exception as e:
                eng.error(str(e))
            iv = max(30, int(self.S["interval"]))
            self.post("next", time.time() + iv)
            self.stop_ev.wait(iv)

    def tick(self):
        self.pulse = not self.pulse
        self.dot.config(fg=GREEN if self.pulse else "#1f6b3f")
        if self.last_price_t:
            source = "DEMO 24/7" if self.paper_var.get() else "CENY"
            self.live_lbl.config(text=f" {source} • odświeżono {datetime.datetime.fromtimestamp(self.last_price_t):%H:%M:%S}")
        now = datetime.datetime.now()
        eng = self.engine or (DemoEngine if self.paper_var.get() else Engine)(None, self.feed, self.S, self.watch, self.st, self.lock, None, None, None)
        mo, win = eng.market_open(now), eng.in_window(now)
        if self.paper_var.get():
            self.market_lbl.config(text="RYNEK DEMO 24/7 • ceny całkowicie symulowane • handel dostępny także w nocy i weekendy")
        else:
            self.market_lbl.config(text=f"Giełda USA: {'OTWARTA' if mo else 'zamknięta'}   •   zlecenia dozwolone {self.S['win_start']}–{self.S['win_end']}"
                                        f" ({'teraz tak' if win else 'teraz nie'})")
        v, sub = self.cv["next"]
        if self.running and self.next_check:
            left = max(0, int(self.next_check - time.time()))
            v.config(text=f"{left // 60:02d}:{left % 60:02d}")
            sub.config(text=f"co {int(self.S['interval'])} s")
        else:
            v.config(text="—")
            sub.config(text="bot zatrzymany")
        self.after(1000, self.tick)

    # ---------- start/stop ----------
    def lock_mode(self, locked):
        for b in (self.demo_btn, self.live_btn, self.reset_btn):
            b.config(state="disabled" if locked else "normal")

    def set_mode(self, paper, quiet=False):
        if self.running:
            if not quiet:
                messagebox.showinfo("Tryb", "Zatrzymaj bota, żeby zmienić tryb.")
            return
        self.paper_var.set(bool(paper))
        self.S["paper_mode"] = int(paper)
        self.load_state(paper)
        self.feed = DemoMarket(self.S.get("account_ccy", "PLN"), self.S) if paper else Feed()
        on, off, bd = (self.demo_btn, self.live_btn, (" DEMO ", ACCENT)) if paper else (self.live_btn, self.demo_btn, (" LIVE ", RED))
        on.config(bg=bd[1], fg="#000", font=("Segoe UI", 9, "bold"))
        off.config(bg=PANEL2, fg=FG, font=("Segoe UI", 9))
        self.mode_badge.config(text=bd[0], bg=bd[1], fg="#000")
        self.cv["reserve"][0].config(text=f"{fmt(self.st['reserve'])} {self.S.get('account_ccy', 'PLN')}", fg=ACCENT)
        self.emit_local("event", "Tryb: DEMO 24/7 (sztuczne ceny, bez połączenia z giełdą i bez prawdziwych pieniędzy)." if paper else
                        "Tryb: LIVE - po uruchomieniu bot będzie handlował prawdziwymi pieniędzmi.")

    def apply_demo_market(self, name):
        """Wybor rodzaju sztucznego rynku DEMO; DemoMarket czyta ustawienia na zywo, wiec dziala od razu."""
        vol, drift = DEMO_MARKETS.get(name, (1.0, 0.0))
        self.S["demo_vol"], self.S["demo_drift"], self.S["demo_market"] = vol, drift, name
        self.save_cfg()
        self.emit_local("event", f"Rynek DEMO: {name} (zmienność x{vol:g}).")

    def reset_demo(self):
        if self.running or not self.paper_var.get():
            messagebox.showinfo("Reset DEMO", "Reset działa tylko w trybie DEMO przy zatrzymanym bocie.")
            return
        if not messagebox.askyesno("Reset DEMO", f"Wyzerować konto DEMO do {fmt(self.S['paper_cash'])} {self.S.get('account_ccy', 'PLN')}?\n"
                                                  "Statystyki i skarbiec DEMO zostaną skasowane."):
            return
        with self.lock:
            self.st.clear()
            self.st.update({"reserve": 0.0, "day": "", "day_start": 0.0, "paused_day": "", "last_sell": {}, "last_buy": {}})
            jsave(self.state_path, self.st)
        self.cv["reserve"][0].config(text=f"{fmt(0)} {self.S.get('account_ccy', 'PLN')}")
        self.emit_local("event", "Konto DEMO zresetowane.")

    def connect_wallet(self):
        """Odczyt portfela T212 (tylko GET: saldo i pozycje) - nie sklada zadnych zlecen."""
        k, s = self.key.get().strip(), self.secret.get().strip()
        if not k or not s:
            messagebox.showwarning("Brak kluczy", "Wpisz API Key i API Secret.")
            return
        self.connect_btn.config(state="disabled", text="ŁĄCZĘ…")
        self.wallet_lbl.config(text="Portfel: łączenie z Trading 212…", fg=MUTED)

        def done(ok, txt, rows=None):
            def ui():
                self.wallet_key = (k, s) if ok else None
                self.wallet_lbl.config(text=txt, fg=GREEN if ok else RED)
                self.connect_btn.config(state="normal", text="ODCZYTAJ PORTFEL")
                if ok and not self.running:
                    self.update_positions(rows or [])
                self.emit_local("event", txt.lstrip("✔✘ "))
            self.post("call", ui)

        def work():
            try:
                api = Api(k, s)
                total, free, ccy = api.account()
                raw = api.positions()
                ccy = ccy or self.S.get("account_ccy", "PLN")
                rows = []
                for p in raw:
                    try:
                        q, avg, cur = float(p["quantity"]), float(p["averagePrice"]), float(p["currentPrice"])
                        if q > 0 and avg > 0:
                            rows.append(dict(t=p["ticker"], q=q, avg=avg, cur=cur, chg=(cur / avg - 1) * 100))
                    except (KeyError, TypeError, ValueError):
                        continue
                done(True, f"✔ Połączono • wartość {fmt(total)} {ccy} • wolna gotówka {fmt(free)} • pozycje: {len(rows)}", rows)
            except Exception as exc:
                done(False, f"✘ Odczyt portfela nieudany: {exc}")
        threading.Thread(target=work, daemon=True).start()

    def toggle(self):
        self.stop() if self.running else self.start()

    def save_cfg(self):
        # Klucze API nie trafiają do pliku JSON (wcześniejsze wersje zapisywały je jawnie).
        jsave(P("config.json"), {"settings": self.S, "watch": self.watch,
                                 "notify": {k: self.notifier.cfg.get(k) for k in ("to", "from_", "enabled", "wa_enabled", "wa_phone",
                                                                    "wa_method", "wa_key", "wa_from") if k in self.notifier.cfg},
                                 "code_rain": int(getattr(self, "rain_on", True))})
        with self.lock:
            jsave(self.state_path, self.st)

    def start(self):
        k, s = self.key.get().strip(), self.secret.get().strip()
        paper = self.paper_var.get()
        if not paper and (not k or not s):
            messagebox.showwarning("Brak kluczy", "Wpisz API Key i API Secret (albo wybierz tryb DEMO).")
            return
        if not paper and self.wallet_key != (k, s):
            messagebox.showwarning("Odczytaj portfel", "Przed startem LIVE kliknij „ODCZYTAJ PORTFEL”, żeby sprawdzić klucze i zobaczyć saldo.")
            return
        if not paper:
            confirmed = messagebox.askyesno(
                "Potwierdź handel LIVE",
                "UWAGA: bot będzie składał prawdziwe zlecenia na rachunku Trading 212.\n\n"
                + ("Bot SAM OTWIERA nowe pozycje (kupuje transze obserwowanych akcji), sprzedaje po take profit / stop loss "
                   "i dokupuje po spadkach.\n\n" if self.S.get("auto_entry") else
                   "Bot tylko pilnuje istniejących pozycji (otwieranie nowych wyłączone w ustawieniach).\n\n") +
                "Sprawdź uprawnienia klucza API, limity ryzyka i instrumenty. Zlecenia rynkowe mogą mieć poślizg cenowy.\n\n"
                "Czy świadomie uruchomić handel na prawdziwych środkach?",
                icon="warning")
            if not confirmed:
                return
        self.S["paper_mode"] = int(paper)
        self.load_state(paper)
        self.feed = DemoMarket(self.S.get("account_ccy", "PLN"), self.S) if paper else Feed()
        self.save_cfg()
        if paper:
            self.api = PaperApi(self.feed, self.watch, self.st, start_cash=self.S["paper_cash"], ccy=self.S.get("account_ccy", "PLN"))
        else:
            self.api = Api(k, s)
        engine_cls = DemoEngine if paper else Engine
        self.engine = engine_cls(self.api, self.feed, self.S, self.watch, self.st, self.lock,
                                 self.emit_local, lambda: jsave(self.state_path, self.st), self.post)
        self.lock_mode(True)
        self.running = True
        self.stop_ev.clear()
        self.main_btn.config(text="■  ZATRZYMAJ BOTA", bg=RED, fg="#000")
        self.emit_local("event", "BOT URUCHOMIONY (DEMO - symulacja)." if paper else
                        "BOT URUCHOMIONY - handluje automatycznie na koncie LIVE.")
        threading.Thread(target=self.loop, daemon=True).start()

    def stop(self):
        self.running = False
        self.stop_ev.set()
        self.main_btn.config(text="URUCHOM BOTA", bg=ACCENT, fg="#000")
        self.lock_mode(False)
        self.emit_local("event", "Bot zatrzymany (otwarte pozycje zostaja na koncie).")

    def on_close(self):
        if self.running and not messagebox.askyesno("Zamknąć?", "Bot jest uruchomiony. Po zamknięciu przestanie pilnować pozycji. Zamknąć?"):
            return
        self.destroy()

    # ---------- handel reczny / automatyzacja / CFD ----------
    def build_exchange_page(self, parent, exchange_id, heading):
        """Strona gieldy krypto (Binance / Kraken) – uzywana w zakladkach glownego okna i w Centrum handlu."""
        w = parent.winfo_toplevel()  # okno-rodzic dla komunikatow
        # Binance i Kraken: katalog + ręczne zlecenia + osobny automat dla każdej giełdy.
        self._crypto_market_cache = getattr(self, "_crypto_market_cache", {})
        self._crypto_workers = getattr(self, "_crypto_workers", {})
        self._crypto_stop = getattr(self, "_crypto_stop", {})
        self._crypto_positions = getattr(self, "_crypto_positions", {})
        self._crypto_previous = getattr(self, "_crypto_previous", {})

        def exchange_page(parent, exchange_id, heading):
            EXN = exchange_id.upper()
            CAT_TITLES = {"crypto": "CRYPTO • HANDEL SPOT", "etf": "ETF", "cfd": "CFD • KONTRAKTY"}
            CAT_INFO = {
                "crypto": "Kryptowaluty na rynku SPOT. Połącz API, wybierz parę i handluj ręcznie albo uruchom automat. Klucze są tylko w pamięci programu.",
                "etf": ("ETF dostępne na giełdzie jako tokeny (np. SPYx, QQQx, GLDx na Kraken) albo kontrakty śledzące ETF. "
                        "Binance nie ma ETF na rynku SPOT – pokażą się tylko kontrakty, jeśli giełda je udostępnia. "
                        "UWAGA: klienci Kraken z EOG (także z Polski) nie mogą handlować xStocks przez API – tylko w aplikacji Kraken."),
                "cfd": ("Kraken i Binance nie oferują klasycznych CFD. Zamiast tego są kontrakty perpetual (futures) na surowce, indeksy, akcje i krypto – "
                        "działają podobnie do CFD: dźwignia, pozycja długa (KUP) i krótka (SPRZEDAJ). Przed zleceniem LIVE program ustawia dźwignię 1x. "
                        "Dostęp zależy od kraju i weryfikacji konta. Kontrakty mogą szybko przynieść duże straty."),
            }
            cat = tk.StringVar(value="crypto")
            title = tk.Label(parent, text=f"{EXN} • {CAT_TITLES['crypto']}", fg=ACCENT, bg=BG, font=("Segoe UI", 13, "bold"))
            title.pack(anchor="w", padx=14, pady=(10, 4))
            catbar = tk.Frame(parent, bg=BG); catbar.pack(fill="x", padx=14, pady=(0, 5))
            cat_btns = {}
            for col, (ck, ctext) in enumerate((("crypto", "CRYPTO"), ("etf", "ETF"), ("cfd", "CFD"))):
                b = tk.Button(catbar, text=ctext, command=lambda ck=ck: switch_cat(ck), bg="#18232d", fg=FG,
                              activebackground="#245064", activeforeground="#ffffff", relief="flat", bd=0, pady=6,
                              cursor="hand2", font=("Segoe UI", 10, "bold"), highlightthickness=1, highlightbackground=BORDER)
                b.grid(row=0, column=col, sticky="we", padx=(0 if col == 0 else 5, 0))
                catbar.columnconfigure(col, weight=1, uniform="cat")
                cat_btns[ck] = b
            info = tk.Label(parent, text=CAT_INFO["crypto"], fg=MUTED, bg=BG, wraplength=820, justify="left")
            info.pack(anchor="w", padx=14, pady=(0, 6))
            creds = tk.Frame(parent, bg=BG); creds.pack(fill="x", padx=14, pady=3)
            tk.Label(creds, text="API KEY", fg=FG, bg=BG).grid(row=0,column=0,sticky="w")
            key = tk.Entry(creds, bg=PANEL, fg=FG, insertbackground=FG, relief="flat", width=34, show="•")
            key.grid(row=1,column=0,padx=(0,8),ipady=4)
            tk.Label(creds, text="API SECRET", fg=FG, bg=BG).grid(row=0,column=1,sticky="w")
            secret = tk.Entry(creds, bg=PANEL, fg=FG, insertbackground=FG, relief="flat", width=34, show="•")
            secret.grid(row=1,column=1,padx=(0,8),ipady=4)
            tk.Label(creds, text="Kwota w walucie kwotowanej", fg=FG, bg=BG).grid(row=0,column=2,sticky="w")
            amount = tk.Entry(creds, bg=PANEL, fg=FG, insertbackground=FG, relief="flat", width=14)
            amount.insert(0,"20"); amount.grid(row=1,column=2,ipady=4)
            settings = tk.Frame(parent,bg=BG); settings.pack(fill="x",padx=14,pady=4)
            live = tk.BooleanVar(value=False)
            tk.Checkbutton(settings,text="TRYB LIVE — prawdziwe pieniądze",variable=live,
                           bg=BG,fg=RED,selectcolor=PANEL,activebackground=BG,activeforeground=RED).pack(side="left")
            tk.Label(settings,text="Take Profit %",fg=FG,bg=BG).pack(side="left",padx=(14,3))
            tp=tk.Entry(settings,width=6,bg=PANEL,fg=FG,insertbackground=FG,relief="flat"); tp.insert(0,"1.0"); tp.pack(side="left")
            tk.Label(settings,text="Stop Loss %",fg=FG,bg=BG).pack(side="left",padx=(10,3))
            sl=tk.Entry(settings,width=6,bg=PANEL,fg=FG,insertbackground=FG,relief="flat"); sl.insert(0,"1.0"); sl.pack(side="left")
            tk.Label(settings,text="Interwał (sek.)",fg=FG,bg=BG).pack(side="left",padx=(10,3))
            interval=tk.Entry(settings,width=6,bg=PANEL,fg=FG,insertbackground=FG,relief="flat"); interval.insert(0,"10"); interval.pack(side="left")
            tradfi_only = tk.BooleanVar(value=True)
            tradfi_chk = tk.Checkbutton(settings, text="Tylko surowce / indeksy / akcje", variable=tradfi_only,
                                        command=lambda: populate(self._crypto_market_cache.get((exchange_id, cat.get()), [])),
                                        bg=BG, fg=FG, selectcolor=PANEL, activebackground=BG, activeforeground=FG)
            bar = tk.Frame(parent, bg=BG); bar.pack(fill="x", padx=14, pady=4)
            search_var = tk.StringVar()
            tk.Label(bar, text="Szukaj:", fg=FG, bg=BG).pack(side="left")
            ent = tk.Entry(bar, textvariable=search_var, bg=PANEL, fg=FG, insertbackground=FG, relief="flat", width=22)
            ent.pack(side="left", padx=7, ipady=4)
            status = tk.Label(bar, text="Nie pobrano katalogu.", fg=MUTED, bg=BG); status.pack(side="left", padx=6)
            cols = ("symbol", "base", "quote", "src", "name")
            tree = ttk.Treeview(parent, columns=cols, show="headings", height=9)
            for col,ttl,width in (("symbol","INSTRUMENT",170),("base","AKTYWO",120),("quote","WALUTA",80),("src","RODZAJ",110),("name","ID RYNKU",200)):
                tree.heading(col,text=ttl); tree.column(col,width=width,anchor="w")
            tree.pack(fill="both",expand=True,padx=14,pady=5)

            def selected_row():
                sel = tree.selection()
                if not sel:
                    return None, None
                v = tree.item(sel[0], "values")
                return v[0], v[3]
            def selected_symbol():
                return selected_row()[0]
            def populate(rows):
                tree.delete(*tree.get_children()); term = search_var.get().strip().lower(); shown = 0
                only = cat.get() == "cfd" and tradfi_only.get()
                for item in rows:
                    if only and not item.get("tradfi"):
                        continue
                    hay = " ".join(str(item.get(k, "")) for k in ("symbol", "base", "quote", "name")).lower()
                    if term and term not in hay:
                        continue
                    tree.insert("", "end", values=(item["symbol"], item["base"], item["quote"], item["src"], item["name"])); shown += 1
                status.config(text=f"{shown} instrumentów • w katalogu: {len(rows)}", fg=MUTED)
            search_var.trace_add("write", lambda *_: populate(self._crypto_market_cache.get((exchange_id, cat.get()), [])))

            def ex_class(src):
                return FUTURES_IDS[exchange_id] if src == "KONTRAKT" else exchange_id
            def public_ex(src):
                cache = self.__dict__.setdefault("_crypto_public_ex", {})
                cid = ex_class(src)
                if cid not in cache:
                    opts = {"enableRateLimit": True, "timeout": 20000}
                    if src != "KONTRAKT":
                        opts["options"] = {"defaultType": "spot"}
                    cache[cid] = MINI_EXCHANGES[cid](opts)
                return cache[cid]
            def make_exchange(require_auth=True, src="SPOT"):
                k=key.get().strip(); sec=secret.get().strip()
                if require_auth and (not k or not sec):
                    raise ValueError("Do trybu LIVE wpisz API Key i API Secret.")
                if not (k and sec):
                    return public_ex(src)
                params={"enableRateLimit":True,"timeout":20000,"apiKey":k,"secret":sec}
                if src != "KONTRAKT":
                    params["options"] = {"defaultType":"spot"}
                return MINI_EXCHANGES[ex_class(src)](params)

            def collect(kind):
                rows, notes = [], []
                if kind in ("crypto", "etf"):
                    for sym, m in public_ex("SPOT").load_markets().items():
                        if not m.get("spot") or m.get("active") is False:
                            continue
                        base = m.get("base") or ""
                        etf = is_etf_base(base)
                        if (kind == "etf") != etf:
                            continue
                        if kind == "crypto" and is_tokenized_stock(base):
                            continue
                        rows.append({"symbol": sym, "base": base, "quote": m.get("quote") or "", "src": "SPOT",
                                     "name": m.get("id") or "", "tradfi": etf})
                if kind in ("etf", "cfd"):
                    try:
                        for sym, m in public_ex("KONTRAKT").load_markets().items():
                            if not (m.get("swap") or m.get("future")) or m.get("active") is False:
                                continue
                            base = m.get("base") or ""
                            if kind == "etf" and not is_etf_base(base):
                                continue
                            rows.append({"symbol": sym, "base": base, "quote": m.get("quote") or "", "src": "KONTRAKT",
                                         "name": m.get("id") or "", "tradfi": is_tradfi_market(m)})
                    except Exception as exc:
                        notes.append("kontrakty niedostępne: " + crypto_err(exc)[:80])
                rows.sort(key=lambda x: (not x["tradfi"], x["base"], x["quote"]))
                return rows, notes
            def load():
                kind = cat.get()
                status.config(text="Pobieranie katalogu…", fg=ACCENT)
                def worker():
                    try:
                        rows, notes = collect(kind)
                        self._crypto_market_cache[(exchange_id, kind)] = rows
                        def done():
                            if cat.get() != kind:
                                return
                            populate(rows)
                            txt = f"Pobrano {len(rows)} instrumentów ({CAT_TITLES[kind].split(' •')[0]})."
                            if not rows:
                                txt = "Giełda nie udostępnia tu instrumentów tego typu."
                            if notes:
                                txt += " • " + "; ".join(notes)
                            status.config(text=txt, fg=GREEN if rows else RED)
                        self.post("call", done)
                    except Exception as exc:
                        msg=crypto_err(exc); self.post("call",lambda msg=msg:status.config(text="Błąd: "+msg[:130],fg=RED))
                threading.Thread(target=worker,daemon=True).start()
            def switch_cat(kind):
                cat.set(kind)
                for ck, b in cat_btns.items():
                    b.config(bg="#087f78" if ck == kind else "#18232d", fg="#ffffff" if ck == kind else FG)
                title.config(text=f"{EXN} • {CAT_TITLES[kind]}")
                info.config(text=CAT_INFO[kind], fg=RED if kind == "cfd" else MUTED)
                if kind == "cfd":
                    tradfi_chk.pack(side="left", padx=(12, 0))
                else:
                    tradfi_chk.pack_forget()
                rows = self._crypto_market_cache.get((exchange_id, kind))
                if rows is None:
                    tree.delete(*tree.get_children())
                    load()
                else:
                    populate(rows)
            def get_quote():
                sym, src = selected_row()
                if not sym: messagebox.showinfo("Kurs","Zaznacz instrument.",parent=w); return
                def worker():
                    try:
                        q = public_ex(src).fetch_ticker(sym)
                        msg=f"{sym}: ostatni {q.get('last')} | bid {q.get('bid')} | ask {q.get('ask')}"
                        self.post("call",lambda:status.config(text=msg,fg=GREEN))
                    except Exception as exc:
                        msg=crypto_err(exc); self.post("call",lambda msg=msg:status.config(text="Brak kursu: "+msg[:120],fg=RED))
                threading.Thread(target=worker,daemon=True).start()
            def amount_and_price(ex, sym):
                cash=float(amount.get().replace(",","."))
                if cash<=0: raise ValueError("Kwota musi być większa od zera.")
                price=float(ex.fetch_ticker(sym)["last"])
                if price<=0: raise ValueError("Nieprawidłowa cena rynkowa.")
                qty = cash / price
                try:
                    m = ex.market(sym)
                    if m.get("contract") and m.get("contractSize"):
                        qty = qty / float(m["contractSize"])
                    qty = float(ex.amount_to_precision(sym, qty))
                except Exception:
                    pass
                if qty <= 0:
                    raise ValueError("Kwota za mała na minimalną ilość tego instrumentu.")
                return cash, price, qty
            def prepare_contract(ex, sym, src):
                if src == "KONTRAKT":
                    try:
                        ex.set_leverage(1, sym)
                    except Exception:
                        pass
            def order(side):
                sym, src = selected_row()
                if not sym: messagebox.showinfo("Zlecenie","Zaznacz instrument.",parent=w); return
                is_live=live.get()
                extra = ""
                if src == "KONTRAKT" and side == "sell":
                    extra = "\n\nTo kontrakt: SPRZEDAJ bez pozycji długiej otwiera pozycję KRÓTKĄ (short)."
                if is_live and not messagebox.askyesno("Potwierdzenie LIVE",f"Wysłać prawdziwe zlecenie {side.upper()} na {EXN} ({src}) dla {sym}? Sprawdź kwotę i uprawnienia API.{extra}",parent=w): return
                def worker():
                    try:
                        ex=make_exchange(is_live, src); cash,price,qty=amount_and_price(ex,sym)
                        if is_live:
                            prepare_contract(ex, sym, src)
                            result=ex.create_order(sym,"market",side,qty)
                            msg=f"LIVE {side.upper()} wysłane: {sym}, ilość {qty:.8g}. ID: {result.get('id','—')}"
                            self.crypto_notify(f"{EXN} {msg}")
                        else:
                            msg=f"DEMO: symulacja {side.upper()} {sym}, kwota {cash:g}, cena {price:g}, ilość {qty:.8g}. Bez zlecenia na giełdzie."
                        self.post("call",lambda:status.config(text=msg,fg=GREEN))
                    except Exception as exc:
                        msg=crypto_err(exc); self.post("call",lambda msg=msg:status.config(text="BŁĄD ZLECENIA: "+msg[:150],fg=RED))
                threading.Thread(target=worker,daemon=True).start()
            def start_auto():
                sym, src = selected_row()
                if not sym: messagebox.showinfo("Automat","Najpierw pobierz katalog i zaznacz instrument.",parent=w); return
                if exchange_id in self._crypto_workers and self._crypto_workers[exchange_id].is_alive():
                    messagebox.showinfo("Automat","Automat tej giełdy już działa.",parent=w); return
                is_live=live.get()
                if is_live and not messagebox.askyesno("Uruchomić automat LIVE?",f"Bot będzie sam wysyłał prawdziwe zlecenia na {EXN} ({src}) dla {sym}. Kontroluj ryzyko. Uruchomić?",parent=w): return
                try:
                    cash=float(amount.get().replace(",",".")); take=float(tp.get().replace(",",".")); stop=float(sl.get().replace(",",".")); delay=max(5,int(interval.get()))
                    if cash<=0 or take<=0 or stop<=0: raise ValueError()
                except Exception:
                    messagebox.showerror("Ustawienia","Podaj dodatnią kwotę, TP, SL i interwał co najmniej 5 sekund.",parent=w); return
                ev=threading.Event(); self._crypto_stop[exchange_id]=ev
                close_params = {"reduceOnly": True} if src == "KONTRAKT" else {}
                def loop():
                    entry=None; qty=0.0; last=None
                    try:
                        ex=make_exchange(is_live, src)
                        if is_live:
                            prepare_contract(ex, sym, src)
                        while not ev.is_set():
                            ticker=ex.fetch_ticker(sym); price=float(ticker.get("last") or 0)
                            if price<=0: raise RuntimeError("Giełda zwróciła nieprawidłową cenę.")
                            if entry is None:
                                # Sygnał momentum: wejście dopiero po wzroście względem poprzedniej obserwacji.
                                if last and price>last*1.001:
                                    _,_,qty_now=amount_and_price(ex,sym); qty=qty_now
                                    if is_live: ex.create_order(sym,"market","buy",qty)
                                    entry=price
                                    msg=f"{EXN} {'LIVE' if is_live else 'DEMO'}: KUPNO / otwarcie {sym} po {price:g}"
                                    self.post("call",lambda msg=msg:status.config(text=msg,fg=GREEN)); self.crypto_notify(msg)
                            else:
                                change=(price/entry-1)*100
                                if change>=take or change<=-stop:
                                    if is_live: ex.create_order(sym,"market","sell",qty,None,close_params)
                                    msg=f"{EXN} {'LIVE' if is_live else 'DEMO'}: zamknięcie {sym} po {price:g} ({change:+.2f}%)."
                                    self.post("call",lambda msg=msg,change=change:status.config(text=msg,fg=GREEN if change>=0 else RED)); self.crypto_notify(msg)
                                    entry=None; qty=0.0
                            last=price; ev.wait(delay)
                    except Exception as exc:
                        msg=f"Automat {EXN} zatrzymany (BŁĄD): {crypto_err(exc)}"
                        self.post("call",lambda msg=msg:status.config(text=msg[:180],fg=RED)); self.crypto_notify(msg[:300])
                th=threading.Thread(target=loop,daemon=True); self._crypto_workers[exchange_id]=th; th.start()
                status.config(text=f"AUTOMAT {'LIVE' if is_live else 'DEMO'} uruchomiony: {sym} ({src})",fg=GREEN)
            def stop_auto():
                ev=self._crypto_stop.get(exchange_id)
                if ev: ev.set()
                status.config(text="Wysłano polecenie zatrzymania automatu.",fg=ACCENT)
            self.btn(bar,"POBIERZ KATALOG",load,ACCENT,"#000",True).pack(side="left",padx=5)
            self.btn(bar,"KURS",get_quote).pack(side="left",padx=3)
            actions=tk.Frame(parent,bg=BG); actions.pack(fill="x",padx=14,pady=(2,10))
            self.btn(actions,"KUP",lambda:order("buy"),GREEN,"#06130d",True).pack(side="left",padx=(0,5))
            self.btn(actions,"SPRZEDAJ",lambda:order("sell"),RED,"#20070a",True).pack(side="left",padx=5)
            self.btn(actions,"▶ URUCHOM AUTOMAT",start_auto,ACCENT,"#000",True).pack(side="left",padx=5)
            self.btn(actions,"■ STOP AUTOMAT",stop_auto,PANEL2,FG,True).pack(side="left",padx=5)
            tk.Label(parent,text="Automat: wejście po wzroście ceny o 0,1% między odczytami; wyjście według TP/SL. Sprzedaż dotyczy tylko ilości kupionej przez tę sesję bota (na kontraktach zamknięcie z opcją reduceOnly). DEMO nie wysyła zleceń.",fg=MUTED,bg=BG,wraplength=820,justify="left").pack(anchor="w",padx=14,pady=(0,8))
            for ck, b in cat_btns.items():
                b.config(bg="#087f78" if ck == "crypto" else "#18232d", fg="#ffffff" if ck == "crypto" else FG)
        exchange_page(parent, exchange_id, heading)

    def trading_dialog(self):
        w = tk.Toplevel(self, bg=BG)
        w.title("Centrum handlu • akcje / automat / CFD")
        w.geometry("900x650")
        w.minsize(760, 560)

        nb = ttk.Notebook(w)
        nb.pack(fill="both", expand=True, padx=12, pady=12)

        stock = tk.Frame(nb, bg=BG)
        auto = tk.Frame(nb, bg=BG)
        binance = tk.Frame(nb, bg=BG)
        kraken = tk.Frame(nb, bg=BG)
        etf = tk.Frame(nb, bg=BG)
        cfd = tk.Frame(nb, bg=BG)
        nb.add(stock, text="TRADING 212")
        nb.add(binance, text="BINANCE")
        nb.add(kraken, text="KRAKEN")
        nb.add(etf, text="ETF")
        nb.add(cfd, text="CFD • SUROWCE")
        nb.add(auto, text="AUTOMAT")

        self.build_exchange_page(binance, "binance", "BINANCE • HANDEL SPOT")
        self.build_exchange_page(kraken, "kraken", "KRAKEN • HANDEL SPOT")

        # Katalog ETF-ów: pozycje znane w obecnym pliku; tickery T212 należy zweryfikować w aplikacji brokera.
        tk.Label(etf, text="ETF • FUNDUSZE NOTOWANE NA GIEŁDZIE", fg=ACCENT, bg=BG,
                 font=("Segoe UI", 13, "bold")).pack(anchor="w", padx=14, pady=(12, 4))
        tk.Label(etf, text="Lista startowa z projektu. Nie oznacza, że każdy ETF jest dostępny na każdym rachunku lub u każdego brokera.",
                 fg=MUTED, bg=BG, wraplength=800, justify="left").pack(anchor="w", padx=14, pady=(0, 8))
        etf_tree = ttk.Treeview(etf, columns=("name","ticker","yahoo"), show="headings", height=12)
        for col, title, width in (("name","FUNDUSZ",370),("ticker","TICKER TRADING 212",190),("yahoo","SYMBOL CENOWY",180)):
            etf_tree.heading(col,text=title); etf_tree.column(col,width=width,anchor="w")
        for name, info in POPULAR_ETFS.items():
            etf_tree.insert("", "end", values=(name, info["t"], info["y"]))
        etf_tree.pack(fill="both", expand=True, padx=14, pady=6)
        etf_status = tk.Label(etf, text="Lista startowa. Możesz pobrać katalog ETF dostępny na Twoim rachunku Trading 212.",
                              fg=MUTED, bg=BG)
        etf_status.pack(anchor="w", padx=14, pady=3)
        def load_all_etfs():
            key, secret = self.key.get().strip(), self.secret.get().strip()
            if not key or not secret:
                messagebox.showwarning("API Trading 212", "Wpisz API Key i API Secret w głównym oknie.", parent=w)
                return
            etf_status.config(text="Pobieram katalog instrumentów Trading 212…", fg=ACCENT)
            def worker():
                try:
                    items = Api(key, secret).instruments()
                    found = [i for i in items if "ETF" in str(i.get("type", "")).upper()]
                    def apply():
                        etf_tree.delete(*etf_tree.get_children())
                        for item in found:
                            etf_tree.insert("", "end", values=(item.get("name") or item.get("shortName") or "",
                                                               item.get("ticker") or "", "—"))
                        etf_status.config(text=f"Znaleziono {len(found)} instrumentów typu ETF w katalogu API T212.", fg=GREEN)
                    self.post("call", apply)
                except Exception as exc:
                    msg = str(exc)
                    self.post("call", lambda msg=msg: etf_status.config(text="Nie udało się pobrać ETF: " + msg[:150], fg=RED))
            threading.Thread(target=worker, daemon=True).start()
        self.btn(etf, "POBIERZ WSZYSTKIE ETF Z TRADING 212", load_all_etfs, ACCENT, "#000", True).pack(anchor="w", padx=14, pady=5)
        tk.Label(etf, text="Uwaga: pobrany katalog pokazuje dostępność w API, ale sam w sobie nie dodaje ETF do automatu. Tickery i warunki rachunku sprawdź przed zleceniem.",
                 fg=MUTED, bg=BG, wraplength=800, justify="left").pack(anchor="w", padx=14, pady=6)

        # --- reczne zlecenia akcji / ETF ---
        tk.Label(stock, text="RĘCZNE ZLECENIE", fg=ACCENT, bg=BG,
                 font=("Segoe UI", 12, "bold")).pack(anchor="w", padx=16, pady=(16, 4))
        tk.Label(stock, text="Wybierz instrument z obserwowanych i wpisz ilość. Sprzedaż jest ograniczona do posiadanej pozycji.",
                 fg=MUTED, bg=BG, wraplength=570, justify="left").pack(anchor="w", padx=16, pady=(0, 12))
        names = list(self.watch.keys())
        selected = tk.StringVar(value=names[0] if names else "")
        qty_var = tk.StringVar(value="1")
        form = tk.Frame(stock, bg=BG)
        form.pack(fill="x", padx=16)
        tk.Label(form, text="Instrument", fg=FG, bg=BG).grid(row=0, column=0, sticky="w", pady=5)
        combo = ttk.Combobox(form, textvariable=selected, values=names, state="readonly", width=38)
        combo.grid(row=0, column=1, sticky="ew", padx=10, pady=5)
        tk.Label(form, text="Ilość (ułamkowa dozwolona)", fg=FG, bg=BG).grid(row=1, column=0, sticky="w", pady=5)
        qty_entry = tk.Entry(form, textvariable=qty_var, bg=PANEL, fg=FG, insertbackground=FG,
                             relief="flat", width=18)
        qty_entry.grid(row=1, column=1, sticky="w", padx=10, pady=5, ipady=5)
        form.columnconfigure(1, weight=1)
        feedback = tk.Label(stock, text="Zlecenia ręczne wymagają potwierdzenia przed wysłaniem.",
                            fg=MUTED, bg=BG, wraplength=570, justify="left")
        feedback.pack(anchor="w", padx=16, pady=12)

        def manual_order(side):
            name = selected.get()
            if name not in self.watch:
                messagebox.showwarning("Instrument", "Wybierz instrument z listy obserwowanych.", parent=w)
                return
            try:
                qty = float(qty_var.get().strip().replace(",", "."))
                if not math.isfinite(qty) or qty <= 0 or qty > 1000000:
                    raise ValueError()
            except Exception:
                messagebox.showwarning("Ilość", "Podaj dodatnią ilość, np. 0,5 lub 1.", parent=w)
                return
            paper = bool(self.paper_var.get())
            ticker = self.watch[name]["t"]
            api_key, api_secret = self.key.get().strip(), self.secret.get().strip()
            if not paper and self.wallet_key != (api_key, api_secret):
                messagebox.showwarning("LIVE", "Najpierw wpisz klucze i kliknij ODCZYTAJ PORTFEL.", parent=w)
                return
            if not messagebox.askyesno(
                "Potwierdź zlecenie",
                f"Tryb: {'DEMO' if paper else 'LIVE — PRAWDZIWE PIENIĄDZE'}\n"
                f"Operacja: {'KUP' if side > 0 else 'SPRZEDAJ'}\nInstrument: {name} ({ticker})\nIlość: {qty:g}\n\n"
                "Zlecenie rynkowe może zostać wykonane po innej cenie niż widoczna.\nCzy wysłać?",
                parent=w, icon="warning" if not paper else "question"
            ):
                return

            feedback.config(text="Wysyłam zlecenie…", fg=MUTED)

            def work():
                try:
                    if self.running:
                        api = self.api
                    elif paper:
                        api = PaperApi(self.feed, self.watch, self.st,
                                       start_cash=self.S["paper_cash"],
                                       ccy=self.S.get("account_ccy", "PLN"))
                    else:
                        api = Api(api_key, api_secret)
                    # Odśwież cenę przed zleceniem; nie polegaj na starym cache.
                    self.feed.quote(self.watch[name]["y"])
                    if side < 0:
                        positions = api.positions()
                        pos = next((p for p in positions if p.get("ticker") == ticker), None)
                        available = float((pos or {}).get("sellQuantity", (pos or {}).get("quantity", 0)) or 0)
                        if qty > available + 1e-9:
                            raise RuntimeError(f"Nie masz wystarczającej ilości do sprzedaży. Dostępne: {available:g}.")
                    result = api.order(ticker, qty if side > 0 else -qty)
                    if paper:
                        jsave(P("state_paper.json"), self.st)
                    status = result.get("status", "wysłano")
                    msg = f"{'KUPNO' if side > 0 else 'SPRZEDAŻ'} {qty:g} × {ticker} • {status} • {'DEMO' if paper else 'LIVE'}"
                    self.post("call", lambda: feedback.config(text=msg, fg=GREEN))
                    self.emit_local("event", msg)
                except Exception as exc:
                    msg = f"Nie wysłano zlecenia: {exc}"
                    self.post("call", lambda: feedback.config(text=msg, fg=RED))
                    self.emit_local("event", "BŁĄD ZLECENIA: " + str(exc))

            threading.Thread(target=work, daemon=True).start()

        buttons = tk.Frame(stock, bg=BG)
        buttons.pack(anchor="w", padx=16, pady=4)
        self.btn(buttons, "KUP", lambda: manual_order(1), GREEN, "#000", True).pack(side="left", padx=(0, 8))
        self.btn(buttons, "SPRZEDAJ", lambda: manual_order(-1), RED, "#000", True).pack(side="left", padx=8)
        self.btn(buttons, "DOKUP", lambda: manual_order(1), PANEL2, FG, True).pack(side="left", padx=8)

        # --- automat ---
        tk.Label(auto, text="AUTOMATYCZNY HANDEL — STEROWANIE",
                 fg=ACCENT, bg=BG, font=("Segoe UI", 12, "bold")).pack(anchor="w", padx=16, pady=(16, 6))
        tk.Label(auto, text="Silnik używa ustawień strategii: Take Profit, Stop Loss, dokupienia po spadku, filtr SMA50 i limity ryzyka.",
                 fg=MUTED, bg=BG, wraplength=570, justify="left").pack(anchor="w", padx=16, pady=(0, 12))
        auto_entry = tk.BooleanVar(value=bool(self.S.get("auto_entry", 1)))
        tk.Checkbutton(auto, text="Automatycznie otwieraj nowe pozycje (KUP)", variable=auto_entry,
                       fg=FG, bg=BG, selectcolor=PANEL2, activebackground=BG,
                       activeforeground=FG).pack(anchor="w", padx=18, pady=5)
        no_signal = tk.BooleanVar(value=bool(self.S.get("buy_without_signal", 1)))
        tk.Checkbutton(auto, text="Kupuj bez czekania na sygnał (pomija filtr SMA50 i wejście po spadku)", variable=no_signal,
                       fg=FG, bg=BG, selectcolor=PANEL2, activebackground=BG,
                       activeforeground=FG).pack(anchor="w", padx=18, pady=5)
        tk.Label(auto, text="Automatyczna sprzedaż po TAKE PROFIT / STOP LOSS jest częścią aktywnego silnika.",
                 fg=MUTED, bg=BG, wraplength=560, justify="left").pack(anchor="w", padx=18, pady=5)
        auto_status = tk.Label(auto, text=("BOT DZIAŁA" if self.running else "BOT ZATRZYMANY"),
                               fg=GREEN if self.running else MUTED, bg=BG,
                               font=("Segoe UI", 11, "bold"))
        auto_status.pack(anchor="w", padx=18, pady=(14, 8))

        def save_auto():
            self.S["auto_entry"] = int(auto_entry.get())
            self.S["buy_without_signal"] = int(no_signal.get())
            self.save_cfg()
            self.emit_local("event", "Automatyczne otwieranie nowych pozycji: " +
                            ("WŁĄCZONE" if auto_entry.get() else "WYŁĄCZONE"))
            messagebox.showinfo("Automatyzacja", "Zapisano ustawienie automatycznego kupowania.", parent=w)

        def toggle_bot():
            if self.running:
                self.stop()
            else:
                self.start()
            auto_status.config(text=("BOT DZIAŁA" if self.running else "BOT ZATRZYMANY"),
                               fg=GREEN if self.running else MUTED)
            run_btn.config(text=("■ ZATRZYMAJ BOTA" if self.running else "URUCHOM BOTA"),
                           bg=RED if self.running else ACCENT)

        self.btn(auto, "ZAPISZ USTAWIENIE KUPNA", save_auto, PANEL2, FG, True).pack(anchor="w", padx=18, pady=(10, 8))
        run_btn = self.btn(auto, "■ ZATRZYMAJ BOTA" if self.running else "URUCHOM BOTA",
                           toggle_bot, RED if self.running else ACCENT, "#000", True)
        run_btn.pack(anchor="w", padx=18, pady=4)
        tk.Label(auto, text="Wskazówka: zacznij od DEMO. LIVE składa prawdziwe zlecenia i wymaga osobnego potwierdzenia.",
                 fg=MUTED, bg=BG, wraplength=560, justify="left").pack(anchor="w", padx=18, pady=12)

        # --- CFD / surowce: wyceny informacyjne, bez składania zleceń CFD ---
        tk.Label(cfd, text="CFD • ROPOPA / ZŁOTO / SREBRO / GAZ", fg=ACCENT, bg=BG,
                 font=("Segoe UI", 13, "bold")).pack(anchor="w", padx=14, pady=(12, 4))
        tk.Label(cfd, text="Podgląd cen kontraktów terminowych z Yahoo Finance. To nie są kwotowania CFD brokera i nie można na ich podstawie wysyłać zleceń CFD.",
                 fg=MUTED, bg=BG, wraplength=800, justify="left").pack(anchor="w", padx=14, pady=(0, 8))
        commodity_rows = [
            ("Ropa WTI", "CL=F"), ("Ropa Brent", "BZ=F"), ("Złoto", "GC=F"),
            ("Srebro", "SI=F"), ("Gaz ziemny", "NG=F"), ("Miedź", "HG=F"),
            ("Platyna", "PL=F"), ("Pallad", "PA=F")
        ]
        cfd_tree = ttk.Treeview(cfd, columns=("name","symbol","price","change"), show="headings", height=10)
        for col,title,width in (("name","SUROWIEC",220),("symbol","SYMBOL",130),("price","CENA",150),("change","ZMIANA %",120)):
            cfd_tree.heading(col,text=title); cfd_tree.column(col,width=width,anchor="w")
        for name,sym in commodity_rows:
            cfd_tree.insert("", "end", iid=sym, values=(name,sym,"—","—"))
        cfd_tree.pack(fill="both", expand=True, padx=14, pady=6)
        cfd_status = tk.Label(cfd, text="Kliknij ODŚWIEŻ CENY, aby pobrać notowania informacyjne.", fg=MUTED, bg=BG)
        cfd_status.pack(anchor="w", padx=14, pady=4)
        def refresh_commodities():
            cfd_status.config(text="Pobieram notowania…", fg=ACCENT)
            def worker():
                results=[]
                for name,sym in commodity_rows:
                    try:
                        q=Feed().quote(sym)
                        results.append((name,sym,fmt(q["px"],4),f'{q["chg"]:+.2f}%'))
                    except Exception:
                        results.append((name,sym,"brak danych","—"))
                def apply():
                    for name,sym,price,chg in results:
                        cfd_tree.item(sym, values=(name,sym,price,chg))
                    cfd_status.config(text="Odświeżono dane informacyjne. Sprawdź godzinę notowania i instrument u brokera.", fg=GREEN)
                self.post("call", apply)
            threading.Thread(target=worker, daemon=True).start()
        self.btn(cfd, "ODŚWIEŻ CENY SUROWCÓW", refresh_commodities, ACCENT, "#000", True).pack(anchor="w", padx=14, pady=8)

        tk.Label(cfd, text="HANDEL CFD NIE JEST PODŁĄCZONY", fg=RED, bg=BG,
                 font=("Segoe UI", 10, "bold")).pack(anchor="w", padx=14, pady=(2, 4))
        tk.Label(cfd, text="Obecny plik łączy automat z API Trading 212 dla akcji/ETF. Nie ma w nim API do składania zleceń CFD. "
                           "Nie będę udawał, że przycisk wykonał transakcję. Do prawdziwego handlu CFD potrzebny jest oficjalny interfejs brokera, który obsługuje CFD.",
                 fg=FG, bg=BG, wraplength=800, justify="left").pack(anchor="w", padx=14, pady=4)
        tk.Label(cfd, text="CFD z dźwignią może szybko spowodować duże straty, nawet utratę całego depozytu.",
                 fg=RED, bg=BG, wraplength=800, justify="left").pack(anchor="w", padx=14, pady=4)
        return w

    # ---------- okna ----------
    def withdraw(self):
        amt = simpledialog.askfloat("Skarbiec", "Ile wypłaciłeś z konta T212 (w walucie konta)?", parent=self, minvalue=0.01)
        if not amt:
            return
        with self.lock:
            apply_withdrawal(self.st, amt)
        self.save_cfg()
        self.emit_local("event", f"Wypłata {fmt(amt)} - skarbiec i punkt startowy dnia pomniejszone.")

    def profiles_dialog(self):
        """Wybór gotowego profilu. Zastosowanie jest możliwe tylko przy zatrzymanym bocie."""
        w = tk.Toplevel(self, bg=BG)
        w.title("Gotowe strategie")
        w.geometry("560x520")
        w.transient(self)
        self.lbl(w, "WYBIERZ PROFIL HANDLOWY", FG, BG, 13, True).pack(anchor="w", padx=16, pady=(14, 4))
        self.lbl(w, "Profil zmienia parametry strategii; nie przewiduje rynku ani nie gwarantuje zysku.", MUTED, BG, 9).pack(anchor="w", padx=16, pady=(0, 10))
        current = tk.StringVar(value=self.S.get("strategy_profile", "Zrównoważona"))
        if current.get() not in STRATEGY_PROFILES:
            current.set("Zrównoważona")
        detail = tk.Label(w, text="", fg=FG, bg=PANEL, justify="left", anchor="nw", padx=12, pady=10,
                          font=("Segoe UI", 9), wraplength=500)
        detail.pack(fill="both", expand=True, padx=16, pady=8)

        def show(*_):
            name = current.get()
            cfg = STRATEGY_PROFILES[name]
            txt = (PROFILE_DESCRIPTIONS[name] + "\n\n" +
                   f"Transza: {fmt(cfg['tranche'])} {self.S.get('account_ccy', 'PLN')}\n" +
                   f"Take profit: {cfg['take_profit']}%   |   Stop loss: {cfg['stop_loss']}%\n" +
                   f"Dokup po spadku: {cfg['dip']}%   |   Wejście po spadku: {cfg.get('entry_dip_pct', 0.0)}%   |   Maks. zaangażowanie: {cfg['max_invested']}%\n" +
                   f"Dzienny limit straty: {cfg['daily_loss_limit']}%   |   Max drawdown: {cfg['max_drawdown']}%\n" +
                   f"Kontrola co: {cfg['interval']} s   |   Przerwa między zakupami: {cfg['buy_cooldown_min']} min")
            detail.config(text=txt)

        for name in STRATEGY_PROFILES:
            tk.Radiobutton(w, text=name, variable=current, value=name, command=show, bg=BG, fg=FG,
                           activebackground=BG, activeforeground=ACCENT, selectcolor=PANEL2,
                           font=("Segoe UI", 10, "bold" if name == "Agresywna" else "normal")).pack(anchor="w", padx=20, pady=2)
        show()

        def apply():
            if self.running:
                messagebox.showwarning("Bot pracuje", "Zatrzymaj bota przed zmianą strategii.", parent=w)
                return
            name = current.get()
            self.S.update(STRATEGY_PROFILES[name])
            self.S["strategy_profile"] = name
            self.save_cfg()
            self.emit_local("event", f"Zastosowano profil strategii: {name}. Sprawdź parametry przed startem.")
            w.destroy()
            messagebox.showinfo("Strategia zapisana", f"Zastosowano profil: {name}\nBot pozostaje zatrzymany. Uruchom go ręcznie po sprawdzeniu ustawień.")

        buttons = tk.Frame(w, bg=BG)
        buttons.pack(fill="x", padx=16, pady=12)
        self.btn(buttons, "ZASTOSUJ STRATEGIĘ", apply, ACCENT, "#000", True).pack(side="right")
        self.btn(buttons, "Zamknij", w.destroy).pack(side="right", padx=6)

    def settings_dialog(self):
        w = tk.Toplevel(self, bg=BG)
        w.title("Ustawienia strategii")
        spec = [("tranche", "Kwota jednego zakupu (waluta konta)"), ("take_profit", "Take profit %"), ("stop_loss", "Stop loss %"),
                ("dip", "Dokup po spadku o %"), ("entry_dip_pct", "Nowe wejście po spadku od lokalnego szczytu % (0=wyłączone)"), ("max_invested", "Maks. zainwestowane % konta"), ("reserve", "% zysku do skarbca"),
                ("daily_loss_limit", "Dzienny limit straty %"), ("interval", "Sprawdzaj co (sek., min 30)"),
                ("win_start", "Zlecenia od (GG:MM)"), ("win_end", "Zlecenia do (GG:MM)"),
                ("sell_offhours", "Sprzedawaj poza sesją USA (1/0)"), ("cooldown_h", "Przerwa po sprzedaży (godz.)"),
                ("buy_cooldown_min", "Przerwa między dokupieniami (min)"), ("qty_decimals", "Miejsca po przecinku w ilości"),
                ("account_ccy", "Waluta konta (jeśli nie wykryje)"), ("fx_fee_pct", "Prowizja przewalutowania % (dolicz. do take profit)"),
                ("max_drawdown", "Globalny stop: strata % od szczytu konta"), ("trend_filter", "Filtr trendu - kupuj tylko pow. SMA50 (1/0)"),
                ("dd_cooldown_h", "Po stopie całkowitym: nowy start po (godz., bez pozycji)"), ("paper_cash", "Kapitał konta papierowego (przy pierwszym starcie)"),
                ("auto_entry", "Sam otwieraj nowe pozycje także w LIVE (1/0)"),
                ("demo_vol", "Zmienność rynku DEMO (1=spokojny, 6=niestabilny, max 30)"),
                ("buy_without_signal", "Kupuj bez czekania na sygnał (wyłącza filtr SMA50 i wejście po spadku) (1/0)")]
        ents = {}
        for i, (k, t) in enumerate(spec):
            tk.Label(w, text=t, fg=FG, bg=BG).grid(row=i, column=0, padx=14, pady=3, sticky="w")
            e = tk.Entry(w, width=12, bg=PANEL, fg=FG, insertbackground=FG, relief="flat")
            e.insert(0, str(self.S[k]))
            e.grid(row=i, column=1, padx=14, ipady=3)
            ents[k] = e

        def ok():
            try:
                new = {}
                for k, e in ents.items():
                    v = e.get().strip().replace(",", ".")
                    if k in ("win_start", "win_end"):
                        assert parse_hhmm(v, -1) >= 0
                        new[k] = v
                    elif k == "account_ccy":
                        new[k] = v.upper()
                    else:
                        new[k] = float(v)
                for k in ("interval", "qty_decimals", "sell_offhours", "trend_filter", "auto_entry", "buy_without_signal"):
                    new[k] = int(new[k])
                c = {**self.S, **new}  # najpierw sprawdzamy kopie - zle wartosci nie moga trafic do dzialajacego bota
                if not (0.01 <= c["tranche"] <= 1000000):
                    raise ValueError("Kwota transzy poza zakresem")
                for k in ("take_profit", "stop_loss", "dip", "daily_loss_limit", "max_drawdown"):
                    if not (0.1 <= float(c[k]) <= 50):
                        raise ValueError(f"Nieprawidłowa wartość: {k}")
                if not (0 <= float(c.get("entry_dip_pct", 0.0)) <= 20):
                    raise ValueError("Spadek wejścia musi wynosić 0–20%")
                if not (1 <= c["max_invested"] <= 100):
                    raise ValueError("Maksymalne zaangażowanie musi być 1–100%")
                if not (0 <= c["reserve"] <= 100):
                    raise ValueError("Skarbiec musi być 0–100%")
                if not (30 <= c["interval"] <= 3600):
                    raise ValueError("Interwał musi wynosić 30–3600 sekund")
                if not (0 <= c["cooldown_h"] <= 720 and 0 <= c["buy_cooldown_min"] <= 10080):
                    raise ValueError("Nieprawidłowy czas przerwy")
                if not (0 <= c["qty_decimals"] <= 6):
                    raise ValueError("Miejsca po przecinku: 0–6")
                if not (0.1 <= c["demo_vol"] <= 30):
                    raise ValueError("Zmienność DEMO: 0,1–30")
                if not (0 <= c["fx_fee_pct"] <= 5):
                    raise ValueError("Prowizja FX: 0–5%")
                if not (0 <= c["dd_cooldown_h"] <= 2160):
                    raise ValueError("Przerwa po stopie całkowitym: 0–2160 h")
                if not (1 <= c["paper_cash"] <= 100000000):
                    raise ValueError("Kapitał papierowy poza zakresem")
                if c["sell_offhours"] not in (0, 1) or c["trend_filter"] not in (0, 1) or c["auto_entry"] not in (0, 1) or c["buy_without_signal"] not in (0, 1):
                    raise ValueError("Pola 1/0 przyjmują tylko 0 lub 1")
                self.S.update(new)
                self.save_cfg()
                self.emit_local("event", "Zapisano ustawienia strategii.")
                w.destroy()
            except Exception as exc:
                messagebox.showwarning("Błąd ustawień", f"Sprawdź wartości: {exc}", parent=w)
        self.btn(w, "Zapisz", ok, ACCENT, "#000", True).grid(columnspan=2, pady=12)

    def picker(self):
        k, s = self.key.get().strip(), self.secret.get().strip()
        api = self.api if isinstance(self.api, Api) else (Api(k, s) if k and s else None)  # PaperApi nie ma listy instrumentow
        w = tk.Toplevel(self, bg=BG)
        w.title("Wybierz akcje i ETF-y")
        w.geometry("680x600")

        tk.Label(w, text="POPULARNE ETF-Y (szybki wybór)", fg=MUTED, bg=BG, font=("Segoe UI", 10, "bold")).pack(anchor="w", padx=14, pady=(12, 0))
        tk.Label(w, text="Znane, szeroko zdywersyfikowane fundusze indeksowe. To NIE jest gwarancja zysku - tylko\n"
                         "płynne, popularne wybory. Tickery T212 zweryfikuj przy pierwszym zakupie (dziennik pokaże błąd, jeśli są złe).",
                fg=MUTED, bg=BG, justify="left", font=("Segoe UI", 9)).pack(anchor="w", padx=14, pady=(2, 6))
        etf_lb = tk.Listbox(w, height=6, bg=PANEL, fg=FG, relief="flat", selectbackground=ACCENT,
                            selectforeground="#000", font=("Consolas", 10), highlightthickness=0)
        etf_lb.pack(fill="x", padx=14)
        etf_names = list(POPULAR_ETFS)
        for n in etf_names:
            mark = "  [już obserwujesz]" if n in self.watch else ""
            etf_lb.insert("end", f"{n}{mark}")

        def add_etf(_=None):
            sel = etf_lb.curselection()
            if not sel:
                return
            name = etf_names[sel[0]]
            if name in self.watch:
                return
            if len(self.watch) >= MAX_WATCH:
                messagebox.showwarning("Limit", f"Maksymalnie {MAX_WATCH} pozycji naraz.", parent=w)
                return
            self.watch[name] = {**POPULAR_ETFS[name], "entry": True}
            self.save_cfg()
            self.rebuild_tiles()
            refresh_cur()
            etf_lb.delete(0, "end")
            for n in etf_names:
                etf_lb.insert("end", f"{n}{'  [już obserwujesz]' if n in self.watch else ''}")
            self.emit_local("event", f"Dodano ETF do obserwowanych: {name} [{POPULAR_ETFS[name]['t']}] - bot kupi transzę przy otwartej sesji.")

        etf_lb.bind("<Double-Button-1>", add_etf)
        self.btn(w, "Dodaj zaznaczony ETF", add_etf, ACCENT, "#000", True).pack(anchor="w", padx=14, pady=(6, 14))

        tk.Frame(w, bg=BORDER, height=1).pack(fill="x", padx=14, pady=(0, 10))
        tk.Label(w, text="SZUKAJ WŚRÓD AKCJI Z USA", fg=MUTED, bg=BG, font=("Segoe UI", 10, "bold")).pack(anchor="w", padx=14)
        tk.Label(w, text="Szukaj spółki (ticker lub nazwa) i naciśnij Enter. Dwuklik = obserwuj i kupuj startowo.", fg=MUTED, bg=BG).pack(anchor="w", padx=14, pady=(4, 4))
        q = tk.Entry(w, bg=PANEL, fg=FG, insertbackground=FG, relief="flat", font=("Segoe UI", 11))
        q.pack(fill="x", padx=14, ipady=6)
        lbk = dict(bg=PANEL, fg=FG, relief="flat", selectbackground=ACCENT, selectforeground="#000", font=("Consolas", 10), highlightthickness=0)
        res = tk.Listbox(w, height=10, **lbk)
        res.pack(fill="x", padx=14, pady=8)
        tk.Label(w, text="Obserwowane (zaznacz i usuń; pozycje na koncie zostają):", fg=MUTED, bg=BG).pack(anchor="w", padx=14)
        cur = tk.Listbox(w, height=6, **lbk)
        cur.pack(fill="x", padx=14, pady=6)
        cache = {"items": None, "shown": []}

        def refresh_cur():
            cur.delete(0, "end")
            for n, x in self.watch.items():
                cur.insert("end", f"{x['y']:8} | {x['t']:14} | {n}" + ("  [kupuj startowo]" if x.get("entry") else ""))

        def load():
            c = jload(P("instruments.json"), {})
            if c.get("t", 0) > time.time() - 86400 and c.get("items"):
                items = c["items"]
            else:
                items = [dict(ticker=i.get("ticker"), name=i.get("name"), short=i.get("shortName")) for i in api.instruments()
                         if i.get("type") == "STOCK" and str(i.get("ticker", "")).endswith("_US_EQ")]
                jsave(P("instruments.json"), {"t": time.time(), "items": items})
            cache["items"] = items
            self.post("call", find)

        def find():
            if cache["items"] is None:
                if api is None:
                    messagebox.showwarning("Brak kluczy", "Do wyszukiwania akcji wpisz API Key i Secret (ETF-y z listy działają bez kluczy).", parent=w)
                    return
                self.emit_local("event", "Pobieram liste akcji z T212 (raz na dobe, moze potrwac ~1 min)...")
                threading.Thread(target=lambda: self.safe(load), daemon=True).start()
                return
            txt = q.get().strip().lower()
            res.delete(0, "end")
            cache["shown"] = [i for i in cache["items"] if txt and txt in f"{i['ticker']} {i['name']} {i['short']}".lower()][:60]
            for i in cache["shown"]:
                res.insert("end", f"{i['ticker']:16} | {i['name']}")

        def add(_=None):
            sel = res.curselection()
            if not sel:
                return
            i = cache["shown"][sel[0]]
            if len(self.watch) >= MAX_WATCH:
                messagebox.showwarning("Limit", f"Maksymalnie {MAX_WATCH} spółek naraz.", parent=w)
                return
            name = i["name"] or i["ticker"]
            self.watch[name] = {"t": i["ticker"], "y": (i["short"] or i["ticker"].split("_")[0]), "entry": True}
            self.save_cfg()
            self.rebuild_tiles()
            refresh_cur()
            self.emit_local("event", f"Dodano do obserwowanych: {name} [{i['ticker']}] - bot kupi transzę przy otwartej sesji.")

        def remove():
            sel = cur.curselection()
            if sel:
                self.watch.pop(list(self.watch)[sel[0]], None)
                self.save_cfg()
                self.rebuild_tiles()
                refresh_cur()

        q.bind("<Return>", lambda e: find())
        res.bind("<Double-Button-1>", add)
        row = tk.Frame(w, bg=BG)
        row.pack(pady=6)
        self.btn(row, "Szukaj", find).pack(side="left", padx=4)
        self.btn(row, "Dodaj zaznaczoną", add, ACCENT, "#000", True).pack(side="left", padx=4)
        self.btn(row, "Usuń z obserwowanych", remove).pack(side="left", padx=4)
        refresh_cur()

    def safe(self, fn):
        try:
            fn()
        except Exception as e:
            self.emit_local("event", f"BLAD: {e}")

    def toggle_api_visibility(self):
        self.credentials_visible = not self.credentials_visible
        mode = "normal" if self.credentials_visible else "•"
        self.key.config(show=mode)
        self.secret.config(show=mode)
        self.show_keys_btn.config(text="Ukryj API" if self.credentials_visible else "Pokaż API")

    def journal_dialog(self):
        w = tk.Toplevel(self, bg=BG)
        w.title("Dziennik zdarzeń • Trading 212 AutoBot")
        w.geometry("820x540")
        w.minsize(620, 380)
        head = tk.Frame(w, bg=BG)
        head.pack(fill="x", padx=12, pady=10)
        tk.Label(head, text="HISTORIA ZDARZEŃ", fg=ACCENT, bg=BG,
                 font=("Segoe UI", 12, "bold")).pack(side="left")
        status = tk.StringVar(value="Wszystkie zdarzenia • najnowsze na dole")
        tk.Label(head, textvariable=status, fg=MUTED, bg=BG).pack(side="right")
        body = tk.Frame(w, bg=BG)
        body.pack(fill="both", expand=True, padx=12, pady=(0, 8))
        view = tk.Text(body, bg=PANEL, fg=FG, insertbackground=FG, relief="flat",
                       wrap="word", font=("Consolas", 9), padx=10, pady=8)
        scroll = ttk.Scrollbar(body, orient="vertical", command=view.yview)
        view.configure(yscrollcommand=scroll.set)
        view.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        def refresh():
            try:
                with open(P("dziennik.log"), "r", encoding="utf-8") as f:
                    content = f.read()
            except FileNotFoundError:
                content = "Brak zapisanych zdarzeń. Zdarzenia pojawią się po uruchomieniu programu."
            view.config(state="normal")
            view.delete("1.0", "end")
            view.insert("end", content)
            view.see("end")
            view.config(state="disabled")
            status.set(f"{len(content.splitlines())} wpisów • odświeżono {datetime.datetime.now():%H:%M:%S}")
        foot = tk.Frame(w, bg=BG)
        foot.pack(fill="x", padx=12, pady=(0, 12))
        self.btn(foot, "ODŚWIEŻ", refresh, ACCENT, "#000", True).pack(side="left")
        self.btn(foot, "ZAMKNIJ", w.destroy).pack(side="right")
        refresh()

    def ai_dialog(self):
        w = tk.Toplevel(self, bg=BG)
        w.title("AI Trading Assistant • analiza pomocnicza")
        w.geometry("680x540")
        w.minsize(560, 420)
        tk.Label(w, text="🤖 AI TRADING ASSISTANT", fg=ACCENT, bg=BG,
                 font=("Segoe UI", 14, "bold")).pack(anchor="w", padx=16, pady=(14, 3))
        tk.Label(w, text="Asystent regułowy: interpretuje dane cenowe i ustawienia bota. Nie jest modelem predykcyjnym i nie składa zleceń.",
                 fg=MUTED, bg=BG, wraplength=630, justify="left").pack(anchor="w", padx=16, pady=(0, 10))
        report = tk.Text(w, bg=PANEL, fg=FG, relief="flat", wrap="word", height=14,
                         font=("Segoe UI", 10), padx=12, pady=10)
        report.pack(fill="both", expand=True, padx=16, pady=6)
        def analyze():
            lines = [f"Czas analizy: {datetime.datetime.now():%Y-%m-%d %H:%M:%S}",
                     f"Tryb rachunku: {'DEMO' if self.paper_var.get() else 'LIVE'}",
                     f"Bot: {'URUCHOMIONY' if self.running else 'ZATRZYMANY'}",
                     f"Profil/parametry: TP {self.S.get('take_profit')}% • SL {self.S.get('stop_loss')}% • maks. zaangażowanie {self.S.get('max_invested')}%",
                     "", "OBSERWOWANE INSTRUMENTY:"]
            for name, item in self.watch.items():
                tile = self.tiles.get(item.get("t"), {})
                closes = tile.get("closes", [])
                if len(closes) >= 2:
                    change = (closes[-1] / closes[0] - 1) * 100 if closes[0] else 0
                    verdict = "momentum dodatnie" if change > 0.3 else "momentum ujemne" if change < -0.3 else "ruch niewielki"
                    lines.append(f"• {item.get('y', name)}: {change:+.2f}% w dostępnej próbce — {verdict}.")
                else:
                    lines.append(f"• {item.get('y', name)}: za mało danych do oceny.")
            lines += ["", "WSKAZÓWKI:"]
            if not self.paper_var.get():
                lines.append("• Jesteś w LIVE. Sprawdź wielkość zlecenia i limity przed każdą zmianą.")
            if not self.running:
                lines.append("• Bot jest zatrzymany — nie wykonuje automatycznych transakcji.")
            if not self.S.get("auto_entry", 1):
                lines.append("• Automatyczne otwieranie nowych pozycji jest wyłączone.")
            lines.append("• Nie zwiększaj ryzyka tylko dlatego, że ostatnie notowania były dodatnie.")
            lines.append("• Wynik krótkiej próbki cen nie przewiduje przyszłych notowań.")
            report.config(state="normal")
            report.delete("1.0", "end")
            report.insert("end", "\n".join(lines))
            report.config(state="disabled")
            self.emit_local("event", "Pomocnik AI wygenerował analizę pomocniczą (bez składania zleceń).")
        askrow = tk.Frame(w, bg=BG)
        askrow.pack(fill="x", padx=16, pady=8)
        question = tk.Entry(askrow, bg=PANEL, fg=FG, insertbackground=FG, relief="flat")
        question.pack(side="left", fill="x", expand=True, ipady=6)
        question.insert(0, "Np. dlaczego bot nie kupuje?")
        def answer_question():
            q = question.get().strip().lower()
            if not q:
                return
            if "nie kup" in q or "kupuje" in q:
                ans = ("Sprawdź: czy bot działa, czy włączono automatyczne otwieranie pozycji, czy trwa okno handlu, "
                       "czy filtr trendu/SMA50 przepuszcza sygnał oraz czy limity kapitału i dziennej straty nie blokują zakupu.")
            elif "strat" in q or "stop" in q:
                ans = "Sprawdź Stop Loss, dzienny limit straty i globalny limit obsunięcia. Nie wyłączaj zabezpieczeń, aby wymusić transakcję."
            elif "strateg" in q or "profil" in q:
                ans = "Profil zmienia parametry silnika. Przed LIVE porównaj jego limity i przetestuj go w DEMO."
            else:
                ans = "Mogę pomóc sprawdzić sygnały, ustawienia strategii, blokady zakupów i limity ryzyka. Uruchom też ANALIZUJ TERAZ, aby odświeżyć raport."
            report.config(state="normal")
            report.insert("end", f"\n\nPYTANIE: {question.get()}\nPOMOCNIK: {ans}\n")
            report.see("end")
            report.config(state="disabled")
        self.btn(askrow, "ZAPYTAJ", answer_question, PANEL2, FG, True).pack(side="left", padx=(8, 0))
        self.btn(w, "ANALIZUJ TERAZ", analyze, ACCENT, "#000", True).pack(anchor="w", padx=16, pady=(0, 14))
        analyze()

    def stats_dialog(self):
        s = self.st.get("stats", {"n": 0, "wins": 0, "gross_win": 0.0, "gross_loss": 0.0})
        n, wins = s["n"], s["wins"]
        net = s["gross_win"] - s["gross_loss"]
        avg_win = s["gross_win"] / wins if wins else 0
        losses = n - wins
        avg_loss = s["gross_loss"] / losses if losses else 0
        w = tk.Toplevel(self, bg=BG)
        w.title("Statystyki")
        lines = [
            f"Liczba zamknietych transakcji: {n}",
            f"Trafione (zysk): {wins}  ({(wins / n * 100 if n else 0):.1f}%)",
            f"Nietrafione (strata): {losses}",
            f"Sredni zysk na trafionej: {fmt(avg_win)}",
            f"Srednia strata na nietrafionej: {fmt(avg_loss)}",
            f"Zysk brutto: {fmt(s['gross_win'])}   Strata brutto: {fmt(s['gross_loss'])}",
            f"WYNIK NETTO: {net:+,.2f}".replace(",", " ").replace(".", ","),
            "",
            "Pelna historia transakcji: plik transakcje.csv w folderze programu.",
        ]
        for t in lines:
            tk.Label(w, text=t, fg=FG, bg=BG, font=("Segoe UI", 10), anchor="w").pack(fill="x", padx=16, pady=2)
        if n == 0:
            tk.Label(w, text="Brak jeszcze zamknietych transakcji.", fg=MUTED, bg=BG).pack(padx=16, pady=(6, 14))

    def notify_dialog(self):
        c = self.notifier.cfg
        w = tk.Toplevel(self, bg=BG)
        w.title("Powiadomienia • SMS i WhatsApp")
        w.resizable(False, False)
        tk.Label(w, text="Powiadomienia przy zakupie, sprzedaży, stop lossie, limitach i błędach (Trading 212, Kraken, Binance).\n"
                         "Maks. 10 wiadomości na godzinę, ta sama wiadomość najwyżej co 10 minut.",
                 fg=MUTED, bg=BG, justify="left").grid(row=0, column=0, columnspan=3, padx=14, pady=(12, 6), sticky="w")
        ents = {}

        def entry(row, key, label, secret=False, col=0):
            tk.Label(w, text=label, fg=FG, bg=BG).grid(row=row, column=col, padx=14, pady=3, sticky="w")
            e = tk.Entry(w, width=36, bg=PANEL, fg=FG, insertbackground=FG, relief="flat", show="•" if secret else "")
            e.insert(0, c.get(key, "") or "")
            e.grid(row=row, column=col + 1, padx=14, ipady=3, sticky="w")
            ents[key] = e
            return e

        # --- WhatsApp ---
        tk.Label(w, text="WHATSAPP", fg="#35d68a", bg=BG, font=("Segoe UI", 11, "bold")).grid(row=1, column=0, padx=14, pady=(8, 2), sticky="w")
        wa_on = tk.BooleanVar(value=bool(c.get("wa_enabled")))
        tk.Checkbutton(w, text="Włącz powiadomienia WhatsApp", variable=wa_on, fg="#35d68a", bg=BG, selectcolor=PANEL2,
                       activebackground=BG, activeforeground="#35d68a").grid(row=1, column=1, padx=14, sticky="w")
        method = tk.StringVar(value=c.get("wa_method", "callmebot"))
        mrow = tk.Frame(w, bg=BG); mrow.grid(row=2, column=0, columnspan=2, padx=14, sticky="w")
        tk.Label(mrow, text="Sposób:", fg=FG, bg=BG).pack(side="left")
        for val, txt in (("callmebot", "CallMeBot (darmowy, wiadomości do siebie)"), ("twilio", "Twilio WhatsApp (płatny)")):
            tk.Radiobutton(mrow, text=txt, value=val, variable=method, fg=FG, bg=BG, selectcolor=PANEL2,
                           activebackground=BG, activeforeground=FG, command=lambda: refresh()).pack(side="left", padx=(8, 0))
        entry(3, "wa_phone", "Twój numer WhatsApp (+48...)")
        key_e = entry(4, "wa_key", "Klucz API CallMeBot")
        from_e = entry(5, "wa_from", "Numer WhatsApp Twilio (+1...)")
        help_lbl = tk.Label(w, fg=MUTED, bg=BG, justify="left", wraplength=560)
        help_lbl.grid(row=6, column=0, columnspan=2, padx=14, pady=(2, 6), sticky="w")
        HELP = {
            "callmebot": "Jak zdobyć klucz CallMeBot (jednorazowo, z telefonu):\n"
                         "1) Wejdź na callmebot.com → „Free WhatsApp API” i dodaj do kontaktów podany tam numer bota.\n"
                         "2) Wyślij mu na WhatsAppie: I allow callmebot to send me messages\n"
                         "3) Bot odpisze z Twoim kluczem API (APIKEY) – wpisz go wyżej. Usługa darmowa tylko do użytku osobistego.",
            "twilio": "Twilio WhatsApp używa Account SID i Auth Token z sekcji SMS poniżej. Numer nadawcy to numer WhatsApp z Twilio "
                      "(do testów: sandbox Twilio – najpierw wyślij z telefonu kod „join …” na numer sandboxa).",
        }

        def refresh():
            m = method.get()
            key_e.config(state="normal" if m == "callmebot" else "disabled")
            from_e.config(state="normal" if m == "twilio" else "disabled")
            help_lbl.config(text=HELP[m])

        # --- SMS ---
        tk.Frame(w, bg=BORDER, height=1).grid(row=7, column=0, columnspan=2, sticky="we", padx=14, pady=8)
        tk.Label(w, text="SMS (Twilio)", fg=ACCENT, bg=BG, font=("Segoe UI", 11, "bold")).grid(row=8, column=0, padx=14, pady=(0, 2), sticky="w")
        sms_on = tk.BooleanVar(value=bool(c.get("enabled")))
        tk.Checkbutton(w, text="Włącz powiadomienia SMS", variable=sms_on, fg=ACCENT, bg=BG, selectcolor=PANEL2,
                       activebackground=BG, activeforeground=ACCENT).grid(row=8, column=1, padx=14, sticky="w")
        entry(9, "to", "Twój numer (+48...)")
        entry(10, "from_", "Numer nadawcy Twilio (+1...)")
        entry(11, "sid", "Account SID", True)
        entry(12, "token", "Auth Token", True)
        tk.Label(w, text="SID i token Twilio są tylko w pamięci do zamknięcia programu. Numery, klucz CallMeBot i przełączniki są zapamiętywane.",
                 fg=MUTED, bg=BG, wraplength=560, justify="left").grid(row=13, column=0, columnspan=2, padx=14, pady=4, sticky="w")

        def collect(check_sms, check_wa):
            v = {k: e.get().strip() for k, e in ents.items()}
            v["wa_method"] = method.get()
            v["enabled"], v["wa_enabled"] = bool(sms_on.get()), bool(wa_on.get())
            if check_wa:
                if not valid_phone(v["wa_phone"]):
                    messagebox.showwarning("WhatsApp", "Podaj numer WhatsApp w formacie +48123456789.", parent=w); return None
                if v["wa_method"] == "callmebot" and not v["wa_key"]:
                    messagebox.showwarning("WhatsApp", "Wpisz klucz API CallMeBot.", parent=w); return None
                if v["wa_method"] == "twilio" and (not valid_phone(v["wa_from"]) or not v["sid"] or not v["token"]):
                    messagebox.showwarning("WhatsApp", "Dla Twilio WhatsApp wpisz numer WhatsApp Twilio oraz SID i token w sekcji SMS.", parent=w); return None
            if check_sms:
                if not valid_phone(v["to"]) or not valid_phone(v["from_"]):
                    messagebox.showwarning("SMS", "Podaj numery SMS w formacie +48123456789.", parent=w); return None
                if not v["sid"] or not v["token"]:
                    messagebox.showwarning("SMS", "Wpisz Account SID i Auth Token.", parent=w); return None
            return v

        def save():
            v = collect(sms_on.get(), wa_on.get())
            if v:
                self.notifier.cfg.update(v)
                self.save_cfg()
                self.emit_local("event", "Zapisano ustawienia powiadomień (SMS: %s, WhatsApp: %s)." %
                                ("wł." if v["enabled"] else "wył.", "wł." if v["wa_enabled"] else "wył."))
                w.destroy()

        def test(kind):
            v = collect(kind == "sms", kind == "wa")
            if not v:
                return
            self.notifier.cfg.update(v)
            name = "WhatsApp" if kind == "wa" else "SMS"

            def go():
                try:
                    msg = "NORSOK: test powiadomień OK ✅"
                    self.notifier.send_whatsapp(msg) if kind == "wa" else self.notifier.send_now(msg)
                    self.post("call", lambda: messagebox.showinfo(name, f"Wysłano wiadomość testową ({name}).", parent=w))
                except Exception as e:
                    err = str(e)
                    self.post("call", lambda: messagebox.showwarning(name, f"Nie udało się: {err}", parent=w))
            threading.Thread(target=go, daemon=True).start()

        row = tk.Frame(w, bg=BG)
        row.grid(row=14, column=0, columnspan=2, pady=12)
        self.btn(row, "Test WhatsApp", lambda: test("wa"), "#35d68a", "#06130d", True).pack(side="left", padx=4)
        self.btn(row, "Test SMS", lambda: test("sms")).pack(side="left", padx=4)
        self.btn(row, "Zapisz", save, ACCENT, "#000", True).pack(side="left", padx=4)
        refresh()

    def backtest_dialog(self):
        w = tk.Toplevel(self, bg=BG)
        w.title("Backtest")
        tk.Label(w, text="Sprawdza te sama logike (take profit / stop loss / dokup / filtr trendu) na\n"
                         "ostatnim roku dziennych notowan. UPROSZCZONY: bez prowizji przewalutowania,\n"
                         "bez dziennego i globalnego limitu straty, ceny dzienne a nie co 60 s.\n"
                         "Wymaga internetu - dziala tylko na Twoim komputerze.",
                fg=MUTED, bg=BG, justify="left").pack(padx=16, pady=14)
        out = tk.Label(w, text="", fg=FG, bg=BG, justify="left", font=("Consolas", 10))
        out.pack(padx=16, pady=(0, 10))

        def run():
            out.config(text="Pobieram dane historyczne i licze...", fg=MUTED)
            try:
                r = run_backtest(self.watch, self.S, self.feed)
                txt = (f"Okres: {r['days']} dni sesyjnych\n"
                      f"Kapital startowy: {fmt(r['start'])}\n"
                      f"Kapital koncowy:  {fmt(r['final'])}\n"
                      f"Wynik: {r['ret_pct']:+.1f}%\n"
                      f"Najwieksze obsuniecie: {r['max_dd']:.1f}%\n"
                      f"Transakcje: {r['trades']}   Win rate: {r['win_rate']:.0f}%")
                self.post("call", lambda: out.config(text=txt, fg=FG))
            except Exception as e:
                self.post("call", lambda: out.config(text=f"Nie udalo sie: {e}", fg=RED))
        threading.Thread(target=run, daemon=True).start()
        self.btn(w, "Uruchom ponownie", run, ACCENT, "#000", True).pack(pady=(0, 14))


if __name__ == "__main__":
    App().mainloop()
