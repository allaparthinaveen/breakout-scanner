"""Strictly read-only US options REST client for ``https://data.alpaca.markets`` (P4).

Hard rules:
- Data host ONLY (``https://data.alpaca.markets``). Never calls any Alpaca trading host (R5).
- Always passes through ``RateLimitedHttpClient`` (<= 150 calls/min) and batches up to 100
  option symbols per snapshot call (verified HTTP 200 in P2.2 Item 4).
- Missing bid, ask, IV, Greeks, or timestamps stay ``None`` (Rule R6 — never fabricated).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Mapping, Sequence

from options.core.flags import OptionsFlags
from options.core.rate_limiter import (
    RateLimitedHttpClient,
    SlidingWindowRateLimiter,
    fetch_snapshots_batched,
)
from options.core.types import (
    Contract,
    DataFeed,
    Greeks,
    Market,
    OptionRight,
    Quote,
)
from options.research.probe_alpaca import (
    PROD_DATA_HOST,
    ReadOnlyHttpClient,
    UrllibReadOnlyClient,
    _alpaca_headers,
    _extract_snapshots_map,
    _parse_numeric_field,
)
from options.research.probe_p2_2_live import parse_occ_symbol, select_atm_straddles

UTC = timezone.utc
MAX_BATCH_SYMBOLS = 100
TRADING_HOST_MARKERS = ("paper-api.alpaca.markets", "api.alpaca.markets", "/v2/orders", "/v2/account")


@dataclass(frozen=True)
class SnapshotBundle:
    """Raw + parsed snapshot result with exact per-call UTC request timestamp."""

    req_ts_utc: datetime
    raw_snapshots: dict[str, dict[str, Any]]
    quotes: dict[str, Quote]


def _assert_data_host_only(url: str) -> None:
    lower = url.lower()
    if not lower.startswith(PROD_DATA_HOST.lower()):
        raise ValueError(f"R5 violation: non-data-host URL refused: {url}")
    for marker in TRADING_HOST_MARKERS:
        if marker in lower:
            raise ValueError(f"R5 violation: trading endpoint refused: {url}")


def snapshot_to_quote(
    symbol: str,
    raw_snap: Mapping[str, Any],
    *,
    feed: DataFeed = DataFeed.INDICATIVE,
) -> Quote | None:
    """Convert one Alpaca option snapshot dict into an immutable ``Quote`` (R6-safe)."""
    parsed = parse_occ_symbol(symbol)
    if parsed is None:
        return None
    underlying, expiry, right_str, strike = parsed
    contract = Contract(
        symbol=symbol,
        underlying=underlying,
        market=Market.US,
        expiry=expiry,
        strike=strike,
        right=OptionRight.CALL if right_str == "C" else OptionRight.PUT,
        multiplier=100,
        is_monthly=None,
    )

    lq = raw_snap.get("latestQuote") or raw_snap.get("latest_quote") or {}
    if not isinstance(lq, Mapping):
        lq = {}
    lt = raw_snap.get("latestTrade") or raw_snap.get("latest_trade") or {}
    if not isinstance(lt, Mapping):
        lt = {}
    gr = raw_snap.get("greeks")
    daily = raw_snap.get("dailyBar") or raw_snap.get("daily_bar") or {}
    if not isinstance(daily, Mapping):
        daily = {}

    bid, _ = _parse_numeric_field(lq, ("bp", "bid_price"))
    ask, _ = _parse_numeric_field(lq, ("ap", "ask_price"))
    bs_f, _ = _parse_numeric_field(lq, ("bs", "bid_size"))
    as_f, _ = _parse_numeric_field(lq, ("as", "ask_size"))
    last, _ = _parse_numeric_field(lt, ("p", "price"))
    iv, _ = _parse_numeric_field(raw_snap, ("impliedVolatility", "implied_volatility"))
    vol_f, _ = _parse_numeric_field(daily, ("v", "volume"))

    quote_ts: datetime | None = None
    ts_raw = lq.get("t", lq.get("timestamp"))
    if ts_raw:
        try:
            quote_ts = datetime.fromisoformat(str(ts_raw).replace("Z", "+00:00")).astimezone(UTC)
        except ValueError:
            quote_ts = None

    greeks_obj: Greeks | None = None
    if isinstance(gr, Mapping) and gr:
        d, _ = _parse_numeric_field(gr, ("delta",))
        g, _ = _parse_numeric_field(gr, ("gamma",))
        th, _ = _parse_numeric_field(gr, ("theta",))
        v, _ = _parse_numeric_field(gr, ("vega",))
        rh, _ = _parse_numeric_field(gr, ("rho",))
        if any(x is not None for x in (d, g, th, v, rh)):
            greeks_obj = Greeks(delta=d, gamma=g, theta=th, vega=v, rho=rh)

    return Quote(
        contract=contract,
        bid=bid,
        ask=ask,
        bid_size=int(bs_f) if bs_f is not None else None,
        ask_size=int(as_f) if as_f is not None else None,
        last=last,
        iv=iv,
        greeks=greeks_obj,
        open_interest=None,  # Confirmed ABSENT_IN_RESPONSE on Alpaca data snapshots
        volume=int(vol_f) if vol_f is not None else None,
        quote_ts=quote_ts,
        feed=feed,
    )


class AlpacaUsDataClient:
    """Rate-limited, read-only US options snapshot & spot client (data host only)."""

    def __init__(
        self,
        flags: OptionsFlags,
        *,
        http_client: ReadOnlyHttpClient | None = None,
        max_calls_per_minute: int = 150,
        limiter: SlidingWindowRateLimiter | None = None,
        batch_size: int = MAX_BATCH_SYMBOLS,
        feed: str = "indicative",
    ) -> None:
        self.flags = flags
        self.feed = feed
        self.feed_enum = DataFeed.OPRA if feed.lower() == "opra" else DataFeed.INDICATIVE
        self.batch_size = min(max(1, batch_size), MAX_BATCH_SYMBOLS)
        raw = http_client or UrllibReadOnlyClient()
        self._client = RateLimitedHttpClient(
            raw,
            limiter=limiter or SlidingWindowRateLimiter(max_calls_per_minute=max_calls_per_minute),
        )

    def fetch_latest_spot(self, ticker: str) -> float | None:
        url = f"{PROD_DATA_HOST}/v2/stocks/{ticker}/trades/latest"
        _assert_data_host_only(url)
        resp = self._client.get(
            url,
            headers=_alpaca_headers(self.flags),
            params={"feed": "iex"},
        )
        if isinstance(resp.json_body, Mapping):
            trade = resp.json_body.get("trade")
            if isinstance(trade, Mapping):
                p, _ = _parse_numeric_field(trade, ("p", "price"))
                if p is not None and p > 0.0:
                    return p
        return None

    def fetch_chain_snapshots_around_spot(
        self,
        ticker: str,
        *,
        spot: float,
        as_of_date: date,
        min_dte: int = 5,
        max_dte: int = 45,
        strike_band_pct: float = 0.06,
    ) -> SnapshotBundle:
        """Fetch ATM chain snapshots for one underlying within strike & DTE bounds."""
        url = f"{PROD_DATA_HOST}/v1beta1/options/snapshots/{ticker}"
        _assert_data_host_only(url)
        req_utc = datetime.now(UTC)
        resp = self._client.get(
            url,
            headers=_alpaca_headers(self.flags),
            params={
                "feed": self.feed,
                "strike_price_gte": f"{spot * (1.0 - strike_band_pct):.2f}",
                "strike_price_lte": f"{spot * (1.0 + strike_band_pct):.2f}",
                "expiration_date_gte": (as_of_date + timedelta(days=min_dte)).isoformat(),
                "expiration_date_lte": (as_of_date + timedelta(days=max_dte)).isoformat(),
                "limit": "200",
            },
        )
        raw_map = {str(k): dict(v) for k, v in _extract_snapshots_map(resp.json_body).items()}
        quotes: dict[str, Quote] = {}
        for sym, snap in raw_map.items():
            q = snapshot_to_quote(sym, snap, feed=self.feed_enum)
            if q is not None:
                quotes[sym] = q
        return SnapshotBundle(req_ts_utc=req_utc, raw_snapshots=raw_map, quotes=quotes)

    def fetch_snapshots_for_symbols(self, symbols: Sequence[str]) -> SnapshotBundle:
        """Fetch latest snapshots for specific OCC symbols in batches of <= 100."""
        url = f"{PROD_DATA_HOST}/v1beta1/options/snapshots"
        _assert_data_host_only(url)
        req_utc = datetime.now(UTC)
        raw_map, _ = fetch_snapshots_batched(
            self._client,
            base_url=url,
            symbols=list(dict.fromkeys(symbols)),
            headers=_alpaca_headers(self.flags),
            feed=self.feed,
            batch_size=self.batch_size,
        )
        clean_raw = {str(k): dict(v) for k, v in raw_map.items() if isinstance(v, Mapping)}
        quotes: dict[str, Quote] = {}
        for sym, snap in clean_raw.items():
            q = snapshot_to_quote(sym, snap, feed=self.feed_enum)
            if q is not None:
                quotes[sym] = q
        return SnapshotBundle(req_ts_utc=req_utc, raw_snapshots=clean_raw, quotes=quotes)

    def select_atm_5plus_and_30dte(
        self,
        ticker: str,
        *,
        as_of_date: date,
        min_dte_short: int = 5,
        target_dte_long: int = 30,
    ) -> tuple[float | None, dict[str, tuple[str, str] | None], SnapshotBundle | None]:
        """Fetch spot + ATM chain and select nearest 5+DTE and ~30DTE ATM straddles."""
        spot = self.fetch_latest_spot(ticker)
        if spot is None:
            return None, {"5plus_dte": None, "30_dte": None}, None
        bundle = self.fetch_chain_snapshots_around_spot(
            ticker, spot=spot, as_of_date=as_of_date, min_dte=min_dte_short
        )
        selected = select_atm_straddles(
            bundle.raw_snapshots,
            spot=spot,
            as_of_date=as_of_date,
            min_dte_short=min_dte_short,
            target_dte_long=target_dte_long,
        )
        return spot, selected, bundle
