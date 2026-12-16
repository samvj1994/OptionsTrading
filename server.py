"""Local Python server for the Option Trade Analyzer dashboard.

The Streamlit interface and this read-only local data service are both Python.
SAHI API, preview, and market-data processing live in this file.
"""

from __future__ import annotations

import json
import math
import os
import secrets
import ssl
import threading
import time
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlparse
from urllib.request import Request, urlopen

import certifi
from sahiapi import SahiAPI

from smc_engine import analyze as analyze_smc


def load_dotenv() -> None:
    """Load simple KEY=value settings from .env without overriding the shell."""
    env_file = Path(__file__).resolve().parent / ".env"
    if not env_file.is_file():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if key and key.replace("_", "").isalnum():
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                value = value[1:-1]
            os.environ.setdefault(key, value)


load_dotenv()
ROOT = Path(__file__).resolve().parent
IST = timezone(timedelta(hours=5, minutes=30))
SYMBOLS = ("NIFTY", "SENSEX")
EXCHANGES = {"NIFTY": "NSE", "SENSEX": "BSE"}
STRIKE_RANGES = {"NIFTY": 500.0, "SENSEX": 1000.0}
HOLIDAY_URL = "https://www.nseindia.com/api/holiday-master?type=trading"
HOLIDAY_SOURCE = "https://www.nseindia.com/resources/exchange-communication-holidays"
WEIGHTS = {
    "premiumMomentum": float(os.getenv("OI_SCORE_WEIGHT_PREMIUM", "25")),
    "underlyingTrend": float(os.getenv("OI_SCORE_WEIGHT_TREND", "25")),
    "volumeLiquidity": float(os.getenv("OI_SCORE_WEIGHT_LIQUIDITY", "20")),
    "oiPositioning": float(os.getenv("OI_SCORE_WEIGHT_OI", "20")),
    "volatility": float(os.getenv("OI_SCORE_WEIGHT_VOLATILITY", "5")),
    "greeksSuitability": float(os.getenv("OI_SCORE_WEIGHT_GREEKS", "5")),
    # Keep the old risk/reward setting as a migration fallback. This factor
    # ranks open-interest concentration; no stop or target is needed.
    "oiLevel": float(os.getenv("OI_SCORE_WEIGHT_OI_LEVEL", os.getenv("OI_SCORE_WEIGHT_RISK_REWARD", "0"))),
}
MIN_DELTA = float(os.getenv("OI_MIN_ABSOLUTE_DELTA", "0.45"))
MAX_DELTA = float(os.getenv("OI_MAX_ABSOLUTE_DELTA", "0.65"))
MAX_SPREAD = float(os.getenv("OI_MAX_BID_ASK_SPREAD_PERCENT", "2"))
MIN_TREND_CHECKS = int(os.getenv("OI_MIN_TREND_CHECKS", "4"))
MIN_OPTION_RR = float(os.getenv("OI_MIN_OPTION_RR", "1.5"))
MIN_SCORE = float(os.getenv("OI_MIN_CANDIDATE_SCORE", "65"))
STRONG_SCORE = float(os.getenv("OI_STRONG_CANDIDATE_SCORE", "80"))
RSI_BULLISH = float(os.getenv("OI_RSI_BULLISH_THRESHOLD", "55"))
RSI_BEARISH = float(os.getenv("OI_RSI_BEARISH_THRESHOLD", "45"))
PREVIEW = os.getenv("DASHBOARD_TEST_PREVIEW") == "1"
SAHI_KEY_ID = os.getenv("SAHI_KEY_ID", "").strip()
SAHI_API_SECRET = os.getenv("SAHI_API_SECRET", "").strip()
SAHI_TOTP_SECRET = os.getenv("SAHI_TOTP_SECRET", "").strip()

_sahi_client: SahiAPI | None = None
_sahi_instruments: list[dict] | None = None
_oi_history: list[dict] = []
_holiday_cache: tuple[float, dict] | None = None
_trading_cache: tuple[float, dict] | None = None
_cache_lock = threading.RLock()
_near_atm_oi_cache: dict[str, tuple[float, dict]] = {}

if abs(sum(WEIGHTS.values()) - 100) > 0.001:
    raise ValueError("OI score weight settings must total 100.")
if not (0 <= MIN_DELTA <= MAX_DELTA <= 1 and MAX_SPREAD >= 0
        and 0 <= MIN_TREND_CHECKS <= 9 and MIN_OPTION_RR > 0 and RSI_BEARISH < RSI_BULLISH
        and 0 <= MIN_SCORE <= STRONG_SCORE <= 100):
    raise ValueError("Invalid OI score threshold settings.")


class FeedError(Exception):
    """An expected API/configuration error safe to show in the dashboard."""


def number(value, signed=False):
    try:
        result = float(value)
        return result if math.isfinite(result) and (signed or result >= 0) else None
    except (TypeError, ValueError):
        return None


def request_json(url: str, *, headers=None, body=None, timeout=25):
    request = Request(url, data=body, headers=headers or {}, method="POST" if body else "GET")
    try:
        # Use the Python environment's maintained CA bundle so installs on
        # macOS do not depend on running the framework's certificate installer.
        context = ssl.create_default_context(cafile=certifi.where())
        with urlopen(request, timeout=timeout, context=context) as response:
            raw = response.read().decode("utf-8")
            status = response.status
    except HTTPError as exc:
        raw, status = exc.read().decode("utf-8", "replace"), exc.code
    except (URLError, TimeoutError, OSError) as exc:
        raise FeedError("Could not connect to the requested market-data service.") from exc
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise FeedError(f"The service returned an unreadable response (HTTP {status}).") from exc
    if not 200 <= status < 300:
        detail = payload.get("error", {}).get("message") if isinstance(payload, dict) else None
        raise FeedError(detail or f"The service returned HTTP {status}.")
    return payload


def sahi_api() -> SahiAPI:
    """Return the authenticated SAHI client, minting at most once per process."""
    global _sahi_client
    if _sahi_client is not None:
        return _sahi_client
    if not SAHI_KEY_ID or not SAHI_API_SECRET:
        raise FeedError("Add SAHI_KEY_ID and SAHI_API_SECRET to .env.")
    try:
        # Let SAHI issue the token with the scopes granted to the key. A
        # marketdata-only key can then run the market screen without requiring
        # optional account scopes used by the P&L tab.
        kwargs = {"key_id": SAHI_KEY_ID, "secret": SAHI_API_SECRET}
        # TOTP is optional for SAHI keys that are provisioned without it. If
        # an old/placeholder value remains in .env, do not let pyotp prevent
        # key-and-secret authentication from being attempted.
        totp_secret = "".join(SAHI_TOTP_SECRET.split()).replace("-", "")
        if totp_secret and all(char in "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567=" for char in totp_secret.upper()):
            import pyotp
            kwargs["totp"] = pyotp.TOTP(totp_secret).now()
        _sahi_client = SahiAPI.from_credentials(**kwargs)
    except Exception as exc:
        raise FeedError(f"SAHI authentication failed: {exc}") from exc
    return _sahi_client


def sahi_instruments() -> list[dict]:
    global _sahi_instruments
    if _sahi_instruments is None:
        try:
            _sahi_instruments = sahi_api().get_instruments()
        except Exception as exc:
            raise FeedError(f"SAHI instrument master could not be loaded: {exc}") from exc
    return _sahi_instruments


def sahi_index_id(symbol: str) -> int:
    company_name = {"NIFTY": "Nifty 50", "SENSEX": "Sensex"}[symbol]
    matches = [row for row in sahi_instruments() if row.get("company_name") == company_name]
    if not matches:
        raise FeedError(f"SAHI instrument master has no {company_name} index.")
    return int(matches[0]["id"])


def sahi_instrument(instrument_id: int) -> dict:
    matches = [row for row in sahi_instruments() if int(row.get("id", -1)) == instrument_id]
    return matches[0] if matches else {}


def holidays():
    global _holiday_cache
    now = time.monotonic()
    with _cache_lock:
        if _holiday_cache and now - _holiday_cache[0] < 6 * 60 * 60:
            return _holiday_cache[1]
    try:
        payload = request_json(HOLIDAY_URL, headers={"Accept": "application/json", "User-Agent": "Mozilla/5.0"})
        rows = payload.get("CM", []) if isinstance(payload, dict) else []
        entries = []
        for row in rows:
            try:
                day = datetime.strptime(row.get("tradingDate", ""), "%d-%b-%Y").date()
                entries.append({"date": day.isoformat(), "day": row.get("weekDay"), "description": row.get("description")})
            except (ValueError, AttributeError):
                continue
        if not entries:
            raise FeedError("NSE holiday calendar contained no valid dates.")
        result = {"dates": sorted({item["date"] for item in entries}), "entries": sorted(entries, key=lambda x: x["date"]),
                  "source": HOLIDAY_SOURCE, "sourceName": "NSE India official trading holiday calendar",
                  "updatedAt": datetime.now(timezone.utc).isoformat(), "status": "live",
                  "scope": "NSE cash-market calendar; used as the shared NIFTY/SENSEX closure calendar."}
        with _cache_lock:
            _holiday_cache = (now, result)
        return result
    except (FeedError, ValueError, TypeError) as exc:
        return {"dates": [], "entries": [], "source": HOLIDAY_SOURCE,
                "sourceName": "NSE India official trading holiday calendar", "updatedAt": None,
                "status": "unavailable", "warning": f"Could not load NSE's holiday calendar: {exc}"}


def available_expiries(token, symbol, exchange, today):
    payload = token.get_option_expiries(sahi_index_id(symbol))
    result = sorted(date.fromisoformat(item) for item in payload.get("expiries", []) if item >= today.isoformat())
    if not result:
        raise FeedError(f"SAHI returned no upcoming expiry for {symbol}.")
    return result


def candle_data(token, symbol, exchange, today):
    start = datetime.combine(today - timedelta(days=14), datetime.min.time(), IST).replace(hour=9, minute=15)
    end = datetime.now(IST)
    rows = token.get_candle_history(sahi_index_id(symbol), SahiAPI.CANDLE_5M,
                                    int(start.timestamp() * 1000), int(end.timestamp() * 1000))
    if not isinstance(rows, list):
        raise FeedError(f"SAHI candle response for {symbol} is missing candles.")
    candles = []
    for row in rows:
        if not isinstance(row, list) or len(row) < 5:
            continue
        try:
            raw_time = row[0]
            stamp = datetime.fromtimestamp(float(raw_time) / 1000, timezone.utc).astimezone(IST)
            o, h, low, close = [number(value / 100) for value in row[1:5]]
            if stamp + timedelta(minutes=5) > end or not all((o, h, low, close)):
                continue
            if h < max(o, close, low) or low > min(o, close):
                continue
            candles.append({"time": stamp, "open": o, "high": h, "low": low, "close": close, "volume": number(row[5]) if len(row) > 5 else None})
        except (TypeError, ValueError):
            continue
    return sorted({item["time"]: item for item in candles}.values(), key=lambda item: item["time"])


def fetch_index(token, symbol, requested):
    today = datetime.now(IST).date()
    exchange = EXCHANGES[symbol]
    expiries = available_expiries(token, symbol, exchange, today)
    selected = requested.get(symbol)
    if selected:
        try:
            expiry = date.fromisoformat(selected)
        except ValueError as exc:
            raise FeedError(f"Invalid expiry selection for {symbol}.") from exc
        if expiry not in expiries:
            raise FeedError(f"Selected expiry {selected} is not available for {symbol}.")
    else:
        expiry = expiries[0]
    chain = token.get_option_chain(sahi_index_id(symbol), expiry.isoformat())
    strikes = chain.get("strikes") if isinstance(chain, dict) else None
    if not isinstance(strikes, list):
        raise FeedError(f"SAHI option chain for {symbol} is missing strike data.")
    spot = number(chain.get("last_price", 0) / 100) if chain.get("last_price") is not None else None
    contracts, best, total_oi = {}, {"call": None, "put": None}, {"call": 0, "put": 0}
    available_strikes = []
    for row in strikes:
        strike = number(row.get("strike", 0) / 100) if isinstance(row, dict) else None
        sides = row if isinstance(row, dict) else {}
        if not strike or not isinstance(sides, dict):
            continue
        available_strikes.append(strike)
        for side_key, side_name in (("ce", "call"), ("pe", "put")):
            contract = sides.get(side_key)
            if not isinstance(contract, dict):
                continue
            oi = number(contract.get("open_interest"))
            if oi is None:
                continue
            greeks = contract.get("greeks") if isinstance(contract.get("greeks"), dict) else {}
            instrument_id = int(contract.get("instrument_id"))
            instrument = sahi_instrument(instrument_id)
            record = {"oi": int(oi), "ltp": number(contract.get("last_trade_price", 0) / 100),
                      "volume": number(contract.get("volume_today")), "tradingSymbol": instrument.get("symbol"),
                      "instrumentId": instrument_id, "delta": number(greeks.get("delta"), signed=True),
                      "gamma": number(greeks.get("gamma"), signed=True), "theta": number(greeks.get("theta"), signed=True),
                      "vega": number(greeks.get("vega"), signed=True), "iv": number(contract.get("implied_volatility")),
                      "oiDayChange": number((oi or 0) - (contract.get("prev_open_interest") or 0), signed=True),
                      "previousOi": number(contract.get("prev_open_interest")),
                      "lotSize": number(instrument.get("lot_size"))}
            contracts[f"{expiry.isoformat()}|{strike}|{side_key.upper()}"] = record
            total_oi[side_name] += oi
            if spot is not None and abs(strike - spot) <= STRIKE_RANGES[symbol] and (best[side_name] is None or oi > best[side_name]["oi"]):
                best[side_name] = {"strike": strike, "oi": int(oi)}
    if not contracts:
        raise FeedError(f"SAHI returned no option OI for {symbol} at expiry {expiry}.")
    candles = candle_data(token, symbol, exchange, today)
    return {"symbol": symbol, "expiry": expiry.strftime("%d %b %Y"), "expiryDate": expiry.isoformat(),
            "strikeRangePoints": STRIKE_RANGES[symbol],
            "availableExpiries": [item.isoformat() for item in expiries], "spotPrice": spot,
            "availableStrikes": sorted(set(available_strikes)),
            "pcr": total_oi["put"] / total_oi["call"] if total_oi["call"] else None,
            "call": best["call"], "put": best["put"], "contracts": contracts, "candles": candles}


def preview_candidate(strike, rank, score, side, premium, oi_change, volume):
    component_values = {"premiumMomentum": 14, "underlyingTrend": 15, "volumeLiquidity": 11,
                        "oiPositioning": 9, "volatility": 9, "greeksSuitability": 6, "oiLevel": 4}
    components = {key: {"score": value, "weight": WEIGHTS[key], "available": True,
                        "detail": "Illustrative display value only"}
                  for key, value in component_values.items()}
    return {"strike": strike, "moneyness": "PREVIEW", "ltp": premium, "volume": volume,
            "oi": 12345 + volume, "oiChange": oi_change, "oiChangePercent": 2.4,
            "premiumChangePercent": 1.8, "premiumOiPattern": "SYNTHETIC UI PREVIEW ONLY",
            "delta": 0.56 if side == "call" else -0.54, "iv": 18.2, "bidAskSpreadPercent": 0.7,
            "score": score, "scoreOutOf": 100, "availableWeight": 95, "rank": rank,
            "status": "PREVIEW ONLY", "reason": "Synthetic UI fixture. This is not a market signal or trade recommendation.",
            "rejections": ["Preview-only fixture; no live market data or actual contract quote is used."],
            "scoreComponents": components}


def synthetic_preview_feed(requested=None):
    requested = requested or {}
    expiries = ["PREVIEW-A", "PREVIEW-B", "PREVIEW-C"]
    spots = {"NIFTY": 25100.0, "SENSEX": 82100.0}
    symbols, comparisons = [], []
    for symbol, spot in spots.items():
        expiry = requested.get(symbol, expiries[0])
        if expiry not in expiries:
            raise FeedError(f"Selected preview expiry {expiry} is not available for {symbol}.")
        preview_time = datetime.now(IST).isoformat()
        bullish_preview = symbol == "NIFTY"
        preview_structure = "bullish" if bullish_preview else "bearish"
        preview_swings = ([
            {"kind": "high", "label": "SH", "price": spot - 80, "index": 2, "timestamp": preview_time, "confirmed_at": preview_time, "strength": "major"},
            {"kind": "low", "label": "SL", "price": spot - 180, "index": 3, "timestamp": preview_time, "confirmed_at": preview_time, "strength": "major"},
            {"kind": "high", "label": "HH", "price": spot + 40, "index": 7, "timestamp": preview_time, "confirmed_at": preview_time, "strength": "major"},
            {"kind": "low", "label": "HL", "price": spot - 40, "index": 8, "timestamp": preview_time, "confirmed_at": preview_time, "strength": "major"},
        ] if bullish_preview else [
            {"kind": "high", "label": "SH", "price": spot + 80, "index": 2, "timestamp": preview_time, "confirmed_at": preview_time, "strength": "major"},
            {"kind": "low", "label": "SL", "price": spot + 180, "index": 3, "timestamp": preview_time, "confirmed_at": preview_time, "strength": "major"},
            {"kind": "high", "label": "LH", "price": spot + 40, "index": 7, "timestamp": preview_time, "confirmed_at": preview_time, "strength": "major"},
            {"kind": "low", "label": "LL", "price": spot - 40, "index": 8, "timestamp": preview_time, "confirmed_at": preview_time, "strength": "major"},
        ])
        preview_entry = spot - 25 if bullish_preview else spot + 25
        preview_stop = spot - 100 if bullish_preview else spot + 100
        preview_target = spot + 125 if bullish_preview else spot - 125
        preview_smc = {
            "status": "ok", "structure": preview_structure, "candles": 60,
            "swings": preview_swings, "majorSwings": preview_swings,
            "protected": {"high": preview_swings[-2], "low": preview_swings[-1]},
            "multiTimeframe": {"higherTimeframe": "15m", "higherBias": preview_structure,
                                "currentTimeframe": "5m", "currentBias": preview_structure,
                                "aligned": True, "alignmentScore": 100},
            "latestBOS": {"type": "BOS", "direction": preview_structure,
            "level": spot + 20 if bullish_preview else spot - 20, "timestamp": preview_time},
            "latestCHoCH": None, "dealingRange": {"low": spot - 120, "high": spot + 120,
            "equilibrium": spot, "zone": "discount" if bullish_preview else "premium"},
            "liquidity": [], "fvg": [], "orderBlocks": [],
            "setups": [{"type": "continuation", "direction": preview_structure,
                        "entryZone": [preview_entry, preview_entry + 20 if bullish_preview else preview_entry - 20],
                        "stopLoss": preview_stop, "target1": preview_target, "target2": preview_target,
                        "riskReward": 2.0, "score": 75, "confidence": "moderate",
                        "timestamp": preview_time,
                        "explanation": "Synthetic HH/HL or LH/LL continuation setup for interface preview only."}],
        }
        symbols.append({"symbol": symbol, "spotPrice": spot, "expiry": expiry, "expiryDate": expiry,
                        "availableExpiries": expiries, "strikeRangePoints": STRIKE_RANGES[symbol],
                        "candidateCountWithinRange": 3,
                        "call": {"strike": spot + 100, "oi": 150000 if symbol == "NIFTY" else 89000},
                        "put": {"strike": spot - 100, "oi": 142000 if symbol == "NIFTY" else 84000}})
        calls = [preview_candidate(spot + d, i, score, "call", premium, oi, vol)
                 for i, (d, score, premium, oi, vol) in enumerate(((100,72.4,125.5,2100,18500),(0,68.1,148,1700,16200),(-100,61.6,182.5,800,12300)), 1)]
        puts = [preview_candidate(spot + d, i, score, "put", premium, oi, vol)
                for i, (d, score, premium, oi, vol) in enumerate(((-100,70.2,119,1900,17800),(0,66.8,146.5,1400,15500),(100,60.9,179,700,11900)), 1)]
        add_option_risk_levels(preview_smc["setups"][0], calls[0] if bullish_preview else puts[0], spot)
        indicator = lambda close, vwap, ema20, ema50, rsi_value: {"close": close, "vwap": vwap, "ema20": ema20, "ema50": ema50, "rsi14": rsi_value, "rsi14Previous": rsi_value-1}
        previous_day = {"date": "PREVIEW", "high": spot + (100 if bullish_preview else 20),
                        "low": spot - (20 if bullish_preview else 100),
                        "close": spot + (20 if bullish_preview else -20)}
        preview_bias = "bullish" if bullish_preview else "bearish"
        preview_move = 24.5 if bullish_preview else -24.5
        preview_rsi_5m = 58 if bullish_preview else 42
        preview_rsi_15m = 56 if bullish_preview else 44
        preview_indicators = {"fiveMinute": indicator(spot + (25 if bullish_preview else -25), spot,
                                                          spot + (10 if bullish_preview else -10), spot + (-5 if bullish_preview else 5), preview_rsi_5m),
                              "fifteenMinute": indicator(spot + (15 if bullish_preview else -15), spot + (-3 if bullish_preview else 3),
                                                          spot + (7 if bullish_preview else -7), spot + (-8 if bullish_preview else 8), preview_rsi_15m),
                              "previousDay": previous_day, "fibonacciPivots": fibonacci_pivots(previous_day)}
        comparisons.append({"symbol": symbol, "expiry": expiry, "strikeRangePoints": STRIKE_RANGES[symbol],
            "call": {"change": 3200, "largestIncrease": {"strike": spot+100, "change": 2100}},
            "put": {"change": 2800, "largestIncrease": {"strike": spot-100, "change": 1900}},
                "tradeAnalysis": {"regime": "PREVIEW ONLY", "supertrend": {"direction": preview_bias, "level": spot},
                "spotChange": preview_move, "pcr": 0.94, "pcrChange": 0.03, "support": spot-150, "resistance": spot+150,
                "trendStructure": {"headline": "Broke above R2 · bullish continuation" if bullish_preview else "Broke below S2 · bearish continuation",
                                    "detail": "Above R2 · EMA and VWAP aligned bullish · momentum balanced" if bullish_preview else "Below S2 · EMA and VWAP aligned bearish · momentum balanced",
                                    "zone": "Above R2 · bullish continuation" if bullish_preview else "Below S2 · bearish continuation",
                                    "event": "Broke above R2" if bullish_preview else "Broke below S2",
                                    "nearbyLevel": "R2" if bullish_preview else "S2", "regime": "PREVIEW ONLY", "supertrend": preview_bias,
                                    "spotChange": preview_move},
                "indicators": preview_indicators,
                "smc": preview_smc,
                "call": {**calls[0], "rankings": calls}, "put": {**puts[0], "rankings": puts}}})
    return {"source": "test-preview", "testPreview": True, "lastUpdated": None, "symbols": symbols,
            "selectedExpiries": {item["symbol"]: item["expiryDate"] for item in symbols},
            "oiChange": {"windowMinutes": 5, "referenceTime": None, "availableAt": None, "symbols": comparisons}}


def synthetic_candle_feed():
    now = datetime.now(IST)
    session_start = datetime.combine(now.date(), datetime.min.time(), IST).replace(hour=9, minute=15)
    symbols = []
    for symbol, base in (("NIFTY", 25100.0), ("SENSEX", 82100.0)):
        candles = []
        for index in range(12):
            close = base + index * 8 + (index % 3 - 1) * 4
            candles.append({"time": session_start + timedelta(minutes=index * 5), "open": close - 6,
                            "high": close + 12, "low": close - 14, "close": close, "volume": 100000 + index * 2500})
        symbols.append({"symbol": symbol, "spotPrice": base, "candles": candles})
    return {"source": "test-preview", "testPreview": True, "lastUpdated": None, "symbols": symbols}


def candle_feed():
    """Return completed 5-minute candles for the current trading session."""
    token = sahi_api()
    today = datetime.now(IST).date()
    symbols = []
    for symbol in SYMBOLS:
        exchange = EXCHANGES[symbol]
        candles = candle_data(token, symbol, exchange, today)
        session_candles = [item for item in candles if item["time"].astimezone(IST).date() == today]
        symbols.append({"symbol": symbol, "candles": session_candles})
    return {"source": "sahi", "testPreview": False, "lastUpdated": datetime.now(timezone.utc).isoformat(), "symbols": symbols}


def trade_cycles(fills):
    """Match same-session buy/sell fills into completed long/short cycles."""
    cycles = []
    positions = {}
    ordered = []
    for fill in fills:
        try:
            stamp = datetime.fromisoformat(str(fill.get("time", "")).replace("Z", "+00:00"))
        except ValueError:
            continue
        ordered.append((stamp, fill))
    for stamp, fill in sorted(ordered, key=lambda pair: pair[0]):
        symbol = str(fill.get("symbol") or "")
        side = str(fill.get("side") or "").upper()
        quantity = int(number(fill.get("quantity")) or 0)
        price = number(fill.get("price"))
        direction = 1 if side == "BUY" else -1 if side == "SELL" else 0
        if not symbol or not direction or quantity <= 0 or not price or price <= 0:
            continue
        position = positions.setdefault(symbol, {"quantity": 0, "cycle": None})
        remaining = quantity
        if position["quantity"] == 0 or position["quantity"] * direction > 0:
            if position["cycle"] is None:
                position["cycle"] = {"side": "LONG" if direction > 0 else "SHORT", "entryValue": 0.0,
                                     "entryQuantity": 0, "exitValue": 0.0, "quantity": 0,
                                     "realizedPnl": 0.0, "entryTime": stamp, "fillIds": []}
            cycle = position["cycle"]
            cycle["entryValue"] += price * remaining
            cycle["entryQuantity"] += remaining
            if fill.get("id"):
                cycle["fillIds"].append(fill["id"])
            position["quantity"] += direction * remaining
            continue
        cycle = position["cycle"]
        matched = min(abs(position["quantity"]), remaining)
        cycle["exitValue"] += price * matched
        cycle["quantity"] += matched
        average_entry = cycle["entryValue"] / cycle["entryQuantity"]
        cycle["realizedPnl"] += (price - average_entry) * matched * (1 if position["quantity"] > 0 else -1)
        if fill.get("id"):
            cycle["fillIds"].append(fill["id"])
        position["quantity"] += direction * matched
        remaining -= matched
        if position["quantity"] == 0:
            cycles.append({"id": ":".join(map(str, cycle["fillIds"])), "symbol": symbol,
                "side": cycle["side"], "quantity": cycle["quantity"],
                "entryPrice": cycle["entryValue"] / cycle["entryQuantity"],
                "exitPrice": cycle["exitValue"] / cycle["quantity"],
                "realizedPnl": round(cycle["realizedPnl"], 2),
                "entryTime": cycle["entryTime"].astimezone(timezone.utc).isoformat(),
                "exitTime": stamp.astimezone(timezone.utc).isoformat()})
            position["cycle"] = None
        if remaining:
            position["cycle"] = {"side": "LONG" if direction > 0 else "SHORT", "entryValue": price * remaining,
                "entryQuantity": remaining, "exitValue": 0.0, "quantity": 0, "realizedPnl": 0.0,
                "entryTime": stamp, "fillIds": [fill["id"]] if fill.get("id") else []}
            position["quantity"] = direction * remaining
    return cycles


def ema(values, period):
    """Return an exponential moving average aligned to the input list."""
    if len(values) < period:
        return []
    average = sum(values[:period]) / period
    result = [None] * (period - 1) + [average]
    smoothing = 2 / (period + 1)
    for value in values[period:]:
        average += (value - average) * smoothing
        result.append(average)
    return result


def rsi(values, period=14):
    if len(values) <= period:
        return None
    changes = [right - left for left, right in zip(values, values[1:])]
    gains = [max(change, 0) for change in changes[:period]]
    losses = [max(-change, 0) for change in changes[:period]]
    average_gain, average_loss = sum(gains) / period, sum(losses) / period
    for change in changes[period:]:
        average_gain = (average_gain * (period - 1) + max(change, 0)) / period
        average_loss = (average_loss * (period - 1) + max(-change, 0)) / period
    if average_loss == 0:
        return 100.0 if average_gain > 0 else 50.0
    return 100 - 100 / (1 + average_gain / average_loss)


def aggregate_candles(candles, minutes):
    """Combine complete consecutive five-minute candles into larger bars."""
    seconds = minutes * 60
    buckets = {}
    for candle in candles:
        buckets.setdefault(int(candle["time"].timestamp()) // seconds, []).append(candle)
    result = []
    expected_count = minutes // 5
    for bucket, rows in sorted(buckets.items()):
        rows.sort(key=lambda row: row["time"])
        if len(rows) != expected_count or any(
            (right["time"] - left["time"]).total_seconds() != 300
            for left, right in zip(rows, rows[1:])
        ):
            continue
        volumes = [row["volume"] for row in rows]
        result.append({
            "time": datetime.fromtimestamp(bucket * seconds, IST),
            "open": rows[0]["open"],
            "high": max(row["high"] for row in rows),
            "low": min(row["low"] for row in rows),
            "close": rows[-1]["close"],
            "volume": sum(volumes) if all(value is not None for value in volumes) else None,
        })
    return result


def candle_indicators(candles, vwap_candles=None):
    if not candles:
        return {}
    vwap_candles = candles if vwap_candles is None else vwap_candles
    closes = [row["close"] for row in candles]
    ema9, ema20, ema50 = ema(closes, 9), ema(closes, 20), ema(closes, 50)
    rsi_now = rsi(closes)
    rsi_before = rsi(closes[:-1]) if len(closes) > 1 else None
    total_volume = sum(row["volume"] or 0 for row in vwap_candles)
    vwap = None
    if vwap_candles and all(row["volume"] is not None for row in vwap_candles) and total_volume > 0:
        vwap = sum(((row["high"] + row["low"] + row["close"]) / 3) * row["volume"] for row in vwap_candles) / total_volume
    true_ranges = []
    for index, row in enumerate(candles):
        previous_close = candles[index - 1]["close"] if index else row["close"]
        true_ranges.append(max(row["high"] - row["low"], abs(row["high"] - previous_close), abs(row["low"] - previous_close)))
    adx = None
    if len(candles) > 28:
        plus_moves, minus_moves, ranges = [], [], []
        for prior, current in zip(candles, candles[1:]):
            up, down = current["high"] - prior["high"], prior["low"] - current["low"]
            plus_moves.append(up if up > down and up > 0 else 0.0)
            minus_moves.append(down if down > up and down > 0 else 0.0)
            ranges.append(max(current["high"] - current["low"], abs(current["high"] - prior["close"]), abs(current["low"] - prior["close"])))
        plus_sum, minus_sum, range_sum = sum(plus_moves[:14]), sum(minus_moves[:14]), sum(ranges[:14])
        dx_values = []
        for index in range(13, len(plus_moves)):
            if index >= 14:
                plus_sum += plus_moves[index] - plus_sum / 14
                minus_sum += minus_moves[index] - minus_sum / 14
                range_sum += ranges[index] - range_sum / 14
            if range_sum <= 0:
                continue
            plus_di, minus_di = 100 * plus_sum / range_sum, 100 * minus_sum / range_sum
            denominator = plus_di + minus_di
            dx_values.append(100 * abs(plus_di-minus_di) / denominator if denominator else 0.0)
        if len(dx_values) >= 14:
            adx_value = sum(dx_values[:14]) / 14
            for value in dx_values[14:]:
                adx_value = (adx_value * 13 + value) / 14
            adx = {"adx": adx_value, "plusDi": 100 * plus_sum / range_sum, "minusDi": 100 * minus_sum / range_sum}
    bands = None
    if len(closes) >= 20:
        window = closes[-20:]
        mean = sum(window) / 20
        deviation = math.sqrt(sum((value - mean) ** 2 for value in window) / 20)
        bands = {"upper": mean + 2 * deviation, "middle": mean, "lower": mean - 2 * deviation,
                 "widthPercent": 400 * deviation / mean if mean > 0 else None}
    result = {"close": closes[-1], "previousClose": closes[-2] if len(closes) > 1 else None,
              "ema9": ema9[-1] if ema9 else None,
              "ema20": ema20[-1] if ema20 else None, "ema50": ema50[-1] if ema50 else None,
              "sma20": sum(closes[-20:]) / 20 if len(closes) >= 20 else None,
              "sma50": sum(closes[-50:]) / 50 if len(closes) >= 50 else None,
              "vwap": vwap, "rsi14": rsi_now, "rsi14Previous": rsi_before,
              "latestCandleTime": candles[-1]["time"].astimezone(timezone.utc).isoformat(),
              "atr14": sum(true_ranges[-14:]) / 14 if len(true_ranges) >= 14 else None,
              "adx14": adx, "bollinger20": bands}
    return result


def fibonacci_pivots(previous_day):
    if not previous_day:
        return None
    high = number(previous_day.get("high"))
    low = number(previous_day.get("low"))
    close = number(previous_day.get("close"))
    if high is None or low is None or close is None or high < low:
        return None
    pivot = (high + low + close) / 3
    candle_range = high - low
    return {
        "pivot": pivot,
        "r1": pivot + 0.382 * candle_range,
        "r2": pivot + 0.618 * candle_range,
        "r3": pivot + candle_range,
        "s1": pivot - 0.382 * candle_range,
        "s2": pivot - 0.618 * candle_range,
        "s3": pivot - candle_range,
    }


def trend_structure(spot, indicators, pivots, supertrend_info, regime, spot_change):
    """Translate price location and indicator alignment into trader-facing context."""
    if spot is None or not pivots:
        return {"headline": "Trend context unavailable", "detail": "Prior-session levels are not available yet."}

    five = indicators.get("fiveMinute", {})
    price = five.get("close") or spot
    previous_price = five.get("previousClose")
    atr = five.get("atr14") or (abs(pivots["r1"] - pivots["pivot"]) * 2.6)
    tolerance = max(atr * 0.35, spot * 0.0008)
    levels = [("R3", pivots["r3"]), ("R2", pivots["r2"]), ("R1", pivots["r1"]),
              ("Pivot", pivots["pivot"]), ("S1", pivots["s1"]), ("S2", pivots["s2"]),
              ("S3", pivots["s3"])]

    event = None
    for name, level in levels:
        if previous_price is not None and previous_price < level <= price:
            event = f"Broke above {name}"
            break
        if previous_price is not None and previous_price > level >= price:
            event = f"Broke below {name}"
            break

    if price >= pivots["r3"]:
        zone = "Above R3 · extended bullish"
    elif price >= pivots["r2"]:
        zone = "Above R2 · bullish continuation"
    elif price >= pivots["r1"]:
        zone = "Between R1 and R2 · bullish"
    elif price >= pivots["pivot"]:
        zone = "Above pivot · positive bias"
    elif price > pivots["s1"]:
        zone = "Between pivot and S1 · neutral-to-bearish"
    elif price > pivots["s2"]:
        zone = "Below S1 · testing S2"
    elif price > pivots["s3"]:
        zone = "Below S2 · bearish"
    else:
        zone = "Below S3 · extended bearish"

    nearby = min(levels, key=lambda item: abs(price - item[1]))
    if abs(price - nearby[1]) <= tolerance and nearby[0].startswith("S"):
        hold = f"Playing {nearby[0]} support"
    elif abs(price - nearby[1]) <= tolerance and nearby[0].startswith("R"):
        hold = f"Testing {nearby[0]} resistance"
    else:
        hold = None

    ema = []
    for frame in (five, indicators.get("fifteenMinute", {})):
        if frame.get("ema20") is not None and frame.get("ema50") is not None:
            ema.append(frame["ema20"] > frame["ema50"])
    vwap = []
    for frame in (five, indicators.get("fifteenMinute", {})):
        if frame.get("close") is not None and frame.get("vwap") is not None:
            vwap.append(frame["close"] > frame["vwap"])
    rsi = five.get("rsi14")
    momentum = "momentum unavailable"
    if rsi is not None:
        momentum = "momentum strong" if rsi >= 60 else "momentum weak" if rsi <= 40 else "momentum balanced"
    alignment = ""
    if len(ema) == 2 and len(vwap) == 2:
        alignment = "EMA and VWAP aligned bullish" if all(ema) and all(vwap) else "EMA and VWAP aligned bearish" if not any(ema) and not any(vwap) else "mixed EMA/VWAP alignment"

    headline = event or hold or zone
    detail = " · ".join(item for item in (zone, alignment, momentum) if item)
    return {"headline": headline, "detail": detail, "zone": zone, "event": event,
            "nearbyLevel": nearby[0], "regime": regime, "supertrend": (supertrend_info or {}).get("direction"),
            "spotChange": spot_change}


def market_indicators(candles, now):
    today = now.astimezone(IST).date()
    todays_candles = [row for row in candles if row["time"].astimezone(IST).date() == today]
    bars_15m = aggregate_candles(candles, 15)
    bars_15m_today = [row for row in bars_15m if row["time"].astimezone(IST).date() == today]
    opening = [row for row in todays_candles if row["time"].astimezone(IST).hour == 9 and 15 <= row["time"].astimezone(IST).minute < 30]
    prior_days = sorted({row["time"].astimezone(IST).date() for row in candles if row["time"].astimezone(IST).date() < today})
    prior_rows = [row for row in candles if prior_days and row["time"].astimezone(IST).date() == prior_days[-1]]
    recent = todays_candles[:-1][-3:]
    previous_day = {"date": prior_days[-1].isoformat(), "high": max(row["high"] for row in prior_rows),
                    "low": min(row["low"] for row in prior_rows), "close": prior_rows[-1]["close"]} if prior_rows else None
    return {
        "fiveMinute": candle_indicators(candles, todays_candles),
        "fifteenMinute": candle_indicators(bars_15m, bars_15m_today),
        "openingRange": {"high": max(row["high"] for row in opening), "low": min(row["low"] for row in opening)} if len(opening) == 3 else None,
        "previousDay": previous_day,
        "fibonacciPivots": fibonacci_pivots(previous_day),
        "recentSupport": min(row["low"] for row in recent) if recent else None,
        "recentResistance": max(row["high"] for row in recent) if recent else None,
        "completedCandles": len(candles),
        "latestCandleTime": candles[-1]["time"].astimezone(timezone.utc).isoformat() if candles else None,
    }


def supertrend(candles, period=10, multiplier=3):
    if len(candles) < period:
        return None
    ranges = []
    for index, row in enumerate(candles):
        previous = candles[index - 1]["close"] if index else row["close"]
        ranges.append(max(row["high"] - row["low"], abs(row["high"] - previous), abs(row["low"] - previous)))
    index = period - 1
    atr = sum(ranges[:period]) / period
    middle = (candles[index]["high"] + candles[index]["low"]) / 2
    upper, lower = middle + multiplier * atr, middle - multiplier * atr
    direction = "bullish" if candles[index]["close"] >= middle else "bearish"
    for index in range(period, len(candles)):
        atr = sum(ranges[index - period + 1:index + 1]) / period
        row, previous_close = candles[index], candles[index - 1]["close"]
        middle = (row["high"] + row["low"]) / 2
        basic_upper, basic_lower = middle + multiplier * atr, middle - multiplier * atr
        upper = basic_upper if basic_upper < upper or previous_close > upper else upper
        lower = basic_lower if basic_lower > lower or previous_close < lower else lower
        if direction == "bearish" and row["close"] > upper:
            direction = "bullish"
        elif direction == "bullish" and row["close"] < lower:
            direction = "bearish"
    return {"direction": direction, "level": lower if direction == "bullish" else upper}


def compare_values(left, right, positive):
    if left is None or right is None:
        return None
    return left > right if positive else left < right


def trend_checks(context, side):
    positive = side == "call"
    five, fifteen = context["indicators"].get("fiveMinute", {}), context["indicators"].get("fifteenMinute", {})
    opening = context["indicators"].get("openingRange") or {}
    close = five.get("close")
    levels = [opening.get("high" if positive else "low"),
              context["indicators"].get("recentResistance" if positive else "recentSupport")]
    breakout = None if close is None else any((close > level if positive else close < level) for level in levels if level is not None)
    checks = [
        ("15-min EMA20/50 alignment", compare_values(fifteen.get("ema20"), fifteen.get("ema50"), positive)),
        ("15-min close vs VWAP", compare_values(fifteen.get("close"), fifteen.get("vwap"), positive)),
        ("15-min RSI direction", None if fifteen.get("rsi14") is None or fifteen.get("rsi14Previous") is None else (fifteen["rsi14"] > RSI_BULLISH and fifteen["rsi14"] > fifteen["rsi14Previous"] if positive else fifteen["rsi14"] < RSI_BEARISH and fifteen["rsi14"] < fifteen["rsi14Previous"])),
        ("5-min close vs VWAP", compare_values(five.get("close"), five.get("vwap"), positive)),
        ("5-min EMA20/50 alignment", compare_values(five.get("ema20"), five.get("ema50"), positive)),
        ("5-min RSI direction", None if five.get("rsi14") is None or five.get("rsi14Previous") is None else (five["rsi14"] > RSI_BULLISH and five["rsi14"] > five["rsi14Previous"] if positive else five["rsi14"] < RSI_BEARISH and five["rsi14"] < five["rsi14Previous"])),
        ("5-min Supertrend", context.get("supertrend", {}).get("direction") == ("bullish" if positive else "bearish") if context.get("supertrend") else None),
        ("15-min index price change", None if not context.get("spotChange") else (context["spotChange"] > 0 if positive else context["spotChange"] < 0)),
        ("Opening-range or recent swing break", breakout),
    ]
    return checks


def percentile_rank(value, peer_values):
    values = sorted(item for item in peer_values if item is not None)
    if value is None or not values:
        return None
    if len(values) == 1:
        return 0.5
    lower = sum(item < value for item in values)
    equal = sum(item == value for item in values)
    return (lower + (equal - 1) / 2) / (len(values) - 1)


def score_candidate(candidate, peers, side, context):
    components = {}
    score, available_weight = 0.0, 0.0
    def add(name, points, detail, available=True, used_weight=None):
        nonlocal score, available_weight
        weight = WEIGHTS[name]
        components[name] = {"score": round(points, 2), "weight": weight, "available": available,
                            "availableWeight": used_weight if used_weight is not None else (weight if available else 0), "detail": detail}
        if available: score += points
        available_weight += components[name]["availableWeight"]

    premium, oi_change = candidate.get("premiumChangePercent"), candidate.get("oiChange")
    premium_rank = percentile_rank(premium, [peer.get("premiumChangePercent") for peer in peers])
    add("premiumMomentum", WEIGHTS["premiumMomentum"] * premium_rank if premium and premium > 0 and premium_rank is not None else 0,
        "5-minute premium history unavailable" if premium is None else f"{premium:.2f}% over 5 minutes", premium is not None)
    checks = trend_checks(context, side)
    known = [passed for _label, passed in checks if passed is not None]
    trend_points = WEIGHTS["underlyingTrend"] * sum(known) / len(checks) if known else 0
    add("underlyingTrend", trend_points, f"{sum(known)}/{len(checks)} checks aligned; {len(checks)-len(known)} unavailable",
        bool(known), WEIGHTS["underlyingTrend"] * len(known) / len(checks))
    volume_rank = percentile_rank(candidate.get("volume"), [peer.get("volume") for peer in peers])
    spread_rank = percentile_rank(-candidate["bidAskSpreadPercent"] if candidate.get("bidAskSpreadPercent") is not None else None,
                                 [-peer["bidAskSpreadPercent"] if peer.get("bidAskSpreadPercent") is not None else None for peer in peers])
    liquidity_half_weight = WEIGHTS["volumeLiquidity"] / 2
    liquidity = (liquidity_half_weight * (volume_rank or 0)) + (liquidity_half_weight * (spread_rank or 0))
    add("volumeLiquidity", liquidity, f"volume rank {volume_rank if volume_rank is not None else 'n/a'}; spread unavailable",
        volume_rank is not None or spread_rank is not None,
        (liquidity_half_weight if volume_rank is not None else 0) + (liquidity_half_weight if spread_rank is not None else 0))
    oi_rank = percentile_rank(candidate.get("oiChangePercent"), [peer.get("oiChangePercent") for peer in peers])
    spot_change = context.get("spotChange")
    aligned = (oi_change is not None and oi_change > 0 and premium is not None and premium > 0
               and spot_change is not None and ((spot_change > 0) == (side == "call")))
    oi_points = WEIGHTS["oiPositioning"] * (oi_rank or 0) if aligned else 0
    add("oiPositioning", oi_points, candidate.get("oiHypothesis", "5-minute OI snapshot unavailable; neutral"), oi_change is not None)
    oi_level_rank = percentile_rank(candidate.get("oi"), [peer.get("oi") for peer in peers])
    add("oiLevel", WEIGHTS["oiLevel"] * (oi_level_rank or 0),
        f"Open interest percentile {oi_level_rank:.0%}" if oi_level_rank is not None else "Open interest unavailable",
        oi_level_rank is not None)

    # Treat option IV, IV change, and observed premium movement as distinct
    # volatility inputs. Percentiles compare contracts at this expiry/side;
    # they are relative activity measures, not a win probability.
    volatility_inputs = [
        (0.40, candidate.get("iv"), [peer.get("iv") for peer in peers], "IV level"),
        (0.30, abs(candidate["ivChange"]) if candidate.get("ivChange") is not None else None,
         [abs(peer["ivChange"]) if peer.get("ivChange") is not None else None for peer in peers], "IV move"),
        (0.30, abs(premium) if premium is not None else None,
         [abs(peer.get("premiumChangePercent")) if peer.get("premiumChangePercent") is not None else None for peer in peers], "premium move"),
    ]
    volatility_points, volatility_available = 0.0, 0.0
    volatility_details = []
    for share, value, peer_values, label in volatility_inputs:
        rank = percentile_rank(value, peer_values)
        if rank is not None:
            volatility_points += WEIGHTS["volatility"] * share * rank
            volatility_available += WEIGHTS["volatility"] * share
            volatility_details.append(f"{label} {rank:.0%} of nearby strikes")
    add("volatility", volatility_points, "; ".join(volatility_details) or "IV/premium movement unavailable",
        volatility_available > 0, volatility_available)
    volatility_percentile = volatility_points / volatility_available if volatility_available else None
    absolute_delta = abs(candidate["delta"]) if candidate.get("delta") is not None else None
    delta_valid = absolute_delta is not None and MIN_DELTA <= absolute_delta <= MAX_DELTA
    greek_score_out_of_ten = 5 * max(0, 1 - abs(absolute_delta - 0.575) / 0.125) if delta_valid else 0
    theta_ratio = abs(candidate["theta"]) / candidate["ltp"] if candidate.get("theta") is not None and candidate.get("ltp") else None
    theta_rank = percentile_rank(-theta_ratio if theta_ratio is not None else None,
        [-abs(peer["theta"]) / peer["ltp"] if peer.get("theta") is not None and peer.get("ltp") else None for peer in peers])
    gamma_rank = percentile_rank(candidate.get("gamma"), [peer.get("gamma") for peer in peers])
    vega_rank = percentile_rank(candidate.get("vega"), [peer.get("vega") for peer in peers])
    greek_score_out_of_ten += (2 * theta_rank if theta_rank is not None else 0)
    greek_score_out_of_ten += (2 * gamma_rank if gamma_rank is not None else 0)
    greek_score_out_of_ten += (vega_rank if vega_rank is not None else 0)
    greek_weight = ((5 if absolute_delta is not None else 0) + (2 if theta_rank is not None else 0)
                    + (2 if gamma_rank is not None else 0) + (1 if vega_rank is not None else 0))
    greek_detail = "SAHI delta unavailable" if absolute_delta is None else f"absolute delta {absolute_delta:.3f}"
    if theta_ratio is not None: greek_detail += f"; theta/premium {theta_ratio*100:.2f}%"
    if gamma_rank is not None: greek_detail += f"; gamma percentile {gamma_rank:.0%}"
    if vega_rank is not None: greek_detail += f"; vega percentile {vega_rank:.0%}"
    greek_weight_scale = WEIGHTS["greeksSuitability"] / 10
    add("greeksSuitability", greek_weight_scale * greek_score_out_of_ten, greek_detail,
        greek_weight > 0, greek_weight_scale * greek_weight)
    candidate.update({"score": round(score, 1), "scoreOutOf": 100, "availableWeight": available_weight,
                      "scoreComponents": components, "trendChecks": [{"check": label, "passed": passed} for label, passed in checks],
                      "directionalTrendConfirmed": len(known) >= MIN_TREND_CHECKS and sum(known) >= MIN_TREND_CHECKS,
                      "fastTrendAlignedCount": sum(passed is True for label, passed in checks if label.startswith("5-min")),
                      "deltaValid": delta_valid,
                      "oiLevelPercentile": round(oi_level_rank * 100, 1) if oi_level_rank is not None else None,
                      "volatilityPercentile": round(volatility_percentile * 100, 1) if volatility_percentile is not None else None,
                      "trendAlignedCount": sum(known), "trendAvailableCount": len(known),
                      "trendCheckCount": len(checks)})
    return candidate


def contract_quote(token, symbol, trading_symbol):
    """Read the best available bid/offer for one option contract."""
    instrument_id = None
    for item in sahi_instruments():
        if item.get("symbol") == trading_symbol:
            instrument_id = int(item["id"])
            break
    if instrument_id is None:
        raise FeedError("SAHI instrument master has no matching option contract.")
    quote = token.get_quotes(instrument_id).get("data", {}).get(str(instrument_id)) or {}
    bid, ask = number((quote.get("best_buys") or [{}])[0].get("price", 0) / 100), number((quote.get("best_sells") or [{}])[0].get("price", 0) / 100)
    buys, sells = quote.get("best_buys") or [], quote.get("best_sells") or []
    if bid is None:
        bid_prices = [number(row.get("price", 0) / 100) for row in buys if isinstance(row, dict)]
        bid_prices = [price for price in bid_prices if price is not None]
        bid = max(bid_prices, default=None)
    if ask is None:
        ask_prices = [number(row.get("price", 0) / 100) for row in sells if isinstance(row, dict)]
        ask_prices = [price for price in ask_prices if price is not None]
        ask = min(ask_prices, default=None)
    spread = None
    if bid is not None and ask is not None and ask >= bid and ask + bid > 0:
        spread = (ask - bid) / ((ask + bid) / 2) * 100
    return {"bestBid": bid, "bestAsk": ask, "bidAskSpreadPercent": spread,
            "bidQuantity": number((buys[0] if buys else {}).get("qty")), "askQuantity": number((sells[0] if sells else {}).get("qty"))}


def rank_candidates(current, previous, side, context, token):
    side_key = "CE" if side == "call" else "PE"
    spot, symbol = current.get("spotPrice"), current["symbol"]
    if not spot:
        return {"status": "WAIT / NO TRADE", "reason": "Underlying price is unavailable.", "rankings": [], "candidateCountWithinRange": 0, "strikeRangePoints": STRIKE_RANGES[symbol]}
    candidates = []
    for key, contract in current["contracts"].items():
        expiry, strike_text, kind = key.split("|")
        if kind != side_key or expiry != current["expiryDate"]:
            continue
        strike, ltp = number(strike_text), number(contract.get("ltp"))
        if strike is None or abs(strike - spot) > STRIKE_RANGES[symbol]:
            continue
        record = dict(contract)
        record.update({"strike": strike, "ltp": ltp, "distance": abs(strike - spot),
                       "moneyness": "ATM" if abs(strike-spot)/spot <= .001 else ("ITM" if ((side == "call" and strike < spot) or (side == "put" and strike > spot)) else "OTM"),
                       "volume": int(contract["volume"]) if contract.get("volume") is not None else None,
                       "bidAskSpreadPercent": None})
        old = previous.get("contracts", {}).get(key) if previous else None
        if old:
            old_oi, old_ltp = number(old.get("oi")), number(old.get("ltp"))
            record["oiChange"] = record["oi"] - old_oi if old_oi is not None else None
            record["oiChangePercent"] = record["oiChange"] / old_oi * 100 if old_oi and record["oiChange"] is not None else None
            record["premiumChangePercent"] = (ltp-old_ltp)/old_ltp*100 if ltp is not None and old_ltp else None
            record["ivChange"] = record.get("iv") - old.get("iv") if record.get("iv") is not None and old.get("iv") is not None else None
        record["oiHypothesis"] = "5-minute OI snapshot unavailable; neutral"
        change = record.get("oiChange")
        premium = record.get("premiumChangePercent")
        if change is not None and premium is not None:
            if change > 0 and premium > 0: record["premiumOiPattern"] = "Premium ↑ · OI ↑"
            elif change > 0 and premium < 0: record["premiumOiPattern"] = "Premium ↓ · OI ↑"
            elif change < 0 and premium > 0: record["premiumOiPattern"] = "Premium ↑ · OI ↓"
            elif change < 0 and premium < 0: record["premiumOiPattern"] = "Premium ↓ · OI ↓"
            else: record["premiumOiPattern"] = "Premium/OI mixed"
        else:
            record["premiumOiPattern"] = "Collecting comparable premium/OI data"
        record["oiHypothesis"] = record["premiumOiPattern"]
        candidates.append(record)
    if not candidates:
        return {"status": "WAIT / NO TRADE", "reason": f"No {side_key} strikes found within ±{STRIKE_RANGES[symbol]:.0f} points of spot.",
                "rankings": [], "candidateCountWithinRange": 0, "strikeRangePoints": STRIKE_RANGES[symbol]}
    for item in candidates: score_candidate(item, candidates, side, context)
    candidates.sort(key=lambda item: (-item["score"], item["distance"]))
    # Market depth is available through SAHI's live quote API. Check a small
    # preliminary shortlist to keep request volume bounded, then include spread
    # quality in the final comparison. Failure to quote stays visible as a gate.
    for item in candidates[:3]:
        trading_symbol = item.get("tradingSymbol")
        if trading_symbol:
            try:
                item.update(contract_quote(token, symbol, trading_symbol))
            except FeedError:
                pass
    for item in candidates: score_candidate(item, candidates, side, context)
    candidates.sort(key=lambda item: (-item["score"], item["distance"]))
    for rank, item in enumerate(candidates, 1): item["rank"] = rank
    for item in candidates:
        gates = []
        if not context["live"]: gates.append("Market/candles are stale or market is closed")
        if not item.get("tradingSymbol"): gates.append("Contract symbol is unavailable")
        if not item.get("ltp") or not item.get("oi") or not item.get("volume"): gates.append("Candidate has no current premium, OI, or traded volume")
        if not item["deltaValid"]: gates.append(f"Absolute delta is unavailable or outside {MIN_DELTA}-{MAX_DELTA}")
        if item.get("bidAskSpreadPercent") is None: gates.append("Live bid/ask spread is unavailable")
        elif item["bidAskSpreadPercent"] > MAX_SPREAD: gates.append(f"Bid/ask spread is wider than {MAX_SPREAD:.2f}%")
        if not item["directionalTrendConfirmed"]: gates.append(f"At least {MIN_TREND_CHECKS} directional checks are not confirmed")
        if item.get("fastTrendAlignedCount", 0) < 2: gates.append("At least 2 fast 5-minute checks are not aligned")
        premium_confirmed = item.get("premiumChangePercent") is not None and item["premiumChangePercent"] > 0
        underlying_confirmed = context.get("spotChange") is not None and ((context["spotChange"] > 0) == (side == "call"))
        if not premium_confirmed and not underlying_confirmed: gates.append("Neither 5-minute premium nor underlying momentum confirms direction")
        item["rejections"] = gates
        item["status"] = "ALIGNED CANDIDATE" if not gates else "WAIT / CHECK GATES"
        item["reason"] = ". ".join(gates) if gates else "Trend, liquidity, premium, OI, IV, and Greeks checks align on this scan."
        item.pop("key", None)
    top = candidates[0]
    return {**top, "candidateCountWithinRange": len(candidates), "strikeRangePoints": STRIKE_RANGES[symbol],
            "rankings": [{key:value for key,value in item.items() if key not in ("scoreComponents", "trendChecks")} for item in candidates[:3]]}


def top_five_open_interest(current, previous):
    """Sum CE OI at the next five listed strikes above ATM and PE below ATM."""
    spot = current.get("spotPrice")
    expiry = current.get("expiryDate")
    strikes = current.get("availableStrikes", [])
    if not strikes:
        strikes = sorted({number(key.split("|")[1]) for key in current.get("contracts", {}) if number(key.split("|")[1]) is not None})
    if spot is None or not strikes:
        return {"atmStrike": None, "call": {"total": None, "strikes": [], "count": 0, "change5m": None},
                "put": {"total": None, "strikes": [], "count": 0, "change5m": None},
                "condition": "OI totals are context only", "rule": "OI totals do not set trade direction"}
    atm = min(strikes, key=lambda strike: (abs(strike - spot), strike))
    selected_strikes = {"call": [strike for strike in strikes if strike > atm][:5],
                        "put": sorted((strike for strike in strikes if strike < atm), reverse=True)[:5]}
    sides = {}
    for side_key, side_name in (("CE", "call"), ("PE", "put")):
        selected = selected_strikes[side_name]
        values, old_values = [], []
        for strike in selected:
            key = f"{expiry}|{strike}|{side_key}"
            record = current.get("contracts", {}).get(key)
            oi = number(record.get("oi")) if record else None
            if oi is not None:
                values.append(int(oi))
            old = (previous or {}).get("contracts", {}).get(key)
            old_oi = number(old.get("oi")) if old else None
            old_values.append(old_oi)
        sides[side_name] = {"total": sum(values) if values else None, "strikes": selected,
                            "count": len(values), "expectedCount": 5,
                            "change5m": sum(values) - sum(old_values) if len(values) == 5 and all(value is not None for value in old_values) else None}

    return {"atmStrike": atm, "call": sides["call"], "put": sides["put"],
            "condition": "OI totals are context only", "rule": "OI totals do not set trade direction"}


def cached_near_atm_open_interest(current, previous):
    """Publish this OI summary at most once per 5-minute cycle per index/expiry."""
    cache_key = f"{current['symbol']}|{current.get('expiryDate')}"
    now = time.monotonic()
    with _cache_lock:
        cached = _near_atm_oi_cache.get(cache_key)
        if cached and now - cached[0] < 5 * 60:
            return cached[1]
        summary = top_five_open_interest(current, previous)
        _near_atm_oi_cache[cache_key] = (now, summary)
        return summary


def live_feed(requested=None):
    holidays()  # Keep the browser's calendar cache warm along with the market feed.
    token = sahi_api()
    current = {symbol: fetch_index(token, symbol, requested or {}) for symbol in SYMBOLS}
    # The OI comparison is held in process memory only and resets when the server stops.
    now = datetime.now(timezone.utc)
    current_sample = {"timestamp": now.isoformat(), "tradingDate": now.astimezone(IST).date().isoformat(),
                      "symbols": {symbol: {key: value for key, value in item.items() if key != "candles"}
                                  for symbol, item in current.items()}}
    with _cache_lock:
        if _oi_history and (now - datetime.fromisoformat(_oi_history[-1]["timestamp"])).total_seconds() < 60:
            current_sample["timestamp"] = _oi_history[-1]["timestamp"]
            _oi_history[-1] = current_sample
        else:
            _oi_history.append(current_sample)
        _oi_history[:] = [item for item in _oi_history if (now - datetime.fromisoformat(item["timestamp"])).total_seconds() <= 15 * 60]
        candidates = [item for item in _oi_history[:-1] if item["tradingDate"] == current_sample["tradingDate"]]
        baseline = min(candidates, key=lambda item: abs((now-datetime.fromisoformat(item["timestamp"])).total_seconds()-300), default=None)
        if baseline and abs((now-datetime.fromisoformat(baseline["timestamp"])).total_seconds()-300) > 180:
            baseline = None
    summaries = []
    for symbol in SYMBOLS:
        item = current[symbol]
        previous = baseline["symbols"].get(symbol) if baseline else None
        side_changes = {}
        for side_key, side_name in (("CE", "call"), ("PE", "put")):
            common = [key for key in item["contracts"] if key.endswith("|" + side_key) and previous and key in previous["contracts"]]
            delta = sum(item["contracts"][key]["oi"]-previous["contracts"][key]["oi"] for key in common) if common else None
            increases = []
            for key in common:
                change = item["contracts"][key]["oi"] - previous["contracts"][key]["oi"]
                if change > 0:
                    increases.append({"strike": float(key.split("|")[1]), "change": change,
                                      "oi": item["contracts"][key]["oi"]})
            largest = max(increases, key=lambda row: row["change"], default=None)
            side_changes[side_name] = {"change": delta, "largestIncrease": largest}

        analysis = build_trade_analysis(item, previous, token)
        top_five_oi = cached_near_atm_open_interest(item, previous)
        summaries.append({"symbol": symbol, "expiry": item["expiry"], **side_changes,
                          "topFiveOi": top_five_oi, "tradeAnalysis": analysis})
    first_sample = min(_oi_history, key=lambda row: row["timestamp"], default=None)
    available_at = None
    if first_sample:
        available_at = (datetime.fromisoformat(first_sample["timestamp"]) + timedelta(minutes=5)).isoformat()
    return {"lastUpdated": datetime.now(timezone.utc).isoformat(),
            "symbols": [{key: value for key, value in item.items() if key != "contracts" and key != "candles"} for item in current.values()],
            "oiChange": {"windowMinutes": 5, "referenceTime": baseline["timestamp"] if baseline else None,
                          "availableAt": available_at, "symbols": summaries},
            "selectedExpiries": {key: item["expiryDate"] for key, item in current.items()}, "source": "sahi"}


def build_trade_analysis(current, previous, token):
    """Build indicators, time context, and fail-closed candidate rankings."""
    candles = current.get("candles", [])
    now = datetime.now(IST)
    latest = candles[-1] if candles else None
    candle_age = (now - latest["time"].astimezone(IST)).total_seconds() if latest else float("inf")
    date_info = holidays()
    today = now.date()
    is_weekday = today.weekday() < 5
    calendar_ok = date_info.get("status") in ("live", "stale")
    not_holiday = today.isoformat() not in date_info.get("dates", [])
    seconds = now.hour * 3600 + now.minute * 60 + now.second
    market_open = is_weekday and calendar_ok and not_holiday and 9 * 3600 + 15 * 60 <= seconds <= 15 * 3600 + 30 * 60
    live = market_open and 0 <= candle_age <= 600
    indicators = market_indicators(candles, now)
    direction = supertrend(candles)
    reference = latest["time"] - timedelta(minutes=15) if latest else None
    baseline_candle = None
    if reference:
        eligible = [row for row in candles if row["time"] <= reference]
        if eligible:
            nearest = min(eligible, key=lambda row: abs((row["time"] - reference).total_seconds()))
            if abs((nearest["time"] - reference).total_seconds()) <= 300:
                baseline_candle = nearest
    spot_change = latest["close"] - baseline_candle["close"] if latest and baseline_candle else None
    pcr_change = current.get("pcr") - previous.get("pcr") if previous and current.get("pcr") is not None and previous.get("pcr") is not None else None
    context = {"live": live, "spotChange": spot_change, "supertrend": direction, "indicators": indicators}
    recent_candles = [row for row in candles if latest and row["time"] >= latest["time"] - timedelta(minutes=15)]
    spot = current.get("spotPrice")
    if spot is None or spot <= 0:
        raise FeedError(f"SAHI returned no underlying price for {current['symbol']}.")
    regime = classify_regime(indicators)
    structure = trend_structure(spot, indicators, indicators.get("fibonacciPivots"), direction, regime, spot_change)
    # SMC is evaluated from the same completed 5-minute feed as the existing
    # indicators. The 15-minute context is derived from completed bars only.
    smc = analyze_smc(candles)
    smc_higher = analyze_smc(aggregate_candles(candles, 15)) if len(candles) >= 6 else {"status": "insufficient_data"}
    smc["multiTimeframe"] = {
        "higherTimeframe": "15m",
        "higherBias": smc_higher.get("structure", "unknown"),
        "currentTimeframe": "5m",
        "currentBias": smc.get("structure", "unknown"),
        "aligned": smc_higher.get("structure") in ("bullish", "bearish") and smc_higher.get("structure") == smc.get("structure"),
        "alignmentScore": 100 if smc_higher.get("structure") == smc.get("structure") and smc.get("structure") in ("bullish", "bearish") else 50 if smc_higher.get("structure") == "ranging" else 0,
    }
    call = rank_candidates(current, previous, "call", context, token)
    put = rank_candidates(current, previous, "put", context, token)
    option_candidate = call if smc.get("structure") == "bullish" else put if smc.get("structure") == "bearish" else None
    if smc.get("setups") and option_candidate:
        for setup in smc["setups"]:
            add_option_risk_levels(setup, option_candidate, spot)
    return {"spotPrice": spot, "supertrend": direction, "spotChange": spot_change, "pcr": current.get("pcr"), "pcrChange": pcr_change,
            "regime": regime, "trendStructure": structure, "indicators": indicators,
            "smc": smc,
            "support": min((row["low"] for row in recent_candles), default=None),
            "resistance": max((row["high"] for row in recent_candles), default=None),
            "call": call, "put": put}


def add_option_risk_levels(setup, candidate, spot, stop_buffer=3.0):
    """Translate index structure levels into estimated option-premium levels."""
    ltp = number(candidate.get("ltp"))
    delta = number(candidate.get("delta"), signed=True)
    if ltp is None or delta is None or spot is None:
        return
    entry_zone = setup.get("entryZone") or []
    if len(entry_zone) < 2:
        return

    def premium_at(index_level):
        return ltp + delta * (index_level - spot)

    option_entry_zone = sorted(round(premium_at(level), 2) for level in entry_zone)
    option_stop = round(premium_at(setup["stopLoss"]) - stop_buffer, 2)
    option_target1 = round(premium_at(setup["target1"]), 2)
    option_target2 = round(premium_at(setup.get("target2", setup["target1"])), 2)
    option_entry = round(sum(option_entry_zone) / len(option_entry_zone), 2)
    risk = option_entry - option_stop
    reward = option_target1 - option_entry
    setup.update({"optionEntry": option_entry, "optionEntryZone": option_entry_zone,
                  "optionStopLoss": option_stop, "optionTarget1": option_target1,
                  "optionTarget2": option_target2,
                  "optionRiskReward": round(reward / risk, 2) if risk > 0 else None,
                  "optionRiskRewardValid": risk > 0 and reward / risk >= MIN_OPTION_RR,
                  "minimumOptionRiskReward": MIN_OPTION_RR,
                  "optionStopBuffer": stop_buffer,
                  "optionRiskMethod": "Option premium projected with SAHI delta; ₹3 buffer below projected structural stop."})


def classify_regime(indicators):
    five, fifteen = indicators.get("fiveMinute", {}), indicators.get("fifteenMinute", {})
    adx = fifteen.get("adx14", {}).get("adx") if isinstance(fifteen.get("adx14"), dict) else None
    bull = (five.get("ema20") is not None and five.get("ema50") is not None and five["ema20"] > five["ema50"]
            and fifteen.get("ema20") is not None and fifteen.get("ema50") is not None and fifteen["ema20"] > fifteen["ema50"]
            and compare_values(fifteen.get("close"), fifteen.get("vwap"), True)
            and compare_values(five.get("close"), five.get("vwap"), True))
    bear = (five.get("ema20") is not None and five.get("ema50") is not None and five["ema20"] < five["ema50"]
            and fifteen.get("ema20") is not None and fifteen.get("ema50") is not None and fifteen["ema20"] < fifteen["ema50"]
            and compare_values(fifteen.get("close"), fifteen.get("vwap"), False)
            and compare_values(five.get("close"), five.get("vwap"), False))
    if bull and adx is not None and adx >= 20: return "bullish"
    if bear and adx is not None and adx >= 20: return "bearish"
    if adx is not None and adx < 20: return "sideways"
    return "uncertain"


def trading_summary():
    """Read SAHI F&O orders, fills, and positions; never place an order."""
    global _trading_cache
    today = datetime.now(IST).date().isoformat()
    with _cache_lock:
        if _trading_cache and _trading_cache[1].get("date") == today and time.monotonic()-_trading_cache[0] < 60:
            return _trading_cache[1]
    token = sahi_api()
    orders = token.get_order_list().get("orders", [])
    if not isinstance(orders, list):
        raise FeedError("SAHI order response is missing orders.")
    fills = []
    for order in orders:
        if not isinstance(order, dict) or order.get("exchange_segment") not in ("NFO", "BFO"):
            continue
        order_id = str(order.get("order_id", ""))
        if not order_id:
            continue
        trades = token.get_trade_list_for_order(order_id).get("trades", [])
        for trade in trades if isinstance(trades, list) else []:
            stamp = datetime.fromtimestamp(float(trade.get("traded_at", 0)) / 1000, timezone.utc)
            if stamp.astimezone(IST).date().isoformat() != today:
                continue
            fills.append({"id": trade.get("exchange_trade_id"), "orderId": order_id,
                          "symbol": trade.get("symbol") or order.get("symbol"),
                          "side": "BUY" if trade.get("txn_type") == "B" else "SELL",
                          "quantity": number(trade.get("qty")), "price": number(trade.get("price", 0) / 100),
                          "time": stamp.isoformat(), "product": trade.get("product"),
                          "exchange": trade.get("exchange_segment")})
    positions = token.get_positions().get("positions", [])
    if not isinstance(positions, list):
        raise FeedError("SAHI positions response is missing positions.")
    clean_positions = [{"symbol": p.get("symbol"), "exchange": p.get("exchange_segment"), "product": p.get("product"),
        "creditQuantity": number(p.get("cf_buy_qty")), "creditPrice": number(p.get("cf_buy_avg_price", 0) / 100),
        "debitQuantity": number(p.get("cf_sell_qty")), "debitPrice": number(p.get("cf_sell_avg_price", 0) / 100),
        "carryForwardCreditQuantity": number(p.get("cf_buy_qty")),
        "carryForwardDebitQuantity": number(p.get("cf_sell_qty")),
        "quantity": number(p.get("net_qty")), "netPrice": number(p.get("net_avg_price", 0) / 100),
        "realizedPnl": number(p.get("realised_pnl", 0) / 100, signed=True)} for p in positions if isinstance(p, dict)]
    order_details = [{"orderId": o.get("order_id"), "symbol": o.get("symbol"),
        "exchange": o.get("exchange_segment"), "status": o.get("status"),
        "side": "BUY" if o.get("txn_type") == "B" else "SELL", "type": o.get("order_type"), "product": o.get("product"),
        "quantity": number(o.get("qty")), "filledQuantity": number(o.get("filled_qty")),
        "remainingQuantity": number((o.get("qty") or 0) - (o.get("filled_qty") or 0)),
        "price": number(o.get("price", 0) / 100), "averageFillPrice": number(o.get("avg_price", 0) / 100),
        "createdAt": datetime.fromtimestamp(o["created_at"] / 1000, timezone.utc).isoformat() if o.get("created_at") else None,
        "tradeDate": today, "remark": o.get("rejection_reason")}
        for o in orders if isinstance(o, dict) and o.get("exchange_segment") in ("NFO", "BFO")]
    result = {"date":today,"updatedAt":datetime.now(timezone.utc).isoformat(),"source":"sahi","orders":len(order_details),
              "orderDetails":order_details,"fills":fills,"fillCount":len(fills),"closedCycles":trade_cycles(fills),
              "realizedPnl":sum(p["realizedPnl"] or 0 for p in clean_positions),"positions":clean_positions}
    with _cache_lock: _trading_cache = (time.monotonic(), result)
    return result


class DashboardHandler(BaseHTTPRequestHandler):
    """Serve the local dashboard's read-only Python data API."""
    server_version = "OptionTradeAnalyzerPython/1.0"

    def log_message(self, fmt, *args):
        print("[%s] %s" % (self.log_date_time_string(), fmt % args))

    def send_json(self, status, payload):
        data = json.dumps(payload, ensure_ascii=False, default=lambda value: value.isoformat() if isinstance(value, datetime) else str(value)).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        if parsed.path == "/api/oi":
            requested = {symbol: query[f"expiry_{symbol}"][0] for symbol in SYMBOLS if query.get(f"expiry_{symbol}")}
            try:
                self.send_json(200, synthetic_preview_feed(requested) if PREVIEW else live_feed(requested))
            except FeedError as exc:
                self.send_json(503, {"error": str(exc)})
            return
        if parsed.path == "/api/candles":
            try: self.send_json(200, synthetic_candle_feed() if PREVIEW else candle_feed())
            except FeedError as exc: self.send_json(503, {"error": str(exc)})
            return
        if parsed.path == "/api/trading":
            try: self.send_json(200, trading_summary())
            except FeedError as exc: self.send_json(503, {"error": str(exc)})
            return
        if parsed.path == "/api/holidays":
            self.send_json(200, holidays())
            return
        self.send_json(404, {"error": "Unknown API route."})

    def do_POST(self):
        self.send_response(405)
        self.send_header("Allow", "GET")
        self.end_headers()


def main():
    port = int(os.getenv("API_PORT", "8765"))
    server = ThreadingHTTPServer(("127.0.0.1", port), DashboardHandler)
    server.daemon_threads = True
    print(f"Option Trade Analyzer Python data service running on 127.0.0.1:{port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("Stopping dashboard server...", flush=True)
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
