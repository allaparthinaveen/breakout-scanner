#!/usr/bin/env python3
"""
Out-of-Sample Scoring Factor Calibration Study (2-Year Real 1H Data, 393 US + NSE Stocks)
=========================================================================================
Evaluates every scoring factor (and the current scorer.py tiers) on Year 1 (Train) vs
Year 2 (Out-of-Sample Test) using strictly causal 1H CONTRACTION -> +0.15% live pivot
cross events with engine-aligned ATR structural stops.
"""
from __future__ import annotations

import glob
from pathlib import Path
from typing import Any, Dict, List, Tuple

import numpy as np
import pandas as pd
import yaml

from breakout_scanner.engine import compute_indicators


def _load_yaml(p: str) -> Dict[str, Any]:
    with open(p, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def _prep_daily_maps(market: str) -> Tuple[Dict[str, Dict[pd.Timestamp, Tuple[bool, float]]], Dict[pd.Timestamp, bool], Dict[pd.Timestamp, float]]:
    """Precomputes shifted-by-1-day daily trend (Close > SMA50 > SMA200) and 20d return (zero lookahead)."""
    bench_path = "data/research_etf/SPY_1d.pkl" if market == "US" else "data/research_etf/^NSEI_1d.pkl"
    b = pd.read_pickle(bench_path).copy()
    if b.index.tz is not None:
        b.index = b.index.tz_localize(None)
    b.index = b.index.normalize()
    bc = b["Close"].astype(float)
    reg50 = (bc > bc.rolling(50).mean()).shift(1).fillna(False).to_dict()
    bret20 = bc.pct_change(20).shift(1).fillna(0.0).to_dict()

    sym_daily: Dict[str, Dict[pd.Timestamp, Tuple[bool, float]]] = {}
    for p in sorted(glob.glob("data/research_daily/*_1d.pkl")):
        sym = Path(p).name.replace("_1d.pkl", "")
        is_nse = sym.endswith(".NS") or sym.endswith(".BO")
        if (market == "NSE") != is_nse:
            continue
        try:
            d = pd.read_pickle(p)
            if len(d) < 210:
                continue
            if d.index.tz is not None:
                d.index = d.index.tz_localize(None)
            d.index = d.index.normalize()
            c = d["Close"].astype(float)
            s50 = c.rolling(50).mean()
            s200 = c.rolling(200).mean()
            dt_ok = ((c > s50) & (s50 > s200)).shift(1).fillna(False)
            r20 = c.pct_change(20).shift(1).fillna(0.0)
            sym_daily[sym] = {ts: (bool(ok), float(rv)) for ts, ok, rv in zip(d.index, dt_ok, r20)}
        except Exception:
            continue
    return sym_daily, reg50, bret20


def collect_events(market: str) -> pd.DataFrame:
    cfg = _load_yaml("config/profiles/us_production.yaml" if market == "US" else "config/profiles/nse_production.yaml")
    sym_daily, reg50, bret20 = _prep_daily_maps(market)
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
        vols = df["Volume"].to_numpy(dtype=float)
        atrs = df["ATR"].to_numpy(dtype=float)
        b_hi = df["BaseHigh"].to_numpy(dtype=float)
        b_lo = df["BaseLow"].to_numpy(dtype=float)
        b_rng = df["BaseRangePct"].to_numpy(dtype=float)
        t_rng = df["TightRangePct"].to_numpy(dtype=float)
        e_rng = df["EarlierRangePct"].to_numpy(dtype=float)
        vcp = df["VCPQualified"].fillna(False).to_numpy(dtype=bool)
        ltr = df["LongTrendOK"].fillna(False).to_numpy(dtype=bool)
        b_av = df["BaseAvgVol"].to_numpy(dtype=float)
        t_av = df["TightAvgVol"].to_numpy(dtype=float)
        av = df["AvgVolume"].to_numpy(dtype=float)

        idx = pd.DatetimeIndex(df.index)
        naive = idx.tz_localize(None) if idx.tz is not None else idx
        days = naive.normalize().to_pydatetime()
        hours = naive.hour.to_numpy()

        # Session VWAP approximation on 1H bars
        tp = (highs + lows + closes) / 3.0
        vwap = np.full(len(df), np.nan)
        cum_pv, cum_v = 0.0, 0.0
        prev_d = None
        for i in range(len(df)):
            if days[i] != prev_d:
                cum_pv, cum_v = 0.0, 0.0
                prev_d = days[i]
            cum_pv += tp[i] * max(vols[i], 0.0)
            cum_v += max(vols[i], 0.0)
            if cum_v > 0:
                vwap[i] = cum_pv / cum_v

        d_map = sym_daily.get(sym, {})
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
            o1, h1, l1, c1 = opens[t + 1], highs[t + 1], lows[t + 1], closes[t + 1]
            if o1 > cap:
                in_box = False
                continue
            if o1 >= trig:
                raw_in = o1
            elif h1 >= trig:
                raw_in = trig
            else:
                continue

            atr = float(atrs[t]) if (np.isfinite(atrs[t]) and atrs[t] > 0) else pivot * 0.01
            struct_sl = box_sup * 0.9975
            atr_sl = pivot - 1.50 * atr
            raw_sl = max(struct_sl, atr_sl)
            stop = min(raw_sl, pivot * (1.0 - 0.0075))
            risk_pct = (raw_in - stop) / raw_in * 100.0
            if stop <= 0 or risk_pct <= 0.2 or risk_pct > max_stop_pct:
                in_box = False
                continue

            eff_in = raw_in * (1.0 + slip)
            risk_ps = eff_in - stop
            if risk_ps <= 0:
                in_box = False
                continue

            # Outcome 1: Standard 1R/2R (50% scale TP1 + BE, 50% TP2, max 35 bars)
            # Outcome 2: Uncapped 20-bar trailing low exit (max 70 bars)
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

            # Features strictly known at arming / trigger bar
            day_k = pd.Timestamp(days[t])
            d_ok, sym_r20 = d_map.get(day_k, (False, 0.0))
            mkt_bull = bool(reg50.get(day_k, False))
            rs_pos = (sym_r20 - float(bret20.get(day_k, 0.0))) > 0.0
            bw = (box_res - box_sup) / ((box_res + box_sup) / 2.0) * 100.0
            dec = float(t_rng[t] / e_rng[t]) if (np.isfinite(e_rng[t]) and e_rng[t] > 0 and np.isfinite(t_rng[t])) else 1.0
            vdu = float(t_av[t] / b_av[t]) if (np.isfinite(b_av[t]) and b_av[t] > 0 and np.isfinite(t_av[t])) else 1.0
            vratio1 = float(vols[t + 1] / av[t]) if (np.isfinite(av[t]) and av[t] > 0) else 1.0
            above_vwap = bool(np.isfinite(vwap[t + 1]) and raw_in >= vwap[t + 1])

            # Approximate current scorer.py points on CONTRACTION
            p1 = (10 if bw <= 4 else 8 if bw <= 6.5 else 5 if bw <= 9 else 3) + (10 if dec <= 0.4 else 8 if dec <= 0.7 else 5 if dec <= 0.85 else 2)
            p2 = 20 if vdu <= 0.6 else 16 if vdu <= 0.75 else 11 if vdu <= 0.9 else 5
            p3 = (12 if d_ok else 0) + 8
            p4 = (10 if rs_pos else 4) + (8 if sym_r20 > 0 else 2)
            p5 = (12 if risk_pct <= 1.2 else 9 if risk_pct <= 2.0 else 6 if risk_pct <= 3.0 else 2) + 8
            old_score = min(100, p1 + p2 + p3 + p4 + p5 - (3 if not mkt_bull else 0) - pierced * 5)

            rows.append({
                "ts": pd.Timestamp(naive[t + 1]),
                "sym": sym,
                "r_2r": r_2r,
                "r_trail": r_trail,
                "base_width": bw,
                "decay": dec,
                "vdu": vdu,
                "daily_trend": int(d_ok),
                "mkt_bull": int(mkt_bull),
                "rs_pos": int(rs_pos),
                "risk_pct": risk_pct,
                "above_vwap": int(above_vwap),
                "vol_surge": int(vratio1 >= 1.5),
                "pierced": pierced,
                "old_score": old_score,
                "hour": int(hours[t + 1]),
            })
            in_box = False
            cooldown = t + 12

    return pd.DataFrame(rows)


def analyze_market(market: str) -> None:
    df = collect_events(market)
    print(f"\n==================== {market} ({len(df)} live-pivot cross events, 2Y) ====================", flush=True)
    if df.empty:
        return
    mid = df["ts"].min() + (df["ts"].max() - df["ts"].min()) / 2
    df["half"] = np.where(df["ts"] <= mid, "Y1", "Y2")

    def _show(label: str, groups: pd.Series) -> None:
        print(f"\n  [{label}]", flush=True)
        for g_val in sorted(groups.dropna().unique(), key=str):
            sub = df[groups == g_val]
            y1 = sub[sub["half"] == "Y1"]
            y2 = sub[sub["half"] == "Y2"]
            if len(sub) < 20:
                continue
            wr = (sub["r_2r"] > 0).mean() * 100
            mr = sub["r_2r"].mean()
            mr1 = y1["r_2r"].mean() if len(y1) else np.nan
            mr2 = y2["r_2r"].mean() if len(y2) else np.nan
            tr = sub["r_trail"].mean()
            tr1 = y1["r_trail"].mean() if len(y1) else np.nan
            tr2 = y2["r_trail"].mean() if len(y2) else np.nan
            print(
                f"    {str(g_val):16s} | N={len(sub):4d} | 2R: WR={wr:4.1f}% Mean={mr:+.3f}R (Y1={mr1:+.3f}/Y2={mr2:+.3f}) "
                f"| Trail: Mean={tr:+.3f}R (Y1={tr1:+.3f}/Y2={tr2:+.3f})",
                flush=True,
            )

    _show("CURRENT scorer.py TIERS", pd.cut(df["old_score"], bins=[-1, 69, 79, 89, 101], labels=["<70 (C)", "70-79 (B)", "80-89 (A)", "90+ (A+)"]))
    _show("RISK_PCT (Stop Width)", pd.cut(df["risk_pct"], bins=[0, 1.2, 2.0, 3.0, 6.0], labels=["<=1.2% (Ultra)", "1.2-2.0%", "2.0-3.0%", ">3.0% (Wide)"]))
    _show("BASE_WIDTH_PCT", pd.cut(df["base_width"], bins=[0, 4.0, 7.0, 20.0], labels=["<=4% Tight", "4-7% Med", ">7% Wide"]))
    _show("VDU_RATIO", pd.cut(df["vdu"], bins=[0, 0.70, 0.90, 99.0], labels=["<=0.70 DryUp", "0.70-0.90", ">0.90 Heavy"]))
    _show("DAILY_TREND (1D>50>200)", df["daily_trend"].map({0: "0_BEAR_1D", 1: "1_BULL_1D"}))
    _show("MARKET_REGIME (Idx>50)", df["mkt_bull"].map({0: "0_MKT_BEAR", 1: "1_MKT_BULL"}))
    _show("RELATIVE_STRENGTH (20d)", df["rs_pos"].map({0: "0_WEAK_RS", 1: "1_STRONG_RS"}))
    _show("ABOVE_SESSION_VWAP", df["above_vwap"].map({0: "0_BELOW_VWAP", 1: "1_ABOVE_VWAP"}))
    _show("BREAKOUT_VOL >= 1.5x", df["vol_surge"].map({0: "0_LOW_VOL", 1: "1_VOL_SURGE"}))
    _show("PIERCED_IN_BASE", df["pierced"].map(lambda x: "0_CLEAN" if x == 0 else ("1_PIERCE" if x == 1 else "2+_PIERCE")))


if __name__ == "__main__":
    for m in ("US", "NSE"):
        analyze_market(m)
