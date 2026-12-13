"""
Automated Shadow Paper-Trading Ledger & T+5 Outcome Evaluator (20-30 US Sessions).

Strictly zero live broker orders, zero production Telegram alerts, zero options.
Tracks every pre-market alert, LATE_CHASE counterfactual, 09:46 ET open-confirmation
decision, realistic executable entry, MFE, MAE, $5/$7.50/$10 target hits & time-to-hit,
stop-loss / gap-through-stop exits, and R-normalized performance vs. Track A control.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence
import json
import sqlite3

import numpy as np
import pandas as pd

from breakout_scanner.friction import MarketFrictionEngine
from .models import (
    ExtendedHoursQuote,
    MoveStatus,
    OpenConfirmationOutcome,
    OpenConfirmationResult,
    PreMarketOpportunity,
    PreTriggerAlertState,
)
from .providers.base import USMarketClock


class ShadowPaperTradingLedger:
    """
    SQLite WAL ledger for 20-30 session shadow paper validation of Overnight & Pre-Market
    US Stock Intelligence (Track B) vs. Existing Scanner Control (Track A).
    """

    def __init__(
        self,
        db_path: str = "data/paper_trading/shadow_ledger.sqlite",
        clock: Optional[USMarketClock] = None,
        friction_engine: Optional[MarketFrictionEngine] = None,
    ) -> None:
        self.db_path = str(db_path)
        self.clock = clock or USMarketClock()
        self.friction_engine = friction_engine or MarketFrictionEngine()
        p = Path(self.db_path)
        if p.parent and str(p.parent) != ".":
            p.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS paper_alerts (
                    alert_id TEXT PRIMARY KEY,
                    session_date TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    direction INTEGER NOT NULL,
                    alert_ts_utc TEXT NOT NULL,
                    alert_ts_et TEXT NOT NULL,
                    alert_ts_sgt TEXT NOT NULL,
                    alert_state TEXT NOT NULL,
                    decision TEXT NOT NULL,
                    is_late_chase_counterfactual INTEGER NOT NULL DEFAULT 0,
                    prev_close REAL,
                    overnight_price REAL,
                    alert_price REAL,
                    alert_bid REAL,
                    alert_ask REAL,
                    alert_spread_pct REAL,
                    feed_scope TEXT,
                    breakout_trigger REAL,
                    trigger_distance_pct REAL,
                    setup_type TEXT,
                    news_category TEXT,
                    news_source TEXT,
                    news_pub_ts TEXT,
                    expected_5d_usd REAL,
                    remaining_upside_usd REAL,
                    rem_5_avail INTEGER NOT NULL DEFAULT 0,
                    rem_75_avail INTEGER NOT NULL DEFAULT 0,
                    rem_10_avail INTEGER NOT NULL DEFAULT 0,
                    move_status TEXT,
                    ranking_score REAL,
                    planned_stop REAL,
                    planned_tp1 REAL,
                    planned_tp2 REAL,
                    score_json TEXT
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS paper_trades (
                    trade_id TEXT PRIMARY KEY,
                    session_date TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    direction INTEGER NOT NULL,
                    alert_id TEXT,
                    alert_price REAL,
                    planned_stop REAL,
                    planned_tp1 REAL,
                    planned_tp2 REAL,
                    rem_5_avail INTEGER NOT NULL DEFAULT 0,
                    rem_75_avail INTEGER NOT NULL DEFAULT 0,
                    rem_10_avail INTEGER NOT NULL DEFAULT 0,
                    is_late_chase_counterfactual INTEGER NOT NULL DEFAULT 0,
                    open_price_0930 REAL,
                    open_confirm_ts_utc TEXT,
                    open_confirm_outcome TEXT,
                    actual_entry_opportunity INTEGER NOT NULL DEFAULT 0,
                    actual_entry_price REAL,
                    entry_slippage_vs_alert_usd REAL,
                    was_late_entry INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'PENDING_OPEN',
                    mfe_usd REAL DEFAULT 0.0,
                    mae_usd REAL DEFAULT 0.0,
                    mfe_r REAL DEFAULT 0.0,
                    mae_r REAL DEFAULT 0.0,
                    hit_5_target INTEGER NOT NULL DEFAULT 0,
                    hit_75_target INTEGER NOT NULL DEFAULT 0,
                    hit_10_target INTEGER NOT NULL DEFAULT 0,
                    time_to_5_days INTEGER,
                    time_to_75_days INTEGER,
                    time_to_10_days INTEGER,
                    stop_loss_hit INTEGER NOT NULL DEFAULT 0,
                    exit_reason TEXT,
                    exit_price REAL,
                    exit_date TEXT,
                    net_pnl_per_share REAL,
                    net_r_multiple REAL,
                    days_held INTEGER DEFAULT 0,
                    was_false_breakout INTEGER NOT NULL DEFAULT 0,
                    last_eval_date TEXT
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS track_a_baseline (
                    signal_id TEXT PRIMARY KEY,
                    session_date TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    signal_ts_utc TEXT NOT NULL,
                    entry_price REAL,
                    stop_loss REAL,
                    tp2 REAL,
                    exit_price REAL,
                    net_r_multiple REAL,
                    hit_5_target INTEGER NOT NULL DEFAULT 0,
                    hit_10_target INTEGER NOT NULL DEFAULT 0,
                    days_held INTEGER
                );
                """
            )
            conn.commit()

    def record_premarket_scan(
        self,
        top_opportunities: Sequence[PreMarketOpportunity],
        all_evaluated: Optional[Sequence[PreMarketOpportunity]] = None,
        now_utc: Optional[datetime] = None,
        max_counterfactuals: int = 5,
    ) -> Dict[str, int]:
        """
        Records top pre-market candidates plus up to `max_counterfactuals` LATE_CHASE /
        MOVE_EXHAUSTED rejections for counterfactual validation.
        """
        now = now_utc or datetime.now(timezone.utc)
        session_date = self.clock.trading_session_date(now)
        ny_str = self.clock.to_ny(now).isoformat()
        sgt_str = self.clock.to_sgt(now).isoformat()

        to_log: List[tuple[PreMarketOpportunity, bool]] = [(o, False) for o in top_opportunities]

        if all_evaluated:
            cf_list = [
                o for o in all_evaluated
                if (o.remaining_move.is_exhausted or o.alert_state == PreTriggerAlertState.LATE_CHASE)
                and o.quote.effective_price is not None
                and o.technical.setup_label in ("VCP", "Breakout", "Retest")
            ]
            cf_list.sort(key=lambda o: abs(o.quote.gap_pct or 0.0), reverse=True)
            for cf in cf_list[:max_counterfactuals]:
                to_log.append((cf, True))

        inserted_alerts = 0
        inserted_cf = 0
        with self._connect() as conn:
            for opp, is_cf in to_log:
                tier_tag = f"t{opp.proximity_tier_hit:g}" if opp.proximity_tier_hit is not None else "none"
                alert_id = f"{session_date}:{opp.symbol}:{opp.alert_state.value}:{tier_tag}"
                rm = opp.remaining_move
                f5 = rm.dollar_feasibility.get(5.0)
                f75 = rm.dollar_feasibility.get(7.5)
                f10 = rm.dollar_feasibility.get(10.0)
                tc = opp.news.top_catalyst

                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO paper_alerts (
                        alert_id, session_date, symbol, direction,
                        alert_ts_utc, alert_ts_et, alert_ts_sgt,
                        alert_state, decision, is_late_chase_counterfactual,
                        prev_close, overnight_price, alert_price,
                        alert_bid, alert_ask, alert_spread_pct, feed_scope,
                        breakout_trigger, trigger_distance_pct, setup_type,
                        news_category, news_source, news_pub_ts,
                        expected_5d_usd, remaining_upside_usd,
                        rem_5_avail, rem_75_avail, rem_10_avail,
                        move_status, ranking_score,
                        planned_stop, planned_tp1, planned_tp2, score_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        alert_id, session_date, opp.symbol, int(opp.direction),
                        now.isoformat(), ny_str, sgt_str,
                        opp.alert_state.value, opp.decision, int(is_cf),
                        opp.quote.prev_close, opp.quote.overnight_price, opp.quote.effective_price,
                        opp.quote.bid, opp.quote.ask, opp.quote.spread_pct, opp.quote.feed_scope,
                        opp.technical.breakout_trigger, opp.technical.distance_to_trigger_pct, opp.technical.setup_label,
                        tc.category.value if tc else None,
                        tc.article.source if tc else None,
                        tc.published_at_utc.isoformat() if tc else None,
                        rm.expected_5d_move_usd, rm.remaining_upside_usd,
                        int(bool(f5 and f5.available)),
                        int(bool(f75 and f75.available)),
                        int(bool(f10 and f10.available)),
                        rm.move_status.value, opp.score.total_score,
                        rm.stop_loss, rm.target_1, rm.target_2,
                        json.dumps({"components": opp.score.components, "penalties": opp.score.penalties}),
                    ),
                )
                if cur.rowcount == 1:
                    if is_cf:
                        inserted_cf += 1
                        # Track LATE_CHASE counterfactual directly from alert_price to prove rejections add value
                        trade_id = f"{session_date}:{opp.symbol}:CF"
                        conn.execute(
                            """
                            INSERT OR IGNORE INTO paper_trades (
                                trade_id, session_date, symbol, direction, alert_id,
                                alert_price, planned_stop, planned_tp1, planned_tp2,
                                rem_5_avail, rem_75_avail, rem_10_avail,
                                is_late_chase_counterfactual, actual_entry_opportunity,
                                actual_entry_price, was_late_entry, status
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 1, ?, 1, 'OPEN')
                            """,
                            (
                                trade_id, session_date, opp.symbol, int(opp.direction), alert_id,
                                opp.quote.effective_price, rm.stop_loss, rm.target_1, rm.target_2,
                                int(bool(f5 and f5.available)),
                                int(bool(f75 and f75.available)),
                                int(bool(f10 and f10.available)),
                                opp.quote.effective_price,
                            ),
                        )
                    else:
                        inserted_alerts += 1
            conn.commit()
        return {"session_date": session_date, "alerts_logged": inserted_alerts, "counterfactuals_logged": inserted_cf}

    def record_open_confirmation(
        self,
        results: Sequence[OpenConfirmationResult],
        open_quotes: Optional[Dict[str, ExtendedHoursQuote]] = None,
        now_utc: Optional[datetime] = None,
    ) -> Dict[str, int]:
        """
        Records 09:46 ET market-open confirmation outcomes and opens paper trades ONLY
        for CONFIRMED BUY / CONFIRMED SELL outcomes at realistic executable prices.
        """
        now = now_utc or datetime.now(timezone.utc)
        session_date = self.clock.trading_session_date(now)
        oq_map = open_quotes or {}
        confirmed = 0
        not_entered = 0

        with self._connect() as conn:
            for res in results:
                sym = res.symbol.upper()
                alert_row = conn.execute(
                    """
                    SELECT * FROM paper_alerts
                    WHERE session_date = ? AND symbol = ? AND is_late_chase_counterfactual = 0
                    ORDER BY alert_ts_utc DESC LIMIT 1
                    """,
                    (session_date, sym),
                ).fetchone()

                direction = int(alert_row["direction"]) if alert_row else (
                    -1 if res.outcome == OpenConfirmationOutcome.CONFIRMED_SELL else 1
                )
                alert_id = alert_row["alert_id"] if alert_row else None
                alert_px = alert_row["alert_price"] if alert_row else None
                planned_stop = alert_row["planned_stop"] if alert_row else None
                planned_tp1 = alert_row["planned_tp1"] if alert_row else None
                planned_tp2 = alert_row["planned_tp2"] if alert_row else None
                r5 = int(alert_row["rem_5_avail"]) if alert_row else 0
                r75 = int(alert_row["rem_75_avail"]) if alert_row else 0
                r10 = int(alert_row["rem_10_avail"]) if alert_row else 0

                is_confirmed = res.outcome in (
                    OpenConfirmationOutcome.CONFIRMED_BUY,
                    OpenConfirmationOutcome.CONFIRMED_SELL,
                )
                oq = oq_map.get(sym)
                exec_px: Optional[float] = None
                if is_confirmed:
                    if direction == 1 and oq and oq.ask:
                        exec_px = float(oq.ask)
                    elif direction == -1 and oq and oq.bid:
                        exec_px = float(oq.bid)
                    elif res.open_price:
                        # Conservative 4 bps slippage when L1 side unavailable
                        exec_px = round(float(res.open_price) * (1.0 + 0.0004 * direction), 4)

                # Guard inverted stop vs actual executable fill
                if is_confirmed and exec_px and planned_stop:
                    if (direction == 1 and planned_stop >= exec_px) or (direction == -1 and planned_stop <= exec_px):
                        planned_stop = round(exec_px * (0.975 if direction == 1 else 1.025), 4)

                slip = round((exec_px - alert_px) * direction, 4) if (exec_px and alert_px) else None
                status = "OPEN" if (is_confirmed and exec_px) else "NOT_ENTERED"
                was_late = int(res.outcome == OpenConfirmationOutcome.MOVE_EXHAUSTED)

                trade_id = f"{session_date}:{sym}:MAIN"
                conn.execute(
                    """
                    INSERT INTO paper_trades (
                        trade_id, session_date, symbol, direction, alert_id,
                        alert_price, planned_stop, planned_tp1, planned_tp2,
                        rem_5_avail, rem_75_avail, rem_10_avail,
                        is_late_chase_counterfactual,
                        open_price_0930, open_confirm_ts_utc, open_confirm_outcome,
                        actual_entry_opportunity, actual_entry_price,
                        entry_slippage_vs_alert_usd, was_late_entry, status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(trade_id) DO UPDATE SET
                        open_price_0930 = excluded.open_price_0930,
                        open_confirm_ts_utc = excluded.open_confirm_ts_utc,
                        open_confirm_outcome = excluded.open_confirm_outcome,
                        actual_entry_opportunity = excluded.actual_entry_opportunity,
                        actual_entry_price = COALESCE(paper_trades.actual_entry_price, excluded.actual_entry_price),
                        entry_slippage_vs_alert_usd = COALESCE(paper_trades.entry_slippage_vs_alert_usd, excluded.entry_slippage_vs_alert_usd),
                        status = CASE WHEN paper_trades.status = 'CLOSED' THEN 'CLOSED' ELSE excluded.status END
                    """,
                    (
                        trade_id, session_date, sym, direction, alert_id,
                        alert_px, planned_stop, planned_tp1, planned_tp2,
                        r5, r75, r10,
                        res.open_price, now.isoformat(), res.outcome.value,
                        int(status == "OPEN"), exec_px, slip, was_late, status,
                    ),
                )
                if status == "OPEN":
                    confirmed += 1
                else:
                    not_entered += 1
            conn.commit()
        return {"session_date": session_date, "confirmed_opened": confirmed, "not_entered": not_entered}

    def evaluate_open_trades(
        self,
        daily_dfs: Optional[Dict[str, pd.DataFrame]] = None,
        max_hold_days: int = 5,
        now_utc: Optional[datetime] = None,
    ) -> Dict[str, int]:
        """
        Nightly T+5 grader: updates MFE, MAE, $5/$7.50/$10 target hits, stop-loss / gap-stop,
        and 5-trading-day time exits for every OPEN shadow paper trade (and counterfactual).
        """
        with self._connect() as conn:
            open_rows = conn.execute(
                "SELECT * FROM paper_trades WHERE status = 'OPEN' ORDER BY session_date ASC"
            ).fetchall()

        if not open_rows:
            return {"evaluated": 0, "closed": 0, "still_open": 0}

        dfs = dict(daily_dfs) if daily_dfs is not None else {}
        missing_syms = sorted({str(r["symbol"]).upper() for r in open_rows if str(r["symbol"]).upper() not in dfs})
        if missing_syms:
            try:
                import yfinance as yf
                raw = yf.download(
                    tickers=missing_syms,
                    period="1mo",
                    interval="1d",
                    group_by="ticker",
                    auto_adjust=False,
                    progress=False,
                    threads=True,
                )
                if raw is not None and not raw.empty:
                    if isinstance(raw.columns, pd.MultiIndex):
                        lvl0 = set(raw.columns.get_level_values(0))
                        for sym in missing_syms:
                            if sym in lvl0:
                                sub = raw[sym][["Open", "High", "Low", "Close", "Volume"]].dropna()
                                if not sub.empty:
                                    dfs[sym] = sub
                    elif len(missing_syms) == 1:
                        sub = raw[["Open", "High", "Low", "Close", "Volume"]].dropna()
                        if not sub.empty:
                            dfs[missing_syms[0]] = sub
            except Exception:
                pass

        evaluated = 0
        closed = 0
        with self._connect() as conn:
            for r in open_rows:
                sym = str(r["symbol"]).upper()
                df = dfs.get(sym)
                entry_px = r["actual_entry_price"]
                if df is None or df.empty or not entry_px or float(entry_px) <= 0:
                    continue

                entry_px = float(entry_px)
                direction = int(r["direction"])
                stop_px = float(r["planned_stop"]) if r["planned_stop"] else round(entry_px * (0.975 if direction == 1 else 1.025), 4)
                tp2_px = float(r["planned_tp2"]) if r["planned_tp2"] else None
                risk = abs(entry_px - stop_px)
                if risk <= 1e-6:
                    risk = max(0.01, entry_px * 0.025)

                # Slice bars >= trade's session_date
                df_sorted = df.sort_index()
                bar_dates = [str(ts)[:10] for ts in df_sorted.index]
                trade_bars = [
                    (bar_dates[k], df_sorted.iloc[k])
                    for k in range(len(df_sorted))
                    if bar_dates[k] >= str(r["session_date"])
                ]
                if not trade_bars:
                    continue

                mfe = 0.0
                mae = 0.0
                hit_5 = 0
                hit_75 = 0
                hit_10 = 0
                t5 = None
                t75 = None
                t10 = None
                stop_hit = 0
                exit_reason = None
                exit_px = None
                exit_date = None
                days_held = 0

                for day_idx, (bdate, row) in enumerate(trade_bars[: max_hold_days + 1]):
                    days_held = day_idx + 1
                    o_px = float(row["Open"])
                    h_px = float(row["High"])
                    l_px = float(row["Low"])
                    c_px = float(row["Close"])

                    # Track MFE / MAE conservatively
                    if direction == 1:
                        fav = max(0.0, h_px - entry_px)
                        adv = max(0.0, entry_px - l_px)
                    else:
                        fav = max(0.0, entry_px - l_px)
                        adv = max(0.0, h_px - entry_px)

                    # Conservative stop-first ordering
                    if direction == 1:
                        if day_idx > 0 and o_px <= stop_px:
                            stop_hit = 1
                            exit_px = o_px
                            exit_reason = "STOP_GAP"
                            exit_date = bdate
                            mae = max(mae, max(0.0, entry_px - o_px))
                            break
                        if l_px <= stop_px:
                            stop_hit = 1
                            exit_px = stop_px
                            exit_reason = "STOP_LOSS"
                            exit_date = bdate
                            mae = max(mae, risk)
                            break
                    else:
                        if day_idx > 0 and o_px >= stop_px:
                            stop_hit = 1
                            exit_px = o_px
                            exit_reason = "STOP_GAP"
                            exit_date = bdate
                            mae = max(mae, max(0.0, o_px - entry_px))
                            break
                        if h_px >= stop_px:
                            stop_hit = 1
                            exit_px = stop_px
                            exit_reason = "STOP_LOSS"
                            exit_date = bdate
                            mae = max(mae, risk)
                            break

                    mfe = max(mfe, fav)
                    mae = max(mae, adv)
                    if fav >= 5.0 and not hit_5:
                        hit_5 = 1
                        t5 = days_held
                    if fav >= 7.5 and not hit_75:
                        hit_75 = 1
                        t75 = days_held
                    if fav >= 10.0 and not hit_10:
                        hit_10 = 1
                        t10 = days_held

                    if tp2_px is not None:
                        if (direction == 1 and h_px >= tp2_px) or (direction == -1 and l_px <= tp2_px):
                            exit_px = tp2_px
                            exit_reason = "TP2_HIT"
                            exit_date = bdate
                            break

                    if days_held >= max_hold_days:
                        exit_px = c_px
                        exit_reason = "TIME_EXIT_5D"
                        exit_date = bdate
                        break

                status = "CLOSED" if exit_reason is not None else "OPEN"
                net_pnl = None
                net_r = None
                was_fbo = 0
                if status == "CLOSED" and exit_px is not None:
                    fb = self.friction_engine.calculate_round_trip_friction(
                        sym, entry_px, stop_px, shares=100.0, held_overnight=(days_held > 1)
                    )
                    fee_ps = fb.total_dollar_friction / 100.0
                    net_pnl = round(((exit_px - entry_px) * direction) - fee_ps, 4)
                    net_r = round(net_pnl / risk, 3)
                    was_fbo = int(stop_hit == 1 and days_held <= 2)
                    closed += 1

                conn.execute(
                    """
                    UPDATE paper_trades SET
                        status = ?,
                        mfe_usd = ?, mae_usd = ?,
                        mfe_r = ?, mae_r = ?,
                        hit_5_target = ?, hit_75_target = ?, hit_10_target = ?,
                        time_to_5_days = ?, time_to_75_days = ?, time_to_10_days = ?,
                        stop_loss_hit = ?, exit_reason = ?, exit_price = ?, exit_date = ?,
                        net_pnl_per_share = ?, net_r_multiple = ?,
                        days_held = ?, was_false_breakout = ?, last_eval_date = ?
                    WHERE trade_id = ?
                    """,
                    (
                        status,
                        round(mfe, 4), round(mae, 4),
                        round(mfe / risk, 3), round(mae / risk, 3),
                        hit_5, hit_75, hit_10,
                        t5, t75, t10,
                        stop_hit, exit_reason, exit_px, exit_date,
                        net_pnl, net_r,
                        days_held, was_fbo, trade_bars[-1][0],
                        r["trade_id"],
                    ),
                )
                evaluated += 1
            conn.commit()
        return {"evaluated": evaluated, "closed": closed, "still_open": evaluated - closed}

    def generate_scorecard_markdown(self) -> str:
        """Generates the weekly Track B (Shadow Paper) vs. Track A & Counterfactual scorecard."""
        with self._connect() as conn:
            sessions = conn.execute("SELECT COUNT(DISTINCT session_date) FROM paper_alerts").fetchone()[0]
            alerts_cnt = conn.execute("SELECT COUNT(*) FROM paper_alerts WHERE is_late_chase_counterfactual = 0").fetchone()[0]
            cf_alerts = conn.execute("SELECT COUNT(*) FROM paper_alerts WHERE is_late_chase_counterfactual = 1").fetchone()[0]
            main_trades = conn.execute(
                "SELECT * FROM paper_trades WHERE is_late_chase_counterfactual = 0 ORDER BY session_date ASC"
            ).fetchall()
            cf_trades = conn.execute(
                "SELECT * FROM paper_trades WHERE is_late_chase_counterfactual = 1 ORDER BY session_date ASC"
            ).fetchall()

        closed_main = [t for t in main_trades if t["status"] == "CLOSED"]
        open_main = [t for t in main_trades if t["status"] == "OPEN"]
        not_entered = [t for t in main_trades if t["status"] == "NOT_ENTERED"]
        closed_cf = [t for t in cf_trades if t["status"] == "CLOSED"]

        def _summarize(rows: Sequence[sqlite3.Row]) -> Dict[str, Any]:
            if not rows:
                return {"n": 0}
            n = len(rows)
            wins = [r for r in rows if (r["net_pnl_per_share"] or 0.0) > 0]
            rw = sum(float(r["net_r_multiple"] or 0.0) for r in rows if (r["net_r_multiple"] or 0.0) > 0)
            rl = abs(sum(float(r["net_r_multiple"] or 0.0) for r in rows if (r["net_r_multiple"] or 0.0) <= 0))
            r_pf = round(rw / rl, 3) if rl > 0 else (999.0 if rw > 0 else 0.0)
            return {
                "n": n,
                "wr": round(len(wins) / n * 100.0, 2),
                "r_pf": r_pf,
                "exp_r": round(float(np.mean([float(r["net_r_multiple"] or 0.0) for r in rows])), 3),
                "avg_mfe": round(float(np.mean([float(r["mfe_usd"] or 0.0) for r in rows])), 2),
                "avg_mae": round(float(np.mean([float(r["mae_usd"] or 0.0) for r in rows])), 2),
                "h5": round(sum(int(r["hit_5_target"]) for r in rows) / n * 100.0, 2),
                "h75": round(sum(int(r["hit_75_target"]) for r in rows) / n * 100.0, 2),
                "h10": round(sum(int(r["hit_10_target"]) for r in rows) / n * 100.0, 2),
                "fbo": round(sum(int(r["was_false_breakout"]) for r in rows) / n * 100.0, 2),
                "avg_days": round(float(np.mean([int(r["days_held"] or 0) for r in rows])), 2),
            }

        s_main = _summarize(closed_main)
        s_cf = _summarize(closed_cf)
        lines = [
            "# Shadow Paper-Trading Weekly Scorecard (20–30 US Session Validation)",
            "",
            f"- **Generated:** `{self.clock.format_dual_timestamp()}`",
            f"- **Ledger DB:** `{self.db_path}`",
            f"- **Sessions Logged:** `{sessions}` / 20–30 target sessions",
            f"- **Pre-Market Alerts Logged:** `{alerts_cnt}` (`{round(alerts_cnt / sessions, 2) if sessions else 0.0}`/session) | **Late-Chase Counterfactuals:** `{cf_alerts}`",
            f"- **09:46 ET Open Confirmation:** Confirmed & Open = `{len(open_main)}`, Confirmed & Closed = `{len(closed_main)}`, Filtered Out (`NOT_ENTERED`) = `{len(not_entered)}`",
            "",
            "---",
            "",
            "## 1. Track B Performance (Closed Confirmed Paper Trades)",
            "",
        ]
        if s_main["n"] == 0:
            lines.append("_No closed confirmed paper trades yet. Waiting for first T+5 evaluations._")
        else:
            lines.extend([
                "| Metric | Track B Confirmed | LATE_CHASE Counterfactual | Promotion Gate |",
                "|---|---:|---:|---|",
                f"| Closed Trades | `{s_main['n']}` | `{s_cf['n']}` | `>= 25` (or 30 sessions) |",
                f"| Win Rate | `{s_main['wr']}%` | `{s_cf.get('wr', 'N/A')}%` | Track B > Track A |",
                f"| R-Normalized Profit Factor | `{s_main['r_pf']}` | `{s_cf.get('r_pf', 'N/A')}` | `>= 1.25` |",
                f"| Expectancy (R) | `{s_main['exp_r']:+.3f}R` | `{s_cf.get('exp_r', 0.0):+.3f}R` | `> +0.15R` |",
                f"| Avg MFE / Avg MAE | `+${s_main['avg_mfe']:.2f}` / `-${s_main['avg_mae']:.2f}` | `N/A` | MFE > MAE |",
                f"| `$5` / `$7.50` / `$10` Hit Rates | `{s_main['h5']}%` / `{s_main['h75']}%` / `{s_main['h10']}%` | `{s_cf.get('h5', 'N/A')}%` / `{s_cf.get('h75', 'N/A')}%` / `{s_cf.get('h10', 'N/A')}%` | `$5 >= 45%` on `$100+` |",
                f"| Early Stop-Out (`<=2d`) | `{s_main['fbo']}%` | `{s_cf.get('fbo', 'N/A')}%` | `<= 30%` |",
                f"| Avg Holding Days | `{s_main['avg_days']}d` | `{s_cf.get('avg_days', 'N/A')}d` | `2.0–5.0d` |",
            ])

            lines.extend(["", "### Breakdown by Price Tier (Closed Confirmed Trades)", ""])
            lines.append("| Price Tier | N | Win Rate | R-PF | Expectancy (R) | `$5` Hit | `$7.50` Hit | `$10` Hit |")
            lines.append("|---|---:|---:|---:|---:|---:|---:|---:|")
            for lbl, lo, hi in [("<$100", 0, 100), ("$100-$200", 100, 200), (">$200", 200, 1e9)]:
                sub = [r for r in closed_main if lo <= float(r["actual_entry_price"] or 0) < hi]
                if sub:
                    ss = _summarize(sub)
                    lines.append(
                        f"| `{lbl}` | `{ss['n']}` | `{ss['wr']}%` | `{ss['r_pf']}` | `{ss['exp_r']:+.3f}R` | "
                        f"`{ss['h5']}%` | `{ss['h75']}%` | `{ss['h10']}%` |"
                    )

        return "\n".join(lines) + "\n"
