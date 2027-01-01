"""
Live Breakout Tripwire Engine (`fast_trigger/tripwire.py`)
==========================================================
Monitors ONLY the ~5-15 armed coiled VCP setups saved after each 1H scan and
fires a single deduped live Telegram alert the moment price crosses above the
breakout pivot (`live_price > pivot`) without waiting for the 1H candle close:

  - US  : Alpaca real-time IEX `/v2/stocks/trades/latest` (1 single batch call)
  - NSE : Upstox real-time `/v2/market-quote/ltp` (1 single batch call, real
          exchange LTP; auto-reloads `UPSTOX_ACCESS_TOKEN` from `.env` daily
          with ZERO daemon restart required!)

Safety guards:
  1. Anti-wick guard: requires `confirm_ticks` consecutive polls above pivot
     (default 2 polls x 30s = ~60s hold above pivot) to filter 1-second spikes.
  2. Max-extension guard: skips already-extended gaps (`> max_ext_pct`, default 1.5%).
  3. Per-session dedupe: fires at most ONCE per `(market, session_date, symbol, pivot)`.
  4. Event logging: appends every trigger to `data/fast_trigger/tripwire_events.jsonl`
     so we can objectively evaluate live win rate & fakeout rate.
  5. Token expiry notice: sends ONE polite Telegram alert per NSE session if Upstox
     returns HTTP 401 (never crashes, never spams).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import gzip
import json
import logging
import os
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from dotenv import dotenv_values, find_dotenv
import requests

from .armed import ArmedCandidate, ArmedListStore, build_armed_candidates

logger = logging.getLogger("fast_trigger.tripwire")

ALPACA_LATEST_TRADES_URL = "https://data.alpaca.markets/v2/stocks/trades/latest"
ALPACA_SNAPSHOTS_URL = "https://data.alpaca.markets/v2/stocks/snapshots"
UPSTOX_NSE_INSTRUMENTS_URL = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"
UPSTOX_LTP_URL = "https://api.upstox.com/v2/market-quote/ltp"
UPSTOX_QUOTES_URL = "https://api.upstox.com/v2/market-quote/quotes"


@dataclass
class LiveQuote:
    price: float
    volume: Optional[float] = None
    vwap: Optional[float] = None


@dataclass
class TripwireConfig:
    enabled: bool = False
    telegram_enabled: bool = False
    allow_1h_vcp_telegram: bool = False   # 1H_VCP is net negative across all score buckets -> log-only by default!
    poll_interval_sec: int = 30
    confirm_ticks: int = 2
    min_hold_seconds: int = 180           # 3-min time-based acceptance above pivot for 1H_VCP
    daily_min_hold_seconds: int = 300     # 5-min time-based acceptance above pivot for DAILY_55D
    skip_last_minutes: int = 15           # Suppress Telegram alerts in final N mins before session close (0=disabled)
    min_extension_pct: float = 0.15       # Filters ₹0.01 / +0.01% micro-kisses
    max_extension_pct: float = 1.5
    min_score_to_alert: float = 70.0      # Filters low-score (<70) noise
    alpaca_feed: str = "iex"
    data_dir: str = "data/fast_trigger"

    @classmethod
    def from_env(cls) -> "TripwireConfig":
        env_p = find_dotenv(usecwd=True)
        vals = dotenv_values(env_p) if env_p else {}

        def _get(key: str, default: str = "") -> str:
            v = os.getenv(key)
            if v is not None and str(v).strip() != "":
                return str(v).strip()
            v2 = vals.get(key)
            return str(v2).strip() if v2 is not None else default

        def _bool(key: str, default: bool = False) -> bool:
            raw = _get(key, "")
            if not raw:
                return default
            return raw.lower() in ("1", "true", "yes", "on")

        poll_s = max(15, min(300, int(_get("FAST_TRIGGER_POLL_SEC", "30") or "30")))
        ticks = max(1, min(5, int(_get("FAST_TRIGGER_CONFIRM_TICKS", "2") or "2")))
        min_hold_s = max(0, min(3600, int(_get("FAST_TRIGGER_MIN_HOLD_SEC", "180") or "180")))
        daily_hold_s = max(0, min(3600, int(_get("FAST_TRIGGER_DAILY_MIN_HOLD_SEC", "300") or "300")))
        skip_last_m = max(0, min(120, int(_get("FAST_TRIGGER_SKIP_LAST_MIN", "15") or "15")))
        min_ext = max(0.0, float(_get("FAST_TRIGGER_MIN_EXT_PCT", "0.15") or "0.15"))
        max_ext = float(_get("FAST_TRIGGER_MAX_EXT_PCT", "1.5") or "1.5")
        min_sc = float(_get("FAST_TRIGGER_MIN_SCORE", "70") or "70")
        feed = _get("FAST_TRIGGER_ALPACA_FEED", "iex").lower()
        if feed not in ("iex", "sip", "delayed_sip"):
            feed = "iex"

        return cls(
            enabled=_bool("FAST_TRIGGER_ENABLED", False),
            telegram_enabled=_bool("FAST_TRIGGER_TELEGRAM_ENABLED", False),
            allow_1h_vcp_telegram=_bool("FAST_TRIGGER_ALLOW_1H_VCP_TELEGRAM", False),
            poll_interval_sec=poll_s,
            confirm_ticks=ticks,
            min_hold_seconds=min_hold_s,
            daily_min_hold_seconds=daily_hold_s,
            skip_last_minutes=skip_last_m,
            min_extension_pct=min_ext,
            max_extension_pct=max_ext,
            min_score_to_alert=min_sc,
            alpaca_feed=feed,
            data_dir=_get("FAST_TRIGGER_DATA_DIR", "data/fast_trigger") or "data/fast_trigger",
        )


@dataclass
class TripwireEvent:
    market: str
    session_date: str
    symbol: str
    pivot: float
    live_price: float
    extension_pct: float
    structural_stop: float
    risk_pct: float
    tp1_ref: float
    tp2_ref: float
    atr: float
    score: float
    provider: str
    confirm_ticks: int
    time_armed_utc: str
    triggered_at_utc: str
    day_volume: Optional[float] = None
    vwap: Optional[float] = None
    context_summary: str = ""
    source_timeframe: str = "1H_VCP"   # "1H_VCP" or "DAILY_55D"
    hold_seconds: int = 0
    extension_atr: Optional[float] = None
    max_size_pct_at_1pct_risk: Optional[float] = None
    # Phase 4 forward-audit fields (logged for ALL triggers, including score < 70!)
    alert_sent: bool = False
    minutes_to_close: Optional[int] = None
    factor_htf_confirmed: Optional[bool] = None
    factor_sector_rs_pct: Optional[float] = None
    factor_rs_trend: Optional[str] = None
    factor_risk_pct: Optional[float] = None
    factor_vdu_ratio: Optional[float] = None
    factor_pierced_count: Optional[int] = None
    # Lifecycle & outcome tracking (populated by backfill_tripwire_outcomes)
    trade_status: str = "OPEN"
    exit_date: Optional[str] = None
    exit_price: Optional[float] = None
    exit_reason: Optional[str] = None
    current_stop: Optional[float] = None
    days_held: int = 0
    unrealized_r_after_costs: Optional[float] = None
    next_day_open: Optional[float] = None
    next_day_open_r_after_costs: Optional[float] = None
    outcome_r_after_costs: Optional[float] = None
    outcome_model_version: Optional[str] = None


def _read_fresh_env_value(keys: Sequence[str], env_path: Optional[str] = None) -> str:
    """
    Reads the latest value for any of `keys`, preferring the `.env` file on disk
    so daily Upstox token updates take effect WITHOUT restarting the daemon!
    Falls back to `os.environ` if not present in `.env`.
    """
    path = env_path or find_dotenv(usecwd=True)
    if not path and (Path.cwd() / ".env").is_file():
        path = str(Path.cwd() / ".env")
    if path and Path(path).is_file():
        try:
            file_vals = dotenv_values(path)
            for k in keys:
                val = file_vals.get(k)
                if val and str(val).strip():
                    return str(val).strip()
        except Exception:
            pass
    for k in keys:
        val = os.getenv(k)
        if val and str(val).strip():
            return str(val).strip()
    return ""


def get_armed_store_path(market: str, data_dir: str = "data/fast_trigger") -> str:
    m = market.strip().lower()
    return str(Path(data_dir) / f"armed_list_{m}.json")


def get_daily_armed_store_path(market: str, data_dir: str = "data/fast_trigger") -> str:
    m = market.strip().lower()
    return str(Path(data_dir) / f"armed_daily_{m}.json")


def save_daily_armed_candidates(
    market: str,
    candidates: Sequence[Dict[str, Any]],
    as_of_date: str,
    data_dir: str = "data/fast_trigger",
) -> int:
    """Atomically stores Daily 55-Day High coiled leaders armed at EOD for next session's live tripwire."""
    mkt = market.strip().upper()
    if mkt not in ("US", "NSE"):
        return 0
    now_iso = datetime.now(timezone.utc).isoformat()
    armed_objs: List[ArmedCandidate] = []
    for item in candidates:
        armed_objs.append(
            ArmedCandidate(
                symbol=str(item["symbol"]).upper(),
                session_date=as_of_date,
                pivot=float(item["pivot"]),
                structural_stop=float(item["structural_stop"]),
                atr=float(item["atr"]),
                score=float(item.get("score", 85.0)),
                time_armed_utc=now_iso,
                direction=1,
                state_at_arm="DAILY_55D_COIL",
                distance_atr=None,
                context_summary=str(item.get("context_summary", "")),
                source_timeframe="DAILY_55D",
            )
        )
    store = ArmedListStore(get_daily_armed_store_path(mkt, data_dir))
    store.save(session_date=as_of_date, candidates=armed_objs, replace_existing=True)
    return len(armed_objs)


def load_fresh_daily_armed(
    market: str,
    today_local: str,
    data_dir: str = "data/fast_trigger",
    max_age_days: int = 5,
) -> List[ArmedCandidate]:
    """
    Loads EOD-armed Daily 55D candidates saved within the last `max_age_days`
    (covers weekends & 3-day market holidays cleanly) and scopes session_date to `today_local`.
    """
    p = Path(get_daily_armed_store_path(market, data_dir))
    if not p.is_file():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        as_of = data.get("session_date")
        if not as_of:
            return []
        dt_today = datetime.strptime(today_local, "%Y-%m-%d").date()
        dt_asof = datetime.strptime(str(as_of), "%Y-%m-%d").date()
        age = (dt_today - dt_asof).days
        if age < 0 or age > max_age_days:
            return []
        out: List[ArmedCandidate] = []
        for item in data.get("candidates", []):
            try:
                c = ArmedCandidate(**item)
                c.session_date = today_local
                c.source_timeframe = "DAILY_55D"
                out.append(c)
            except Exception:
                continue
        return out
    except Exception:
        return []


def save_armed_from_scan(
    market: str,
    setups: Sequence[Any],
    session_date: str,
    data_dir: str = "data/fast_trigger",
    max_atr_below_pivot: float = 1.0,
) -> int:
    """
    Called by scheduler.py at the end of a US or NSE 1H scan when FAST_TRIGGER_ENABLED=true.
    Atomically stores coiled CONTRACTION / near-pivot candidates for live tripwire polling.
    """
    mkt = market.strip().upper()
    if mkt not in ("US", "NSE"):
        return 0
    cands = build_armed_candidates(
        setups,
        session_date=session_date,
        max_atr_below_pivot=max_atr_below_pivot,
        market=mkt,
    )
    store = ArmedListStore(get_armed_store_path(mkt, data_dir))
    # Replace active session list so broken-down setups are immediately disarmed
    store.save(session_date=session_date, candidates=cands, replace_existing=True)
    return len(cands)


def clear_armed_for_market(market: str, data_dir: str = "data/fast_trigger") -> None:
    mkt = market.strip().upper()
    if mkt not in ("US", "NSE"):
        return
    ArmedListStore(get_armed_store_path(mkt, data_dir)).clear_session()


class UpstoxInstrumentResolver:
    """
    Downloads and caches Upstox's official NSE equity instrument master (`NSE.json.gz`)
    once per 24 hours to map Yahoo-style symbols (`RELIANCE.NS`) -> `NSE_EQ|INE002A01018`.
    """

    def __init__(self, cache_path: str = "data/fast_trigger/upstox_nse_instruments.json") -> None:
        self.cache_path = Path(cache_path)
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        self._mapping: Dict[str, str] = {}

    def _is_cache_fresh(self) -> bool:
        if not self.cache_path.is_file():
            return False
        age_sec = datetime.now(timezone.utc).timestamp() - self.cache_path.stat().st_mtime
        return age_sec < 86400  # Refresh max once per 24h

    def load_mapping(self, force_refresh: bool = False) -> Dict[str, str]:
        if self._mapping and not force_refresh and self._is_cache_fresh():
            return self._mapping

        if not force_refresh and self._is_cache_fresh():
            try:
                data = json.loads(self.cache_path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and data:
                    self._mapping = data
                    return self._mapping
            except Exception:
                pass

        try:
            resp = requests.get(UPSTOX_NSE_INSTRUMENTS_URL, timeout=30)
            resp.raise_for_status()
            instruments = json.loads(gzip.decompress(resp.content).decode("utf-8"))
            mapping: Dict[str, str] = {}
            for item in instruments:
                if item.get("segment") == "NSE_EQ" and item.get("trading_symbol") and item.get("instrument_key"):
                    tsym = str(item["trading_symbol"]).strip().upper()
                    mapping[tsym] = str(item["instrument_key"]).strip()
            if mapping:
                tmp = self.cache_path.with_suffix(".json.tmp")
                tmp.write_text(json.dumps(mapping), encoding="utf-8")
                os.replace(tmp, self.cache_path)
                self._mapping = mapping
                logger.info(f"[tripwire] Cached {len(mapping)} Upstox NSE_EQ instrument keys.")
        except Exception as exc:
            logger.warning(f"[tripwire] Failed to refresh Upstox NSE instrument master: {type(exc).__name__}")
            if self.cache_path.is_file():
                try:
                    self._mapping = json.loads(self.cache_path.read_text(encoding="utf-8"))
                except Exception:
                    pass
        return self._mapping

    def resolve(self, symbols: Sequence[str]) -> Dict[str, str]:
        """Returns {original_symbol: instrument_key}, e.g. {'RELIANCE.NS': 'NSE_EQ|INE002A01018'}."""
        mapping = self.load_mapping()
        resolved: Dict[str, str] = {}
        for sym in symbols:
            base = sym.upper().replace(".NS", "").replace(".BO", "").strip()
            if base in mapping:
                resolved[sym] = mapping[base]
        return resolved


def fetch_alpaca_live_quotes(
    symbols: Sequence[str],
    feed: str = "iex",
    env_path: Optional[str] = None,
) -> Tuple[Dict[str, LiveQuote], Optional[str]]:
    """
    Single batch HTTP call to Alpaca `/v2/stocks/snapshots` for US armed symbols.
    Returns live trade price + cumulative day volume + live session VWAP.
    """
    if not symbols:
        return {}, None
    key = _read_fresh_env_value(["ALPACA_API_KEY", "APCA_API_KEY_ID", "OPTIONS_ALPACA_KEY_ID"], env_path)
    secret = _read_fresh_env_value(["ALPACA_SECRET_KEY", "APCA_API_SECRET_KEY", "OPTIONS_ALPACA_SECRET"], env_path)
    if not key or not secret:
        return {}, "MISSING_ALPACA_KEYS"

    headers = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}
    params = {"symbols": ",".join(symbols), "feed": feed}
    try:
        resp = requests.get(ALPACA_SNAPSHOTS_URL, headers=headers, params=params, timeout=10)
        if resp.status_code == 401:
            return {}, "ALPACA_401"
        if resp.status_code == 429:
            return {}, "ALPACA_429"
        resp.raise_for_status()
        snaps = resp.json() or {}
        out: Dict[str, LiveQuote] = {}
        for sym in symbols:
            snap = snaps.get(sym)
            if not isinstance(snap, dict):
                continue
            lt = snap.get("latestTrade") or {}
            db = snap.get("dailyBar") or {}
            px = lt.get("p") if lt.get("p") is not None else db.get("c")
            if px is None or float(px) <= 0:
                continue
            vol = float(db["v"]) if db.get("v") is not None and float(db["v"]) >= 0 else None
            vwap = float(db["vw"]) if db.get("vw") is not None and float(db["vw"]) > 0 else None
            out[sym] = LiveQuote(price=float(px), volume=vol, vwap=vwap)
        return out, None
    except Exception as exc:
        return {}, f"ALPACA_ERR:{type(exc).__name__}"


def fetch_alpaca_live_prices(
    symbols: Sequence[str],
    feed: str = "iex",
    env_path: Optional[str] = None,
) -> Tuple[Dict[str, float], Optional[str]]:
    quotes, err = fetch_alpaca_live_quotes(symbols, feed=feed, env_path=env_path)
    return {s: q.price for s, q in quotes.items()}, err


def fetch_upstox_live_quotes(
    symbols: Sequence[str],
    resolver: UpstoxInstrumentResolver,
    env_path: Optional[str] = None,
) -> Tuple[Dict[str, LiveQuote], Optional[str]]:
    """
    Single batch HTTP call to Upstox `/v2/market-quote/quotes` for NSE armed symbols.
    Returns real-time exchange LTP + live day volume + live VWAP (`average_price`).
    Dynamically re-reads `UPSTOX_ACCESS_TOKEN` / `OPTIONS_NSE_UPSTOX_ACCESS_TOKEN`
    from `.env` so daily token updates require ZERO daemon restart.
    """
    if not symbols:
        return {}, None
    token = _read_fresh_env_value(["UPSTOX_ACCESS_TOKEN", "OPTIONS_NSE_UPSTOX_ACCESS_TOKEN"], env_path)
    if not token:
        return {}, "MISSING_UPSTOX_TOKEN"

    sym_to_key = resolver.resolve(symbols)
    if not sym_to_key:
        return {}, "NO_INSTRUMENT_KEYS"

    keys_csv = ",".join(sym_to_key.values())
    headers = {"Accept": "application/json", "Authorization": f"Bearer {token}"}
    try:
        resp = requests.get(UPSTOX_QUOTES_URL, headers=headers, params={"instrument_key": keys_csv}, timeout=10)
        if resp.status_code == 401:
            return {}, "UPSTOX_TOKEN_EXPIRED_401"
        if resp.status_code == 429:
            return {}, "UPSTOX_429"
        resp.raise_for_status()
        data = resp.json().get("data") or {}

        token_to_q: Dict[str, LiveQuote] = {}
        tsym_to_q: Dict[str, LiveQuote] = {}
        for k, v in data.items():
            if not isinstance(v, dict):
                continue
            ltp = v.get("last_price")
            if ltp is None or float(ltp) <= 0:
                continue
            vol_raw = v.get("volume")
            vol = float(vol_raw) if (vol_raw is not None and float(vol_raw) >= 0) else None
            avg_raw = v.get("average_price")
            vwap = float(avg_raw) if (avg_raw is not None and float(avg_raw) > 0) else None
            lq = LiveQuote(price=float(ltp), volume=vol, vwap=vwap)

            inst_tok = v.get("instrument_token")
            if inst_tok:
                token_to_q[str(inst_tok)] = lq
            if ":" in str(k):
                tsym_to_q[str(k).split(":", 1)[1].upper()] = lq

        out: Dict[str, LiveQuote] = {}
        for sym, inst_key in sym_to_key.items():
            base = sym.upper().replace(".NS", "").replace(".BO", "").strip()
            if inst_key in token_to_q:
                out[sym] = token_to_q[inst_key]
            elif base in tsym_to_q:
                out[sym] = tsym_to_q[base]
        return out, None
    except Exception as exc:
        return {}, f"UPSTOX_ERR:{type(exc).__name__}"


def fetch_upstox_live_prices(
    symbols: Sequence[str],
    resolver: UpstoxInstrumentResolver,
    env_path: Optional[str] = None,
) -> Tuple[Dict[str, float], Optional[str]]:
    quotes, err = fetch_upstox_live_quotes(symbols, resolver=resolver, env_path=env_path)
    return {s: q.price for s, q in quotes.items()}, err


def _format_volume_short(vol: Optional[float]) -> str:
    if vol is None or vol <= 0:
        return "N/A"
    if vol >= 1_000_000:
        return f"{vol / 1_000_000:.2f}M"
    if vol >= 1_000:
        return f"{vol / 1_000:.1f}K"
    return f"{int(vol)}"


def _format_event_timestamps(triggered_at_utc: str, market: str) -> str:
    from zoneinfo import ZoneInfo
    try:
        dt = datetime.fromisoformat(triggered_at_utc.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        sgt = dt.astimezone(ZoneInfo("Asia/Singapore")).strftime("%I:%M %p SGT")
        if market == "NSE":
            loc = dt.astimezone(ZoneInfo("Asia/Kolkata")).strftime("%d/%m/%Y %I:%M %p IST")
        else:
            loc = dt.astimezone(ZoneInfo("America/New_York")).strftime("%d/%m/%Y %I:%M %p EST")
        return f"{loc} | {sgt}"
    except Exception:
        return triggered_at_utc


def _format_hold_duration(hold_seconds: int, confirm_ticks: int) -> str:
    if hold_seconds >= 60:
        mins, secs = divmod(int(hold_seconds), 60)
        return f"{mins}m {secs:02d}s hold ({confirm_ticks} checks)"
    if hold_seconds > 0:
        return f"{int(hold_seconds)}s hold ({confirm_ticks} checks)"
    return f"{confirm_ticks} checks"


def _split_rs_and_trend(context_summary: str) -> Tuple[Optional[str], Optional[str]]:
    """Splits `context_summary` into clean (relative_strength, trend) lines for the Telegram card."""
    if not context_summary:
        return None, None
    parts = [p.strip() for p in context_summary.split("·") if p.strip()]
    rs_parts: List[str] = []
    trend_parts: List[str] = []
    for p in parts:
        cleaned = p.replace("⭐⭐", "").replace("⭐", "").strip()
        if cleaned.startswith("RS60") or "(" in cleaned and "%" in cleaned:
            rs_parts.append(cleaned)
        else:
            trend_parts.append(cleaned.replace(" > ", " above "))
    rs_str = " · ".join(rs_parts) if rs_parts else None
    tr_str = " · ".join(trend_parts) if trend_parts else None
    return rs_str, tr_str


def format_tripwire_telegram_html(
    ev: TripwireEvent,
    fundamentals_snapshot: Optional[Dict[str, Any]] = None,
    include_fundamentals_line: bool = False,
) -> str:
    import html as _html

    cur = "₹" if ev.market == "NSE" else "$"
    ts_line = _format_event_timestamps(ev.triggered_at_utc, ev.market)
    is_partial_iex = (ev.market == "US" and "IEX" in (ev.provider or "").upper())

    ext_atr_val = ev.extension_atr
    if ext_atr_val is None and ev.atr and ev.atr > 0:
        ext_atr_val = round((ev.live_price - ev.pivot) / ev.atr, 2)
    ext_atr_str = f"+{ext_atr_val:.2f} × ATR" if ext_atr_val is not None else "n/a"

    raw_alloc_pct = (100.0 / ev.risk_pct) if (ev.risk_pct and ev.risk_pct > 0) else None
    if raw_alloc_pct is not None:
        if raw_alloc_pct > 20.0:
            alloc_str = "20.00% (cap)"
        else:
            alloc_str = f"{raw_alloc_pct:.2f}%"
    else:
        alloc_str = "n/a"

    rs_str, trend_str = _split_rs_and_trend(ev.context_summary)
    hold_str = _format_hold_duration(getattr(ev, "hold_seconds", 0) or 0, ev.confirm_ticks)

    # Top aligned metrics block
    pivot_label = "55-day pivot" if ev.source_timeframe == "DAILY_55D" else "Breakout pivot"
    metric_rows = [
        ("Live price", f"{cur}{ev.live_price:.2f} (+{ev.extension_pct:.2f}%)"),
        (pivot_label, f"{cur}{ev.pivot:.2f}"),
        ("ATR extension", ext_atr_str),
    ]
    if rs_str:
        metric_rows.append(("Rel. strength", rs_str))
    metrics_pre = "\n".join(f"{k:<16s}{_html.escape(v)}" for k, v in metric_rows)

    # Confirmation aligned code block (matching Live & Risk blocks)
    conf_rows: List[Tuple[str, str]] = [("Above pivot", f"{hold_str} ✅")]
    if ev.vwap is not None and ev.vwap > 0:
        vwap_tag = " (IEX)" if is_partial_iex else ""
        if ev.live_price >= ev.vwap:
            conf_rows.append(("VWAP", f"Above {cur}{ev.vwap:.2f}{vwap_tag} ✅ PASS"))
        else:
            conf_rows.append(("VWAP", f"Below {cur}{ev.vwap:.2f}{vwap_tag} ⚠️"))
    if ev.day_volume is not None and ev.day_volume > 0:
        vol_src = "IEX partial" if is_partial_iex else ("NSE exchange" if ev.market == "NSE" else "Consolidated")
        conf_rows.append(("Volume", f"{vol_src} — {_format_volume_short(ev.day_volume)}"))
    if trend_str:
        conf_rows.append(("Trend", trend_str))
    conf_pre = "\n".join(f"{k:<14s}{_html.escape(v)}" for k, v in conf_rows)

    # Risk management aligned code block
    if ev.source_timeframe == "DAILY_55D":
        icon = "🏆"
        title = f"DAILY_55D BREAKOUT — {_html.escape(ev.symbol)}"
        stop_dist = f"{ev.risk_pct:.2f}% (2.5×ATR)"
        exit_str = "20-day low trailing"
    else:
        icon = "⚡"
        title = f"1H_VCP BREAKOUT — {_html.escape(ev.symbol)}"
        stop_dist = f"{ev.risk_pct:.2f}%"
        exit_str = f"TP1 {cur}{ev.tp1_ref:.2f} / TP2 {cur}{ev.tp2_ref:.2f}"

    risk_rows = [
        ("Initial stop", f"{cur}{ev.structural_stop:.2f}"),
        ("Stop distance", stop_dist),
        ("Max alloc @ 1% risk", alloc_str),
        ("Exit plan", exit_str),
    ]
    risk_pre = "\n".join(f"{k:<21s}{_html.escape(v)}" for k, v in risk_rows)

    sections = [
        f"{icon} <b>{title}</b>  <code>[WATCH]</code>\n<i>{_html.escape(ts_line)} · {_html.escape(ev.provider)}</i>",
        f"<pre>{metrics_pre}</pre>",
        f"<b>Confirmation</b>\n<pre>{conf_pre}</pre>",
        f"<b>Risk management</b>\n<pre>{risk_pre}</pre>",
    ]
    if include_fundamentals_line:
        from breakout_scanner.fundamentals_lite import format_fundamentals_telegram_line

        sections.append(f"<i>{_html.escape(format_fundamentals_telegram_line(fundamentals_snapshot))}</i>")
    sections.append(
        "<i>Early breakout detection. Verify market-wide volume and chart before execution.</i>"
    )
    return "\n\n".join(sections)


def dispatch_tripwire_telegram(message: str, env_path: Optional[str] = None) -> bool:
    """Sends tripwire alert to dedicated tripwire Telegram target or default scanner targets."""
    ded_tok = _read_fresh_env_value(["FAST_TRIGGER_TELEGRAM_BOT_TOKEN"], env_path)
    ded_chat = _read_fresh_env_value(["FAST_TRIGGER_TELEGRAM_CHAT_ID"], env_path)
    targets: List[Tuple[str, str]] = []
    if ded_tok and ded_chat:
        targets = [(ded_tok, ded_chat)]
    else:
        try:
            from breakout_scanner.secrets import get_telegram_targets
            targets = list(get_telegram_targets())
        except Exception:
            targets = []

    if not targets:
        logger.warning("[tripwire] No Telegram targets configured; alert not sent.")
        return False

    ok = True
    for tok, cid in targets:
        try:
            res = requests.post(
                f"https://api.telegram.org/bot{tok}/sendMessage",
                json={"chat_id": cid, "text": message[:4000], "parse_mode": "HTML"},
                timeout=10,
            )
            if not res.ok:
                ok = False
                logger.error(f"[tripwire] Telegram HTTP {res.status_code}")
        except Exception as exc:
            ok = False
            logger.error(f"[tripwire] Telegram dispatch error: {type(exc).__name__}")
    return ok


def _minutes_to_session_close(now_dt: datetime, market: str) -> Optional[int]:
    from zoneinfo import ZoneInfo
    try:
        dt = now_dt if now_dt.tzinfo is not None else now_dt.replace(tzinfo=timezone.utc)
        if market == "NSE":
            loc = dt.astimezone(ZoneInfo("Asia/Kolkata"))
            close_dt = loc.replace(hour=15, minute=30, second=0, microsecond=0)
        elif market == "US":
            loc = dt.astimezone(ZoneInfo("America/New_York"))
            close_dt = loc.replace(hour=16, minute=0, second=0, microsecond=0)
        else:
            return None
        return int((close_dt - loc).total_seconds() // 60)
    except Exception:
        return None


OUTCOME_MODEL_VERSION = "v2_stop_trail"


def _simulate_1h_vcp_daily_exit(
    df_daily: Any,
    entry_date: str,
    entry_price: float,
    initial_stop: float,
    slippage_pct: float,
    commission_pct: float,
    max_hold_days: int = 5,
) -> Dict[str, Any]:
    """
    Daily-bar stop-checked exit tracker for logged `1H_VCP` events:
      - Trigger day: checks `Low <= initial_stop` (conservative same-day stop-out).
      - Subsequent days (up to `max_hold_days` sessions): checks gap/intrabar stop first,
        then 50% TP1 scale + BE stop, then TP2, else closes at `max_hold_days` close.
      - Trade stays `OPEN` (`outcome_r_after_costs = None`) until stop/TP2/max_hold hits.
      - Records `next_day_open` & `next_day_open_r_after_costs` as separate diagnostic fields.
    """
    import numpy as np
    import pandas as pd

    out: Dict[str, Any] = {
        "trade_status": "OPEN",
        "exit_date": None,
        "exit_price": None,
        "exit_reason": None,
        "current_stop": round(float(initial_stop), 4),
        "days_held": 0,
        "outcome_r_after_costs": None,
        "unrealized_r_after_costs": None,
        "next_day_open": None,
        "next_day_open_r_after_costs": None,
    }
    if df_daily is None or df_daily.empty or entry_price <= 0 or initial_stop <= 0:
        return out

    idx = df_daily.index
    if getattr(idx, "tz", None) is not None:
        idx = idx.tz_localize(None)
    idx = pd.DatetimeIndex(idx).normalize()
    opens = df_daily["Open"].to_numpy(dtype=float)
    highs = df_daily["High"].to_numpy(dtype=float)
    lows = df_daily["Low"].to_numpy(dtype=float)
    closes = df_daily["Close"].to_numpy(dtype=float)

    entry_ts = pd.Timestamp(entry_date).normalize()
    slip = float(slippage_pct) / 100.0
    comm = float(commission_pct) / 100.0
    eff_in = float(entry_price) * (1.0 + slip)
    risk_ps = max(eff_in - float(initial_stop), 1e-6)

    def _net_r(exit_px: float) -> float:
        return ((exit_px * (1.0 - slip) - eff_in) - (float(entry_price) + exit_px) * comm) / risk_ps

    after_pos = np.flatnonzero(idx > entry_ts)
    if len(after_pos) > 0:
        nd_open = float(opens[after_pos[0]])
        if np.isfinite(nd_open) and nd_open > 0:
            out["next_day_open"] = round(nd_open, 4)
            out["next_day_open_r_after_costs"] = round(float(_net_r(nd_open)), 3)

    curr_stop = float(initial_stop)
    tp1 = eff_in + risk_ps
    tp2 = eff_in + 2.0 * risk_ps
    be_stop = eff_in * 1.001
    tp1_hit = False
    banked = 0.0
    rem = 1.0

    same_pos = np.flatnonzero(idx == entry_ts)
    if len(same_pos) > 0:
        i0 = int(same_pos[0])
        o0, l0, c0 = float(opens[i0]), float(lows[i0]), float(closes[i0])
        if np.isfinite(l0) and l0 <= curr_stop:
            ex_px = min(o0, curr_stop) if (np.isfinite(o0) and o0 < curr_stop) else curr_stop
            out["trade_status"] = "CLOSED"
            out["exit_date"] = str(idx[i0].date())
            out["exit_price"] = round(ex_px, 4)
            out["exit_reason"] = "STOP_SAME_DAY"
            out["outcome_r_after_costs"] = round(float(_net_r(ex_px)), 3)
            return out
        if np.isfinite(c0):
            out["unrealized_r_after_costs"] = round(float(_net_r(c0)), 3)

    days_held = 0
    for pos in after_pos:
        k = int(pos)
        days_held += 1
        ok, hk, lk, ck = float(opens[k]), float(highs[k]), float(lows[k]), float(closes[k])
        dt_str = str(idx[k].date())

        if np.isfinite(ok) and ok <= curr_stop:
            out["trade_status"] = "CLOSED"
            out["exit_date"] = dt_str
            out["exit_price"] = round(ok, 4)
            out["exit_reason"] = "STOP_GAP_OPEN"
            out["current_stop"] = round(curr_stop, 4)
            out["days_held"] = days_held
            out["outcome_r_after_costs"] = round(float(banked + rem * _net_r(ok)), 3)
            out["unrealized_r_after_costs"] = None
            return out
        if np.isfinite(lk) and lk <= curr_stop:
            out["trade_status"] = "CLOSED"
            out["exit_date"] = dt_str
            out["exit_price"] = round(curr_stop, 4)
            out["exit_reason"] = "STOP_HIT"
            out["current_stop"] = round(curr_stop, 4)
            out["days_held"] = days_held
            out["outcome_r_after_costs"] = round(float(banked + rem * _net_r(curr_stop)), 3)
            out["unrealized_r_after_costs"] = None
            return out
        if not tp1_hit and np.isfinite(hk) and hk >= tp1:
            tp1_hit = True
            banked += 0.5 * _net_r(tp1)
            rem = 0.5
            curr_stop = max(curr_stop, be_stop)
        if np.isfinite(hk) and hk >= tp2:
            out["trade_status"] = "CLOSED"
            out["exit_date"] = dt_str
            out["exit_price"] = round(tp2, 4)
            out["exit_reason"] = "TP2_HIT"
            out["current_stop"] = round(curr_stop, 4)
            out["days_held"] = days_held
            out["outcome_r_after_costs"] = round(float(banked + rem * _net_r(tp2)), 3)
            out["unrealized_r_after_costs"] = None
            return out
        if days_held >= max_hold_days:
            out["trade_status"] = "CLOSED"
            out["exit_date"] = dt_str
            out["exit_price"] = round(ck, 4)
            out["exit_reason"] = "TIME_MAX_HOLD"
            out["current_stop"] = round(curr_stop, 4)
            out["days_held"] = days_held
            out["outcome_r_after_costs"] = round(float(banked + rem * _net_r(ck)), 3)
            out["unrealized_r_after_costs"] = None
            return out
        if np.isfinite(ck):
            out["unrealized_r_after_costs"] = round(float(banked + rem * _net_r(ck)), 3)

    out["current_stop"] = round(curr_stop, 4)
    out["days_held"] = days_held
    return out


def backfill_tripwire_outcomes(
    events_path: str,
    daily_frames: Dict[str, Any],
    slippage_pct_by_market: Optional[Dict[str, float]] = None,
    comm_pct_by_market: Optional[Dict[str, float]] = None,
    recompute_all: bool = False,
) -> int:
    """
    Forward-log outcome tracker for `tripwire_events.jsonl`:
      - `DAILY_55D`: runs the EXACT shared `daily_trend.swing_engine.simulate_daily_55d_exit()`
        used by the backtest (trigger-day stop check + initial stop + monotonic 20-day low trail).
      - `1H_VCP`: runs stop-checked 1R/2R scale + 5-day max hold.
      - Trades remain `trade_status='OPEN'` (`outcome_r_after_costs=None`) until an actual
        stop, target, or max-hold exit occurs; never prematurely closed at next-day open.
      - `next_day_open` and `next_day_open_r_after_costs` are recorded as separate diagnostic fields.
      - Automatically recomputes legacy rows (`outcome_model_version != 'v2_stop_trail'`) and
        updates all `OPEN` rows on each EOD pass (or every row if `recompute_all=True`).
    """
    from daily_trend.swing_engine import simulate_daily_55d_exit

    p = Path(events_path)
    if not p.is_file():
        return 0
    slip_map = slippage_pct_by_market or {"US": 0.03, "NSE": 0.04}
    comm_map = comm_pct_by_market or {"US": 0.005, "NSE": 0.10}
    lines = [ln.strip() for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]
    updated = 0
    out_rows = []
    for ln in lines:
        try:
            obj = json.loads(ln)
        except Exception:
            continue

        needs_eval = (
            recompute_all
            or obj.get("outcome_model_version") != OUTCOME_MODEL_VERSION
            or obj.get("trade_status") != "CLOSED"
        )
        if needs_eval:
            sym = obj.get("symbol")
            df = daily_frames.get(sym)
            sess_str = obj.get("session_date")
            if df is not None and not df.empty and sess_str:
                mkt = str(obj.get("market", "US")).upper()
                slip_pct = float(slip_map.get(mkt, 0.03))
                comm_pct = float(comm_map.get(mkt, 0.005))
                entry = float(obj["live_price"])
                stop = float(obj["structural_stop"])
                tf_tag = str(obj.get("source_timeframe", "1H_VCP") or "1H_VCP")

                if tf_tag == "DAILY_55D":
                    res = simulate_daily_55d_exit(
                        df_daily=df,
                        entry_date=sess_str,
                        entry_price=entry,
                        initial_stop=stop,
                        slippage_pct=slip_pct,
                        commission_pct=comm_pct,
                        max_hold_days=180,
                    )
                else:
                    res = _simulate_1h_vcp_daily_exit(
                        df_daily=df,
                        entry_date=sess_str,
                        entry_price=entry,
                        initial_stop=stop,
                        slippage_pct=slip_pct,
                        commission_pct=comm_pct,
                        max_hold_days=5,
                    )

                prev_snapshot = {k: obj.get(k) for k in list(res.keys()) + ["outcome_model_version"]}
                obj.update(res)
                obj["outcome_model_version"] = OUTCOME_MODEL_VERSION
                new_snapshot = {k: obj.get(k) for k in list(res.keys()) + ["outcome_model_version"]}
                if new_snapshot != prev_snapshot:
                    updated += 1

        out_rows.append(json.dumps(obj))

    if updated > 0:
        tmp = p.with_suffix(".jsonl.tmp")
        tmp.write_text("\n".join(out_rows) + "\n", encoding="utf-8")
        os.replace(tmp, p)
    return updated


class LiveTripwireMonitor:
    """
    Stateful live-quote tripwire monitor with:
      - Consecutive-tick anti-wick confirmation
      - Session-scoped deduplication (disk-persisted in tripwire_events.jsonl)
      - 1-time-per-session Upstox 401 expiry notice
    """

    def __init__(
        self,
        cfg: Optional[TripwireConfig] = None,
        telegram_sender: Optional[Callable[[str], bool]] = None,
        env_path: Optional[str] = None,
    ) -> None:
        self.cfg = cfg or TripwireConfig.from_env()
        self.env_path = env_path
        self.data_dir = Path(self.cfg.data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.events_path = self.data_dir / "tripwire_events.jsonl"
        self.resolver = UpstoxInstrumentResolver(str(self.data_dir / "upstox_nse_instruments.json"))
        self.telegram_sender = telegram_sender or (lambda msg: dispatch_tripwire_telegram(msg, env_path=self.env_path))

        self._tick_counts: Dict[Tuple[str, str, str, str], int] = {}
        self._first_above_utc: Dict[Tuple[str, str, str, str], datetime] = {}
        self._fired_keys: set = self._load_fired_keys()
        self._token_alerted_sessions: set = set()

    def _load_fired_keys(self) -> set:
        keys = set()
        if not self.events_path.is_file():
            return keys
        for ln in self.events_path.read_text(encoding="utf-8").splitlines():
            ln = ln.strip()
            if not ln:
                continue
            try:
                obj = json.loads(ln)
                keys.add((obj.get("market"), obj.get("session_date"), obj.get("symbol"), obj.get("source_timeframe", "1H_VCP")))
            except Exception:
                continue
        return keys

    def _append_event(self, ev: TripwireEvent, fundamentals: Optional[Dict[str, Any]] = None) -> None:
        payload = asdict(ev)
        if fundamentals is not None:
            payload["fundamentals"] = fundamentals
        with self.events_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(payload) + "\n")

    def evaluate_prices(
        self,
        market: str,
        armed: Sequence[ArmedCandidate],
        prices: Dict[str, Any],
        provider_label: str,
        now_utc: Optional[datetime] = None,
    ) -> List[TripwireEvent]:
        """
        Pure state-machine evaluation of live prices/quotes against armed pivots.
        Phase 4 audit rule: logs EVERY confirmed cross to `tripwire_events.jsonl`
        (INCLUDING score < min_score_to_alert, with alert_sent=False) so forward
        analysis can verify whether score >= 70 actually outperforms score < 70.
        Returns only the events that passed `min_score_to_alert` (alertable events).
        """
        mkt = market.strip().upper()
        now_dt = now_utc or datetime.now(timezone.utc)
        now_iso = now_dt.isoformat()
        mins_to_close = _minutes_to_session_close(now_dt, mkt)
        fired_now: List[TripwireEvent] = []

        for cand in armed:
            tf_tag = getattr(cand, "source_timeframe", "1H_VCP") or "1H_VCP"
            key = (mkt, cand.session_date, cand.symbol, tf_tag)
            if key in self._fired_keys:
                continue
            raw_q = prices.get(cand.symbol)
            if isinstance(raw_q, LiveQuote):
                px = raw_q.price
                day_vol = raw_q.volume
                vwap = raw_q.vwap
            elif raw_q is not None:
                px = float(raw_q)
                day_vol = None
                vwap = None
            else:
                continue
            if px <= 0:
                continue

            ext_pct = ((px - cand.pivot) / cand.pivot) * 100.0
            if ext_pct >= self.cfg.min_extension_pct:
                if ext_pct > self.cfg.max_extension_pct:
                    # Already ran too far (gap/late chase) — do not alert
                    self._tick_counts[key] = 0
                    self._first_above_utc.pop(key, None)
                    continue

                cnt = self._tick_counts.get(key, 0) + 1
                self._tick_counts[key] = cnt
                first_ts = self._first_above_utc.setdefault(key, now_dt)
                held_sec = max(0, int((now_dt - first_ts).total_seconds()))
                req_hold_sec = self.cfg.daily_min_hold_seconds if tf_tag == "DAILY_55D" else self.cfg.min_hold_seconds

                if cnt >= self.cfg.confirm_ticks and held_sec >= req_hold_sec:
                    risk_ps = max(px - cand.structural_stop, 1e-6)
                    risk_pct = (risk_ps / px) * 100.0
                    ext_atr = round((px - cand.pivot) / cand.atr, 2) if (cand.atr and cand.atr > 0) else None
                    max_sz_pct = round(min(20.0, 100.0 / risk_pct), 1) if risk_pct > 0 else None
                    passes_score = cand.score >= self.cfg.min_score_to_alert
                    is_1h_vcp = (tf_tag == "1H_VCP")
                    telegram_allowed_for_source = (not is_1h_vcp) or self.cfg.allow_1h_vcp_telegram
                    in_close_blackout = (
                        self.cfg.skip_last_minutes > 0
                        and mins_to_close is not None
                        and 0 <= mins_to_close <= self.cfg.skip_last_minutes
                    )
                    should_send = bool(
                        passes_score
                        and self.cfg.telegram_enabled
                        and telegram_allowed_for_source
                        and not in_close_blackout
                    )
                    ev = TripwireEvent(
                        market=mkt,
                        session_date=cand.session_date,
                        symbol=cand.symbol,
                        pivot=round(cand.pivot, 4),
                        live_price=round(px, 4),
                        extension_pct=round(ext_pct, 2),
                        structural_stop=round(cand.structural_stop, 4),
                        risk_pct=round(risk_pct, 2),
                        tp1_ref=round(px + risk_ps, 4),
                        tp2_ref=round(px + 2.0 * risk_ps, 4),
                        atr=round(cand.atr, 4),
                        score=round(cand.score, 1),
                        provider=provider_label,
                        confirm_ticks=cnt,
                        time_armed_utc=cand.time_armed_utc,
                        triggered_at_utc=now_iso,
                        day_volume=day_vol,
                        vwap=round(vwap, 4) if vwap is not None else None,
                        context_summary=getattr(cand, "context_summary", "") or "",
                        source_timeframe=tf_tag,
                        hold_seconds=held_sec,
                        extension_atr=ext_atr,
                        max_size_pct_at_1pct_risk=max_sz_pct,
                        alert_sent=should_send,
                        minutes_to_close=mins_to_close,
                        factor_htf_confirmed=getattr(cand, "factor_htf_confirmed", None),
                        factor_sector_rs_pct=getattr(cand, "factor_sector_rs_pct", None),
                        factor_rs_trend=getattr(cand, "factor_rs_trend", None),
                        factor_risk_pct=getattr(cand, "factor_risk_pct", round(risk_pct, 2)),
                        factor_vdu_ratio=getattr(cand, "factor_vdu_ratio", None),
                        factor_pierced_count=getattr(cand, "factor_pierced_count", None),
                        current_stop=round(cand.structural_stop, 4),
                    )
                    self._fired_keys.add(key)
                    self._first_above_utc.pop(key, None)

                    # Optional Fundamentals-Lite sidecar (LOG-ONLY, behind FUNDAMENTALS_LITE_ENABLED)
                    fl_snap = None
                    fl_tg_on = False
                    try:
                        from breakout_scanner.fundamentals_lite import (
                            fetch_fundamentals_for_candidates,
                            is_fundamentals_lite_enabled,
                            is_fundamentals_lite_telegram_enabled,
                        )

                        if is_fundamentals_lite_enabled():
                            snaps, _ = fetch_fundamentals_for_candidates(
                                [cand.symbol], market=mkt, as_of_utc=now_dt
                            )
                            fl_snap = snaps.get(cand.symbol)
                            fl_tg_on = is_fundamentals_lite_telegram_enabled()
                    except Exception:
                        fl_snap = None
                        fl_tg_on = False

                    # Log EVERY confirmed cross (1H_VCP + DAILY_55D, including score < 70)
                    self._append_event(ev, fundamentals=fl_snap)

                    if passes_score and telegram_allowed_for_source and not in_close_blackout:
                        fired_now.append(ev)
                        if should_send:
                            self.telegram_sender(
                                format_tripwire_telegram_html(
                                    ev,
                                    fundamentals_snapshot=fl_snap,
                                    include_fundamentals_line=fl_tg_on,
                                )
                            )
            else:
                # Below pivot or below min push cushion -> reset anti-wick streak & hold timer
                self._tick_counts[key] = 0
                self._first_above_utc.pop(key, None)

        return fired_now

    def poll_market_once(self, market: str, now_utc: Optional[datetime] = None) -> Dict[str, Any]:
        """Loads today's session armed list for `market`, fetches 1 batch live quote, evaluates tripwires."""
        from zoneinfo import ZoneInfo
        mkt = market.strip().upper()
        now_ref = now_utc or datetime.now(timezone.utc)
        tz_name = "America/New_York" if mkt == "US" else ("Asia/Kolkata" if mkt == "NSE" else "UTC")
        today_local = now_ref.astimezone(ZoneInfo(tz_name)).strftime("%Y-%m-%d")
        store = ArmedListStore(get_armed_store_path(mkt, str(self.data_dir)))
        armed_1h = store.load(session_date=today_local)
        armed_daily = load_fresh_daily_armed(mkt, today_local=today_local, data_dir=str(self.data_dir))
        armed = list(armed_daily) + list(armed_1h)
        if not armed:
            return {"market": mkt, "armed": 0, "armed_daily": 0, "armed_1h": 0, "quoted": 0, "fired": 0, "error": None}

        syms = list(dict.fromkeys(c.symbol for c in armed))
        if mkt == "US":
            quotes, err = fetch_alpaca_live_quotes(syms, feed=self.cfg.alpaca_feed, env_path=self.env_path)
            provider = f"Alpaca Live ({self.cfg.alpaca_feed.upper()})"
        elif mkt == "NSE":
            quotes, err = fetch_upstox_live_quotes(syms, resolver=self.resolver, env_path=self.env_path)
            provider = "Upstox Live NSE"
            if err == "UPSTOX_TOKEN_EXPIRED_401":
                sess_key = (mkt, armed[0].session_date)
                if sess_key not in self._token_alerted_sessions:
                    self._token_alerted_sessions.add(sess_key)
                    logger.warning("[tripwire] Upstox token returned 401 Unauthorized.")
                    if self.cfg.telegram_enabled:
                        self.telegram_sender(
                            "⚠️ <b>NSE LIVE TRIPWIRE PAUSED — UPSTOX TOKEN EXPIRED</b>\n"
                            "Update <code>UPSTOX_ACCESS_TOKEN</code> in EC2 <code>.env</code> "
                            "(auto-reloads on next 30s check — no restart needed!)."
                        )
        else:
            return {"market": mkt, "armed": len(armed), "quoted": 0, "fired": 0, "error": "UNSUPPORTED_MARKET"}

        if err and not quotes:
            logger.warning(f"[tripwire] [{mkt}] Live quote fetch error: {err}")
            return {"market": mkt, "armed": len(armed), "quoted": 0, "fired": 0, "error": err}

        events = self.evaluate_prices(mkt, armed, quotes, provider_label=provider, now_utc=now_ref)
        if events:
            logger.info(f"[tripwire] [{mkt}] ⚡ Fired {len(events)} live breakout tripwire(s): {[e.symbol for e in events]}")
        return {
            "market": mkt,
            "armed": len(armed),
            "quoted": len(quotes),
            "fired": len(events),
            "symbols_fired": [e.symbol for e in events],
            "error": err,
        }
