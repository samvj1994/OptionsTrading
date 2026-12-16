"""Python-only Streamlit interface for the Option Trade Analyzer."""

from __future__ import annotations

import json
import math
import os
import sqlite3
import ssl
from html import escape
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import streamlit as st
import certifi


ROOT = Path(__file__).resolve().parent


def load_dotenv() -> None:
    """Load simple KEY=value settings from .env without overriding the shell."""
    env_file = ROOT / ".env"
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
API_URL = os.getenv("DASHBOARD_API_URL", "http://127.0.0.1:8765")
PREVIEW = os.getenv("DASHBOARD_TEST_PREVIEW") == "1"
DB_PATH = ROOT / ".dashboard_data" / "journal.sqlite3"
INDIA_TZ = ZoneInfo("Asia/Kolkata")
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
st.set_page_config(page_title="Option Trade Analyzer", page_icon="📈", layout="wide")

# Keep the interface native to Streamlit/Python while giving it a compact
# workstation layout. CSS is presentation only; market and preview logic below
# remains unchanged.
st.markdown("""
<style>
:root { color-scheme: light; }
.stApp { background: #f4f7fb; color: #172334; }
[data-testid="stHeader"] { background: rgba(255,255,255,.92); }
[data-testid="stAppViewContainer"] > .main .block-container { max-width: 1700px; padding: .8rem 1.25rem 1.5rem; }
html, body, [class*="css"] { font-family: 'Manrope', sans-serif; }
h1, h2, h3, h4 { color: #172334 !important; letter-spacing: -.035em; }
h1 { font-size: 1.75rem !important; margin: 0 !important; }
h2 { font-size: 1.3rem !important; }
h3 { font-size: 1.05rem !important; }
p, label, [data-testid="stCaptionContainer"] { color: #65758a; }
code, .mono { font-family: 'DM Mono', monospace; }
[data-testid="stMetric"] { background: #ffffff; border: 1px solid #d9e1ea; border-radius: 9px; padding: 8px 11px; min-height: 70px; box-shadow: 0 2px 8px rgba(31,48,71,.04); }
[data-testid="stMetricLabel"] { color: #65758a !important; font-size: .65rem; letter-spacing: .08em; text-transform: uppercase; }
[data-testid="stMetricValue"] { color: #172334 !important; font-family: 'DM Mono',monospace; font-size: 1.05rem !important; }
[data-testid="stMetricDelta"] { font-family: 'DM Mono',monospace; }
[data-testid="stTabs"] [role="tablist"] { display:flex; gap:12px; border:0; padding:0; margin:4px 0 12px; background:transparent; }
[data-testid="stTabs"] button[role="tab"] { flex:1; justify-content:center; color:#65758a; border:1px solid #d9e1ea; border-radius:11px; min-height:48px; padding:.72rem 1.1rem; background:#ffffff; box-shadow:0 2px 8px rgba(31,48,71,.04); transition:border-color .15s ease,background .15s ease,color .15s ease,transform .15s ease; }
[data-testid="stTabs"] button[role="tab"]:hover { color:#172334; border-color:#9fb0c3; background:#f8fafc; }
[data-testid="stTabs"] button[role="tab"][aria-selected="true"] { color:#0b766e; border:1px solid #1aa398; background:#e8f7f4; box-shadow:inset 0 0 0 1px rgba(26,163,152,.08),0 4px 14px rgba(31,48,71,.08); }
[data-testid="stVerticalBlockBorderWrapper"] { background: #ffffff; border: 1px solid #d9e1ea !important; border-radius: 12px !important; box-shadow: 0 3px 12px rgba(31,48,71,.045); }
[data-testid="stExpander"] { border: 1px solid #d9e1ea; border-radius: 9px; background: #ffffff; }
[data-testid="stButton"] button, [data-testid="stLinkButton"] a { border: 1px solid #168f86; border-radius: 7px; background: #e8f7f4; color: #0b766e; font-weight: 700; }
[data-testid="stButton"] button:hover, [data-testid="stLinkButton"] a:hover { border-color: #0b766e; color: #075d57; background:#d9f2ee; }
[data-testid="stSelectbox"] div[data-baseweb="select"] > div { background: #ffffff; border-color: #c7d3df; }
[data-testid="stProgress"] > div > div { background: #168f86; }
[data-testid="stAlert"] { border-radius: 8px; }
.terminal-header { display:flex; align-items:center; justify-content:space-between; gap:18px; padding:14px 18px; margin:2px 0 14px; background:#ffffff; border:1px solid #d9e1ea; border-radius:12px; box-shadow:0 8px 24px rgba(31,48,71,.08); }
.terminal-brand { display:flex; align-items:center; gap:13px; }
.brand-mark { display:grid; place-items:center; width:38px; height:38px; border-radius:10px; color:#0b766e; font-size:20px; background:#e8f7f4; border:1px solid #9bdcd5; }
.terminal-title { color:#172334; font-size:1.03rem; font-weight:800; letter-spacing:-.03em; }
.terminal-subtitle { color:#65758a; font-size:.72rem; margin-top:2px; letter-spacing:.04em; }
.terminal-status { display:flex; align-items:center; gap:8px; color:#65758a; font-family:'DM Mono',monospace; font-size:.72rem; }
.refresh-strip { display:flex; align-items:center; justify-content:space-between; gap:12px; padding:8px 12px; margin:-5px 0 12px; color:#65758a; background:#ffffff; border:1px solid #d9e1ea; border-radius:9px; font-size:.72rem; }
.refresh-strip strong { color:#172334; font-weight:700; }
.status-dot { width:8px; height:8px; border-radius:50%; background:#e3a51a; box-shadow:0 0 12px rgba(227,165,26,.45); }
.status-pill { padding:6px 9px; border:1px solid #c7d3df; background:#f4f7fb; border-radius:20px; }
.section-kicker { color:#0b766e; font-family:'DM Mono',monospace; font-size:.68rem; letter-spacing:.13em; text-transform:uppercase; margin:0 0 5px; }
.decision-line { color:#172334; font-size:.78rem; line-height:1.35; margin:.2rem 0 .35rem; }
.why-line { color:#65758a; font-size:.72rem; line-height:1.35; margin:0 0 .25rem; }
.annotation-summary { color:#516276; font-size:.72rem; line-height:1.45; padding:8px 10px; margin:8px 0; border:1px solid #d9e1ea; border-radius:8px; background:#f8fafc; }
.index-meta { color:#65758a; font-size:.72rem; margin:.1rem 0 .45rem; }
.desk-strip { display:flex; align-items:center; justify-content:space-between; gap:8px; padding:8px 10px; margin:2px 0 10px; border:1px solid #d9e1ea; border-radius:8px; background:#f8fafc; font-size:.72rem; }
.sentiment { font-weight:800; letter-spacing:.02em; }
.sentiment-positive { color:#0a8f63; }
.sentiment-negative { color:#d14343; }
.sentiment-neutral { color:#9a6b00; }
.checklist { color:#65758a; font-size:.69rem; line-height:1.45; }
[data-testid="stDataFrame"] { border:1px solid #d9e1ea; border-radius:8px; }
[data-testid="stVerticalBlockBorderWrapper"] [data-testid="stVerticalBlock"] { gap:.55rem; }
@media(max-width:760px) { [data-testid="stAppViewContainer"] > .main .block-container { padding:1rem .8rem 2rem; } .terminal-header { align-items:flex-start; flex-direction:column; } }
</style>
""", unsafe_allow_html=True)


def api(path: str, params: dict | None = None) -> dict:
    query = urllib.parse.urlencode(params or {})
    request = urllib.request.Request(f"{API_URL}{path}?{query}", headers={"Cache-Control": "no-cache"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read().decode("utf-8")).get("error", str(exc))
        except (ValueError, AttributeError):
            detail = str(exc)
        raise RuntimeError(detail) from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise RuntimeError(f"Python data service is unavailable at {API_URL}. Restart the dashboard.") from exc
    if not isinstance(payload, dict):
        raise RuntimeError("The data service returned an invalid response.")
    return payload


def fmt(value, decimals=2):
    if value is None:
        return "—"
    try:
        return f"{float(value):,.{decimals}f}"
    except (TypeError, ValueError):
        return str(value)


def expiry_days(expiry):
    try:
        return max(0, (date.fromisoformat(str(expiry)[:10]) - datetime.now(INDIA_TZ).date()).days)
    except (ValueError, TypeError):
        return None


def format_ist(value):
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(INDIA_TZ).strftime("%d %b %H:%M IST")
    except (ValueError, TypeError):
        return "—"


def market_sentiment(regime, momentum, supertrend):
    """Return a compact, directional colour cue without implying a trade signal."""
    text = f"{regime} {momentum} {supertrend}".lower()
    bullish = "bull" in text
    bearish = "bear" in text
    if bullish and not bearish:
        return "▲ Positive bias", "positive"
    if bearish and not bullish:
        return "▼ Negative bias", "negative"
    return "● Balanced / wait", "neutral"


def session_phase(now=None):
    now = now or datetime.now(INDIA_TZ)
    minutes = now.hour * 60 + now.minute
    if minutes < 9 * 60 + 15:
        return "Pre-open", "Prepare levels · no live session"
    if minutes < 10 * 60 + 30:
        return "Opening range", "Let the first 15m structure form"
    if minutes < 13 * 60 + 30:
        return "Mid-session", "Prioritise clean setups and liquidity"
    if minutes < 15 * 60 + 30:
        return "Closing session", "Manage risk · avoid late chasing"
    return "Post-market", "Review fills and journal the session"


def candle_rows(candles):
    return [{"Time": format_ist(item.get("time")), "Open": fmt(item.get("open")),
             "High": fmt(item.get("high")), "Low": fmt(item.get("low")),
             "Close": fmt(item.get("close")), "Volume": fmt(item.get("volume"), 0)} for item in candles]


def journal_connection():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DB_PATH)
    connection.execute("""CREATE TABLE IF NOT EXISTS reviews (
        cycle_key TEXT PRIMARY KEY, setup TEXT, trigger TEXT, entry_emotion TEXT,
        exit_emotion TEXT, exit_reason TEXT, mistake TEXT, followed_plan INTEGER,
        stop REAL, target REAL, max_loss REAL, lesson TEXT, updated_at TEXT)""")
    connection.execute("CREATE TABLE IF NOT EXISTS charges (session_date TEXT PRIMARY KEY, amount REAL NOT NULL)")
    connection.execute("""CREATE TABLE IF NOT EXISTS closed_trades (
        cycle_key TEXT PRIMARY KEY, session_date TEXT NOT NULL, symbol TEXT NOT NULL, side TEXT,
        quantity REAL, entry_price REAL, exit_price REAL, realized_pnl REAL,
        entry_time TEXT, exit_time TEXT, captured_at TEXT NOT NULL)""")
    connection.execute("""CREATE TABLE IF NOT EXISTS strategy_signals (
        signal_key TEXT PRIMARY KEY, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        symbol TEXT NOT NULL, option_side TEXT NOT NULL, strike REAL, contract TEXT,
        structure TEXT, confidence TEXT, score REAL, trigger_low REAL, trigger_high REAL,
        projected_entry REAL, stop_price REAL, target_price REAL, entry_price REAL,
        triggered_at TEXT, exit_price REAL, exit_time TEXT, exit_reason TEXT,
        status TEXT NOT NULL, max_price REAL, min_price REAL, last_option_price REAL,
        last_spot REAL, preview INTEGER NOT NULL DEFAULT 0)""")
    return connection


def strategy_signal_key(symbol, option_side, candidate, setup):
    contract = candidate.get("tradingSymbol") or candidate.get("strike") or "unknown"
    levels = (setup.get("optionEntry"), setup.get("optionStopLoss"), setup.get("optionTarget1"))
    return "|".join(str(value) for value in (symbol, option_side, contract, *levels))


def send_telegram_signal(signal, spot, option_price, now):
    """Send one newly recorded signal to Telegram when configured."""
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return "Telegram is not configured; add TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID to .env."
    message = "\n".join([
        f"🚨 BUY {signal['symbol']} {fmt(signal.get('strike'), 0)} {signal['optionSide']}",
        f"Entry: ₹{fmt(signal.get('projectedEntry'))}",
        f"Target: ₹{fmt(signal.get('targetPrice'))}",
        f"SL: ₹{fmt(signal.get('stopPrice'))}",
        f"R:R: {fmt(signal.get('riskReward'), 2)}",
    ])
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
        data=urllib.parse.urlencode({
            "chat_id": TELEGRAM_CHAT_ID,
            "text": message,
            "disable_web_page_preview": "true",
        }).encode("utf-8"),
        method="POST",
    )
    try:
        context = ssl.create_default_context(cafile=certifi.where())
        with urllib.request.urlopen(request, timeout=10, context=context) as response:
            result = json.loads(response.read().decode("utf-8"))
        if not result.get("ok"):
            return str(result.get("description") or "Telegram rejected the message.")
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, ValueError) as exc:
        return f"Telegram notification failed: {exc}"
    return None


def record_strategy_signal(signal, spot, option_price, now):
    """Persist a setup and advance its state from current premium snapshots."""
    key = signal["signalKey"]
    now_text = now.isoformat()
    is_new = False
    with journal_connection() as connection:
        existing = connection.execute("SELECT * FROM strategy_signals WHERE signal_key=?", (key,)).fetchone()
        if not existing:
            is_new = True
            connection.execute("""INSERT INTO strategy_signals
                (signal_key,created_at,updated_at,symbol,option_side,strike,contract,structure,confidence,score,
                 trigger_low,trigger_high,projected_entry,stop_price,target_price,status,last_option_price,last_spot,preview)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (key, now_text, now_text, signal["symbol"], signal["optionSide"], signal.get("strike"), signal.get("contract"),
                 signal.get("structure"), signal.get("confidence"), signal.get("score"), signal["triggerLow"], signal["triggerHigh"],
                 signal.get("projectedEntry"), signal["stopPrice"], signal["targetPrice"], "ARMED", option_price, spot, 0))
            existing = connection.execute("SELECT * FROM strategy_signals WHERE signal_key=?", (key,)).fetchone()
        row = dict(zip([item[1] for item in connection.execute("PRAGMA table_info(strategy_signals)").fetchall()], existing))
        status = row["status"]
        entry_price = row["entry_price"]
        exit_price = row["exit_price"]
        exit_reason = row["exit_reason"]
        triggered_at = row["triggered_at"]
        if status == "ARMED" and signal["triggerLow"] <= spot <= signal["triggerHigh"] and option_price is not None:
            status, entry_price, triggered_at = "OPEN", option_price, now_text
        if status == "OPEN" and option_price is not None:
            if option_price <= row["stop_price"]:
                status, exit_price, exit_reason = "LOSS", option_price, "Option premium hit stop-loss"
            elif option_price >= row["target_price"]:
                status, exit_price, exit_reason = "WIN", option_price, "Option premium hit target"
            else:
                market_minutes = now.hour * 60 + now.minute
                session_rollover = str(row["created_at"])[:10] != now.date().isoformat()
                if market_minutes >= 15 * 60 + 20 or session_rollover:
                    status, exit_price, exit_reason = "TIME_EXIT", option_price, "Session risk exit at 15:20"
        elif status == "ARMED" and str(row["created_at"])[:10] != now.date().isoformat():
            status, exit_price, exit_reason = "EXPIRED", option_price, "Trigger was not reached during the session"
        max_price = max(float(row["max_price"] or option_price or 0), float(option_price or 0)) or None
        min_price = min(float(row["min_price"] or option_price or 0), float(option_price or 0)) or None
        connection.execute("""UPDATE strategy_signals SET updated_at=?,status=?,entry_price=?,triggered_at=?,
            exit_price=?,exit_time=?,exit_reason=?,max_price=?,min_price=?,last_option_price=?,last_spot=?
            WHERE signal_key=?""", (now_text, status, entry_price, triggered_at, exit_price,
            now_text if status in ("WIN", "LOSS", "TIME_EXIT", "EXPIRED") else row["exit_time"], exit_reason, max_price, min_price,
            option_price, spot, key))
    return is_new


def strategy_signal_rows():
    with journal_connection() as connection:
        rows = connection.execute("SELECT * FROM strategy_signals WHERE preview=0 ORDER BY created_at DESC").fetchall()
        names = [item[1] for item in connection.execute("PRAGMA table_info(strategy_signals)").fetchall()]
    return [dict(zip(names, row)) for row in rows]


def get_review(key):
    with journal_connection() as connection:
        row = connection.execute("SELECT * FROM reviews WHERE cycle_key=?", (key,)).fetchone()
    if not row:
        return {}
    names = ["cycle_key", "setup", "trigger", "entry_emotion", "exit_emotion", "exit_reason",
             "mistake", "followed_plan", "stop", "target", "max_loss", "lesson", "updated_at"]
    return dict(zip(names, row))


def save_review(key, values):
    with journal_connection() as connection:
        connection.execute("""INSERT INTO reviews VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(cycle_key) DO UPDATE SET setup=excluded.setup, trigger=excluded.trigger,
            entry_emotion=excluded.entry_emotion, exit_emotion=excluded.exit_emotion,
            exit_reason=excluded.exit_reason, mistake=excluded.mistake,
            followed_plan=excluded.followed_plan, stop=excluded.stop, target=excluded.target,
            max_loss=excluded.max_loss, lesson=excluded.lesson, updated_at=excluded.updated_at""",
            (key, values["setup"], values["trigger"], values["entry_emotion"], values["exit_emotion"],
             values["exit_reason"], values["mistake"], values["followed_plan"], values["stop"],
             values["target"], values["max_loss"], values["lesson"], datetime.now().isoformat()))


def saved_charges(session_date):
    with journal_connection() as connection:
        row = connection.execute("SELECT amount FROM charges WHERE session_date=?", (session_date,)).fetchone()
    return float(row[0]) if row else 0.0


def has_saved_charges(session_date):
    with journal_connection() as connection:
        row = connection.execute("SELECT 1 FROM charges WHERE session_date=?", (session_date,)).fetchone()
    return row is not None


def store_charges(session_date, amount):
    with journal_connection() as connection:
        connection.execute("INSERT INTO charges VALUES (?, ?) ON CONFLICT(session_date) DO UPDATE SET amount=excluded.amount",
                           (session_date, amount))


def session_date_from_timestamp(value):
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(INDIA_TZ).date().isoformat()
    except (ValueError, TypeError):
        return None


def archive_closed_cycles(cycles):
    if not cycles:
        return
    captured_at = datetime.now(INDIA_TZ).isoformat()
    with journal_connection() as connection:
        for cycle in cycles:
            session_date = session_date_from_timestamp(cycle.get("exitTime"))
            if not session_date or not cycle.get("symbol"):
                continue
            connection.execute("""INSERT INTO closed_trades VALUES (?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(cycle_key) DO UPDATE SET quantity=excluded.quantity,
                entry_price=excluded.entry_price, exit_price=excluded.exit_price,
                realized_pnl=excluded.realized_pnl, entry_time=excluded.entry_time,
                exit_time=excluded.exit_time, captured_at=excluded.captured_at""",
                (journal_key(cycle), session_date, cycle.get("symbol"), cycle.get("side"),
                 cycle.get("quantity"), cycle.get("entryPrice"), cycle.get("exitPrice"),
                 cycle.get("realizedPnl"), cycle.get("entryTime"), cycle.get("exitTime"), captured_at))


def load_closed_cycles(start_date, end_date):
    with journal_connection() as connection:
        rows = connection.execute("""SELECT t.cycle_key,t.session_date,t.symbol,t.side,t.quantity,
            t.entry_price,t.exit_price,t.realized_pnl,t.entry_time,t.exit_time,
            r.setup,r.trigger,r.entry_emotion,r.exit_emotion,r.exit_reason,r.mistake,
            r.followed_plan,r.lesson,r.updated_at
            FROM closed_trades t LEFT JOIN reviews r ON r.cycle_key=t.cycle_key
            WHERE t.session_date BETWEEN ? AND ? ORDER BY t.exit_time""", (start_date, end_date)).fetchall()
    names = ["cycle_key","sessionDate","symbol","side","quantity","entryPrice","exitPrice","realizedPnl",
             "entryTime","exitTime","setup","trigger","entry_emotion","exit_emotion","exit_reason","mistake",
             "followed_plan","lesson","reviewUpdatedAt"]
    return [dict(zip(names, row)) for row in rows]


def saved_charge_total(start_date, end_date):
    with journal_connection() as connection:
        row = connection.execute("SELECT COALESCE(SUM(amount),0) FROM charges WHERE session_date BETWEEN ? AND ?",
                                 (start_date, end_date)).fetchone()
    return float(row[0] or 0)


def market_context(analysis):
    indicators = analysis.get("indicators", {})
    def alignment(name):
        data = indicators.get(name, {})
        fast, slow = data.get("ema20"), data.get("ema50")
        if fast is None or slow is None:
            return "—"
        return "Bullish" if fast > slow else "Bearish" if fast < slow else "Flat"
    five, fifteen = indicators.get("fiveMinute", {}), indicators.get("fifteenMinute", {})
    supertrend = analysis.get("supertrend", {})
    return {
        "Regime": analysis.get("regime", "uncertain"),
        "EMA 5m / 15m": f"{alignment('fiveMinute')} / {alignment('fifteenMinute')}",
        "RSI 5m / 15m": f"{fmt(five.get('rsi14'))} / {fmt(fifteen.get('rsi14'))}",
        "Supertrend": supertrend.get("direction", "—"),
        "PCR": fmt(analysis.get("pcr")),
        "15m index change": f"{fmt(analysis.get('spotChange'))} pts",
    }


def render_candidate(candidate, option_side, preview, strike_range, symbol, expiry):
    candidate = candidate or {}
    status = str(candidate.get("status", "WAIT / NO TRADE"))
    strike = candidate.get("strike")
    ltp = f"₹{fmt(candidate.get('ltp'))}" if candidate.get("ltp") is not None else "—"
    oi_change = candidate.get("oiChange")
    premium_change = candidate.get("premiumChangePercent")
    iv = candidate.get("iv")
    with st.container(border=True):
        st.markdown(f"**{option_side} · {status}**")
        first, second = st.columns(2)
        first.metric("Candidate strike · LTP", f"{fmt(strike, 0)} · {ltp}" if strike else "Unavailable")
        second.metric("Open interest", fmt(candidate.get("oi"), 0))
        if preview:
            st.caption(f"Preview only · Δ {fmt(candidate.get('delta'))} · IV {fmt(iv)}% · volume {fmt(candidate.get('volume'), 0)}")
        elif status.upper().startswith("WAIT") or "NO TRADE" in status.upper():
            reasons = candidate.get("rejections") or []
            # The full gate list stays in the backend; show the first actionable
            # blocker so the user can scan both index cards without scrolling.
            why = str(reasons[0]) if reasons else str(candidate.get("reason") or "Required checks are not confirmed.")
            if len(why) > 112:
                why = why[:109].rstrip() + "…"
            st.markdown(f'<div class="decision-line">⏸ <b>Screen status:</b> wait; recheck on the next 5-minute refresh.</div><div class="why-line"><b>Blocking check:</b> {escape(why)}</div>', unsafe_allow_html=True)
        else:
            st.markdown('<div class="decision-line">✓ <b>Screen status:</b> leading scan candidate</div>', unsafe_allow_html=True)
        premium_text = f"{float(premium_change):+,.2f}%" if isinstance(premium_change, (int, float)) else "—"
        oi_text = f"{float(oi_change):+,.0f}" if isinstance(oi_change, (int, float)) else "—"
        oi_change_percent = candidate.get("oiChangePercent")
        oi_pct_text = f" ({float(oi_change_percent):+,.2f}%)" if isinstance(oi_change_percent, (int, float)) else ""
        spread = candidate.get("bidAskSpreadPercent")
        spread_text = f"{fmt(spread)}% spread" if isinstance(spread, (int, float)) else "spread n/a"
        st.caption(f"5m premium {premium_text} · 5m OI {oi_text}{oi_pct_text} · IV {fmt(iv)}% · Δ {fmt(candidate.get('delta'))} · volume {fmt(candidate.get('volume'), 0)} · {spread_text}")
    if strike and not preview:
        query = urllib.parse.quote(f"{symbol} {expiry} {strike} {option_side}")
        st.link_button("Open SAHI", "https://sahi.com")


def render_smc_panel(smc, preview, symbol):
    """Render a compact structure map; option risk is kept in Trade Setups."""
    st.caption("Structure map from completed 5-minute candles · use Trade Setups for option-premium risk levels")
    if not smc or smc.get("status") != "ok":
        st.info(f"SMC is waiting for more completed candles ({smc.get('candles', 0) if smc else 0} received).")
        return
    structure = str(smc.get("structure", "unknown")).upper()
    protected = smc.get("protected") or {}
    mtf = smc.get("multiTimeframe") or {}
    latest_bos, latest_choch = smc.get("latestBOS"), smc.get("latestCHoCH")
    metric_cols = st.columns(5)
    metric_cols[0].metric("Structure", structure)
    metric_cols[1].metric("Protected high", fmt((protected.get("high") or {}).get("price")))
    metric_cols[2].metric("Protected low", fmt((protected.get("low") or {}).get("price")))
    metric_cols[3].metric("HTF bias", str(mtf.get("higherBias", "—")).upper())
    metric_cols[4].metric("Alignment", f"{mtf.get('alignmentScore', 0)}/100")
    latest_event = latest_bos or latest_choch
    event_text = f"{latest_event.get('type')} {latest_event.get('direction', '').upper()} @ {fmt(latest_event.get('level'))}" if latest_event else "No confirmed break"
    st.markdown(f'<div class="annotation-summary"><b>Latest structure event:</b> {escape(event_text)} · <b>Dealing zone:</b> {escape(str((smc.get("dealingRange") or {}).get("zone", "—")).upper())}</div>', unsafe_allow_html=True)

    layer = st.selectbox(
        "Inspect annotation",
        ["Structure sequence", "BOS / CHoCH", "Liquidity", "FVG", "Order blocks"],
        key=f"smc_layer_{symbol}",
    )
    if layer == "Structure sequence":
        swings = smc.get("majorSwings") or smc.get("swings") or []
        if swings:
            st.dataframe([{"Label": item.get("label", "—"), "Price": fmt(item.get("price")), "Time": format_ist(item.get("timestamp")), "Strength": item.get("strength", "—")} for item in swings[-6:]], hide_index=True, width="stretch")
        else:
            st.caption("No confirmed swing sequence yet.")
    elif layer == "BOS / CHoCH":
        events = smc.get("events", [])[-6:]
        st.dataframe([{"Event": item.get("type", "—"), "Direction": str(item.get("direction", "—")).upper(), "Level": fmt(item.get("level")), "Time": format_ist(item.get("timestamp"))} for item in events], hide_index=True, width="stretch") if events else st.caption("No confirmed BOS or CHoCH yet.")
    elif layer == "Liquidity":
        levels = smc.get("liquidity", [])[-6:]
        st.dataframe([{"Pool": item.get("side", "—"), "Level": fmt(item.get("price")), "Touches": item.get("touches", "—"), "Status": item.get("inducementStatus", "—"), "Swept": "Yes" if item.get("swept") else "No"} for item in levels], hide_index=True, width="stretch") if levels else st.caption("No confirmed liquidity pool yet.")
    elif layer == "FVG":
        zones = smc.get("fvg", [])[-6:]
        st.dataframe([{"FVG": str(item.get("direction", "—")).upper(), "Zone": f"{fmt(item.get('lower'))}–{fmt(item.get('upper'))}", "Mitigation": f"{fmt(item.get('mitigationPercent'), 0)}%", "Status": "Filled" if item.get("filled") else "Unfilled"} for item in zones], hide_index=True, width="stretch") if zones else st.caption("No active fair-value gap detected.")
    else:
        blocks = smc.get("orderBlocks", [])[-6:]
        st.dataframe([{"OB": str(item.get("direction", "—")).upper(), "Zone": f"{fmt(item.get('lower'))}–{fmt(item.get('upper'))}", "Retests": item.get("retests", "—"), "Status": "Invalidated" if item.get("invalidated") else "Mitigated" if item.get("mitigated") else "Active"} for item in blocks], hide_index=True, width="stretch") if blocks else st.caption("No active order block detected.")
    dealing = smc.get("dealingRange")
    if dealing:
        st.caption(f"Dealing range {dealing['low']:.2f}–{dealing['high']:.2f} · equilibrium {dealing['equilibrium']:.2f} · {dealing['zone'].upper()}")
    setups = smc.get("setups", [])
    if setups:
        setup = setups[0]
        st.success(f"{setup['direction'].upper()} continuation · structure score {setup['score']}/100 · {setup['confidence'].title()}")
        st.caption("The actionable option entry, premium stop-loss, and premium target are shown in the Trade Setups tab.")
    else:
        st.caption("No complete structure setup: required break, liquidity, zone, or risk conditions are missing.")
    if preview:
        st.caption("Synthetic preview only; these are not live levels or trading signals.")
    else:
        st.caption("Research context only—not a probability of winning or an instruction to trade.")


@st.fragment(run_every="5m")
def market_panel():
    holidays = st.session_state.get("holidays", {})
    with st.spinner("Loading market data…"):
        try:
            payload = api("/api/oi", {f"expiry_{symbol}": st.session_state.get(f"expiry_{symbol}", "")
                                       for symbol in ("NIFTY", "SENSEX") if st.session_state.get(f"expiry_{symbol}")})
        except RuntimeError as exc:
            st.session_state["market_refresh_status"] = {
                "updated": "unavailable · check that the Python data service is running",
                "source": "SYNTHETIC PREVIEW" if PREVIEW else "SAHI DATA",
            }
            st.error(str(exc))
            if PREVIEW:
                st.warning("Synthetic preview mode is enabled. Restart with `--preview` to view example values.")
            return
    preview = payload.get("testPreview") is True and payload.get("source") == "test-preview"
    if payload.get("source") != "sahi" and not preview:
        st.error("Unexpected feed source. Only SAHI data or explicit synthetic preview is accepted.")
        return
    updated = payload.get("lastUpdated")
    try:
        updated = datetime.fromisoformat(updated.replace("Z", "+00:00")).astimezone(INDIA_TZ).strftime("%H:%M:%S IST") if updated else None
    except (ValueError, TypeError):
        updated = None
    updated = updated or datetime.now(INDIA_TZ).strftime("%H:%M:%S IST")
    st.session_state["market_refresh_status"] = {
        "updated": updated,
        "source": "SYNTHETIC SAMPLE DATA · not live market data" if preview else "SAHI LIVE DATA",
    }
    change_data = payload.get("oiChange") or {}
    if not preview and not change_data.get("referenceTime"):
        st.caption(f"Collecting OI snapshots. First 5-minute comparison becomes available at {change_data.get('availableAt') or 'approximately 5 minutes after startup'}.")
    symbol_items = {item.get("symbol"): item for item in payload.get("symbols", [])}
    comparisons = {item.get("symbol"): item for item in change_data.get("symbols", [])}
    index_columns = st.columns(2, gap="medium")
    for index_column, symbol in zip(index_columns, ("NIFTY", "SENSEX")):
        market = symbol_items.get(symbol, {})
        comparison = comparisons.get(symbol, {})
        analysis = comparison.get("tradeAnalysis", {})
        expiry_options = market.get("availableExpiries", [])
        selected = payload.get("selectedExpiries", {}).get(symbol) or market.get("expiryDate") or market.get("expiry")
        default_index = 0
        if expiry_options:
            try:
                default_index = expiry_options.index(selected)
            except ValueError:
                default_index = 0
        with index_column:
            with st.container(border=True):
                title_col, expiry_col = st.columns([1, 1.4])
                title_col.subheader(symbol)
                if expiry_options:
                    selected = expiry_col.selectbox("Expiry", expiry_options, index=default_index, key=f"expiry_{symbol}")
                else:
                    expiry_col.caption(f"Expiry {selected or '—'}")
                dte = expiry_days(selected)
                st.caption(f"Time to expiry: {dte} trading-calendar day{'s' if dte != 1 else ''}" if dte is not None else "Time to expiry: preview contract")
                spot, move_col = st.columns(2)
                spot.metric("Spot", f"₹{fmt(market.get('spotPrice'))}")
                move = analysis.get("spotChange")
                move_col.metric("5m move", f"{float(move):+,.2f} pts" if isinstance(move, (int, float)) else "—")
                phase, phase_hint = session_phase()
                indicators = analysis.get("indicators", {})
                five_minute = indicators.get("fiveMinute", {})
                fifteen_minute = indicators.get("fifteenMinute", {})
                rsi_five, rsi_fifteen = st.columns(2)
                rsi_five.metric("RSI 14 · 5m", fmt(five_minute.get("rsi14")))
                rsi_fifteen.metric("RSI 14 · 15m", fmt(fifteen_minute.get("rsi14")))
                structure = analysis.get("trendStructure") or {}
                regime = str(analysis.get("regime", "uncertain")).replace("_", " ").title()
                supertrend = str(analysis.get("supertrend", {}).get("direction", "—")).replace("_", " ").title()
                rsi_value = five_minute.get("rsi14")
                momentum = "Strong" if isinstance(rsi_value, (int, float)) and rsi_value >= 60 else "Weak" if isinstance(rsi_value, (int, float)) and rsi_value <= 40 else "Balanced" if isinstance(rsi_value, (int, float)) else "Unavailable"
                sentiment, sentiment_tone = market_sentiment(regime, momentum, supertrend)
                sentiment_class = f"sentiment-{sentiment_tone}"
                st.markdown(
                    f'<div class="desk-strip"><span class="sentiment {sentiment_class}">{sentiment}</span>'
                    f'<span>Session: <b>{escape(phase)}</b> · {escape(phase_hint)}</span></div>',
                    unsafe_allow_html=True,
                )
                with st.container(border=True):
                    st.caption("OPTION CONTEXT · DECISION FILTER")
                    headline = escape(str(structure.get("headline") or "Trend context unavailable"))
                    detail = escape(str(structure.get("detail") or "Waiting for enough candles and prior-session levels."))
                    st.markdown(f'<div class="decision-line"><b>{headline}</b></div><div class="why-line">{detail}</div>', unsafe_allow_html=True)
                    trend_columns = st.columns(4)
                    trend_columns[0].metric("Bias", regime)
                    trend_columns[1].metric("Supertrend", supertrend)
                    trend_columns[2].metric("Momentum", momentum)
                    trend_columns[3].metric("Nearest zone", structure.get("nearbyLevel", "—"))
                with st.expander("Research detail · SMC / structure", expanded=False):
                    render_smc_panel(analysis.get("smc", {}), preview, symbol)
                call, put = comparison.get("call", {}), comparison.get("put", {})
                st.caption("OPTION QUALITY · highest-ranked contracts near the underlying")
                oi_left, oi_right = st.columns(2)
                oi_left.metric("CE 5m OI change", f"{call.get('change'):+,.0f}" if isinstance(call.get('change'), (int, float)) else "Collecting")
                oi_right.metric("PE 5m OI change", f"{put.get('change'):+,.0f}" if isinstance(put.get('change'), (int, float)) else "Collecting")
                call_col, put_col = st.columns(2, gap="small")
                with call_col:
                    render_candidate(analysis.get("call"), "CE", preview, market.get("strikeRangePoints"), symbol, selected)
                with put_col:
                    render_candidate(analysis.get("put"), "PE", preview, market.get("strikeRangePoints"), symbol, selected)


@st.fragment(run_every="5m")
def candles_panel():
    with st.spinner("Loading completed 5-minute candles…"):
        try:
            payload = api("/api/candles")
        except RuntimeError as exc:
            st.error(str(exc))
            return
    preview = payload.get("testPreview") is True and payload.get("source") == "test-preview"
    source = "Synthetic sample candles · not live market data" if preview else "SAHI live completed candles"
    st.caption(f"{source} · Only completed 5-minute bars are shown; the currently forming bar is excluded.")
    for item in payload.get("symbols", []):
        symbol = item.get("symbol", "Index")
        candles = item.get("candles") or []
        with st.container(border=True):
            st.subheader(symbol)
            if not candles:
                st.info("No completed candles are available for today's session yet.")
                continue
            latest = candles[-1]
            latest_col, range_col, volume_col = st.columns(3)
            latest_col.metric("Latest close", f"₹{fmt(latest.get('close'))}")
            range_col.metric("Latest bar range", f"₹{fmt((latest.get('high') or 0) - (latest.get('low') or 0))}")
            volume_col.metric("Completed bars", len(candles))
            st.dataframe(candle_rows(candles), width="stretch", hide_index=True)
            if preview:
                st.caption("Preview values are for interface testing only.")


@st.fragment(run_every="5m")
def trade_setups_panel():
    """Show the confirmed HH/HL/LH/LL setup scan without raw candle tables."""
    with st.spinner("Loading structure-based trade setups…"):
        try:
            payload = api("/api/oi", {f"expiry_{symbol}": st.session_state.get(f"expiry_{symbol}", "")
                                       for symbol in ("NIFTY", "SENSEX") if st.session_state.get(f"expiry_{symbol}")})
        except RuntimeError as exc:
            st.error(str(exc))
            return
    preview = payload.get("testPreview") is True and payload.get("source") == "test-preview"
    comparisons = {item.get("symbol"): item for item in (payload.get("oiChange") or {}).get("symbols", [])}
    st.caption("Pro scalping mode · underlying trigger first, liquid near-ATM option, 2 fast confirmations, and minimum 1.5R projected reward")
    if preview:
        st.warning("Synthetic preview mode · setup values are examples, not live signals.")
    risk_budget = st.number_input("Max planned loss per trade (₹)", min_value=0.0, value=2000.0, step=500.0,
                                  help="Position sizing only; the dashboard never places orders.", key="strategy_risk_budget")

    for symbol in ("NIFTY", "SENSEX"):
        comparison = comparisons.get(symbol, {})
        analysis = comparison.get("tradeAnalysis") or {}
        smc = analysis.get("smc") or {}
        structure = str(smc.get("structure", "unknown")).upper()
        major_swings = smc.get("majorSwings") or []
        sequence = " → ".join(item.get("label", "—") for item in major_swings[-6:]) or "Not enough confirmed swings"
        latest_bos = smc.get("latestBOS") or {}
        setups = smc.get("setups") or []
        setup = setups[0] if setups else None
        bullish = str(smc.get("structure", "")) == "bullish"
        bearish = str(smc.get("structure", "")) == "bearish"
        option_side = "call" if bullish else "put" if bearish else None
        option = analysis.get(option_side) if option_side else None
        option_name = "CE" if bullish else "PE" if bearish else "—"
        option_status = str((option or {}).get("status", "WAIT / NO TRADE"))

        with st.container(border=True):
            option_rr_valid = bool(setup and setup.get("optionRiskRewardValid") is True)
            if setup and option and not option_status.upper().startswith("WAIT") and option_rr_valid:
                if not preview and setup.get("optionStopLoss") is not None and setup.get("optionTarget1") is not None:
                    signal = {
                        "signalKey": strategy_signal_key(symbol, option_name, option, setup),
                        "symbol": symbol, "optionSide": option_name, "strike": option.get("strike"),
                        "contract": option.get("tradingSymbol"), "structure": structure,
                        "confidence": setup.get("confidence"), "score": setup.get("score"),
                        "riskReward": setup.get("optionRiskReward"),
                        "triggerLow": min(setup["entryZone"]), "triggerHigh": max(setup["entryZone"]),
                        "projectedEntry": setup.get("optionEntry"), "stopPrice": setup.get("optionStopLoss"),
                        "targetPrice": setup.get("optionTarget1"),
                    }
                    signal_time = datetime.now(INDIA_TZ)
                    is_new_signal = record_strategy_signal(signal, analysis.get("spotPrice"), option.get("ltp"), signal_time)
                    if is_new_signal:
                        telegram_error = send_telegram_signal(signal, analysis.get("spotPrice"), option.get("ltp"), signal_time)
                        if telegram_error and TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID:
                            st.warning(telegram_error)
                st.success(f"{symbol} · BUY {option_name} · {setup.get('confidence', 'confirmed').upper()} STRUCTURE SIGNAL")
                signal_cols = st.columns(5)
                option_entry_zone = setup.get("optionEntryZone") or [option.get("ltp")]
                option_entry_text = f"₹{fmt(option_entry_zone[0])}–₹{fmt(option_entry_zone[-1])}" if len(option_entry_zone) > 1 else f"₹{fmt(option_entry_zone[0])}"
                signal_cols[0].metric(f"{option_name} entry", option_entry_text)
                signal_cols[1].metric("Index trigger", f"{fmt(setup['entryZone'][0])}–{fmt(setup['entryZone'][1])}")
                signal_cols[2].metric("Option stop-loss", f"₹{fmt(setup.get('optionStopLoss'))}")
                signal_cols[3].metric("Option target", f"₹{fmt(setup.get('optionTarget1'))}")
                option_rr = setup.get("optionRiskReward")
                signal_cols[4].metric("Option R:R", f"{float(option_rr):.2f}" if isinstance(option_rr, (int, float)) else "—")
                option_entry = float(setup.get("optionEntry") or option.get("ltp") or 0)
                option_stop = float(setup.get("optionStopLoss") or 0)
                lot_size = option.get("lotSize") or (75 if symbol == "NIFTY" else 20)
                risk_per_option = max(0.0, option_entry - option_stop)
                risk_per_lot = risk_per_option * float(lot_size) if risk_per_option and lot_size else 0.0
                suggested_lots = math.floor(risk_budget / risk_per_lot) if risk_budget and risk_per_lot else 0
                sizing_cols = st.columns(4)
                sizing_cols[0].metric("Premium risk / unit", f"₹{risk_per_option:,.2f}")
                sizing_cols[1].metric("Lot size", f"{float(lot_size):,.0f}")
                sizing_cols[2].metric("Suggested lots", str(suggested_lots))
                sizing_cols[3].metric("Planned max loss", f"₹{risk_per_lot * suggested_lots:,.0f}")
                if suggested_lots == 0:
                    st.warning("Risk budget is below one lot of premium risk; do not take a partial or oversized trade.")
                st.caption(f"HH/HL or LH/LL sequence: {sequence} · Enter only after the index reaches the trigger zone, then manage the trade using option premium levels.")
                st.caption(setup.get("optionRiskMethod", "Option premium levels are unavailable until a valid delta is available."))
            elif setup:
                if option and not option_status.upper().startswith("WAIT") and not option_rr_valid:
                    rr_floor = setup.get("minimumOptionRiskReward", 1.5)
                    st.warning(f"{symbol} · WAIT · projected option R:R is below {float(rr_floor):.1f}")
                    st.caption("The underlying trigger is valid, but the option premium does not offer enough reward after the structural stop and ₹3 buffer.")
                else:
                    st.warning(f"{symbol} · WAIT · {option_name} option gates are not confirmed")
                    blockers = (option or {}).get("rejections") or []
                    detail = "; ".join(str(item) for item in blockers) if blockers else "required option-quality checks are incomplete"
                    st.caption(f"Structure setup exists ({sequence}). Option blockers: {detail}. No entry, exit, or stop-loss is suggested.")
            else:
                blockers = []
                if structure not in ("BULLISH", "BEARISH"):
                    blockers.append("structure is ranging or unavailable")
                if not latest_bos:
                    blockers.append("confirmed BOS is missing")
                if not smc.get("dealingRange"):
                    blockers.append("dealing range is unavailable")
                st.info(f"{symbol} · WAIT · no complete continuation signal")
                st.caption(f"HH/HL/LH/LL sequence: {sequence} · Blocking checks: {', '.join(blockers or ['required confluence is incomplete'])}.")

    st.caption("WAIT is the default when the structure, confluence, or option-quality gates are incomplete. This is research context, not an order instruction.")


@st.fragment(run_every="5m")
def strategy_stats_panel():
    st.subheader("Strategy tracker · forward-test evidence")
    st.caption("Signals are recorded only after the dashboard confirms structure and option-quality gates. This ledger does not place orders and is not a historical backtest.")
    rows = strategy_signal_rows()
    completed = [row for row in rows if row["status"] in ("WIN", "LOSS", "TIME_EXIT") and row.get("entry_price")]
    wins = [row for row in completed if row["status"] == "WIN"]
    losses = [row for row in completed if row["status"] == "LOSS"]
    triggered = [row for row in rows if row["status"] in ("OPEN", "WIN", "LOSS", "TIME_EXIT")]
    r_values = []
    for row in completed:
        risk = float(row["entry_price"] or 0) - float(row["stop_price"] or 0)
        pnl = float(row["exit_price"] or 0) - float(row["entry_price"] or 0)
        if risk > 0:
            r_values.append(pnl / risk)
    positive_r = sum(value for value in r_values if value > 0)
    negative_r = abs(sum(value for value in r_values if value < 0))
    metrics = st.columns(6)
    values = [str(len(rows)), str(len(triggered)), str(len(wins)), str(len(losses)),
              f"{len(wins)/len(completed)*100:.1f}%" if completed else "—",
              f"{sum(r_values)/len(r_values):.2f}R" if r_values else "—"]
    for col, label, value in zip(metrics, ["Signals logged", "Triggered", "Wins", "Losses", "Win rate", "Avg R"], values):
        col.metric(label, value)
    secondary = st.columns(4)
    secondary[0].metric("Expectancy", f"{sum(r_values)/len(r_values):.2f}R" if r_values else "—")
    secondary[1].metric("Profit factor", f"{positive_r/negative_r:.2f}" if negative_r else ("∞" if positive_r else "—"))
    secondary[2].metric("Open", str(sum(row["status"] == "OPEN" for row in rows)))
    secondary[3].metric("Armed / no trigger", str(sum(row["status"] == "ARMED" for row in rows)))
    if not rows:
        st.info("No live strategy signals have been logged yet. The tracker begins with the next confirmed setup refresh.")
        return
    log_rows = []
    for row in rows[:100]:
        risk = float(row["entry_price"] or row["projected_entry"] or 0) - float(row["stop_price"] or 0)
        r_value = None
        if row["status"] in ("WIN", "LOSS", "TIME_EXIT") and row.get("exit_price") is not None and risk > 0:
            r_value = (float(row["exit_price"]) - float(row["entry_price"])) / risk
        log_rows.append({"Created": format_ist(row["created_at"]), "Symbol": row["symbol"], "Option": row["option_side"],
                         "Strike": fmt(row["strike"], 0), "Status": row["status"], "Trigger": f"{fmt(row['trigger_low'])}–{fmt(row['trigger_high'])}",
                         "Entry ₹": fmt(row["entry_price"] or row["projected_entry"]), "SL ₹": fmt(row["stop_price"]),
                         "Target ₹": fmt(row["target_price"]), "Exit ₹": fmt(row["exit_price"]), "R": f"{r_value:.2f}" if r_value is not None else "—",
                         "Reason": row.get("exit_reason") or "Waiting for trigger / outcome"})
    st.dataframe(log_rows, hide_index=True, width="stretch")
    st.caption("Outcome tracking is snapshot-based at the 5-minute refresh cadence. A true historical option backtest requires stored historical option candles, including bid/ask and implied-volatility history.")


def upcoming_sessions(holidays, count=5):
    excluded = set(holidays.get("dates", []))
    current = datetime.now(INDIA_TZ).date()
    result = []
    for offset in range(1, 370):
        day = current + timedelta(days=offset)
        if day.weekday() < 5 and day.isoformat() not in excluded:
            result.append(day)
        if len(result) >= count:
            break
    return result


def journal_key(cycle):
    return "|".join(str(cycle.get(name, "")) for name in ("symbol", "entryTime", "exitTime", "quantity", "realizedPnl"))


def record_frame(rows):
    if not rows:
        return
    st.dataframe(rows, use_container_width=True, hide_index=True)


@st.fragment(run_every="5m")
def pnl_panel():
    st.subheader("P&L · live orders, fills and positions")
    try:
        data = api("/api/trading")
    except RuntimeError as exc:
        st.error(str(exc))
        st.caption("Check the private `.env` SAHI credentials and internet connection.")
        return
    if data.get("source") != "sahi":
        st.error("Trading data source is not SAHI.")
        return
    cycles = data.get("closedCycles", [])
    archive_closed_cycles(cycles)
    today = datetime.now(INDIA_TZ).date().isoformat()
    pnl = float(data.get("realizedPnl") or 0)
    charge_key = f"pnl_contract_charges_{today}"
    if charge_key not in st.session_state:
        st.session_state[charge_key] = saved_charges(today)
    charges = st.number_input("Actual transaction charges from today's contract note (₹)",
                              min_value=0.0, step=1.0, key=charge_key)
    if st.button("Save today's charges", key="save_today_charges"):
        store_charges(today, charges)
        st.success("Today's contract-note charges saved locally.")
    if not has_saved_charges(today):
        st.caption("Enter and save charges after the contract note arrives. Net P&L currently excludes charges.")
    wins = sum(float(c.get("realizedPnl") or 0) > 0 for c in cycles)
    losses = sum(float(c.get("realizedPnl") or 0) < 0 for c in cycles)
    gross_wins = sum(float(c.get("realizedPnl") or 0) for c in cycles if float(c.get("realizedPnl") or 0) > 0)
    gross_losses = abs(sum(float(c.get("realizedPnl") or 0) for c in cycles if float(c.get("realizedPnl") or 0) < 0))
    metrics = st.columns(6)
    values = [f"₹{pnl:,.2f}", f"₹{pnl-charges:,.2f}", str(data.get("orders", 0)),
              str(data.get("fillCount", 0)), f"{wins} / {losses}",
              f"{gross_wins/gross_losses:.2f}" if gross_losses else ("∞" if gross_wins else "—")]
    for col, label, value in zip(metrics, ["SAHI realized P&L", "Net after entered charges", "F&O orders",
                                            "Executed fills", "Wins / losses", "Profit factor"], values):
        col.metric(label, value)
    st.caption(f"Today's SAHI snapshot · {datetime.fromisoformat(data['updatedAt'].replace('Z', '+00:00')).astimezone(INDIA_TZ).strftime('%H:%M:%S IST')} · account data refreshes every 5 minutes.")
    st.caption("Order history is today's F&O activity. SAHI realized P&L is before charges; charges are entered from your contract note. This dashboard never places or changes orders.")
    st.markdown("#### Orders")
    order_rows = [{"Order ID": item.get("orderId"), "Contract": item.get("symbol"), "Side": item.get("side"),
        "Status": item.get("status"), "Type": item.get("type"), "Qty": item.get("quantity"),
        "Filled": item.get("filledQuantity"), "Avg fill ₹": item.get("averageFillPrice"),
        "Limit ₹": item.get("price"), "Time": item.get("createdAt"), "Remark": item.get("remark")}
        for item in data.get("orderDetails", [])]
    if order_rows: record_frame(order_rows)
    else: st.info("No F&O orders returned for today.")
    st.markdown("#### Executions")
    fill_rows = [{"Time": item.get("time"), "Contract": item.get("symbol"), "Side": item.get("side"),
        "Qty": item.get("quantity"), "Fill ₹": item.get("price"), "Exchange": item.get("exchange"),
        "Order ID": item.get("orderId")} for item in data.get("fills", [])]
    if fill_rows: record_frame(fill_rows)
    else: st.info("No executed F&O fills returned for today.")
    st.markdown("#### Open positions")
    position_rows = [{"Contract": item.get("symbol"), "Exchange": item.get("exchange"),
        "Product": item.get("product"), "Buy qty": item.get("creditQuantity"),
        "Avg buy ₹": item.get("creditPrice"), "Sell qty": item.get("debitQuantity"),
        "Avg sell ₹": item.get("debitPrice"), "Carry buy qty": item.get("carryForwardCreditQuantity"),
        "Carry sell qty": item.get("carryForwardDebitQuantity"), "Net quantity": item.get("quantity"),
        "Net price ₹": item.get("netPrice"),
        "SAHI realized P&L ₹": item.get("realizedPnl")} for item in data.get("positions", [])]
    if position_rows: record_frame(position_rows)
    else: st.caption("No open F&O positions returned.")
    st.caption(f"Closed cycles captured locally for Journal: {len(cycles)} today. Captured account records and journal notes remain on this computer.")


def review_form(cycle, key_suffix, previous_review=None):
    key = cycle["cycle_key"]
    saved = get_review(key)
    stamp = session_date_from_timestamp(cycle.get("exitTime")) or cycle.get("sessionDate", "")
    with st.expander(f"Review {cycle.get('symbol', 'contract')} · {stamp} · gross P&L ₹{float(cycle.get('realizedPnl') or 0):,.2f}"):
        st.caption(f"{cycle.get('side', '—')} · {fmt(cycle.get('quantity'), 0)} quantity · Entry ₹{fmt(cycle.get('entryPrice'))} at {cycle.get('entryTime', '—')} · Exit ₹{fmt(cycle.get('exitPrice'))} at {cycle.get('exitTime', '—')}")
        widget_prefix = f"review_field_{key_suffix}_"
        field_defaults = {
            "setup": saved.get("setup", ""), "trigger": saved.get("trigger", ""),
            "exit_reason": saved.get("exit_reason", ""), "entry_emotion": saved.get("entry_emotion", ""),
            "exit_emotion": saved.get("exit_emotion", ""),
            "mistake": "Other" if str(saved.get("mistake") or "").startswith("Other:") else saved.get("mistake", ""),
            "mistake_detail": str(saved.get("mistake") or "").removeprefix("Other: "),
            "followed_plan": saved.get("followed_plan") == 1, "lesson": saved.get("lesson", ""),
        }
        for field, value in field_defaults.items():
            st.session_state.setdefault(widget_prefix + field, value)
        if st.button("Copy review above", key=f"copy_review_{key_suffix}", disabled=not previous_review,
                     help="Copy the previous reviewed trade's notes here. You can edit them before saving.") and previous_review:
            previous_mistake = str(previous_review.get("mistake") or "")
            copied = {
                "setup": previous_review.get("setup") or "", "trigger": previous_review.get("trigger") or "",
                "exit_reason": previous_review.get("exit_reason") or "",
                "entry_emotion": previous_review.get("entry_emotion") or "",
                "exit_emotion": previous_review.get("exit_emotion") or "",
                "mistake": "Other" if previous_mistake.startswith("Other:") else previous_mistake,
                "mistake_detail": previous_mistake.removeprefix("Other: ") if previous_mistake.startswith("Other:") else "",
                "followed_plan": previous_review.get("followed_plan") == 1,
                "lesson": previous_review.get("lesson") or "",
            }
            for field, value in copied.items():
                st.session_state[widget_prefix + field] = value
        with st.form(f"review_{key_suffix}"):
            cols = st.columns(3)
            setup = cols[0].text_input("Setup type", placeholder="Trend continuation, breakout, reversal…", key=widget_prefix + "setup")
            trigger = cols[1].text_input("Entry trigger", placeholder="What confirmed the entry?", key=widget_prefix + "trigger")
            exit_reason = cols[2].text_input("Exit reason", placeholder="Planned exit, signal change…", key=widget_prefix + "exit_reason")
            cols = st.columns(3)
            entry_emotion = cols[0].text_input("Entry emotion", placeholder="Calm, FOMO, uncertain…", key=widget_prefix + "entry_emotion")
            exit_emotion = cols[1].text_input("Exit emotion", placeholder="Calm, regret, relief…", key=widget_prefix + "exit_emotion")
            mistake_options = ["", "No mistake / followed plan", "FOMO / chased entry", "Late entry",
                "Exited too early", "Held too long", "Oversized position", "Revenge trade",
                "Ignored confirmation", "Wrong strike / poor liquidity", "Other"]
            selected_mistake = st.session_state[widget_prefix + "mistake"]
            if selected_mistake and selected_mistake not in mistake_options and selected_mistake != "Other":
                mistake_options.insert(-1, selected_mistake)
            mistake = st.selectbox("Execution / mistake tag", mistake_options,
                                   index=mistake_options.index(selected_mistake) if selected_mistake in mistake_options else 0,
                                   key=widget_prefix + "mistake")
            if mistake == "Other":
                detail = st.text_input("Describe the mistake", key=widget_prefix + "mistake_detail")
                mistake = f"Other: {detail}" if detail else "Other"
            followed_plan = st.checkbox("Followed written plan", key=widget_prefix + "followed_plan")
            lesson = st.text_area("Lesson / next-session action", key=widget_prefix + "lesson")
            if st.form_submit_button("Save review"):
                save_review(key, {"setup": setup, "trigger": trigger, "entry_emotion": entry_emotion,
                    "exit_emotion": exit_emotion, "exit_reason": exit_reason, "mistake": mistake,
                    "followed_plan": int(followed_plan), "stop": None, "target": None,
                    "max_loss": None, "lesson": lesson})
                st.success("Review saved locally.")


def period_bounds(period, selected):
    if period == "Day":
        return selected.isoformat(), selected.isoformat(), selected.strftime("%d %b %Y")
    if period == "Month":
        year, month = map(int, selected.split("-"))
        start = date(year, month, 1)
        next_month = date(year + month // 12, month % 12 + 1, 1)
        return start.isoformat(), (next_month - timedelta(days=1)).isoformat(), start.strftime("%B %Y")
    year = int(selected)
    return date(year, 1, 1).isoformat(), date(year, 12, 31).isoformat(), str(year)


def entry_time_bucket(value):
    try:
        local = datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(INDIA_TZ)
        minutes = local.hour * 60 + local.minute
        if minutes < 10 * 60 + 30:
            return "Open · 09:15–10:30"
        if minutes < 13 * 60 + 30:
            return "Midday · 10:30–13:30"
        return "Close · 13:30–15:30"
    except (ValueError, TypeError):
        return "Time unavailable"


@st.fragment(run_every="5m")
def journal_period_panel():
    st.subheader("Trading journal · performance and behavior review")
    try:
        data = api("/api/trading")
        if data.get("source") == "sahi":
            archive_closed_cycles(data.get("closedCycles", []))
    except RuntimeError:
        data = None
    all_cycles = load_closed_cycles("0001-01-01", "9999-12-31")
    today = datetime.now(INDIA_TZ).date()
    dates = sorted({item["sessionDate"] for item in all_cycles})
    archive_start = date.fromisoformat(dates[0]) if dates else today
    month_cursor = date(archive_start.year, archive_start.month, 1)
    current_month = date(today.year, today.month, 1)
    months = []
    while month_cursor <= current_month:
        months.append(month_cursor.strftime("%Y-%m"))
        month_cursor = date(month_cursor.year + month_cursor.month // 12,
                            month_cursor.month % 12 + 1, 1)
    years = [str(year) for year in range(today.year, archive_start.year - 1, -1)]
    period = st.radio("Analysis period", ["Day", "Month", "Year"], horizontal=True, key="journal_period")
    if period == "Day":
        selected = st.date_input("Trading day", value=today, max_value=today, key="journal_selected_day")
    elif period == "Month":
        selected = st.selectbox("Month", months, format_func=lambda value: date(int(value[:4]), int(value[5:]), 1).strftime("%B %Y"), key="journal_selected_month")
    else:
        selected = st.selectbox("Year", years, key="journal_selected_year")
    start_date, end_date, title = period_bounds(period, selected)
    cycles = load_closed_cycles(start_date, end_date)
    if period == "Day":
        charge_key = f"journal_contract_charges_{selected.isoformat()}"
        if charge_key not in st.session_state:
            st.session_state[charge_key] = saved_charges(selected.isoformat())
        day_charges = st.number_input("Contract-note charges for selected day (₹)", min_value=0.0,
                                      step=1.0, key=charge_key)
        if st.button("Save selected day's charges", key="save_journal_day_charges"):
            store_charges(selected.isoformat(), day_charges)
            st.success("Charges saved locally for this day.")
    trades_per_day = {}
    for cycle in cycles:
        trades_per_day[cycle["sessionDate"]] = trades_per_day.get(cycle["sessionDate"], 0) + 1
    charges_by_day = {}
    with journal_connection() as connection:
        charge_rows = connection.execute("SELECT session_date,amount FROM charges WHERE session_date BETWEEN ? AND ?", (start_date, end_date)).fetchall()
    charges_by_day = {day: float(amount) for day, amount in charge_rows}
    for cycle in cycles:
        cycle["grossPnl"] = float(cycle.get("realizedPnl") or 0)
        cycle["allocatedCharges"] = charges_by_day.get(cycle["sessionDate"], 0) / max(1, trades_per_day.get(cycle["sessionDate"], 0))
        cycle["netPnl"] = cycle["grossPnl"] - cycle["allocatedCharges"]
    net_values = [cycle["netPnl"] for cycle in cycles]
    gross_values = [cycle["grossPnl"] for cycle in cycles]
    winners = [value for value in net_values if value > 0]
    losers = [value for value in net_values if value < 0]
    reviews = [cycle for cycle in cycles if cycle.get("reviewUpdatedAt")]
    reviewed_plans = [cycle for cycle in reviews if cycle.get("followed_plan") is not None]
    adhered = sum(cycle.get("followed_plan") == 1 for cycle in reviewed_plans)
    gross_profit, gross_loss = sum(value for value in net_values if value > 0), abs(sum(value for value in net_values if value < 0))
    running, peak, max_drawdown = 0.0, 0.0, 0.0
    durations = []
    for cycle in cycles:
        running += cycle["netPnl"]
        peak = max(peak, running)
        max_drawdown = max(max_drawdown, peak - running)
        try:
            entered = datetime.fromisoformat(cycle["entryTime"].replace("Z", "+00:00"))
            exited = datetime.fromisoformat(cycle["exitTime"].replace("Z", "+00:00"))
            durations.append(max(0, (exited - entered).total_seconds() / 60))
        except (ValueError, TypeError, AttributeError):
            pass
    metric_cols = st.columns(6)
    metric_values = [str(len(cycles)), f"₹{sum(gross_values):,.2f}", f"₹{sum(net_values):,.2f}",
        f"{len(winners)/len(cycles)*100:.1f}%" if cycles else "—",
        f"{gross_profit/gross_loss:.2f}" if gross_loss else ("∞" if gross_profit else "—"),
        f"{adhered/len(reviewed_plans)*100:.0f}%" if reviewed_plans else "—"]
    for col, label, value in zip(metric_cols, ["Closed cycles", "Gross P&L", "Net after recorded charges", "Win rate", "Profit factor", "Plan adherence"], metric_values):
        col.metric(label, value)
    extra_cols = st.columns(4)
    extra_values = [f"₹{sum(net_values)/len(net_values):,.2f}" if cycles else "—",
        f"₹{max_drawdown:,.2f}" if cycles else "—",
        f"{sum(durations)/len(durations):.0f} min" if durations else "—",
        f"{len(reviews)}/{len(cycles)}" if cycles else "—"]
    for col, label, value in zip(extra_cols, ["Expectancy / trade", "Max drawdown", "Average hold", "Reviews completed"], extra_values):
        col.metric(label, value)
    charged_sessions = len(set(charges_by_day) & set(trades_per_day))
    st.caption(f"{title} · captured archive starts {archive_start.isoformat()} · {len({item['sessionDate'] for item in cycles})} active trading days · charges recorded for {charged_sessions}/{len(trades_per_day)} sessions; missing charges are excluded. Recorded daily charges are allocated evenly across that day's closed cycles for analysis.")
    if not cycles:
        st.info("No closed cycles are stored for this period yet. The app starts building this local journal as it captures SAHI fills; it does not fabricate earlier trades.")
    else:
        outcomes = [{"Outcome": "Win", "Trades": len(winners)}, {"Outcome": "Loss", "Trades": len(losers)},
                    {"Outcome": "Flat", "Trades": len(cycles)-len(winners)-len(losers)}]
        chart_cols = st.columns(2)
        outcome_spec = {"mark": {"type": "arc", "innerRadius": 48}, "encoding": {
            "theta": {"field": "Trades", "type": "quantitative"}, "color": {"field": "Outcome", "type": "nominal",
            "scale": {"domain": ["Win", "Loss", "Flat"], "range": ["#29c7a7", "#ff6b75", "#8fa2b7"]}},
            "tooltip": [{"field": "Outcome"}, {"field": "Trades"}]}}
        chart_cols[0].markdown("#### Trade outcomes")
        chart_cols[0].vega_lite_chart(outcomes, outcome_spec, use_container_width=True)
        mistake_counts = {}
        for cycle in reviews:
            mistake = str(cycle.get("mistake") or "").strip()
            if mistake and mistake != "No mistake / followed plan":
                mistake_counts[mistake] = mistake_counts.get(mistake, 0) + 1
        chart_cols[1].markdown("#### Tagged execution mistakes")
        if mistake_counts:
            mistakes = [{"Mistake": name, "Trades": count} for name, count in sorted(mistake_counts.items(), key=lambda item: (-item[1], item[0]))]
            mistake_spec = {"mark": {"type": "arc", "innerRadius": 48}, "encoding": {
                "theta": {"field": "Trades", "type": "quantitative"}, "color": {"field": "Mistake", "type": "nominal"},
                "tooltip": [{"field": "Mistake"}, {"field": "Trades"}]}}
            chart_cols[1].vega_lite_chart(mistakes, mistake_spec, use_container_width=True)
        else:
            chart_cols[1].info("Tag mistakes in trade reviews to build this chart.")
        session_summary = {}
        for cycle in cycles:
            day = cycle["sessionDate"]
            row = session_summary.setdefault(day, {"Date": day, "Trades": 0, "Wins": 0, "Gross P&L ₹": 0.0, "Charges ₹": 0.0, "Net P&L ₹": 0.0,
                "Charges entered": "Yes" if day in charges_by_day else "No"})
            row["Trades"] += 1
            row["Wins"] += int(cycle["netPnl"] > 0)
            row["Gross P&L ₹"] += cycle["grossPnl"]
            row["Charges ₹"] += cycle["allocatedCharges"]
            row["Net P&L ₹"] += cycle["netPnl"]
        st.markdown("#### Session performance")
        session_rows = []
        for row in sorted(session_summary.values(), key=lambda item: item["Date"]):
            row["Win rate"] = f"{row['Wins']/row['Trades']*100:.1f}%"
            row["Gross P&L ₹"] = round(row["Gross P&L ₹"], 2)
            row["Charges ₹"] = round(row["Charges ₹"], 2)
            row["Net P&L ₹"] = round(row["Net P&L ₹"], 2)
            session_rows.append(row)
        record_frame(session_rows)
        mistake_stats = {}
        setup_stats = {}
        for cycle in reviews:
            mistake = str(cycle.get("mistake") or "").strip()
            setup = str(cycle.get("setup") or "").strip()
            for label, store in ((mistake, mistake_stats), (setup, setup_stats)):
                if label and label != "No mistake / followed plan":
                    row = store.setdefault(label, {"Tag": label, "Trades": 0, "Wins": 0, "Net P&L ₹": 0.0})
                    row["Trades"] += 1
                    row["Wins"] += int(cycle["netPnl"] > 0)
                    row["Net P&L ₹"] += cycle["netPnl"]
        time_stats = {}
        for cycle in cycles:
            bucket = entry_time_bucket(cycle.get("entryTime"))
            row = time_stats.setdefault(bucket, {"Entry window": bucket, "Trades": 0, "Wins": 0, "Net P&L ₹": 0.0})
            row["Trades"] += 1
            row["Wins"] += int(cycle["netPnl"] > 0)
            row["Net P&L ₹"] += cycle["netPnl"]
        insight_cols = st.columns(3)
        if mistake_stats:
            mistake_rows = []
            for row in mistake_stats.values():
                row["Win rate"] = f"{row['Wins']/row['Trades']*100:.1f}%"
                row["Net P&L ₹"] = round(row["Net P&L ₹"], 2)
                mistake_rows.append(row)
            insight_cols[0].markdown("#### Mistake review · association, not causation")
            insight_cols[0].dataframe(mistake_rows, use_container_width=True, hide_index=True)
        if setup_stats:
            setup_rows = []
            for row in setup_stats.values():
                row["Win rate"] = f"{row['Wins']/row['Trades']*100:.1f}%"
                row["Net P&L ₹"] = round(row["Net P&L ₹"], 2)
                setup_rows.append(row)
            insight_cols[1].markdown("#### Setup performance")
            insight_cols[1].dataframe(setup_rows, use_container_width=True, hide_index=True)
        if time_stats:
            time_rows = []
            for row in time_stats.values():
                row["Win rate"] = f"{row['Wins']/row['Trades']*100:.1f}%"
                row["Net P&L ₹"] = round(row["Net P&L ₹"], 2)
                time_rows.append(row)
            insight_cols[2].markdown("#### Entry time performance")
            insight_cols[2].dataframe(time_rows, use_container_width=True, hide_index=True)
        log_rows = [{"Date": cycle["sessionDate"], "Contract": cycle["symbol"], "Side": cycle["side"],
            "Qty": cycle["quantity"], "Entry ₹": cycle["entryPrice"], "Exit ₹": cycle["exitPrice"],
            "Gross P&L ₹": cycle["grossPnl"], "Allocated charges ₹": round(cycle["allocatedCharges"], 2),
            "Charges entered": "Yes" if cycle["sessionDate"] in charges_by_day else "No",
            "Net P&L ₹": round(cycle["netPnl"], 2), "Setup": cycle.get("setup") or "—",
            "Mistake tag": cycle.get("mistake") or "—", "Lesson": cycle.get("lesson") or "—"} for cycle in cycles]
        st.markdown("#### Trade journal")
        record_frame(log_rows)
        st.caption("Trade-cycle P&L is reconstructed from SAHI fills; the broker's position realized P&L remains the account-level source of truth. Past cycles are available only from the date this local archive begins.")
        previous_review = None
        for index, cycle in enumerate(cycles, 1):
            review_form(cycle, f"{index}_{cycle['cycle_key']}", previous_review)
            current_review = get_review(cycle["cycle_key"])
            if current_review:
                previous_review = current_review


mode_label = "SYNTHETIC PREVIEW" if PREVIEW else "SAHI DATA MODE"
clock_text = datetime.now(INDIA_TZ).strftime("%a · %d %b %Y · %H:%M:%S IST")
st.markdown(f"""
<div class="terminal-header">
  <div class="terminal-brand">
    <div class="brand-mark">⌁</div>
    <div><div class="terminal-title">OPTION TRADE ANALYZER</div>
    <div class="terminal-subtitle">INDIA DERIVATIVES DESK · NIFTY 50 · SENSEX</div></div>
  </div>
  <div class="terminal-status"><span class="status-dot"></span><span class="status-pill">{mode_label}</span><span>{clock_text}</span></div>
</div>
""", unsafe_allow_html=True)


@st.fragment(run_every="5m")
def refresh_status():
    status = st.session_state.get("market_refresh_status", {})
    updated = status.get("updated", "Waiting for first market data refresh")
    source = status.get("source", "SYNTHETIC SAMPLE DATA · not live market data" if PREVIEW else "SAHI LIVE DATA")
    st.markdown(f"""
    <div class="refresh-strip"><span><strong>{source}</strong> · Last refreshed {updated}</span>
    <span>Screen refresh: every 5 min · Open-interest comparison: 5 min</span></div>
    """, unsafe_allow_html=True)


refresh_status()
try:
    holiday_data = api("/api/holidays")
except RuntimeError as exc:
    holiday_data = {"status": "unavailable", "warning": str(exc), "dates": [], "entries": []}
st.session_state["holidays"] = holiday_data
market_tab, setups_tab, stats_tab, pnl_tab, journal_tab = st.tabs(["Market & OI", "Trade Setups", "Strategy Stats", "P&L", "Journal"])
with market_tab:
    market_panel()
with setups_tab:
    trade_setups_panel()
with stats_tab:
    strategy_stats_panel()
with pnl_tab:
    if holiday_data.get("status") == "live":
        st.caption(f"Holiday calendar: {holiday_data.get('sourceName')} · {holiday_data.get('scope', '')}")
    else:
        st.warning(f"Holiday calendar unavailable: {holiday_data.get('warning', 'Weekday-only schedule will be used.')}")
    st.link_button("NSE official holiday calendar", holiday_data.get("source", "https://www.nseindia.com/resources/exchange-communication-holidays"))
    sessions = upcoming_sessions(holiday_data)
    if sessions:
        st.write("Upcoming sessions: " + " · ".join(item.isoformat() for item in sessions))
    india_today = datetime.now(INDIA_TZ).date().isoformat()
    future_holidays = [item for item in holiday_data.get("entries", []) if item.get("date", "") >= india_today][:6]
    if future_holidays:
        st.write("Upcoming NSE holidays: " + " · ".join(f"{item['date']} · {item.get('description', 'Holiday')}" for item in future_holidays))
    pnl_panel()
with journal_tab:
    st.caption("Trade reviews, mistake patterns, setup results, and day/month/year performance. Journal entries and archived cycles stay local on this computer.")
    journal_period_panel()
