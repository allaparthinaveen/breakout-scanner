"""
Atomic SQLite Paper-Trading Ledger for Daily Trend (`S1`/`S2`) & Monthly Core (`S5`)
====================================================================================
Tracks the complete zero-lookahead paper lifecycle:
  1. EOD signal logged as `PENDING_OPEN` with `max_entry_price` (+2.5% gap cap).
  2. On the next completed session, fills at real `Open[t+1]` + slippage (or marks
     `SKIPPED_GAP` if `Open > max_entry_price`), with pessimistic same-bar SL check.
  3. Every evening updates monotonic trailing stops, checks stop hits, queues
     `SMA50_EXIT` for next open, and marks portfolio equity vs benchmark.
  4. Tracks Monthly Momentum Core (`S5`) baskets and rebalance executions with full
     US (0.07% RT) / NSE (0.28% RT) friction.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence
import json
import sqlite3

import numpy as np
import pandas as pd

from .config import MarketDailyConfig
from .momentum_engine import MonthlyBasketPlan
from .swing_engine import (
    PositionTrailUpdate,
    SwingSignalCandidate,
    compute_initial_stop,
    compute_position_shares,
    evaluate_open_position_update,
)


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS swing_signals (
    signal_id TEXT PRIMARY KEY,
    market TEXT NOT NULL,
    strategy TEXT NOT NULL,
    symbol TEXT NOT NULL,
    signal_date TEXT NOT NULL,
    signal_close REAL NOT NULL,
    breakout_level REAL NOT NULL,
    max_entry_price REAL NOT NULL,
    atr14 REAL NOT NULL,
    est_initial_stop REAL NOT NULL,
    score REAL NOT NULL,
    status TEXT NOT NULL,            -- PENDING_OPEN, FILLED, SKIPPED_GAP, SKIPPED_SLOTS, EXPIRED
    resolved_date TEXT,
    notes TEXT,
    created_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS swing_positions (
    trade_id TEXT PRIMARY KEY,
    signal_id TEXT NOT NULL,
    market TEXT NOT NULL,
    strategy TEXT NOT NULL,
    symbol TEXT NOT NULL,
    entry_date TEXT NOT NULL,
    raw_entry_price REAL NOT NULL,
    entry_price REAL NOT NULL,       -- Incl. entry slippage
    initial_stop REAL NOT NULL,
    current_stop REAL NOT NULL,
    highest_high REAL NOT NULL,
    shares INTEGER NOT NULL,
    notional REAL NOT NULL,
    status TEXT NOT NULL,            -- OPEN, PENDING_EXIT_OPEN, CLOSED
    last_eval_date TEXT,
    last_close REAL,
    days_held INTEGER DEFAULT 0,
    exit_date TEXT,
    raw_exit_price REAL,
    exit_price REAL,
    exit_reason TEXT,
    net_pnl REAL,
    net_ret_pct REAL,
    net_r REAL,
    updated_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS monthly_state (
    market TEXT PRIMARY KEY,
    equity REAL NOT NULL,
    cash REAL NOT NULL,
    last_rebalance_date TEXT,
    regime_label TEXT,
    holdings_json TEXT NOT NULL,     -- {symbol: {shares, avg_price, weight_pct}}
    pending_plan_json TEXT,          -- Queued EOD plan awaiting next-open execution
    updated_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS monthly_history (
    rebalance_id TEXT PRIMARY KEY,
    market TEXT NOT NULL,
    signal_date TEXT NOT NULL,
    exec_date TEXT NOT NULL,
    regime_label TEXT NOT NULL,
    target_exposure REAL NOT NULL,
    equity_before REAL NOT NULL,
    equity_after REAL NOT NULL,
    period_ret_pct REAL NOT NULL,
    holdings_json TEXT NOT NULL,
    created_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS equity_snapshots (
    snapshot_id TEXT PRIMARY KEY,
    market TEXT NOT NULL,
    sleeve TEXT NOT NULL,            -- SWING or MONTHLY
    as_of_date TEXT NOT NULL,
    equity REAL NOT NULL,
    cash REAL NOT NULL,
    open_positions INTEGER NOT NULL,
    benchmark_close REAL,
    created_utc TEXT NOT NULL
);
"""


class DailyTrendPaperLedger:
    def __init__(self, db_path: str = "data/daily_trend/paper_ledger.sqlite") -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)

    # ------------------------------------------------------------------
    # SWING SLEEVE HELPERS
    # ------------------------------------------------------------------
    def get_swing_equity_and_cash(self, cfg: MarketDailyConfig, frames: Optional[Dict[str, pd.DataFrame]] = None) -> Dict[str, Any]:
        with self._connect() as conn:
            closed_pnl = conn.execute(
                "SELECT COALESCE(SUM(net_pnl), 0.0) FROM swing_positions WHERE market = ? AND status = 'CLOSED'",
                (cfg.market,),
            ).fetchone()[0]
            open_rows = conn.execute(
                "SELECT * FROM swing_positions WHERE market = ? AND status IN ('OPEN', 'PENDING_EXIT_OPEN')",
                (cfg.market,),
            ).fetchall()

        realized_eq = float(cfg.starting_equity) + float(closed_pnl)
        invested_cost = sum(float(r["notional"]) for r in open_rows)
        unrealized = 0.0
        for r in open_rows:
            px = float(r["last_close"] or r["entry_price"])
            if frames and r["symbol"] in frames and not frames[r["symbol"]].empty:
                px = float(frames[r["symbol"]]["Close"].iloc[-1])
            unrealized += (px - float(r["entry_price"])) * int(r["shares"])

        mtm_equity = realized_eq + unrealized
        free_cash = max(0.0, realized_eq - invested_cost)
        return {
            "starting_equity": float(cfg.starting_equity),
            "realized_equity": round(realized_eq, 2),
            "mtm_equity": round(mtm_equity, 2),
            "free_cash": round(free_cash, 2),
            "open_count": len(open_rows),
            "open_symbols": [r["symbol"] for r in open_rows],
            "open_rows": [dict(r) for r in open_rows],
        }

    def _close_swing_position(
        self,
        conn: sqlite3.Connection,
        pos: Dict[str, Any],
        exit_date: str,
        raw_exit: float,
        reason: str,
        days_held: int,
        cfg: MarketDailyConfig,
    ) -> Dict[str, Any]:
        slip = cfg.slippage_pct / 100.0
        comm = cfg.commission_pct / 100.0
        eff_exit = raw_exit * (1.0 - slip)
        entry_px = float(pos["entry_price"])
        raw_entry = float(pos["raw_entry_price"])
        shares = int(pos["shares"])
        init_stop = float(pos["initial_stop"])

        comm_total = (raw_entry + raw_exit) * comm * shares
        net_pnl = (eff_exit - entry_px) * shares - comm_total
        net_ret_pct = (net_pnl / float(pos["notional"])) * 100.0 if float(pos["notional"]) > 0 else 0.0
        risk_ps = max(entry_px - init_stop, 1e-6)
        net_r = (net_pnl / (risk_ps * shares)) if shares > 0 else 0.0
        now_iso = datetime.now(timezone.utc).isoformat()

        conn.execute(
            """
            UPDATE swing_positions
            SET status='CLOSED', exit_date=?, raw_exit_price=?, exit_price=?, exit_reason=?,
                net_pnl=?, net_ret_pct=?, net_r=?, days_held=?, last_eval_date=?, updated_utc=?
            WHERE trade_id=?
            """,
            (
                exit_date, round(raw_exit, 4), round(eff_exit, 4), reason,
                round(net_pnl, 2), round(net_ret_pct, 2), round(net_r, 3),
                int(days_held), exit_date, now_iso, pos["trade_id"],
            ),
        )
        return {
            "trade_id": pos["trade_id"],
            "symbol": pos["symbol"],
            "exit_date": exit_date,
            "exit_price": round(eff_exit, 4),
            "exit_reason": reason,
            "net_pnl": round(net_pnl, 2),
            "net_ret_pct": round(net_ret_pct, 2),
            "net_r": round(net_r, 3),
            "days_held": int(days_held),
        }

    def process_pending_and_open_swings(
        self,
        frames: Dict[str, pd.DataFrame],
        cfg: MarketDailyConfig,
    ) -> Dict[str, Any]:
        """
        1. Executes any `PENDING_EXIT_OPEN` positions at next session's real `Open`.
        2. Evaluates all `OPEN` positions for stop hits, trailing-stop raises, or SMA50 exits.
        3. Resolves `PENDING_OPEN` signals against the next trading day's real `Open`
           (enforcing `+2.5%` gap-up cap & slot limits!).
        """
        closed_today: List[Dict[str, Any]] = []
        filled_today: List[Dict[str, Any]] = []
        skipped_today: List[Dict[str, Any]] = []
        trail_updates: List[PositionTrailUpdate] = []
        now_iso = datetime.now(timezone.utc).isoformat()

        # Step A: Process PENDING_EXIT_OPEN first (frees slots/cash before new entries!)
        with self._connect() as conn:
            pend_exits = conn.execute(
                "SELECT * FROM swing_positions WHERE market=? AND status='PENDING_EXIT_OPEN'",
                (cfg.market,),
            ).fetchall()
            for r in pend_exits:
                pos = dict(r)
                df = frames.get(pos["symbol"])
                if df is None or df.empty:
                    continue
                eval_dt = pd.Timestamp(pos["last_eval_date"]).normalize()
                after = df[df.index > eval_dt]
                if after.empty:
                    continue
                next_dt = str(pd.Timestamp(after.index[0]).date())
                raw_exit = float(after.iloc[0]["Open"])
                days_held = int((df.index <= after.index[0]).sum() - (df.index <= pd.Timestamp(pos["entry_date"])).sum())
                closed_today.append(
                    self._close_swing_position(conn, pos, next_dt, raw_exit, pos.get("exit_reason") or "SMA50_EXIT", days_held, cfg)
                )

        # Step B: Evaluate OPEN positions for stop hits / trailing stop updates
        with self._connect() as conn:
            open_rows = [
                dict(r) for r in conn.execute(
                    "SELECT * FROM swing_positions WHERE market=? AND status='OPEN'",
                    (cfg.market,),
                ).fetchall()
            ]
            for pos in open_rows:
                df = frames.get(pos["symbol"])
                if df is None or df.empty:
                    continue
                upd = evaluate_open_position_update(pos, df, cfg)
                if upd is None:
                    continue
                trail_updates.append(upd)

                if upd.action in ("EXIT_STOP_HIT", "EXIT_TIME") and upd.exit_price_if_hit is not None:
                    closed_today.append(
                        self._close_swing_position(
                            conn, pos, upd.as_of_date, upd.exit_price_if_hit, upd.action, upd.days_held, cfg
                        )
                    )
                elif upd.action == "EXIT_NEXT_OPEN_SMA50":
                    conn.execute(
                        """
                        UPDATE swing_positions
                        SET status='PENDING_EXIT_OPEN', current_stop=?, highest_high=?, last_close=?,
                            last_eval_date=?, days_held=?, exit_reason='SMA50_EXIT', updated_utc=?
                        WHERE trade_id=?
                        """,
                        (upd.new_stop, upd.highest_high, upd.last_close, upd.as_of_date, upd.days_held, now_iso, pos["trade_id"]),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE swing_positions
                        SET current_stop=?, highest_high=?, last_close=?, last_eval_date=?, days_held=?, updated_utc=?
                        WHERE trade_id=?
                        """,
                        (upd.new_stop, upd.highest_high, upd.last_close, upd.as_of_date, upd.days_held, now_iso, pos["trade_id"]),
                    )

        # Step C: Resolve PENDING_OPEN signals at next completed bar's Open
        acct = self.get_swing_equity_and_cash(cfg, frames)
        equity = acct["mtm_equity"]
        free_cash = acct["free_cash"]
        open_count = acct["open_count"]
        held_syms = {s.upper() for s in acct["open_symbols"]}

        with self._connect() as conn:
            pending = conn.execute(
                "SELECT * FROM swing_signals WHERE market=? AND status='PENDING_OPEN' ORDER BY signal_date ASC, score DESC",
                (cfg.market,),
            ).fetchall()

            for r in pending:
                sig = dict(r)
                sym = sig["symbol"]
                df = frames.get(sym)
                if df is None or df.empty:
                    continue
                sig_dt = pd.Timestamp(sig["signal_date"]).normalize()
                after = df[df.index > sig_dt]
                if after.empty:
                    continue  # Next trading session has not completed yet

                fill_dt = str(pd.Timestamp(after.index[0]).date())
                bar = after.iloc[0]
                raw_open = float(bar["Open"])
                bar_high = float(bar["High"])
                bar_low = float(bar["Low"])
                bar_close = float(bar["Close"])

                # Guard 1: Gap-up protection (+2.5% cap)
                if raw_open > float(sig["max_entry_price"]):
                    conn.execute(
                        "UPDATE swing_signals SET status='SKIPPED_GAP', resolved_date=?, notes=? WHERE signal_id=?",
                        (fill_dt, f"Open {raw_open:.2f} > max_entry {sig['max_entry_price']:.2f}", sig["signal_id"]),
                    )
                    skipped_today.append({"symbol": sym, "reason": "SKIPPED_GAP", "open": raw_open, "cap": sig["max_entry_price"]})
                    continue

                # Guard 2: Slot / duplicate symbol protection
                if open_count >= cfg.max_active_trades or sym.upper() in held_syms:
                    conn.execute(
                        "UPDATE swing_signals SET status='SKIPPED_SLOTS', resolved_date=?, notes=? WHERE signal_id=?",
                        (fill_dt, f"Slots full ({open_count}/{cfg.max_active_trades}) or already held", sig["signal_id"]),
                    )
                    skipped_today.append({"symbol": sym, "reason": "SKIPPED_SLOTS"})
                    continue

                # Compute exact fill, initial stop & shares
                eff_entry = round(raw_open * (1.0 + cfg.slippage_pct / 100.0), 4)
                init_stop = compute_initial_stop(raw_open, float(sig["atr14"]), cfg)
                shares = compute_position_shares(eff_entry, init_stop, equity, free_cash, cfg)
                if shares <= 0:
                    conn.execute(
                        "UPDATE swing_signals SET status='SKIPPED_SLOTS', resolved_date=?, notes='Insufficient cash' WHERE signal_id=?",
                        (fill_dt, sig["signal_id"]),
                    )
                    continue

                notional = round(shares * eff_entry, 2)
                trade_id = f"{cfg.market}:{sym}:{fill_dt}"
                conn.execute(
                    """
                    INSERT OR IGNORE INTO swing_positions (
                        trade_id, signal_id, market, strategy, symbol, entry_date, raw_entry_price,
                        entry_price, initial_stop, current_stop, highest_high, shares, notional,
                        status, last_eval_date, last_close, days_held, updated_utc
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', ?, ?, 0, ?)
                    """,
                    (
                        trade_id, sig["signal_id"], cfg.market, cfg.swing_strategy, sym, fill_dt,
                        round(raw_open, 4), eff_entry, init_stop, init_stop, round(max(raw_open, bar_high), 4),
                        shares, notional, fill_dt, round(bar_close, 4), now_iso,
                    ),
                )
                conn.execute(
                    "UPDATE swing_signals SET status='FILLED', resolved_date=?, notes=? WHERE signal_id=?",
                    (fill_dt, f"Filled {shares} @ {eff_entry:.2f}", sig["signal_id"]),
                )

                # Pessimistic same-bar stop check on entry day!
                pos_dict = {
                    "trade_id": trade_id, "symbol": sym, "entry_price": eff_entry, "raw_entry_price": raw_open,
                    "initial_stop": init_stop, "shares": shares, "notional": notional,
                }
                if bar_low <= init_stop:
                    raw_exit = min(raw_open, init_stop) if raw_open < init_stop else init_stop
                    closed_today.append(self._close_swing_position(conn, pos_dict, fill_dt, raw_exit, "SAME_BAR_SL", 0, cfg))
                else:
                    open_count += 1
                    held_syms.add(sym.upper())
                    free_cash = max(0.0, free_cash - notional)
                    filled_today.append({"symbol": sym, "fill_date": fill_dt, "entry_price": eff_entry, "stop": init_stop, "shares": shares})

        return {
            "filled_today": filled_today,
            "skipped_today": skipped_today,
            "closed_today": closed_today,
            "trail_updates": trail_updates,
        }

    def queue_eod_signals(self, candidates: Sequence[SwingSignalCandidate], cfg: MarketDailyConfig) -> List[SwingSignalCandidate]:
        """Logs new EOD candidates as `PENDING_OPEN` (deduped by signal_id)."""
        queued: List[SwingSignalCandidate] = []
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            for c in candidates:
                sig_id = f"{c.market}:{c.symbol}:{c.signal_date}"
                exists = conn.execute("SELECT 1 FROM swing_signals WHERE signal_id=?", (sig_id,)).fetchone()
                if exists:
                    continue
                conn.execute(
                    """
                    INSERT INTO swing_signals (
                        signal_id, market, strategy, symbol, signal_date, signal_close,
                        breakout_level, max_entry_price, atr14, est_initial_stop, score,
                        status, created_utc
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING_OPEN', ?)
                    """,
                    (
                        sig_id, c.market, c.strategy, c.symbol, c.signal_date, c.signal_close,
                        c.breakout_level, c.max_entry_price, c.atr14, c.est_initial_stop,
                        c.score, now_iso,
                    ),
                )
                queued.append(c)
        return queued

    # ------------------------------------------------------------------
    # MONTHLY MOMENTUM CORE (`S5`) HELPERS
    # ------------------------------------------------------------------
    def get_monthly_state(self, cfg: MarketDailyConfig) -> Dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM monthly_state WHERE market=?", (cfg.market,)).fetchone()
        if row is None:
            return {
                "market": cfg.market,
                "equity": float(cfg.starting_equity),
                "cash": float(cfg.starting_equity),
                "last_rebalance_date": None,
                "regime_label": None,
                "holdings": {},
                "pending_plan": None,
            }
        return {
            "market": row["market"],
            "equity": float(row["equity"]),
            "cash": float(row["cash"]),
            "last_rebalance_date": row["last_rebalance_date"],
            "regime_label": row["regime_label"],
            "holdings": json.loads(row["holdings_json"] or "{}"),
            "pending_plan": json.loads(row["pending_plan_json"]) if row["pending_plan_json"] else None,
        }

    def is_monthly_rebalance_due(self, cfg: MarketDailyConfig, as_of_date: str, bench_df: Optional[pd.DataFrame]) -> bool:
        st = self.get_monthly_state(cfg)
        if not st["last_rebalance_date"]:
            return True
        if bench_df is not None and not bench_df.empty:
            last_dt = pd.Timestamp(st["last_rebalance_date"]).normalize()
            curr_dt = pd.Timestamp(as_of_date).normalize()
            trading_days = int(((bench_df.index > last_dt) & (bench_df.index <= curr_dt)).sum())
            return trading_days >= cfg.monthly.rebalance_trading_days
        return (pd.Timestamp(as_of_date) - pd.Timestamp(st["last_rebalance_date"])).days >= 28

    def execute_pending_monthly_rebalance(self, frames: Dict[str, pd.DataFrame], cfg: MarketDailyConfig) -> Optional[Dict[str, Any]]:
        """Executes a previously queued monthly basket plan at next session's real `Open`."""
        st = self.get_monthly_state(cfg)
        plan = st.get("pending_plan")
        if not plan:
            return None
        sig_dt = pd.Timestamp(plan["as_of_date"]).normalize()
        bench = frames.get(cfg.benchmark_symbol)
        if bench is None or bench.empty:
            return None
        after = bench[bench.index > sig_dt]
        if after.empty:
            return None

        exec_dt = after.index[0]
        exec_date_str = str(pd.Timestamp(exec_dt).date())
        rt_one_side = (cfg.slippage_pct + cfg.commission_pct) / 100.0

        # 1. Liquidate old holdings at exec_dt Open to compute true mark-to-market equity
        equity_before = float(st["equity"])
        cash = float(st["cash"])
        old_holdings: Dict[str, Any] = st["holdings"]
        target_syms = {p["symbol"] for p in plan.get("picks", [])}

        for sym, h in old_holdings.items():
            df = frames.get(sym)
            px = float(df.loc[exec_dt, "Open"]) if (df is not None and exec_dt in df.index) else float(h["avg_price"])
            gross = px * int(h["shares"])
            # Charge full exit friction if dropped, minor rebalance friction if kept
            fee = gross * (rt_one_side if sym not in target_syms else rt_one_side * 0.25)
            cash += (gross - fee)

        equity_after = round(cash, 2)
        period_ret_pct = round((equity_after / equity_before - 1.0) * 100.0, 2) if equity_before > 0 else 0.0

        # 2. Allocate new inverse-volatility target basket at exec_dt Open
        new_holdings: Dict[str, Any] = {}
        remaining_cash = equity_after
        for p in plan.get("picks", []):
            sym = p["symbol"]
            df = frames.get(sym)
            if df is None or exec_dt not in df.index:
                continue
            raw_open = float(df.loc[exec_dt, "Open"])
            if raw_open <= 0:
                continue
            eff_in = raw_open * (1.0 + rt_one_side)
            alloc = equity_after * (float(p["target_weight_pct"]) / 100.0)
            shares = int(alloc // eff_in)
            if shares <= 0:
                continue
            cost = shares * eff_in
            if cost > remaining_cash:
                shares = int(remaining_cash // eff_in)
                cost = shares * eff_in
            if shares > 0:
                remaining_cash -= cost
                new_holdings[sym] = {
                    "shares": shares,
                    "avg_price": round(eff_in, 4),
                    "weight_pct": float(p["target_weight_pct"]),
                }

        now_iso = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO monthly_state (market, equity, cash, last_rebalance_date, regime_label, holdings_json, pending_plan_json, updated_utc)
                VALUES (?, ?, ?, ?, ?, ?, NULL, ?)
                ON CONFLICT(market) DO UPDATE SET
                    equity=excluded.equity, cash=excluded.cash, last_rebalance_date=excluded.last_rebalance_date,
                    regime_label=excluded.regime_label, holdings_json=excluded.holdings_json,
                    pending_plan_json=NULL, updated_utc=excluded.updated_utc
                """,
                (cfg.market, equity_after, round(remaining_cash, 2), exec_date_str, plan["regime_label"], json.dumps(new_holdings), now_iso),
            )
            conn.execute(
                """
                INSERT OR REPLACE INTO monthly_history (
                    rebalance_id, market, signal_date, exec_date, regime_label, target_exposure,
                    equity_before, equity_after, period_ret_pct, holdings_json, created_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    f"{cfg.market}:{exec_date_str}", cfg.market, plan["as_of_date"], exec_date_str,
                    plan["regime_label"], float(plan["target_exposure"]), equity_before, equity_after,
                    period_ret_pct, json.dumps(new_holdings), now_iso,
                ),
            )
        return {
            "market": cfg.market,
            "exec_date": exec_date_str,
            "regime_label": plan["regime_label"],
            "equity_after": equity_after,
            "period_ret_pct": period_ret_pct,
            "positions": len(new_holdings),
        }

    def queue_monthly_plan(self, plan: MonthlyBasketPlan, cfg: MarketDailyConfig) -> None:
        st = self.get_monthly_state(cfg)
        payload = {
            "as_of_date": plan.as_of_date,
            "regime_label": plan.regime_label,
            "target_exposure": plan.target_exposure,
            "picks": [
                {"symbol": p.symbol, "target_weight_pct": p.target_weight_pct, "close": p.close, "mom_score": p.mom_score}
                for p in plan.picks
            ],
        }
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO monthly_state (market, equity, cash, last_rebalance_date, regime_label, holdings_json, pending_plan_json, updated_utc)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(market) DO UPDATE SET
                    pending_plan_json=excluded.pending_plan_json, updated_utc=excluded.updated_utc
                """,
                (
                    cfg.market, st["equity"], st["cash"], st["last_rebalance_date"],
                    st["regime_label"], json.dumps(st["holdings"]), json.dumps(payload), now_iso,
                ),
            )

    def record_equity_snapshot(
        self, cfg: MarketDailyConfig, sleeve: str, as_of_date: str, equity: float, cash: float, open_count: int, bench_close: Optional[float]
    ) -> None:
        snap_id = f"{cfg.market}:{sleeve}:{as_of_date}"
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO equity_snapshots (
                    snapshot_id, market, sleeve, as_of_date, equity, cash, open_positions, benchmark_close, created_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (snap_id, cfg.market, sleeve, as_of_date, round(equity, 2), round(cash, 2), int(open_count), bench_close, now_iso),
            )

    def get_scorecard(self, cfg: MarketDailyConfig, frames: Optional[Dict[str, pd.DataFrame]] = None) -> Dict[str, Any]:
        acct = self.get_swing_equity_and_cash(cfg, frames)
        m_st = self.get_monthly_state(cfg)

        # MTM monthly holdings if frames provided
        m_eq = float(m_st["cash"])
        for sym, h in m_st["holdings"].items():
            px = float(h["avg_price"])
            if frames and sym in frames and not frames[sym].empty:
                px = float(frames[sym]["Close"].iloc[-1])
            m_eq += px * int(h["shares"])

        with self._connect() as conn:
            closed = [
                dict(r) for r in conn.execute(
                    "SELECT * FROM swing_positions WHERE market=? AND status='CLOSED' ORDER BY exit_date ASC",
                    (cfg.market,),
                ).fetchall()
            ]
            pend_cnt = conn.execute(
                "SELECT COUNT(*) FROM swing_signals WHERE market=? AND status='PENDING_OPEN'",
                (cfg.market,),
            ).fetchone()[0]
            gap_skips = conn.execute(
                "SELECT COUNT(*) FROM swing_signals WHERE market=? AND status='SKIPPED_GAP'",
                (cfg.market,),
            ).fetchone()[0]

        if closed:
            pnls = np.array([float(r["net_pnl"]) for r in closed], dtype=float)
            rs = np.array([float(r["net_r"]) for r in closed], dtype=float)
            gw = float(pnls[pnls > 0].sum())
            gl = abs(float(pnls[pnls <= 0].sum()))
            pf = round(gw / gl, 2) if gl > 0 else (99.0 if gw > 0 else 0.0)
            wr = round(float(np.mean(pnls > 0) * 100.0), 1)
            mean_r = round(float(rs.mean()), 3)
        else:
            pf, wr, mean_r = 0.0, 0.0, 0.0

        swing_ret_pct = round((acct["mtm_equity"] / cfg.starting_equity - 1.0) * 100.0, 2)
        monthly_ret_pct = round((m_eq / cfg.starting_equity - 1.0) * 100.0, 2)

        return {
            "market": cfg.market,
            "currency": cfg.currency,
            "swing_strategy": cfg.swing_strategy,
            "swing_equity": acct["mtm_equity"],
            "swing_ret_pct": swing_ret_pct,
            "swing_open": acct["open_count"],
            "swing_pending": int(pend_cnt),
            "swing_closed": len(closed),
            "swing_gap_skips": int(gap_skips),
            "swing_wr_pct": wr,
            "swing_pf": pf,
            "swing_mean_r": mean_r,
            "monthly_equity": round(m_eq, 2),
            "monthly_ret_pct": monthly_ret_pct,
            "monthly_positions": len(m_st["holdings"]),
            "monthly_regime": m_st["regime_label"] or "PENDING",
            "monthly_last_rebalance": m_st["last_rebalance_date"] or "NEVER",
        }
