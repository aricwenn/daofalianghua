#!/usr/bin/env python3
"""
Layer 2/3: Quantitative Risk & Statistical Health Check (`risk_math.py`)
Inspired by `51bodila/quant-trading-math` (`qtmath-check`), written in pure Python stdlib
so Mac/Windows require zero numpy/scipy downloads!

Computes:
  - Win Rate, Avg Win %, Avg Loss %, Payoff Ratio, Expectancy, Profit Factor
  - Kelly Fraction & Safe Half-Kelly Cap
  - Current Drawdown vs 12% Tuixue Defense Line, Max Realized Drawdown
  - Annualized Sharpe, Sharpe Significance (t-stat & one-sided p-value via erfc)
  - Execution Discipline Split ("系統執行" vs "小明手癢違規") & Real Slippage (bps)
"""

import json
import math
import os

from config import BENCHMARK_CURVES_PATH, V52_BENCHMARK_4Y


def _normal_sf(z):
    """One-sided survival function P(Z > z) for standard normal using stdlib erfc."""
    return 0.5 * math.erfc(z / math.sqrt(2.0))


def compute_shield_state(cur_eq, peak_eq, dd_trigger=0.12, def_scale=0.55, base_max=0.98):
    eff_peak = max(float(peak_eq or 0), float(cur_eq or 0))
    dd = (eff_peak - cur_eq) / eff_peak if eff_peak > 0 else 0.0
    if dd >= dd_trigger:
        return {
            "dd": dd,
            "dd_pct": round(dd * 100.0, 2),
            "scale": def_scale,
            "max_total": def_scale,
            "in_defense": True,
            "label": "退學防線檔 (55% 降倉止血)",
            "dd_trigger_pct": round(dd_trigger * 100.0, 1),
        }
    return {
        "dd": dd,
        "dd_pct": round(dd * 100.0, 2),
        "scale": 1.0,
        "max_total": base_max,
        "in_defense": False,
        "label": "滿血進攻檔 (100% 全速複利)",
        "dd_trigger_pct": round(dd_trigger * 100.0, 1),
    }


def evaluate_account_health(acc, trades, meta_rows=None):
    """
    Evaluate real/paper trading account metrics (`qtmath-check` style).
    `trades`: list of dicts with action, net_ret_pct, pnl, date, code, discipline (optional).
    """
    init_cap = float(acc.get("init_cap") or 20000.0)
    pos_val = sum(p["shares"] * float(p.get("last_p") or p.get("buy_p") or 0) for p in acc.get("positions", []))
    cur_eq = float(acc.get("cash", 0.0)) + pos_val
    peak_eq = max(float(acc.get("peak_eq") or init_cap), cur_eq)
    total_ret_pct = (cur_eq / init_cap - 1.0) * 100.0 if init_cap > 0 else 0.0
    shield = compute_shield_state(cur_eq, peak_eq)

    # Extract closed sells (realized round-trips)
    sells = [t for t in trades if str(t.get("action", "")).upper() == "SELL"]
    rets = []
    pnls = []
    sys_pnl = 0.0
    sys_cnt = 0
    vio_pnl = 0.0
    vio_cnt = 0

    # Build realized equity curve over closed trades
    eq_curve = [{"label": "起始", "date": "", "equity": round(init_cap, 2), "dd_pct": 0.0}]
    run_eq = init_cap
    run_peak = init_cap
    max_dd = 0.0

    # Sort sells chronologically for equity curve
    sells_chrono = list(reversed(sells)) if (len(sells) >= 2 and sells[0].get("id", 0) > sells[-1].get("id", 0)) else list(sells)

    for s in sells_chrono:
        r = float(s.get("net_ret_pct") or 0.0)
        p = float(s.get("pnl") or 0.0)
        rets.append(r)
        pnls.append(p)
        run_eq += p
        if run_eq > run_peak:
            run_peak = run_eq
        dd_i = (run_peak - run_eq) / run_peak * 100.0 if run_peak > 0 else 0.0
        if dd_i > max_dd:
            max_dd = dd_i
        eq_curve.append({
            "label": f"{s.get('date', '')[5:]} {s.get('name', s.get('code', ''))}",
            "date": s.get("date", ""),
            "equity": round(run_eq, 2),
            "dd_pct": round(-dd_i, 2),
            "pnl": round(p, 2),
        })

        disc = str(s.get("discipline") or "system").lower()
        if disc == "violation" or "違規" in str(s.get("note") or "") or "小明" in str(s.get("note") or ""):
            vio_pnl += p
            vio_cnt += 1
        else:
            sys_pnl += p
            sys_cnt += 1

    # Add current mark-to-market point if open positions exist or equity changed
    if abs(cur_eq - run_eq) > 1.0:
        dd_now = (max(run_peak, cur_eq) - cur_eq) / max(run_peak, cur_eq) * 100.0 if max(run_peak, cur_eq) > 0 else 0.0
        eq_curve.append({
            "label": "當前即時",
            "date": acc.get("updated_at", "")[:10],
            "equity": round(cur_eq, 2),
            "dd_pct": round(-dd_now, 2),
            "pnl": round(cur_eq - run_eq, 2),
        })

    n = len(rets)
    wins = [r for r in rets if r > 0]
    losses = [r for r in rets if r <= 0]
    win_rate = (len(wins) / n * 100.0) if n > 0 else 0.0
    avg_win = (sum(wins) / len(wins)) if wins else 0.0
    avg_loss = (abs(sum(losses) / len(losses))) if losses else 0.0
    payoff = (avg_win / avg_loss) if avg_loss > 1e-6 else (avg_win if avg_win > 0 else 0.0)
    expectancy = (sum(rets) / n) if n > 0 else 0.0

    gross_win = sum(p for p in pnls if p > 0)
    gross_loss = abs(sum(p for p in pnls if p < 0))
    profit_factor = (gross_win / gross_loss) if gross_loss > 1e-6 else (9.99 if gross_win > 0 else 0.0)

    # Kelly Criterion: f* = p - (1-p)/b
    p_win = win_rate / 100.0
    if payoff > 0 and n >= 3:
        kelly = max(0.0, p_win - (1.0 - p_win) / payoff)
    else:
        kelly = 0.0
    half_kelly_pct = round(min(1.0, kelly * 0.5) * 100.0, 1)

    # Trade-level Sharpe & t-statistic (`quant-trading-math` significance check)
    sharpe_est = 0.0
    t_stat = 0.0
    p_val = 1.0
    if n >= 3:
        mean_r = sum(rets) / n
        var_r = sum((x - mean_r) ** 2 for x in rets) / (n - 1)
        std_r = math.sqrt(var_r)
        if std_r > 1e-6:
            # v5.2 averages ~60 closed trades/year
            sharpe_est = (mean_r / std_r) * math.sqrt(60.0)
            t_stat = (mean_r / std_r) * math.sqrt(n)
            p_val = _normal_sf(t_stat)

    # Slippage stats from trade_meta
    slips = [float(m["slip_bps"]) for m in (meta_rows or []) if m.get("theoretical_price", 0) > 0]
    avg_slip_bps = round(sum(slips) / len(slips), 1) if slips else 0.0

    return {
        "init_cap": round(init_cap, 2),
        "cash": round(float(acc.get("cash", 0.0)), 2),
        "pos_val": round(pos_val, 2),
        "cur_eq": round(cur_eq, 2),
        "peak_eq": round(peak_eq, 2),
        "total_ret_pct": round(total_ret_pct, 2),
        "shield": shield,
        "closed_trades": n,
        "win_count": len(wins),
        "loss_count": len(losses),
        "win_rate_pct": round(win_rate, 1),
        "avg_win_pct": round(avg_win, 2),
        "avg_loss_pct": round(-avg_loss, 2),
        "payoff_ratio": round(payoff, 2),
        "expectancy_pct": round(expectancy, 2),
        "profit_factor": round(profit_factor, 2),
        "kelly_pct": round(kelly * 100.0, 1),
        "half_kelly_pct": half_kelly_pct,
        "max_dd_pct": round(-max(max_dd, shield["dd_pct"]), 2),
        "sharpe_est": round(sharpe_est, 2),
        "t_stat": round(t_stat, 2),
        "p_value": round(p_val, 4),
        "stat_note": (
            "樣本不足（需 ≥15 筆實盤平倉才有統計顯著意義）"
            if n < 15
            else ("邊際優勢具統計顯著性 (p<0.05)" if p_val < 0.05 else "尚未達 95% 統計顯著性，繼續按紀律積累樣本")
        ),
        "discipline": {
            "system_trades": sys_cnt,
            "system_pnl": round(sys_pnl, 2),
            "violation_trades": vio_cnt,
            "violation_pnl": round(vio_pnl, 2),
        },
        "avg_slip_bps": avg_slip_bps,
        "slip_samples": len(slips),
        "equity_curve": eq_curve,
        "benchmark_4y": V52_BENCHMARK_4Y,
    }


def load_4y_benchmark_curve():
    """Load downsampled 4-year verified equity curve for visual reference."""
    if not os.path.exists(BENCHMARK_CURVES_PATH):
        return None
    try:
        with open(BENCHMARK_CURVES_PATH, "r", encoding="utf-8") as f:
            raw = json.load(f)
        dates = raw.get("dates") or []
        gears = raw.get("gears") or {}
        # Find spear v5.2 curve key
        spear = None
        for k, v in gears.items():
            if "STORM" in k or "矛" in str(v.get("label", "")):
                spear = v
                break
        if not spear and gears:
            spear = next(iter(gears.values()))
        if not spear or not dates:
            return None
        eqs = spear.get("eq") or []
        hs = raw.get("hs300") or []
        step = max(1, len(dates) // 160)
        pts = []
        for i in range(0, len(dates), step):
            pts.append({
                "date": dates[i],
                "v52": round(eqs[i], 2) if i < len(eqs) else 20000.0,
                "hs300": round(hs[i], 2) if i < len(hs) else 20000.0,
            })
        if len(dates) - 1 > 0 and (len(dates) - 1) % step != 0:
            pts.append({
                "date": dates[-1],
                "v52": round(eqs[-1], 2),
                "hs300": round(hs[-1], 2) if hs else 20000.0,
            })
        return {"label": spear.get("label", "退學熔斷矛 v5.2"), "points": pts}
    except Exception:
        return None
