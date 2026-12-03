"""P4 US Shadow Observation Engine (Option 3 — US v2 Signed Package).

Responsibilities:
1. Verify ``SIGNATURE.json``, frozen v2 registries, frozen universe hashes, and ledger
   ``config_hash`` consistency at startup (refuses to run on any mismatch).
2. Morning earnings fetch (< 12:00 ET) + pre-entry revalidation (<= 30m before 15:55 ET)
   via ``options.core.data_quality.validate_confirmed_earnings`` (with dual-class dedupe).
3. ``H0-US-v2`` sole US decision cost-gate capture (final date-verified volume gate,
   stale-quote exclusion tracking, all-events & gated pass rates, burn-in exclusion).
4. ``H1a-US-v2`` & ``H1b-US-v2`` descriptive-only (``DEV``, non-graduation) shadow capture
   using Method B (``horizon_matched_price``, carried ``<= 0.80x``) across all four fill
   scenarios (``MID``, ``P75``, ``FULL``, ``STRESS2X``) into write-once ``OptionsLedger``.
5. Fixed 40-name intraday spread panel (5x/day — strictly INFORMATION-ONLY, not H0 verdict).
6. Daily ATM ~30 DTE IV capture on the 40-name list to build H2 IV history.

No alerts (P5), no WebSocket (P6), no trading-host calls (R5), no legacy imports (R2).
"""

from __future__ import annotations

from datetime import date, datetime, time, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from options.core.costs import UsCostSchedule, default_us_cost_schedule
from options.core.data_quality import (
    EarningsFetchRecord,
    RejectionReason,
    check_executable_quote,
    check_snapshot_freshness,
)
from options.core.execution import LegQuotePair, simulate_round_trip
from options.core.flags import OptionsFlags, load_flags, verify_startup_safety
from options.core.implied_move import (
    compute_horizon_matched_realized_moves,
    compute_method_b_horizon_matched_price,
)
from options.core.ledger import LedgerRow
from options.core.market_calendar import US_TZ, h1a_schedule, h1b_schedule, is_trading_day
from options.core.rate_limiter import SlidingWindowRateLimiter
from options.core.types import (
    Contract,
    DataFeed,
    DataQualityStatus,
    EarningsEvent,
    Greeks,
    Market,
    OptionRight,
    Quote,
    TradeLeg,
)
from options.research.probe_alpaca import ReadOnlyHttpClient
from options.us.data_client import AlpacaUsDataClient, SnapshotBundle
from options.us.earnings import (
    EarningsFetcher,
    deduplicate_dual_class_tickers,
    fetch_yfinance_upcoming_earnings_record,
    revalidate_earnings_for_entry,
)
from options.us.signature import (
    DEFAULT_SIGNATURE_PATH,
    VerifiedUsV2Package,
    verify_us_v2_signature,
)
from options.us.store import UsShadowStore
from options.us.volume_gate import evaluate_straddle_volume_gate

UTC = timezone.utc
ClosesLoader = Callable[[str], Mapping[date, float]]


def _quote_to_dict(q: Quote) -> dict[str, Any]:
    return {
        "contract": q.contract.to_dict(),
        "bid": q.bid,
        "ask": q.ask,
        "bid_size": q.bid_size,
        "ask_size": q.ask_size,
        "last": q.last,
        "iv": q.iv,
        "greeks": (
            {
                "delta": q.greeks.delta,
                "gamma": q.greeks.gamma,
                "theta": q.greeks.theta,
                "vega": q.greeks.vega,
                "rho": q.greeks.rho,
            }
            if q.greeks is not None
            else None
        ),
        "open_interest": q.open_interest,
        "volume": q.volume,
        "quote_ts": q.quote_ts.isoformat() if q.quote_ts is not None else None,
        "feed": q.feed.value,
    }


def _quote_from_dict(d: Mapping[str, Any]) -> Quote:
    c = d["contract"]
    contract = Contract(
        symbol=str(c["symbol"]),
        underlying=str(c["underlying"]),
        market=Market(str(c["market"])),
        expiry=date.fromisoformat(str(c["expiry"])),
        strike=float(c["strike"]),
        right=OptionRight(str(c["right"])),
        multiplier=int(c["multiplier"]) if c.get("multiplier") is not None else None,
        is_monthly=c.get("is_monthly"),
    )
    gr_raw = d.get("greeks")
    greeks = (
        Greeks(
            delta=gr_raw.get("delta"),
            gamma=gr_raw.get("gamma"),
            theta=gr_raw.get("theta"),
            vega=gr_raw.get("vega"),
            rho=gr_raw.get("rho"),
        )
        if isinstance(gr_raw, Mapping)
        else None
    )
    qts_raw = d.get("quote_ts")
    qts = datetime.fromisoformat(str(qts_raw)).astimezone(UTC) if qts_raw else None
    return Quote(
        contract=contract,
        bid=d.get("bid"),
        ask=d.get("ask"),
        bid_size=d.get("bid_size"),
        ask_size=d.get("ask_size"),
        last=d.get("last"),
        iv=d.get("iv"),
        greeks=greeks,
        open_interest=d.get("open_interest"),
        volume=d.get("volume"),
        quote_ts=qts,
        feed=DataFeed(str(d.get("feed", DataFeed.INDICATIVE.value))),
    )


def _compute_h0_entry_round_trip_cost_pct(
    call_q: Quote,
    put_q: Quote,
    *,
    cost_schedule: UsCostSchedule,
) -> tuple[float | None, float | None]:
    """Return (entry_spread_pct, estimated_round_trip_cost_pct) for an ATM straddle."""
    if call_q.mid is None or put_q.mid is None:
        return None, None
    assert call_q.bid is not None and call_q.ask is not None
    assert put_q.bid is not None and put_q.ask is not None
    mult_c = call_q.contract.multiplier or 100
    mult_p = put_q.contract.multiplier or 100
    spread_dollars = (call_q.ask - call_q.bid) * mult_c + (put_q.ask - put_q.bid) * mult_p
    mid_dollars = call_q.mid * mult_c + put_q.mid * mult_p
    if mid_dollars <= 0.0:
        return None, None
    entry_spread_pct = spread_dollars / mid_dollars
    fees = cost_schedule.calculate_round_trip(
        entry_notional=mid_dollars,
        exit_notional=mid_dollars,
        total_contracts_per_side=2,
    )
    rt_cost_pct = (spread_dollars + fees.total_cost) / mid_dollars
    return entry_spread_pct, rt_cost_pct


class UsShadowEngine:
    """Standalone US P4 shadow REST observation engine."""

    def __init__(
        self,
        *,
        flags: OptionsFlags | None = None,
        signature_path: Path | str = DEFAULT_SIGNATURE_PATH,
        repo_root: Path | str = Path("."),
        db_path: Path | str | None = None,
        http_client: ReadOnlyHttpClient | None = None,
        rate_limiter: SlidingWindowRateLimiter | None = None,
        earnings_fetcher: EarningsFetcher | None = None,
        closes_loader: ClosesLoader | None = None,
        cost_schedule: UsCostSchedule | None = None,
    ) -> None:
        self.flags = flags or load_flags()
        verify_startup_safety(self.flags)

        self.repo_root = Path(repo_root)
        self.package: VerifiedUsV2Package = verify_us_v2_signature(
            signature_path=signature_path,
            repo_root=self.repo_root,
        )
        self.db_path = Path(db_path) if db_path is not None else (Path(self.flags.data_dir) / "ledger_us.sqlite")
        self.store = UsShadowStore(self.db_path)

        # Refuse startup if ledger already has rows with a mismatched config_hash
        self.store.verify_h0_hash(
            self.package.h0_registry.experiment_id,
            self.package.h0_registry.sha256,
        )
        self.store.ledger.verify_experiment_hash(
            self.package.h1a_registry.experiment_id,
            self.package.h1a_registry.sha256,
        )
        self.store.ledger.verify_experiment_hash(
            self.package.h1b_registry.experiment_id,
            self.package.h1b_registry.sha256,
        )

        self.data_client = AlpacaUsDataClient(
            self.flags, http_client=http_client, limiter=rate_limiter
        )
        self._earnings_fetcher: EarningsFetcher = earnings_fetcher or (
            lambda t: fetch_yfinance_upcoming_earnings_record(t)
        )
        self._closes_loader = closes_loader
        self.cost_schedule = cost_schedule or default_us_cost_schedule()

        self.forward_start_date = date.fromisoformat(
            str(self.package.h0_registry.parameters["forward_start_date"])
        )
        self.deduped_universe = tuple(
            deduplicate_dual_class_tickers(self.package.universe_tickers)
        )

    def close(self) -> None:
        self.store.close()

    def __enter__(self) -> UsShadowEngine:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _require_enabled_for_live_capture(self) -> None:
        if not self.flags.enabled or not self.flags.us_enabled:
            raise RuntimeError(
                "US shadow engine is disabled by default (set OPTIONS_ENABLED=true and "
                "OPTIONS_US_ENABLED=true to run capture tasks)."
            )

    def _matching_event_for_session(
        self,
        records: Sequence[EarningsFetchRecord],
        *,
        entry_session_date: date,
    ) -> tuple[EarningsFetchRecord | None, bool, bool]:
        """Return (record, is_h1a_entry, is_h1b_entry) if any upcoming event enters today."""
        for rec in records:
            if rec.earnings_date is None:
                continue
            ev = EarningsEvent(
                underlying=rec.underlying,
                market=Market.US,
                earnings_date=rec.earnings_date,
                timing=rec.timing,
                source=rec.source,
            )
            w_a = h1a_schedule(ev)
            w_b = h1b_schedule(ev)
            is_a = w_a is not None and w_a.entry_dt.date() == entry_session_date
            is_b = w_b is not None and w_b.entry_dt.date() == entry_session_date
            if is_a or is_b:
                return rec, is_a, is_b
        return None, False, False

    def run_morning_earnings_check(
        self,
        *,
        now_et: datetime | None = None,
        tickers: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """Fetch morning (<12:00 ET) confirmed earnings for universe & store for 15:55 revalidation."""
        self._require_enabled_for_live_capture()
        et_now = (now_et or datetime.now(US_TZ)).astimezone(US_TZ)
        session_d = et_now.date()
        if not is_trading_day(Market.US, session_d):
            return {"status": "SKIPPED_NON_TRADING_DAY", "session_date": session_d.isoformat(), "saved": 0}

        universe = list(tickers) if tickers is not None else list(self.deduped_universe)
        saved = 0
        errors = 0
        for ticker in universe:
            try:
                recs = list(self._earnings_fetcher(ticker))
            except Exception:  # noqa: BLE001
                errors += 1
                continue
            rec, is_a, is_b = self._matching_event_for_session(recs, entry_session_date=session_d)
            if rec is not None and (is_a or is_b):
                self.store.save_morning_earnings_fetch(session_d, rec)
                saved += 1

        return {
            "status": "OK",
            "session_date": session_d.isoformat(),
            "tickers_checked": len(universe),
            "morning_fetches_saved": saved,
            "errors": errors,
        }

    def _evaluate_method_b(
        self,
        *,
        ticker: str,
        earnings_date: date,
        expiry: date,
        entry_session_date: date,
        call_q: Quote,
        put_q: Quote,
        spot: float | None,
        all_records: Sequence[EarningsFetchRecord],
        max_ratio: float,
    ) -> dict[str, Any]:
        if self._closes_loader is None:
            return {
                "method": "horizon_matched_price",
                "accepted": False,
                "should_fire": False,
                "rejection_reason": "closes_loader_not_configured",
            }
        closes = self._closes_loader(ticker)
        prior_evs = [
            EarningsEvent(
                underlying=r.underlying,
                market=Market.US,
                earnings_date=r.earnings_date,
                timing=r.timing,
                source=r.source,
            )
            for r in all_records
            if r.earnings_date is not None and r.earnings_date < earnings_date
        ]
        dte_cal = (expiry - entry_session_date).days
        prior_moves = compute_horizon_matched_realized_moves(
            prior_evs,
            closes,
            dte_calendar_days=dte_cal,
            before_event_date=earnings_date,
        )
        ev_res = compute_method_b_horizon_matched_price(
            call_mid=call_q.mid,
            put_mid=put_q.mid,
            spot=spot,
            prior_horizon_moves=prior_moves,
            max_ratio=max_ratio,
        )
        return {
            "method": ev_res.method,
            "accepted": ev_res.accepted,
            "should_fire": ev_res.should_fire,
            "implied_move": ev_res.implied_move,
            "comparator": ev_res.comparator,
            "ratio": ev_res.ratio,
            "rejection_reason": ev_res.rejection_reason.value if ev_res.rejection_reason else None,
            "note": ev_res.note,
        }

    def run_entry_capture(
        self,
        *,
        now_et: datetime | None = None,
        tickers: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """Run 15:55 ET entry capture for H0-US-v2 (sole decision test) + H1a/H1b-US-v2 (DEV descriptive)."""
        self._require_enabled_for_live_capture()
        et_now = (now_et or datetime.now(US_TZ)).astimezone(US_TZ)
        session_d = et_now.date()
        if not is_trading_day(Market.US, session_d):
            return {"status": "SKIPPED_NON_TRADING_DAY", "session_date": session_d.isoformat()}

        is_burn_in = session_d < self.forward_start_date
        h0_params = self.package.h0_registry.parameters
        h1a_params = self.package.h1a_registry.parameters
        h1b_params = self.package.h1b_registry.parameters

        entry_cutoff_dt = datetime.combine(session_d, time(15, 55), tzinfo=US_TZ)
        staleness_limit = float(h0_params["staleness_limit_sec"])
        max_rt_cost = float(h0_params["max_round_trip_cost_pct"])
        min_prev_vol = int(h0_params["min_prev_session_vol"])
        min_curr_vol = int(h0_params["min_curr_session_vol"])
        min_curr_trades = int(h0_params["min_curr_session_trades"])

        universe = list(tickers) if tickers is not None else list(self.deduped_universe)
        h0_logged = 0
        positions_opened = 0
        rejected_logged = 0

        for ticker in universe:
            try:
                recs = list(self._earnings_fetcher(ticker))
            except Exception:  # noqa: BLE001
                continue
            pre_rec, is_a, is_b = self._matching_event_for_session(recs, entry_session_date=session_d)
            if pre_rec is None or not (is_a or is_b):
                continue

            morning_rec = self.store.load_morning_earnings_fetch(session_d, ticker)
            confirmed = revalidate_earnings_for_entry(
                morning_fetch=morning_rec,
                pre_entry_fetch=pre_rec,
                entry_session_date=session_d,
                entry_cutoff_dt=entry_cutoff_dt,
            )
            reval_meta = {
                "is_confirmed": confirmed.is_confirmed,
                "source": confirmed.source,
                "earnings_date": confirmed.earnings_date.isoformat() if confirmed.earnings_date else None,
                "timing": confirmed.timing.value,
                "morning_fetched_ts": (
                    confirmed.morning_fetched_ts.isoformat() if confirmed.morning_fetched_ts else None
                ),
                "pre_entry_fetched_ts": (
                    confirmed.pre_entry_fetched_ts.isoformat() if confirmed.pre_entry_fetched_ts else None
                ),
                "rejection_reasons": [r.value for r in confirmed.rejection_reasons],
                "notes": list(confirmed.notes),
            }

            ed_str = (
                confirmed.earnings_date.isoformat()
                if confirmed.earnings_date is not None
                else (pre_rec.earnings_date.isoformat() if pre_rec.earnings_date else session_d.isoformat())
            )
            created_utc = et_now.astimezone(UTC).isoformat()

            # If earnings revalidation failed -> log explicit rejection (never drop silently)
            if not confirmed.is_confirmed:
                rej_str = ",".join(r.value for r in confirmed.rejection_reasons) or "earnings_unconfirmed"
                if is_a:
                    self.store.record_h0_event_idempotent(
                        {
                            "event_id": f"H0-US-v2-{ticker}-{ed_str}",
                            "experiment_id": self.package.h0_registry.experiment_id,
                            "config_hash": self.package.h0_registry.sha256,
                            "underlying": ticker,
                            "earnings_date": ed_str,
                            "entry_session_date": session_d.isoformat(),
                            "is_burn_in": is_burn_in,
                            "passed_volume_gate": False,
                            "stale_quote_excluded": False,
                            "call_symbol": None,
                            "put_symbol": None,
                            "entry_spread_pct": None,
                            "round_trip_cost_pct": None,
                            "passed_cost_gate": False,
                            "earnings_revalidation": reval_meta,
                            "volume_gate": {"passed": False, "rejection_reasons": ["earnings_unconfirmed"]},
                            "rejection_reason": rej_str,
                            "created_ts": created_utc,
                        }
                    )
                    h0_logged += 1
                for is_strat, reg in ((is_a, self.package.h1a_registry), (is_b, self.package.h1b_registry)):
                    if not is_strat:
                        continue
                    self.store.record_ledger_row_idempotent(
                        LedgerRow(
                            signal_id=f"{reg.experiment_id}-{ticker}-{ed_str}",
                            experiment_id=reg.experiment_id,
                            strategy_id=reg.strategy_id,
                            strategy_version=reg.strategy_version,
                            config_hash=reg.sha256,
                            market=Market.US.value,
                            underlying=ticker,
                            contracts=[],
                            data_feed=self.data_client.feed,
                            data_quality_status=DataQualityStatus.REJECTED.value,
                            quote_timestamps=[],
                            entry_assumption="FULL_ASK_BUY",
                            exit_assumption="FULL_BID_SELL",
                            scenario_fills=None,
                            simulated_costs={
                                "data_role": "DEV",
                                "implied_move_method": str(reg.parameters["implied_move_method"]),
                                "is_burn_in": is_burn_in,
                                "earnings_revalidation": reval_meta,
                            },
                            rejection_reason=rej_str,
                            created_ts=created_utc,
                        )
                    )
                    rejected_logged += 1
                continue

            # Earnings confirmed -> fetch live ATM >= 5 DTE straddle
            spot, selected, bundle = self.data_client.select_atm_5plus_and_30dte(
                ticker,
                as_of_date=session_d,
                min_dte_short=int(h0_params["min_calendar_days_after_event"]),
            )
            pair = selected.get("5plus_dte")
            if bundle is None or pair is None:
                rej_str = RejectionReason.INCOMPLETE_OPTION_CHAIN.value
                if is_a:
                    self.store.record_h0_event_idempotent(
                        {
                            "event_id": f"H0-US-v2-{ticker}-{ed_str}",
                            "experiment_id": self.package.h0_registry.experiment_id,
                            "config_hash": self.package.h0_registry.sha256,
                            "underlying": ticker,
                            "earnings_date": ed_str,
                            "entry_session_date": session_d.isoformat(),
                            "is_burn_in": is_burn_in,
                            "passed_volume_gate": False,
                            "stale_quote_excluded": True,
                            "call_symbol": None,
                            "put_symbol": None,
                            "entry_spread_pct": None,
                            "round_trip_cost_pct": None,
                            "passed_cost_gate": False,
                            "earnings_revalidation": reval_meta,
                            "volume_gate": {"passed": False, "rejection_reasons": [rej_str]},
                            "rejection_reason": rej_str,
                            "created_ts": created_utc,
                        }
                    )
                    h0_logged += 1
                continue

            call_sym, put_sym = pair
            call_q = bundle.quotes.get(call_sym)
            put_q = bundle.quotes.get(put_sym)
            call_raw = bundle.raw_snapshots.get(call_sym)
            put_raw = bundle.raw_snapshots.get(put_sym)

            # Evaluate FINAL date-verified volume gate independently on call & put
            vol_res = evaluate_straddle_volume_gate(
                call_symbol=call_sym,
                call_snapshot=call_raw,
                put_symbol=put_sym,
                put_snapshot=put_raw,
                entry_session_date=session_d,
                min_prev_session_vol=min_prev_vol,
                min_curr_session_vol=min_curr_vol,
                min_curr_session_trades=min_curr_trades,
            )

            # Evaluate quote executability & staleness (<= 60s)
            stale_excluded = False
            quote_reasons: list[str] = []
            if call_q is None or put_q is None:
                stale_excluded = True
                quote_reasons.append(RejectionReason.MISSING_LEG.value)
            else:
                for q in (call_q, put_q):
                    ex_chk = check_executable_quote(q)
                    if ex_chk.is_rejected:
                        quote_reasons.extend(r.value for r in ex_chk.reasons)
                    fr_chk = check_snapshot_freshness(
                        q, as_of=bundle.req_ts_utc, staleness_limit_sec=staleness_limit
                    )
                    if fr_chk.is_rejected:
                        stale_excluded = True
                        quote_reasons.extend(r.value for r in fr_chk.reasons)

            entry_sp_pct: float | None = None
            rt_cost_pct: float | None = None
            passed_cost_gate = False
            if not stale_excluded and not quote_reasons and call_q is not None and put_q is not None:
                entry_sp_pct, rt_cost_pct = _compute_h0_entry_round_trip_cost_pct(
                    call_q, put_q, cost_schedule=self.cost_schedule
                )
                if rt_cost_pct is not None and rt_cost_pct <= max_rt_cost:
                    passed_cost_gate = True

            # Record H0-US-v2 observation on H1a earnings-entry session
            if is_a:
                h0_rej = ",".join(dict.fromkeys(quote_reasons)) if quote_reasons else (
                    None if vol_res.passed else ",".join(vol_res.rejection_reasons)
                )
                self.store.record_h0_event_idempotent(
                    {
                        "event_id": f"H0-US-v2-{ticker}-{ed_str}",
                        "experiment_id": self.package.h0_registry.experiment_id,
                        "config_hash": self.package.h0_registry.sha256,
                        "underlying": ticker,
                        "earnings_date": ed_str,
                        "entry_session_date": session_d.isoformat(),
                        "is_burn_in": is_burn_in,
                        "passed_volume_gate": vol_res.passed,
                        "stale_quote_excluded": stale_excluded,
                        "call_symbol": call_sym,
                        "put_symbol": put_sym,
                        "entry_spread_pct": entry_sp_pct,
                        "round_trip_cost_pct": rt_cost_pct,
                        "passed_cost_gate": passed_cost_gate,
                        "earnings_revalidation": reval_meta,
                        "volume_gate": vol_res.to_dict(),
                        "rejection_reason": h0_rej,
                        "created_ts": created_utc,
                    }
                )
                h0_logged += 1

            # Open descriptive H1a-US-v2 / H1b-US-v2 shadow positions (or log immediate quote rejection)
            ev_obj = EarningsEvent(
                underlying=ticker,
                market=Market.US,
                earnings_date=confirmed.earnings_date,
                timing=confirmed.timing,
                source=confirmed.source,
            )
            for is_strat, reg, sched_fn in (
                (is_a, self.package.h1a_registry, h1a_schedule),
                (is_b, self.package.h1b_registry, h1b_schedule),
            ):
                if not is_strat:
                    continue
                win = sched_fn(ev_obj)
                if win is None:
                    continue
                sig_id = f"{reg.experiment_id}-{ticker}-{ed_str}"
                if stale_excluded or quote_reasons or call_q is None or put_q is None:
                    rej_str = ",".join(dict.fromkeys(quote_reasons)) or "invalid_entry_quotes"
                    self.store.record_ledger_row_idempotent(
                        LedgerRow(
                            signal_id=sig_id,
                            experiment_id=reg.experiment_id,
                            strategy_id=reg.strategy_id,
                            strategy_version=reg.strategy_version,
                            config_hash=reg.sha256,
                            market=Market.US.value,
                            underlying=ticker,
                            contracts=[
                                c.contract.to_dict() for c in (call_q, put_q) if c is not None
                            ],
                            data_feed=self.data_client.feed,
                            data_quality_status=DataQualityStatus.REJECTED.value,
                            quote_timestamps=[
                                (q.quote_ts.isoformat() if q and q.quote_ts else None)
                                for q in (call_q, put_q)
                            ],
                            entry_assumption="FULL_ASK_BUY",
                            exit_assumption="FULL_BID_SELL",
                            scenario_fills=None,
                            simulated_costs={
                                "data_role": "DEV",
                                "implied_move_method": str(reg.parameters["implied_move_method"]),
                                "is_burn_in": is_burn_in,
                                "volume_gate": vol_res.to_dict(),
                                "earnings_revalidation": reval_meta,
                            },
                            rejection_reason=rej_str,
                            created_ts=created_utc,
                        )
                    )
                    rejected_logged += 1
                    continue

                method_b_info = self._evaluate_method_b(
                    ticker=ticker,
                    earnings_date=confirmed.earnings_date,  # type: ignore[arg-type]
                    expiry=call_q.contract.expiry,
                    entry_session_date=session_d,
                    call_q=call_q,
                    put_q=put_q,
                    spot=spot,
                    all_records=recs,
                    max_ratio=float(reg.parameters["implied_to_realized_max_ratio"]),
                )
                opened = self.store.save_open_position(
                    {
                        "signal_id": sig_id,
                        "experiment_id": reg.experiment_id,
                        "strategy_id": reg.strategy_id,
                        "strategy_version": reg.strategy_version,
                        "config_hash": reg.sha256,
                        "implied_move_method": str(reg.parameters["implied_move_method"]),
                        "underlying": ticker,
                        "earnings_date": ed_str,
                        "entry_session_date": session_d.isoformat(),
                        "exit_session_date": win.exit_dt.date().isoformat(),
                        "exit_time_local": str(reg.parameters["exit_time_local"]),
                        "is_burn_in": is_burn_in,
                        "call_symbol": call_sym,
                        "put_symbol": put_sym,
                        "spot_entry": spot,
                        "entry_call": _quote_to_dict(call_q),
                        "entry_put": _quote_to_dict(put_q),
                        "method_b": method_b_info,
                        "volume_gate": vol_res.to_dict(),
                        "earnings_revalidation": reval_meta,
                        "entry_ts_utc": bundle.req_ts_utc.isoformat(),
                    }
                )
                if opened:
                    positions_opened += 1

        return {
            "status": "OK",
            "session_date": session_d.isoformat(),
            "is_burn_in": is_burn_in,
            "h0_events_logged": h0_logged,
            "positions_opened": positions_opened,
            "rejected_logged": rejected_logged,
        }

    def run_exit_capture(self, *, now_et: datetime | None = None) -> dict[str, Any]:
        """Capture exit snapshots for due open descriptive positions & write immutable ledger rows."""
        self._require_enabled_for_live_capture()
        et_now = (now_et or datetime.now(US_TZ)).astimezone(US_TZ)
        session_d = et_now.date()
        due = self.store.fetch_due_open_positions(session_d)
        if not due:
            return {"status": "OK", "session_date": session_d.isoformat(), "closed": 0}

        syms = [s for p in due for s in (p["call_symbol"], p["put_symbol"])]
        exit_bundle: SnapshotBundle = self.data_client.fetch_snapshots_for_symbols(syms)
        staleness_limit = float(self.package.h0_registry.parameters["staleness_limit_sec"])
        closed = 0

        for pos in due:
            entry_call = _quote_from_dict(pos["entry_call"])
            entry_put = _quote_from_dict(pos["entry_put"])
            exit_call = exit_bundle.quotes.get(pos["call_symbol"])
            exit_put = exit_bundle.quotes.get(pos["put_symbol"])
            entry_as_of = datetime.fromisoformat(pos["entry_ts_utc"]).astimezone(UTC)
            spot_exit = self.data_client.fetch_latest_spot(pos["underlying"])

            if exit_call is None or exit_put is None:
                row = LedgerRow(
                    signal_id=pos["signal_id"],
                    experiment_id=pos["experiment_id"],
                    strategy_id=pos["strategy_id"],
                    strategy_version=pos["strategy_version"],
                    config_hash=pos["config_hash"],
                    market=Market.US.value,
                    underlying=pos["underlying"],
                    contracts=[entry_call.contract.to_dict(), entry_put.contract.to_dict()],
                    data_feed=self.data_client.feed,
                    data_quality_status=DataQualityStatus.REJECTED.value,
                    quote_timestamps=[
                        entry_call.quote_ts.isoformat() if entry_call.quote_ts else None,
                        entry_put.quote_ts.isoformat() if entry_put.quote_ts else None,
                        exit_call.quote_ts.isoformat() if exit_call and exit_call.quote_ts else None,
                        exit_put.quote_ts.isoformat() if exit_put and exit_put.quote_ts else None,
                    ],
                    entry_assumption="FULL_ASK_BUY",
                    exit_assumption="FULL_BID_SELL",
                    scenario_fills=None,
                    simulated_costs={
                        "data_role": "DEV",
                        "implied_move_method": pos["implied_move_method"],
                        "is_burn_in": bool(pos["is_burn_in"]),
                        "method_b": pos["method_b"],
                        "volume_gate": pos["volume_gate"],
                        "earnings_revalidation": pos["earnings_revalidation"],
                    },
                    rejection_reason=RejectionReason.MISSING_LEG.value,
                    created_ts=exit_bundle.req_ts_utc.isoformat(),
                )
            else:
                leg_pairs = (
                    LegQuotePair(
                        leg=TradeLeg(contract=entry_call.contract, quantity=1),
                        entry_quote=entry_call,
                        exit_quote=exit_call,
                    ),
                    LegQuotePair(
                        leg=TradeLeg(contract=entry_put.contract, quantity=1),
                        entry_quote=entry_put,
                        exit_quote=exit_put,
                    ),
                )
                # Log all events unfiltered at simulation time (filter at analysis time)
                sim = simulate_round_trip(
                    leg_pairs,
                    entry_as_of=entry_as_of,
                    exit_as_of=exit_bundle.req_ts_utc,
                    cost_schedule=self.cost_schedule,
                    staleness_limit_sec=staleness_limit,
                    max_entry_spread_pct=None,
                    spot_entry=pos.get("spot_entry"),
                    spot_exit=spot_exit,
                    expected_leg_count=2,
                )
                scenarios_dict = (
                    {k.value: v.to_dict() for k, v in sim.scenarios.items()}
                    if sim.accepted
                    else None
                )
                rej_str = (
                    ",".join(r.value for r in sim.rejection_reasons)
                    if sim.rejection_reasons
                    else None
                )
                row = LedgerRow(
                    signal_id=pos["signal_id"],
                    experiment_id=pos["experiment_id"],
                    strategy_id=pos["strategy_id"],
                    strategy_version=pos["strategy_version"],
                    config_hash=pos["config_hash"],
                    market=Market.US.value,
                    underlying=pos["underlying"],
                    contracts=[entry_call.contract.to_dict(), entry_put.contract.to_dict()],
                    data_feed=self.data_client.feed,
                    data_quality_status=sim.quality_status.value,
                    quote_timestamps=[
                        entry_call.quote_ts.isoformat() if entry_call.quote_ts else None,
                        entry_put.quote_ts.isoformat() if entry_put.quote_ts else None,
                        exit_call.quote_ts.isoformat() if exit_call.quote_ts else None,
                        exit_put.quote_ts.isoformat() if exit_put.quote_ts else None,
                    ],
                    entry_assumption="FULL_ASK_BUY",
                    exit_assumption="FULL_BID_SELL",
                    scenario_fills=scenarios_dict,
                    simulated_costs={
                        "data_role": "DEV",
                        "implied_move_method": pos["implied_move_method"],
                        "is_burn_in": bool(pos["is_burn_in"]),
                        "legging_risk_flag": sim.legging_risk_flag,
                        "entry_spread_pct": sim.entry_spread_pct,
                        "method_b": pos["method_b"],
                        "volume_gate": pos["volume_gate"],
                        "earnings_revalidation": pos["earnings_revalidation"],
                    },
                    rejection_reason=rej_str,
                    created_ts=exit_bundle.req_ts_utc.isoformat(),
                )

            self.store.record_ledger_row_idempotent(row)
            self.store.mark_position_closed(pos["signal_id"], exit_bundle.req_ts_utc.isoformat())
            closed += 1

        return {"status": "OK", "session_date": session_d.isoformat(), "closed": closed}

    def run_panel_40_sample(
        self,
        *,
        now_et: datetime | None = None,
        sample_slot: str = "slot_1",
    ) -> dict[str, Any]:
        """Record INFORMATION-ONLY intraday spread sample on the fixed 40-name list."""
        self._require_enabled_for_live_capture()
        et_now = (now_et or datetime.now(US_TZ)).astimezone(US_TZ)
        session_d = et_now.date()
        is_burn_in = session_d < self.forward_start_date
        logged = 0

        for bucket, tickers in self.package.panel40_buckets.items():
            for ticker in tickers:
                spot, selected, bundle = self.data_client.select_atm_5plus_and_30dte(
                    ticker, as_of_date=session_d
                )
                if bundle is None:
                    continue
                chosen_syms = [
                    s for pair in selected.values() if pair is not None for s in pair
                ]
                for sym in dict.fromkeys(chosen_syms):
                    q = bundle.quotes.get(sym)
                    if q is None:
                        continue
                    age = (
                        (bundle.req_ts_utc - q.quote_ts).total_seconds()
                        if q.quote_ts is not None
                        else None
                    )
                    dte = (q.contract.expiry - session_d).days
                    inserted = self.store.record_panel40_sample_idempotent(
                        {
                            "sample_id": f"p40-{session_d.isoformat()}-{sample_slot}-{sym}",
                            "sample_ts_utc": bundle.req_ts_utc.isoformat(),
                            "bucket": bucket,
                            "underlying": ticker,
                            "symbol": sym,
                            "expiry": q.contract.expiry.isoformat(),
                            "dte": dte,
                            "bid": q.bid,
                            "ask": q.ask,
                            "mid": q.mid,
                            "spread_pct": q.spread_pct_of_mid,
                            "quote_ts_utc": q.quote_ts.isoformat() if q.quote_ts else None,
                            "quote_age_sec": age,
                            "iv": q.iv,
                            "is_burn_in": is_burn_in,
                            "note": "information_only_not_part_of_h0_verdict",
                        }
                    )
                    if inserted:
                        logged += 1

        return {
            "status": "OK",
            "session_date": session_d.isoformat(),
            "sample_slot": sample_slot,
            "is_burn_in": is_burn_in,
            "samples_logged": logged,
            "role": "information_only_not_part_of_h0_verdict",
        }

    def run_daily_iv30_capture(self, *, now_et: datetime | None = None) -> dict[str, Any]:
        """Capture daily ATM ~30DTE IV on the 40-name list to build H2 IV history (R6-safe)."""
        self._require_enabled_for_live_capture()
        et_now = (now_et or datetime.now(US_TZ)).astimezone(US_TZ)
        session_d = et_now.date()
        is_burn_in = session_d < self.forward_start_date
        logged = 0

        for bucket, tickers in self.package.panel40_buckets.items():
            for ticker in tickers:
                spot, selected, bundle = self.data_client.select_atm_5plus_and_30dte(
                    ticker, as_of_date=session_d
                )
                pair_30 = selected.get("30_dte")
                if bundle is None or pair_30 is None:
                    inserted = self.store.record_iv30_daily_idempotent(
                        {
                            "capture_id": f"iv30-{session_d.isoformat()}-{ticker}",
                            "capture_date": session_d.isoformat(),
                            "capture_ts_utc": et_now.astimezone(UTC).isoformat(),
                            "bucket": bucket,
                            "underlying": ticker,
                            "call_symbol": None,
                            "put_symbol": None,
                            "dte": None,
                            "call_iv": None,
                            "put_iv": None,
                            "atm_iv_mid": None,
                            "spot": spot,
                            "call_bid": None,
                            "call_ask": None,
                            "put_bid": None,
                            "put_ask": None,
                            "is_burn_in": is_burn_in,
                        }
                    )
                    if inserted:
                        logged += 1
                    continue

                c_sym, p_sym = pair_30
                cq = bundle.quotes.get(c_sym)
                pq = bundle.quotes.get(p_sym)
                c_iv = cq.iv if cq is not None else None
                p_iv = pq.iv if pq is not None else None
                atm_iv = (
                    (c_iv + p_iv) / 2.0
                    if (c_iv is not None and p_iv is not None)
                    else None
                )
                dte = (cq.contract.expiry - session_d).days if cq is not None else None
                inserted = self.store.record_iv30_daily_idempotent(
                    {
                        "capture_id": f"iv30-{session_d.isoformat()}-{ticker}",
                        "capture_date": session_d.isoformat(),
                        "capture_ts_utc": bundle.req_ts_utc.isoformat(),
                        "bucket": bucket,
                        "underlying": ticker,
                        "call_symbol": c_sym,
                        "put_symbol": p_sym,
                        "dte": dte,
                        "call_iv": c_iv,
                        "put_iv": p_iv,
                        "atm_iv_mid": atm_iv,
                        "spot": spot,
                        "call_bid": cq.bid if cq else None,
                        "call_ask": cq.ask if cq else None,
                        "put_bid": pq.bid if pq else None,
                        "put_ask": pq.ask if pq else None,
                        "is_burn_in": is_burn_in,
                    }
                )
                if inserted:
                    logged += 1

        return {
            "status": "OK",
            "capture_date": session_d.isoformat(),
            "is_burn_in": is_burn_in,
            "iv30_rows_logged": logged,
        }

    def render_h0_report(
        self,
        *,
        feed_validation_completed: bool = False,
        feed_validation_median_ratio: float | None = None,
    ) -> dict[str, Any]:
        """Compute mechanical H0-US-v2 summary with all required signed outputs."""
        params = self.package.h0_registry.parameters
        return self.store.summarize_h0_events(
            experiment_id=self.package.h0_registry.experiment_id,
            forward_start_date=self.forward_start_date,
            min_valid_gated_events=int(params["min_valid_gated_events"]),
            min_passing_fraction=float(params["min_passing_event_fraction"]),
            feed_validation_completed=feed_validation_completed,
            feed_validation_median_ratio=feed_validation_median_ratio,
            max_median_spread_ratio=float(params["pre_verdict_max_median_spread_ratio"]),
        )
