#!/usr/bin/env python3
"""
Phase 1 & Phase 2: End-to-End Live-Matched Calibration Study (2-Year Real 1H Data)
===================================================================================
Evaluates the EXACT live `compute_calibrated_tripwire_score()` function end-to-end
on strictly causal 1H CONTRACTION -> +0.15% live pivot cross events using the EXACT
same shared HTF 1D trend (`compute_live_htf_trend`) and 20-bar 1H relative strength
(`compute_live_rs_20bar`) functions used by live `breakout_scanner/scanner.py`.

Reports N, WR%, Mean R (after slippage + statutory costs), and Profit Factor (PF)
by score bucket (<50, 50-69, 70-84, 85+), per market (US, NSE) and across the two
chronological halves (H1, H2) of the 2-year historical sample.

Note: This is an IN-SAMPLE historical evaluation (no train/test split — weights were
inspected on this 2-year dataset and are frozen here without modification). True
prospective validation comes strictly from forward live logs (`tripwire_events.jsonl`).
"""
from __future__ import annotations

import glob
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import yaml

from breakout_scanner.confluence import compute_live_htf_trend, compute_live_rs_20bar
from breakout_scanner.engine import compute_indicators
from fast_trigger.armed import compute_calibrated_tripwire_score


def _load_yaml(p: str) -> Dict[str, Any]:
    with open(p, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def _profit_factor(r_series: pd.Series) -> float:
    vals = r_series.dropna().to_numpy(dtype=float)
    gross_win = float(np.sum(vals[vals > 0]))
    gross_loss = float(abs(np.sum(vals[vals < 0])))
    if gross_loss <= 1e-12:
        return float("inf") if gross_win > 0 else 0.0
    return gross_win / gross_loss


def _prep_live_daily_htf_maps(market: str) -> Dict[str, Dict[pd.Timestamp, Tuple[int, bool]]]:
    """
    Precomputes shifted-by-1-day HTF 1D trend using the EXACT shared live function
    `compute_live_htf_trend()` (Close > SMA50 AND SMA50[-1] > SMA50[-5]).
    On trading day D, maps D -> HTF trend computed strictly from daily closes <= D-1
    (zero lookahead).
    """
    sym_htf: Dict[str, Dict[pd.Timestamp, Tuple[int, bool]]] = {}
    for p in sorted(glob.glob("data/research_daily/*_1d.pkl")):
        sym = Path(p).name.replace("_1d.pkl", "")
        is_nse = sym.endswith(".NS") or sym.endswith(".BO")
        if (market == "NSE") != is_nse:
            continue
        try:
            d = pd.read_pickle(p)
            if len(d) < 60:
                continue
            if d.index.tz is not None:
                d.index = d.index.tz_localize(None)
            d.index = d.index.normalize()
            closes = d["Close"].to_numpy(dtype=float)
            dates = d.index
            mp: Dict[pd.Timestamp, Tuple[int, bool]] = {}
            # Causal shift: bar i's daily close is only known on trading day i+1
            for i in range(54, len(closes) - 1):
                htf_trend, htf_conf, _ = compute_live_htf_trend(closes[: i + 1], direction=1)
                mp[dates[i + 1]] = (htf_trend, htf_conf)
            sym_htf[sym] = mp
        except Exception:
            continue
    return sym_htf


def _build_1h_proxy(market: str) -> Tuple[pd.Series, str]:
    """
    Loads 1H benchmark proxy for `compute_live_rs_20bar()`:
      - US: `data/research_1h/SPY_1h.pkl` (live scanner uses sector ETF when mapped, else SPY).
      - NSE: `data/research_1h/^NSEI_1h.pkl` if present; otherwise constructs a strictly causal
        equal-weighted 1H composite index from cached NSE 1H frames (disclosed explicitly).
    """
    if market == "US":
        spy_p = Path("data/research_1h/SPY_1h.pkl")
        if spy_p.is_file():
            df = pd.read_pickle(spy_p)
            s = df["Close"].astype(float).sort_index()
            if s.index.tz is not None:
                s.index = s.index.tz_convert("UTC")
            return s, "SPY_1h.pkl (live uses sector ETF when mapped, else SPY)"

    nsei_p = Path("data/research_1h/^NSEI_1h.pkl")
    if market == "NSE" and nsei_p.is_file():
        df = pd.read_pickle(nsei_p)
        s = df["Close"].astype(float).sort_index()
        if s.index.tz is not None:
            s.index = s.index.tz_convert("UTC")
        return s, "^NSEI_1h.pkl"

    # Fallback: strictly causal equal-weighted 1H return composite from cached market 1H stocks
    ret_cols: List[pd.Series] = []
    for p in sorted(glob.glob("data/research_1h/*_1h.pkl")):
        sym = Path(p).name.replace("_1h.pkl", "")
        if sym in ("SPY", "^NSEI"):
            continue
        is_nse = sym.endswith(".NS") or sym.endswith(".BO")
        if (market == "NSE") != is_nse:
            continue
        try:
            df = pd.read_pickle(p)
            c = df["Close"].astype(float).sort_index()
            if c.index.tz is not None:
                c.index = c.index.tz_convert("UTC")
            r = c.pct_change().clip(-0.15, 0.15)
            ret_cols.append(r)
        except Exception:
            continue
    if not ret_cols:
        return pd.Series(dtype=float), "NONE (missing 1H cache)"
    mean_ret = pd.concat(ret_cols, axis=1, sort=True).mean(axis=1).fillna(0.0)
    composite = (1.0 + mean_ret).cumprod() * 100.0
    note = (
        f"Equal-weighted cached {market} 1H universe composite ({len(ret_cols)} stocks; "
        f"^NSEI_1h.pkl not cached locally; live scanner uses ^NSEI 1H)"
    )
    return composite, note


def _precompute_4h_confirmed(df_1h: pd.DataFrame, market: str) -> np.ndarray:
    """
    Causal 4H trend confirmation matching `confluence.compute_4h_confluence` (4H Close > 4H SMA20
    and SMA20 rising, strictly from COMPLETED 4H bars prior to bar t).
    """
    out = np.zeros(len(df_1h), dtype=bool)
    if not isinstance(df_1h.index, pd.DatetimeIndex) or len(df_1h) < 85:
        return out
    offset = "30min" if market == "US" else "15min"
    c4 = df_1h["Close"].resample("4h", offset=offset).last().dropna()
    if len(c4) < 22:
        return out
    sma20 = c4.rolling(20).mean()
    bull4 = (c4 > sma20) & (sma20 > sma20.shift(1))
    # Shift by 1 so only strictly COMPLETED prior 4H candles are visible at 1H bar t
    bull4_completed = bull4.shift(1).fillna(False)
    aligned = bull4_completed.reindex(df_1h.index, method="ffill").fillna(False)
    return aligned.to_numpy(dtype=bool)


def collect_events(market: str) -> Tuple[pd.DataFrame, str]:
    cfg = _load_yaml("config/profiles/us_production.yaml" if market == "US" else "config/profiles/nse_production.yaml")
    sym_htf = _prep_live_daily_htf_maps(market)
    proxy_1h, proxy_note = _build_1h_proxy(market)

    slip = 0.0003 if market == "US" else 0.0004
    comm = 0.00005 if market == "US" else 0.0010
    max_stop_pct = 5.0 if market == "US" else 4.5

    rows: List[Dict[str, Any]] = []
    for p in sorted(glob.glob("data/research_1h/*_1h.pkl")):
        sym = Path(p).name.replace("_1h.pkl", "")
        if sym in ("SPY", "^NSEI"):
            continue
        is_nse = sym.endswith(".NS") or sym.endswith(".BO")
        if (market == "NSE") != is_nse:
            continue
        try:
            raw = pd.read_pickle(p)
        except Exception:
            continue
        if len(raw) < 120:
            continue

        df = compute_indicators(raw, cfg)
        opens = df["Open"].to_numpy(dtype=float)
        highs = df["High"].to_numpy(dtype=float)
        lows = df["Low"].to_numpy(dtype=float)
        closes = df["Close"].to_numpy(dtype=float)
        atrs = df["ATR"].to_numpy(dtype=float)
        b_hi = df["BaseHigh"].to_numpy(dtype=float)
        b_lo = df["BaseLow"].to_numpy(dtype=float)
        vcp = df["VCPQualified"].fillna(False).to_numpy(dtype=bool)
        ltr = df["LongTrendOK"].fillna(False).to_numpy(dtype=bool)
        b_av = df["BaseAvgVol"].to_numpy(dtype=float)
        t_av = df["TightAvgVol"].to_numpy(dtype=float)

        htf_4h_arr = _precompute_4h_confirmed(df, market)

        # Normalize stock 1H closes index to UTC for exact timestamp alignment with proxy_1h
        stock_close_s = df["Close"].astype(float).copy()
        if isinstance(stock_close_s.index, pd.DatetimeIndex) and stock_close_s.index.tz is not None:
            stock_close_s.index = stock_close_s.index.tz_convert("UTC")

        idx = pd.DatetimeIndex(df.index)
        naive = idx.tz_localize(None) if idx.tz is not None else idx
        days = naive.normalize().to_pydatetime()

        htf_map = sym_htf.get(sym, {})
        in_box = False
        box_start = 0
        box_res = 0.0
        box_sup = 0.0
        pierced = 0
        cooldown = -1

        for t in range(55, len(df) - 10):
            if t < cooldown:
                in_box = False
                continue
            if not in_box:
                if vcp[t] and ltr[t] and np.isfinite(b_hi[t]) and np.isfinite(b_lo[t]) and b_hi[t] > b_lo[t]:
                    in_box = True
                    box_start = t
                    box_res = float(b_hi[t])
                    box_sup = float(b_lo[t])
                    pierced = 0
                continue

            sbars = t - box_start + 1
            if sbars > 30 or closes[t] < box_sup * 0.999:
                in_box = False
                continue
            if highs[t] > box_res and closes[t] < box_res:
                pierced += 1
            if sbars < 5 or not ltr[t] or pierced > 2:
                continue

            pivot = box_res * 1.001
            if closes[t] >= pivot:
                in_box = False
                continue

            # Trigger at +0.15% push above pivot on bar t+1 (skip if gapped > +1.5%)
            trig = pivot * 1.0015
            cap = pivot * 1.015
            o1, h1, l1 = opens[t + 1], highs[t + 1], lows[t + 1]
            if o1 > cap:
                in_box = False
                continue
            if o1 >= trig:
                raw_in = o1
            elif h1 >= trig:
                raw_in = trig
            else:
                continue

            # Exact live armed.py stop geometry
            atr = float(atrs[t]) if (np.isfinite(atrs[t]) and atrs[t] > 0) else pivot * 0.01
            struct_sl = box_sup * 0.9975
            atr_sl = pivot - 1.50 * atr
            raw_sl = max(struct_sl, atr_sl)
            stop = min(raw_sl, pivot * (1.0 - 0.0075))
            risk_pct_piv = (pivot - stop) / pivot * 100.0
            if stop <= 0 or risk_pct_piv > max_stop_pct:
                atr_tight = min(pivot - 1.50 * atr, pivot * (1.0 - 0.0075))
                if atr_tight > 0 and ((pivot - atr_tight) / pivot * 100.0) <= max_stop_pct:
                    stop = atr_tight
                else:
                    in_box = False
                    continue

            risk_pct_entry = (raw_in - stop) / raw_in * 100.0
            if stop <= 0 or risk_pct_entry <= 0.2 or risk_pct_entry > max_stop_pct:
                in_box = False
                continue

            eff_in = raw_in * (1.0 + slip)
            risk_ps = eff_in - stop
            if risk_ps <= 0:
                in_box = False
                continue

            def _sim_r(uncapped: bool) -> float:
                if l1 <= stop:
                    ex = min(o1, stop) if o1 < stop else stop
                    return ((ex * (1 - slip) - eff_in) - (raw_in + ex) * comm) / risk_ps
                c_stop = stop
                tp1 = eff_in + risk_ps
                tp2 = eff_in + 2.0 * risk_ps
                be = eff_in * 1.001
                tp1_hit = False
                banked = 0.0
                rem = 1.0
                max_k = min(len(df) - 1, t + 1 + (70 if uncapped else 35))
                for k in range(t + 2, max_k + 1):
                    if opens[k] <= c_stop:
                        ex = opens[k]
                        return banked + rem * (((ex * (1 - slip) - eff_in) - (raw_in + ex) * comm) / risk_ps)
                    if lows[k] <= c_stop:
                        ex = c_stop
                        return banked + rem * (((ex * (1 - slip) - eff_in) - (raw_in + ex) * comm) / risk_ps)
                    if not uncapped:
                        if not tp1_hit and highs[k] >= tp1:
                            tp1_hit = True
                            banked += 0.5 * (((tp1 * (1 - slip) - eff_in) - (raw_in + tp1) * comm) / risk_ps)
                            rem = 0.5
                            c_stop = max(c_stop, be)
                        if highs[k] >= tp2:
                            return banked + rem * (((tp2 * (1 - slip) - eff_in) - (raw_in + tp2) * comm) / risk_ps)
                    else:
                        if k - (t + 1) >= 4:
                            c_stop = max(c_stop, float(np.min(lows[max(0, k - 14) : k + 1])))
                ex = closes[max_k]
                return banked + rem * (((ex * (1 - slip) - eff_in) - (raw_in + ex) * comm) / risk_ps)

            r_2r = _sim_r(False)
            r_trail = _sim_r(True)

            # ---- EXACT LIVE-MATCHED FACTORS (strictly causal at arming bar t) ----
            day_k = pd.Timestamp(days[t])
            htf_trend, htf_conf = htf_map.get(day_k, (0, False))
            htf_4h_conf = bool(htf_4h_arr[t])

            # 20-bar 1H RS using the exact shared live function (strictly <= bar t)
            sec_rs_pct, _rs_slope, rs_trend = compute_live_rs_20bar(
                stock_close_s.iloc[: t + 1],
                proxy_1h.loc[: stock_close_s.index[t]] if not proxy_1h.empty else proxy_1h,
            )

            vdu = float(t_av[t] / b_av[t]) if (np.isfinite(b_av[t]) and b_av[t] > 0 and np.isfinite(t_av[t])) else None

            # ---- END-TO-END CALL TO EXACT LIVE `compute_calibrated_tripwire_score` ----
            setup_proxy = SimpleNamespace(
                htf_confirmed=htf_conf,
                htf_trend=htf_trend,
                htf_4h_confirmed=htf_4h_conf,
                sector_rs_pct=sec_rs_pct,
                rs_trend=rs_trend,
                vdu_ratio=vdu,
                failed_breakouts_in_base=pierced,
            )
            cal_score = compute_calibrated_tripwire_score(setup_proxy, pivot=pivot, stop=stop)

            rows.append({
                "ts": pd.Timestamp(naive[t + 1]),
                "sym": sym,
                "r_2r": r_2r,
                "r_trail": r_trail,
                "cal_score": cal_score,
                "htf_confirmed": int(htf_conf),
                "htf_4h_confirmed": int(htf_4h_conf),
                "sector_rs_pct": sec_rs_pct,
                "rs_pos": int((sec_rs_pct is not None and sec_rs_pct > 0.0) or rs_trend == "↗"),
                "risk_pct": round((pivot - stop) / pivot * 100.0, 2),
                "vdu_ratio": vdu if vdu is not None else np.nan,
                "pierced": pierced,
            })
            in_box = False
            cooldown = t + 12

    return pd.DataFrame(rows), proxy_note


def _print_bucket_table(title: str, df: pd.DataFrame, groups: pd.Series, min_n: int = 10) -> None:
    print(f"\n  [{title}]", flush=True)
    header = (
        f"    {'Bucket':12s} | {'Period':4s} | {'N':4s} | "
        f"{'2R WR%':6s} {'2R MeanR':8s} {'2R PF':6s} | "
        f"{'Trl WR%':7s} {'Trl MeanR':9s} {'Trl PF':6s}"
    )
    print(header, flush=True)
    print("    " + "-" * (len(header) - 4), flush=True)
    for g_val in sorted(groups.dropna().unique(), key=str):
        sub_all = df[groups == g_val]
        if len(sub_all) < min_n:
            continue
        for period_lbl, sub in [
            ("ALL", sub_all),
            ("H1", sub_all[sub_all["half"] == "H1"]),
            ("H2", sub_all[sub_all["half"] == "H2"]),
        ]:
            if len(sub) == 0:
                continue
            wr2 = (sub["r_2r"] > 0).mean() * 100.0
            mr2 = sub["r_2r"].mean()
            pf2 = _profit_factor(sub["r_2r"])
            wrt = (sub["r_trail"] > 0).mean() * 100.0
            mrt = sub["r_trail"].mean()
            pft = _profit_factor(sub["r_trail"])
            print(
                f"    {str(g_val):12s} | {period_lbl:4s} | {len(sub):4d} | "
                f"{wr2:5.1f}% {mr2:+8.3f} {pf2:6.2f} | "
                f"{wrt:6.1f}% {mrt:+9.3f} {pft:6.2f}",
                flush=True,
            )


def analyze_market(market: str) -> None:
    df, proxy_note = collect_events(market)
    print(f"\n======================================================================================", flush=True)
    print(f" {market} — LIVE-MATCHED END-TO-END `compute_calibrated_tripwire_score` ({len(df)} events, 2Y)", flush=True)
    print(f" HTF 1D: shared `compute_live_htf_trend` (Close > SMA50 & SMA50[-1] > SMA50[-5])", flush=True)
    print(f" RS 20b: shared `compute_live_rs_20bar`  | Proxy: {proxy_note}", flush=True)
    if df.empty:
        return
    min_ts, max_ts = df["ts"].min(), df["ts"].max()
    mid = min_ts + (max_ts - min_ts) / 2
    df["half"] = np.where(df["ts"] <= mid, "H1", "H2")
    print(f" Window (in-sample chronological halves): H1={min_ts.date()}..{mid.date()} | H2={(mid + pd.Timedelta(days=1)).date()}..{max_ts.date()}", flush=True)
    print(f"======================================================================================", flush=True)

    # Phase 1 + Phase 2 primary deliverable: end-to-end calibrated score buckets by market & year
    score_buckets = pd.cut(
        df["cal_score"],
        bins=[-1, 49.99, 69.99, 84.99, 101],
        labels=["0_<50", "1_50-69", "2_70-84", "3_85+"],
    )
    _print_bucket_table("END-TO-END compute_calibrated_tripwire_score() BUCKETS", df, score_buckets, min_n=1)

    # Threshold split (<70 suppressed vs >=70 live Telegram threshold)
    gate_buckets = np.where(df["cal_score"] >= 70.0, "1_ALERT (>=70)", "0_LOG_ONLY (<70)")
    _print_bucket_table("LIVE GATE SPLIT (min_score_to_alert = 70)", df, pd.Series(gate_buckets, index=df.index), min_n=1)

    # Single-factor diagnostics (all live-matched, accurate Base Volume Ratio naming)
    _print_bucket_table("FACTOR 1: HTF_1D (Live Close>SMA50 rising)", df, df["htf_confirmed"].map({0: "0_NO_HTF", 1: "1_HTF_OK"}), min_n=10)
    _print_bucket_table("FACTOR 2: RS_20BAR_1H (Live 20-bar RS)", df, df["rs_pos"].map({0: "0_WEAK_RS", 1: "1_POS_RS"}), min_n=10)
    _print_bucket_table(
        "FACTOR 3: STOP_ROOM (Risk % to pivot)",
        df,
        pd.cut(df["risk_pct"], bins=[0, 1.2, 2.0, 6.0], labels=["0_<=1.2%", "1_1.2-2.0%", "2_>=2.0%"]),
        min_n=10,
    )
    _print_bucket_table(
        "FACTOR 4: BASE_VOL_RATIO (Tight5/Base20 vdu_ratio)",
        df,
        pd.cut(df["vdu_ratio"], bins=[0, 0.70, 0.85, 99.0], labels=["0_<=0.70", "1_0.70-0.85", "2_>0.85"]),
        min_n=10,
    )
    _print_bucket_table(
        "FACTOR 5: PIERCED_IN_BASE (Failed Breakouts)",
        df,
        df["pierced"].map(lambda x: "0_CLEAN" if x == 0 else ("1_PIERCE" if x == 1 else "2+_PIERCE")),
        min_n=10,
    )


if __name__ == "__main__":
    for m in ("US", "NSE"):
        analyze_market(m)
