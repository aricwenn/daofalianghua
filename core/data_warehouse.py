#!/usr/bin/env python3
"""
Layer 1: Local Financial Data Warehouse (`data_warehouse.py`)
Wraps the 4-year local SQLite market DB (`market_cache.db`) and ultra-lightweight Tencent endpoints.
Zero third-party dependencies, explicit user-triggered network pulls, exact KB accounting.
"""

import argparse
import concurrent.futures
import contextlib
import io
import json
import os
import sqlite3
import sys
import time
from collections import Counter, defaultdict

from config import (
    ENGINE_DIR,
    INTRADAY_CONTEXT_PATH,
    MARKET_DB_PATH,
    NEXT_DAY_PLAN_PATH,
)
from core import state_store

if ENGINE_DIR not in sys.path:
    sys.path.insert(0, ENGINE_DIR)

import live_spear_v52 as v52  # noqa: E402
import intraday_monitor_92kobe as radar  # noqa: E402


STAGE_META = {
    "ICE_RESET": {
        "title": "冰點修復 / 新舊切換試錯期",
        "code": "ICE_RESET",
        "badge_tone": "warn",
        "do": "只做最強活口弱轉強（09:25 獨龍或炸板 Rank#1），嚴格次日不封死漲停就走，不格局。",
        "dont": "絕不抄底老週期放量補跌大票、絕不追無辨識度後排雜毛、絕不買盤中縮量跟風。",
    },
    "MAIN_UP": {
        "title": "主升賺錢效應期",
        "code": "MAIN_UP",
        "badge_tone": "hot",
        "do": "敢於順勢滿血出擊，緊盯空間獨龍與最強炸板反包，封死漲停堅定鎖倉讓利潤奔跑。",
        "dont": "絕不畏高踏空去買低位滯漲雜毛、絕不在封死漲停時賣飛龍頭。",
    },
    "HIGH_SHAKE": {
        "title": "高位震盪分歧期",
        "code": "HIGH_SHAKE",
        "badge_tone": "warn",
        "do": "嚴格去弱留強，只留最高辨識度活口；早盤開盤 <= -6% 核按鈕必須秒砍。",
        "dont": "絕不接力高位縮量加速板、絕不在中位跟風股上死扛回撤。",
    },
    "MAIN_DOWN": {
        "title": "主跌退潮風險期",
        "code": "MAIN_DOWN",
        "badge_tone": "danger",
        "do": "收手管住手！多看少動，若觸發跌停 >=35 或昨漲停溢價 >=+8% 堅決空倉等冰點出清。",
        "dont": "絕不抄底跌停老龍、絕不在退潮中段幻想「反包龍」重倉接飛刀。",
    },
}


def _db_conn():
    return sqlite3.connect(MARKET_DB_PATH)


def get_latest_db_date():
    conn = _db_conn()
    d = conn.execute("SELECT MAX(date) FROM daily_bars WHERE code='IDX_SH'").fetchone()[0]
    conn.close()
    return d


def load_next_day_plan(refresh_if_stale=True):
    latest = get_latest_db_date()
    plan = None
    if os.path.exists(NEXT_DAY_PLAN_PATH):
        try:
            with open(NEXT_DAY_PLAN_PATH, "r", encoding="utf-8") as f:
                plan = json.load(f)
        except Exception:
            plan = None
    if not plan or (refresh_if_stale and plan.get("asof_date") != latest):
        plan = v52.build_next_day_plan(asof_date=latest)
    return plan


def get_eod_dashboard(asof_date=None):
    """Build complete EOD review dashboard payload purely from local SQLite (0 KB network!)."""
    conn = _db_conn()
    cur = conn.cursor()
    if not asof_date:
        asof_date = cur.execute("SELECT MAX(date) FROM daily_bars WHERE code='IDX_SH'").fetchone()[0]

    # Get last 2 trading dates
    d_rows = cur.execute(
        "SELECT date FROM daily_bars WHERE code='IDX_SH' AND date <= ? ORDER BY date DESC LIMIT 2",
        (asof_date,),
    ).fetchall()
    d1 = d_rows[0][0]
    d2 = d_rows[1][0] if len(d_rows) > 1 else d1

    # Indices snapshot (d1 vs d2)
    idx_map = {}
    for code, label in [("IDX_SH", "上證指數"), ("IDX_SZ", "深證成指"), ("IDX_CYB", "創業板指")]:
        b1 = cur.execute(
            "SELECT open, close, high, low, amount FROM daily_bars WHERE code=? AND date=?", (code, d1)
        ).fetchone()
        b2 = cur.execute(
            "SELECT close, amount FROM daily_bars WHERE code=? AND date=?", (code, d2)
        ).fetchone()
        if b1:
            pc = b2[0] if (b2 and b2[0]) else b1[0]
            ret = (b1[1] / pc - 1.0) * 100.0 if pc else 0.0
            idx_map[code] = {
                "code": code,
                "label": label,
                "close": round(b1[1], 2),
                "ret_pct": round(ret, 2),
                "amount": float(b1[4] or 0.0),
            }

    # Apples-to-apples stock turnover change (non-ST main+chinext) + official SH+SZ turnover if normalized
    s_amt_1 = cur.execute(
        "SELECT COALESCE(SUM(amount), 0) FROM daily_bars WHERE date=? AND code NOT LIKE 'IDX_%'", (d1,)
    ).fetchone()[0]
    s_amt_2 = cur.execute(
        "SELECT COALESCE(SUM(amount), 0) FROM daily_bars WHERE date=? AND code NOT LIKE 'IDX_%'", (d2,)
    ).fetchone()[0]
    vol_chg_pct = ((s_amt_1 / s_amt_2 - 1.0) * 100.0) if s_amt_2 > 0 else 0.0

    # Use SH+SZ index amount if reasonable (< 5e13 yuan, i.e., normalized yuan unit, else stock sum)
    sh_sz_amt = (idx_map.get("IDX_SH", {}).get("amount", 0.0) + idx_map.get("IDX_SZ", {}).get("amount", 0.0))
    display_total_amt = sh_sz_amt if (1e11 < sh_sz_amt < 2e13) else s_amt_1

    # Breadth & industry stats on d1
    rows = cur.execute(
        """
        SELECT a.code, s.name, s.industry, s.board, a.open, a.high, a.low, a.close, b.close, a.amount, s.float_mcap
        FROM daily_bars a
        JOIN daily_bars b ON a.code=b.code AND b.date=?
        JOIN stocks s ON a.code=s.code
        WHERE a.date=? AND s.is_st=0 AND s.board IN ('main','chinext')
        """,
        (d2, d1),
    ).fetchall()
    conn.close()

    rets_all = []
    up_cnt = dn_cnt = flat_cnt = 0
    by_ind = defaultdict(list)
    bleed_midcaps = []

    for code, name, ind, board, op, hi, lo, cl, pc, amt, fmcap in rows:
        if not pc or pc <= 0:
            continue
        r = (cl / pc - 1.0) * 100.0
        rets_all.append(r)
        if cl > pc:
            up_cnt += 1
        elif cl < pc:
            dn_cnt += 1
        else:
            flat_cnt += 1
        ind_name = ind or "未知"
        by_ind[ind_name].append((r, amt or 0.0, code, name))
        if r <= -3.5 and (amt or 0.0) >= 10e8:
            bleed_midcaps.append({
                "code": code,
                "name": name,
                "ind": ind_name,
                "close": round(cl, 2),
                "ret_pct": round(r, 2),
                "amt": float(amt or 0.0),
                "turn": round((amt / fmcap * 100.0), 1) if (fmcap and fmcap > 0) else 0.0,
            })
    rets_all.sort()
    median_ret = round(rets_all[len(rets_all) // 2], 2) if rets_all else 0.0
    bleed_midcaps.sort(key=lambda x: (x["ret_pct"], -x["amt"]))

    ind_stats = []
    for ind_name, lst in by_ind.items():
        if ind_name == "未知" or len(lst) < 8:
            continue
        avg_r = sum(x[0] for x in lst) / len(lst)
        tot_a = sum(x[1] for x in lst)
        leader = max(lst, key=lambda x: (x[0], x[1]))
        ind_stats.append({
            "ind": ind_name,
            "avg_ret": round(avg_r, 2),
            "total_amt": float(tot_a),
            "count": len(lst),
            "leader_code": leader[2],
            "leader_name": leader[3],
            "leader_ret": round(leader[0], 2),
        })
    ind_stats.sort(key=lambda x: -x["avg_ret"])
    top_inds = ind_stats[:8]
    worst_inds = list(reversed(ind_stats[-8:]))

    # Rolling 20-day emotion trail + full limit-up ladder from v52 feature engine
    stocks, dates, daily = v52.load_recent_features(asof_date=d1, lookback_days=28)
    trail = v52.classify_dynamic_cycle(dates, stocks, daily)[-20:]
    plan = load_next_day_plan(refresh_if_stale=(d1 == get_latest_db_date()))
    if plan.get("asof_date") != d1:
        plan = v52.build_next_day_plan(asof_date=d1)

    # Full limit-up ladder (streak >= 2, main + chinext)
    dm1 = daily[d1]
    ladder = defaultdict(list)
    zt_by_ind = Counter()
    for c, v in dm1.items():
        if v["is_zt"]:
            st = stocks[c]
            zt_by_ind[st["ind"]] += 1
            if v["streak"] >= 2:
                ladder[v["streak"]].append({
                    "code": c,
                    "name": st["name"],
                    "ind": st["ind"],
                    "board": st["board"],
                    "streak": v["streak"],
                    "yizi": v["yizi_streak"],
                    "close": round(v["c"], 2),
                    "amt": float(v["amt"]),
                    "turn": round(v["turn"], 1),
                    "cret": round(v["cret"], 2),
                })
    ladder_list = []
    for k in sorted(ladder.keys(), reverse=True):
        items = sorted(ladder[k], key=lambda x: -x["amt"])
        ladder_list.append({"boards": k, "stocks": items})

    m = plan["market"]
    zt_cnt = m["zt_cnt"]
    zha_cnt = m["zha_cnt"]
    bomb_rate = round(zha_cnt / max(1, zt_cnt + zha_cnt) * 100.0, 1)
    stage_info = STAGE_META.get(m.get("stage", "ICE_RESET"), STAGE_META["ICE_RESET"])
    note = state_store.get_daily_note(d1)

    return {
        "asof_date": d1,
        "prev_date": d2,
        "indices": [idx_map[k] for k in ("IDX_SH", "IDX_SZ", "IDX_CYB") if k in idx_map],
        "turnover": {
            "total_amt": float(display_total_amt),
            "stock_amt": float(s_amt_1),
            "prev_stock_amt": float(s_amt_2),
            "vol_chg_pct": round(vol_chg_pct, 1),
            "regime": "增量市" if vol_chg_pct >= 10 else ("縮量存量市" if vol_chg_pct <= -8 else "平量存量市"),
        },
        "breadth": {
            "up": up_cnt,
            "down": dn_cnt,
            "flat": flat_cnt,
            "median_ret": median_ret,
            "zt_cnt": zt_cnt,
            "dt_cnt": m["dt_cnt"],
            "zha_cnt": zha_cnt,
            "bomb_rate_pct": bomb_rate,
            "max_b": m["max_b"],
            "pzt_avg": m["pzt_avg"],
            "zha_avg": m.get("zha_avg", 0.0),
        },
        "stage": stage_info,
        "storm_blocked": plan["storm_blocked"],
        "storm_reasons": plan["storm_reasons"],
        "trail_20d": trail,
        "seesaw": {
            "top_inds": top_inds,
            "worst_inds": worst_inds,
            "top_zt_inds": [{"ind": k, "count": v} for k, v in zt_by_ind.most_common(8)],
            "bleed_midcaps": bleed_midcaps[:10],
        },
        "ladder": ladder_list,
        "plan": plan,
        "daily_note": note,
    }


def search_stocks(query, limit=15):
    q = (query or "").strip()
    if not q:
        return []
    conn = _db_conn()
    like = f"%{q}%"
    rows = conn.execute(
        """
        SELECT code, name, industry, board, market
        FROM stocks
        WHERE (code LIKE ? OR name LIKE ?) AND board IN ('main', 'chinext')
        ORDER BY CASE WHEN code = ? THEN 0 WHEN code LIKE ? THEN 1 ELSE 2 END, code
        LIMIT ?
        """,
        (like, like, q, f"{q}%", limit),
    ).fetchall()
    conn.close()
    return [
        {"code": r[0], "name": r[1], "ind": r[2] or "未知", "board": r[3], "sym": f"{r[4]}{r[0]}"}
        for r in rows
    ]


def get_stock_kline(code, limit=95):
    """Return daily OHLCV + MA5/20/60 + limit-up/bomb tags + v5.2 trigger band + watchlist overlay."""
    c = (code or "").strip()
    conn = _db_conn()
    meta = conn.execute(
        "SELECT code, market, board, name, industry, float_mcap, is_st FROM stocks WHERE code=?", (c,)
    ).fetchone()
    if not meta:
        conn.close()
        return None
    _, mkt, board, name, ind, fmcap, is_st = meta
    rows = conn.execute(
        """
        SELECT date, open, high, low, close, vol, amount
        FROM daily_bars
        WHERE code=?
        ORDER BY date DESC
        LIMIT ?
        """,
        (c, limit + 65),
    ).fetchall()
    conn.close()
    rows = list(reversed(rows))

    lim = 0.20 if board == "chinext" else 0.10
    zt_th = 1.1965 if board == "chinext" else 1.0970
    dt_th = 0.8035 if board == "chinext" else 0.9030

    bars = []
    closes = []
    for i, (d, op, hi, lo, cl, vol, amt) in enumerate(rows):
        pc = rows[i - 1][4] if i > 0 else op
        closes.append(cl)
        n = len(closes)
        ma5 = round(sum(closes[max(0, n - 5): n]) / min(5, n), 2)
        ma20 = round(sum(closes[max(0, n - 20): n]) / min(20, n), 2) if n >= 20 else None
        ma60 = round(sum(closes[max(0, n - 60): n]) / min(60, n), 2) if n >= 60 else None
        cret = round((cl / pc - 1.0) * 100.0, 2) if pc > 0 else 0.0
        zt_p = v52.r2(pc * (1.0 + lim)) if pc > 0 else 0.0
        dt_p = v52.r2(pc * (1.0 - lim)) if pc > 0 else 0.0
        hit_zt = pc > 0 and ((hi / pc) >= zt_th or hi >= zt_p - 0.001)
        is_zt = pc > 0 and (((cl / pc) >= zt_th and cl >= hi * 0.9985) or cl >= zt_p - 0.001)
        is_dt = pc > 0 and (((cl / pc) <= dt_th and cl <= lo * 1.0015) or cl <= dt_p + 0.001)
        was_zha = hit_zt and not is_zt
        turn = round((amt / fmcap * 100.0), 2) if (fmcap and fmcap > 0 and amt) else 0.0
        bars.append({
            "date": d,
            "open": round(op, 2),
            "high": round(hi, 2),
            "low": round(lo, 2),
            "close": round(cl, 2),
            "amt": float(amt or 0.0),
            "turn": turn,
            "cret": cret,
            "ma5": ma5,
            "ma20": ma20,
            "ma60": ma60,
            "is_zt": is_zt,
            "was_zha": was_zha,
            "is_dt": is_dt,
        })

    bars = bars[-limit:]
    last_bar = bars[-1] if bars else {}
    next_zt = v52.r2(last_bar["close"] * (1.0 + lim)) if last_bar else 0.0
    next_nuke = v52.r2(last_bar["close"] * 0.94) if last_bar else 0.0

    # Check if in tomorrow's v5.2 plan
    plan = load_next_day_plan(refresh_if_stale=False)
    v52_overlay = None
    for cand in plan.get("sole_cands", []):
        if cand["code"] == c:
            v52_overlay = {
                "engine": "AUCT_SOLE",
                "label": f"引擎一・空間獨龍 ({cand['streak']}B)",
                "trig_lo": cand["trig_lo"],
                "trig_hi": cand["trig_hi"],
                "next_zt": cand["next_zt"],
            }
    if not v52_overlay:
        for cand in plan.get("zha_cands", []):
            if cand["code"] == c:
                v52_overlay = {
                    "engine": "AUCT_ZHA",
                    "label": f"引擎二・炸板修復 ({cand['p2_streak']}B炸)",
                    "trig_lo": cand["trig_lo"],
                    "trig_hi": cand["trig_hi"],
                    "next_zt": cand["next_zt"],
                }

    wl = state_store.get_watchlist_item(c)
    return {
        "meta": {
            "code": c,
            "sym": f"{mkt}{c}",
            "name": name,
            "ind": ind or "未知",
            "board": board,
            "float_mcap": float(fmcap or 0.0),
            "is_st": bool(is_st),
            "next_zt": next_zt,
            "next_nuke": next_nuke,
        },
        "latest": last_bar,
        "bars": bars,
        "v52_overlay": v52_overlay,
        "watchlist": wl,
    }


def fetch_live_quotes(codes):
    """Fetch ultra-lightweight live snapshot (<1 KB) for selected codes."""
    v52.WIRE_BYTES = 0
    conn = _db_conn()
    syms = []
    code_to_sym = {}
    for c in codes:
        c = str(c).strip()
        if not c:
            continue
        row = conn.execute("SELECT market FROM stocks WHERE code=?", (c,)).fetchone()
        mkt = row[0] if row else ("sh" if c.startswith(("6", "9")) else "sz")
        sym = f"{mkt}{c}"
        syms.append(sym)
        code_to_sym[c] = sym
    conn.close()
    raw = v52.fetch_qt_batch(syms) if syms else {}
    out = {}
    for c, sym in code_to_sym.items():
        if sym in raw:
            out[c] = raw[sym]
    return out, round(v52.WIRE_BYTES / 1024.0, 2)


def sync_eod_online(force=False, news=""):
    """Run incremental online EOD update (~0.4 MB max, 0 KB if already up-to-date)."""
    v52.WIRE_BYTES = 0
    radar.WIRE_TRACK["bytes"] = 0
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        asof, updated = v52.sync_eod_db(offline=False, force=force)
        plan = v52.build_next_day_plan(asof_date=asof)
        ns = argparse.Namespace(offline=False, force=False, date=asof, news=news or "")
        radar.cmd_prep(ns)
    wire_kb = round((v52.WIRE_BYTES + radar.WIRE_TRACK["bytes"]) / 1024.0, 1)
    return {
        "asof_date": asof,
        "updated": updated,
        "wire_kb": wire_kb,
        "log": buf.getvalue().strip(),
        "plan": plan,
    }


def fetch_live_radar(acc):
    """
    Structured JSON Live Intraday Radar (~55 KB per sweep).
    Zero mechanical intraday limit-up chasing recommendations!
    """
    radar.WIRE_TRACK["bytes"] = 0
    v52.WIRE_BYTES = 0
    if not os.path.exists(INTRADAY_CONTEXT_PATH):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            radar.cmd_prep(argparse.Namespace(offline=True, force=False, date=None, news=""))
    with open(INTRADAY_CONTEXT_PATH, "r", encoding="utf-8") as f:
        ctx = json.load(f)
    ind_map = radar.load_stock_ind_map()

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        f_hy_up = ex.submit(radar.fetch_qq_board_rank, "hy", "down", 10)
        f_hy_dn = ex.submit(radar.fetch_qq_board_rank, "hy", "up", 8)
        f_gn_up = ex.submit(radar.fetch_qq_board_rank, "gn", "down", 10)
        f_gain = ex.submit(radar.fetch_qq_stock_rank, "down", 120)
        f_lose = ex.submit(radar.fetch_qq_stock_rank, "up", 60)
        hy_up = f_hy_up.result()
        hy_dn = f_hy_dn.result()
        gn_up = f_gn_up.result()
        top_gain = f_gain.result()
        top_lose = f_lose.result()

    sym_set = {"sh000001", "sz399001", "sz399006"}
    for pool_k in ("yest_zt", "midcaps"):
        for x in ctx.get(pool_k, []):
            sym_set.add(x["sym"])
    for p in acc.get("positions", []):
        meta = ind_map.get(p["code"])
        sym_set.add(meta["sym"] if meta else (("sh" if p["code"].startswith(("6", "9")) else "sz") + p["code"]))

    syms = sorted(sym_set)
    chunks = [syms[i: i + 180] for i in range(0, len(syms), 180)]
    quotes = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        for res in ex.map(v52.fetch_qt_batch, chunks):
            quotes.update(res)

    sh_q = quotes.get("sh000001") or {}
    sz_q = quotes.get("sz399001") or {}
    cyb_q = quotes.get("sz399006") or {}
    live_date = sh_q.get("date", "")
    live_time = sh_q.get("time", "")
    is_live_new_day = bool(live_date and live_date > ctx["asof_date"])

    sh_ret = ((sh_q.get("cur", 0) / sh_q.get("pc", 1)) - 1.0) * 100.0 if sh_q.get("pc") else 0.0
    sz_ret = ((sz_q.get("cur", 0) / sz_q.get("pc", 1)) - 1.0) * 100.0 if sz_q.get("pc") else 0.0
    cyb_ret = ((cyb_q.get("cur", 0) / cyb_q.get("pc", 1)) - 1.0) * 100.0 if cyb_q.get("pc") else 0.0
    cur_mkt_amt = sh_q.get("amt", 0.0) + sz_q.get("amt", 0.0)
    est_full_amt = radar.estimate_full_day_turnover(cur_mkt_amt, live_time) if is_live_new_day else cur_mkt_amt
    yest_amt = ctx.get("yest_total_amt") or cur_mkt_amt or 1.0
    vol_chg_pct = (est_full_amt / yest_amt - 1.0) * 100.0 if yest_amt > 0 else 0.0

    # Yesterday ZT live feedback
    zt_rets, zt_red, zt_prom, zt_nukes = [], 0, 0, 0
    if is_live_new_day:
        for x in ctx.get("yest_zt", []):
            q = quotes.get(x["sym"])
            if not q or q["pc"] <= 0 or q["cur"] <= 0:
                continue
            r = (q["cur"] / q["pc"] - 1.0) * 100.0
            zt_rets.append(r)
            if r > 0:
                zt_red += 1
            zt_p = q["zt_p"] if q["zt_p"] > 0 else v52.r2(q["pc"] * (1.20 if x["board"] == "chinext" else 1.10))
            if q["cur"] >= zt_p - 0.001:
                zt_prom += 1
            if r <= -7.0:
                zt_nukes += 1
        yest_zt_avg = sum(zt_rets) / len(zt_rets) if zt_rets else 0.0
        yest_zt_red_pct = (zt_red / len(zt_rets) * 100.0) if zt_rets else 0.0
    else:
        last_tr = ctx["trail"][-1] if ctx.get("trail") else {}
        yest_zt_avg = last_tr.get("pzt_avg", 0.0)
        yest_zt_red_pct = 55.0 if yest_zt_avg > 0 else 35.0

    live_zts = []
    live_zts_by_ind = defaultdict(list)
    for item in top_gain:
        raw_c = item.get("code", "")
        code = radar.strip_sym_prefix(raw_c)
        name = item.get("name", "")
        if raw_c.startswith("bj") or v52.is_st_name(name):
            continue
        turn = radar.fnum(item.get("hsl"))
        if radar.is_new_unopened_ipo(name, turn):
            continue
        zdf = radar.fnum(item.get("zdf"))
        meta = ind_map.get(code, {})
        board = meta.get("board", "chinext" if code.startswith(("30", "68")) else "main")
        if zdf >= (19.6 if board in ("chinext", "star") else 9.7):
            ind = meta.get("ind", "未知")
            y_m = next((y for y in ctx.get("yest_zt", []) if y["code"] == code), None)
            streak_now = (y_m["streak"] + 1) if (y_m and is_live_new_day) else (y_m["streak"] if y_m else 1)
            rec = {
                "code": code, "name": name, "board": board, "ind": ind,
                "zdf": round(zdf, 2), "price": radar.fnum(item.get("zxj")),
                "amt": radar.fnum(item.get("turnover")) * 10000.0, "turn": round(turn, 1), "streak": streak_now,
            }
            live_zts.append(rec)
            live_zts_by_ind[ind].append(rec)

    live_dts = []
    for item in top_lose:
        raw_c = item.get("code", "")
        code = radar.strip_sym_prefix(raw_c)
        name = item.get("name", "")
        if raw_c.startswith("bj") or v52.is_st_name(name):
            continue
        zdf = radar.fnum(item.get("zdf"))
        meta = ind_map.get(code, {})
        board = meta.get("board", "chinext" if code.startswith(("30", "68")) else "main")
        if zdf <= (-19.6 if board in ("chinext", "star") else -9.7):
            live_dts.append({"code": code, "name": name, "zdf": round(zdf, 2)})

    bleeding_midcaps = []
    midcap_by_ind = defaultdict(list)
    for m in ctx.get("midcaps", []):
        q = quotes.get(m["sym"])
        if not q or q["pc"] <= 0:
            continue
        ret = (q["cur"] / q["pc"] - 1.0) * 100.0
        rec = {**m, "live_ret": round(ret, 2), "live_amt": q["amt"], "live_price": q["cur"]}
        midcap_by_ind[m["ind"]].append(rec)
        if ret <= -4.5 and q["amt"] >= 10e8:
            bleeding_midcaps.append(rec)
    bleeding_midcaps.sort(key=lambda x: x["live_ret"])
    bleed_inds = {m["ind"] for m in bleeding_midcaps}

    sec_dragons = []
    for ind, zlist in live_zts_by_ind.items():
        if ind == "未知":
            continue
        pool = [x for x in zlist if x["board"] == "main"] or zlist
        sd = sorted(pool, key=lambda x: (-x["streak"], -x["amt"]))[0]
        relays = [x for x in pool if 6.0 <= x["turn"] < 70.0 and x["amt"] >= 4e8]
        rd = sorted(relays, key=lambda x: (-x["streak"], -x["amt"]))[0] if relays else sd
        mids = midcap_by_ind.get(ind, [])
        ma = sorted(mids, key=lambda x: -x["live_amt"])[0] if mids else None
        score = len(zlist) * 3.0 + max(x["streak"] for x in zlist) * 1.5
        sec_dragons.append({
            "ind": ind, "zt_cnt": len(zlist), "score": score,
            "space_dragon": sd,
            "relay_dragon": rd if rd["code"] != sd["code"] else None,
            "midcap_anchor": ma,
        })
    sec_dragons.sort(key=lambda x: (-x["score"], -x["zt_cnt"]))

    # Holdings live alerts
    alerts = []
    holdings_live = []
    for p in acc.get("positions", []):
        meta = ind_map.get(p["code"], {})
        sym = meta.get("sym") or (("sh" if p["code"].startswith(("6", "9")) else "sz") + p["code"])
        q = quotes.get(sym)
        cur_p = q["cur"] if (q and q["cur"] > 0) else p.get("last_p", p["buy_p"])
        pc = q["pc"] if (q and q["pc"] > 0) else cur_p
        op = q["open"] if (q and q["open"] > 0) else cur_p
        zt = q["zt_p"] if (q and q["zt_p"] > 0) else v52.r2(pc * 1.10)
        dt = q["dt_p"] if (q and q["dt_p"] > 0) else v52.r2(pc * 0.90)
        hi = q["high"] if q else cur_p
        oret = (op / pc - 1.0) * 100.0 if pc > 0 else 0.0
        dret = (cur_p / pc - 1.0) * 100.0 if pc > 0 else 0.0
        pnl_pct = (cur_p / p["buy_p"] - 1.0) * 100.0 if p["buy_p"] > 0 else 0.0
        is_zt = cur_p >= zt - 0.001
        is_dt = cur_p <= dt + 0.001
        ind = meta.get("ind", "未知")
        holdings_live.append({
            "code": p["code"], "name": p["name"], "ind": ind, "shares": p["shares"],
            "buy_p": p["buy_p"], "cur_p": cur_p, "zt_p": zt, "nuke_p": v52.r2(pc * 0.94),
            "oret": round(oret, 2), "dret": round(dret, 2), "pnl_pct": round(pnl_pct, 2),
            "is_zt": is_zt, "is_dt": is_dt,
        })
        if is_dt:
            alerts.append({"prio": "P0", "code": p["code"], "name": p["name"], "msg": f"封死跌停({cur_p:.2f})，掛賣排隊順延次日"})
        elif oret <= -6.0 and is_live_new_day:
            alerts.append({"prio": "P0", "code": p["code"], "name": p["name"], "msg": f"觸發早盤核按鈕(開 {oret:+.1f}% <= -6%) -> 立即賣出逃命！"})
        elif live_time >= "14:44:00" and is_live_new_day and not is_zt:
            alerts.append({"prio": "P0", "code": p["code"], "name": p["name"], "msg": f"臨近尾盤未封死漲停(現 {cur_p:.2f} < {zt:.2f}) -> 14:50 無條件清倉！"})
        elif hi >= zt - 0.001 and not is_zt and is_live_new_day:
            alerts.append({"prio": "P1", "code": p["code"], "name": p["name"], "msg": f"盤中漲停炸板鬆動(現 {cur_p:.2f}) -> 盯緊 14:50 能否回封"})
        elif ind in bleed_inds and not is_zt and is_live_new_day:
            alerts.append({"prio": "P2", "code": p["code"], "name": p["name"], "msg": f"所屬板塊[{ind}]中軍大跌破位 -> 提高警覺"})

    wire_kb = round((radar.WIRE_TRACK["bytes"] + v52.WIRE_BYTES) / 1024.0, 1)
    return {
        "live_date": live_date,
        "live_time": live_time,
        "is_live_new_day": is_live_new_day,
        "wire_kb": wire_kb,
        "indices": [
            {"label": "上證", "close": sh_q.get("cur", 0), "ret": round(sh_ret, 2)},
            {"label": "深成", "close": sz_q.get("cur", 0), "ret": round(sz_ret, 2)},
            {"label": "創指", "close": cyb_q.get("cur", 0), "ret": round(cyb_ret, 2)},
        ],
        "volume": {
            "est_full_amt": est_full_amt,
            "yest_amt": yest_amt,
            "vol_chg_pct": round(vol_chg_pct, 1),
            "regime": "增量市" if vol_chg_pct >= 15 else ("縮量存量市" if vol_chg_pct <= -10 else "存量平量市"),
        },
        "emotion": {
            "yest_zt_avg": round(yest_zt_avg, 2),
            "yest_zt_red_pct": round(yest_zt_red_pct, 0),
            "zt_prom": zt_prom,
            "zt_nukes": zt_nukes,
            "live_zt_cnt": len(live_zts),
            "live_dt_cnt": len(live_dts),
            "max_b_live": max((x["streak"] for x in live_zts if x["board"] == "main"), default=0),
            "storm_watch": len(live_dts) >= 30 or yest_zt_avg >= 8.0,
        },
        "boards": {
            "hy_up": [
                {"name": b.get("name", ""), "ret": round(radar.fnum(b.get("zdf")), 2), "leader": (b.get("lzg") or {}).get("name", "")}
                for b in hy_up[:6]
            ],
            "gn_up": [
                {"name": b.get("name", ""), "ret": round(radar.fnum(b.get("zdf")), 2), "leader": (b.get("lzg") or {}).get("name", "")}
                for b in gn_up[:6]
            ],
            "hy_dn": [
                {"name": b.get("name", ""), "ret": round(radar.fnum(b.get("zdf")), 2)}
                for b in hy_dn[:6]
            ],
        },
        "bleeding_midcaps": bleeding_midcaps[:6],
        "sector_dragons": sec_dragons[:5],
        "holdings_live": holdings_live,
        "alerts": alerts,
    }


_MEM_CACHE = {
    "ind_map": None,
    "ctx_mtime": 0.0,
    "ctx": None,
    "plan_mtime": 0.0,
    "plan": None,
}


def _get_cached_ind_map():
    if _MEM_CACHE["ind_map"] is None:
        _MEM_CACHE["ind_map"] = radar.load_stock_ind_map()
    return _MEM_CACHE["ind_map"]


def _get_cached_ctx():
    if not os.path.exists(INTRADAY_CONTEXT_PATH):
        return None
    mt = os.path.getmtime(INTRADAY_CONTEXT_PATH)
    if _MEM_CACHE["ctx"] is None or mt != _MEM_CACHE["ctx_mtime"]:
        try:
            with open(INTRADAY_CONTEXT_PATH, "r", encoding="utf-8") as f:
                _MEM_CACHE["ctx"] = json.load(f)
                _MEM_CACHE["ctx_mtime"] = mt
        except Exception:
            return _MEM_CACHE["ctx"]
    return _MEM_CACHE["ctx"]


def _get_cached_plan():
    if os.path.exists(NEXT_DAY_PLAN_PATH):
        mt = os.path.getmtime(NEXT_DAY_PLAN_PATH)
        if _MEM_CACHE["plan"] is None or mt != _MEM_CACHE["plan_mtime"]:
            _MEM_CACHE["plan"] = load_next_day_plan(refresh_if_stale=False)
            _MEM_CACHE["plan_mtime"] = mt
        return _MEM_CACHE["plan"]
    return load_next_day_plan(refresh_if_stale=False)


def fetch_fast_monitor_tick(acc, watchlist=None):
    """
    Ultra-fast real-time intraday heartbeat (~100-150 ms per tick!).
    Uses in-memory cached metadata + ONE batched Tencent quote call for 1-2s live streaming.
    """
    v52.WIRE_BYTES = 0
    watchlist = watchlist or []
    plan = _get_cached_plan()
    ctx = _get_cached_ctx()
    ind_map = _get_cached_ind_map()

    def to_sym(code):
        meta = ind_map.get(code)
        if meta:
            return meta["sym"]
        return ("sh" if code.startswith(("6", "9")) else "sz") + code

    sym_set = {"sh000001", "sz399001", "sz399006"}
    focus_order = []
    focus_tags = {}

    def add_focus(code, role_tag, extra=None):
        if code not in focus_tags:
            focus_order.append(code)
            focus_tags[code] = {"roles": [role_tag], "extra": extra or {}}
        else:
            if role_tag not in focus_tags[code]["roles"]:
                focus_tags[code]["roles"].append(role_tag)
            if extra:
                focus_tags[code]["extra"].update(extra)
        sym_set.add(to_sym(code))

    for p in acc.get("positions", []):
        add_focus(p["code"], "實盤持倉", {"buy_p": p["buy_p"], "shares": p["shares"]})
    for c in plan.get("sole_cands", []):
        add_focus(c["code"], f"獨龍 {c['streak']}B", {"trig_lo": c["trig_lo"], "trig_hi": c["trig_hi"]})
    for c in plan.get("zha_cands", []):
        add_focus(c["code"], f"炸板 {c['p2_streak']}B", {"trig_lo": c["trig_lo"], "trig_hi": c["trig_hi"]})
    for e in plan.get("market", {}).get("echelon_3b", []):
        add_focus(e["code"], f"高位梯隊 {e['streak']}B")
    for rk in plan.get("market", {}).get("risk_nukes", [])[:4]:
        add_focus(rk["code"], "老週期風險錨")
    for w in watchlist:
        add_focus(w["code"], w.get("tag") or "自選追蹤", {
            "cost_price": w.get("cost_price", 0),
            "res_price": w.get("res_price", 0),
            "sup_price": w.get("sup_price", 0),
        })

    yest_zt = (ctx or {}).get("yest_zt") or []
    for y in yest_zt:
        sym_set.add(y["sym"])

    syms = sorted(sym_set)
    quotes = {}
    for i in range(0, len(syms), 200):
        quotes.update(v52.fetch_qt_batch(syms[i: i + 200]))

    sh_q = quotes.get("sh000001") or {}
    sz_q = quotes.get("sz399001") or {}
    cyb_q = quotes.get("sz399006") or {}
    live_date = sh_q.get("date", "")
    live_time = sh_q.get("time", "")
    asof = (ctx or {}).get("asof_date") or plan.get("asof_date", "")
    is_live_new_day = bool(live_date and live_date > asof)

    def idx_row(label, q):
        pc = q.get("pc") or 0
        cur = q.get("cur") or 0
        ret = round((cur / pc - 1.0) * 100.0, 2) if pc > 0 else 0.0
        return {"label": label, "close": round(cur, 2), "ret": ret}

    cur_mkt_amt = sh_q.get("amt", 0.0) + sz_q.get("amt", 0.0)
    est_full_amt = radar.estimate_full_day_turnover(cur_mkt_amt, live_time) if is_live_new_day else cur_mkt_amt
    yest_amt = (ctx or {}).get("yest_total_amt") or cur_mkt_amt or 1.0
    vol_chg_pct = round((est_full_amt / yest_amt - 1.0) * 100.0, 1) if yest_amt > 0 else 0.0

    # Yesterday ZT live water-temperature telemetry
    zt_rets, zt_red, zt_prom, zt_nukes, zt_zha_today = [], 0, 0, 0, 0
    for y in yest_zt:
        q = quotes.get(y["sym"])
        if not q or q["pc"] <= 0 or q["cur"] <= 0:
            continue
        r = (q["cur"] / q["pc"] - 1.0) * 100.0
        zt_rets.append(r)
        if r > 0:
            zt_red += 1
        zt_p = q["zt_p"] if q["zt_p"] > 0 else v52.r2(q["pc"] * (1.20 if y["board"] == "chinext" else 1.10))
        if q["cur"] >= zt_p - 0.001:
            zt_prom += 1
        elif q["high"] >= zt_p - 0.001:
            zt_zha_today += 1
        if r <= -7.0:
            zt_nukes += 1

    yest_zt_avg = round(sum(zt_rets) / len(zt_rets), 2) if zt_rets else 0.0
    yest_zt_red_pct = round((zt_red / len(zt_rets) * 100.0), 1) if zt_rets else 0.0

    # Composite real-time intraday water temperature score (0 - 100)
    temp_score = 50.0 + yest_zt_avg * 6.5 + (yest_zt_red_pct - 50.0) * 0.45 + zt_prom * 1.4 - zt_nukes * 5.5 - zt_zha_today * 1.0
    temp_score = max(0, min(100, round(temp_score)))
    if temp_score >= 78:
        temp_label, temp_tone = "滾燙主升 / 強合力", "hot"
    elif temp_score >= 60:
        temp_label, temp_tone = "溫和升溫 / 良性承接", "warm"
    elif temp_score >= 42:
        temp_label, temp_tone = "存量分化 / 結構博弈", "neutral"
    elif temp_score >= 25:
        temp_label, temp_tone = "偏冷分歧 / 謹防炸板", "cool"
    else:
        temp_label, temp_tone = "冰點退潮 / 管住手防核", "cold"

    # Build real-time focus tape + alerts
    focus_rows = []
    alerts = []
    for code in focus_order:
        sym = to_sym(code)
        q = quotes.get(sym)
        if not q or q["pc"] <= 0:
            continue
        meta = ind_map.get(code, {})
        pc = q["pc"]
        cur = q["cur"]
        op = q["open"] or cur
        hi = q["high"] or cur
        lo = q["low"] or cur
        zt_p = q["zt_p"] if q["zt_p"] > 0 else v52.r2(pc * 1.10)
        dt_p = q["dt_p"] if q["dt_p"] > 0 else v52.r2(pc * 0.90)
        ret = round((cur / pc - 1.0) * 100.0, 2)
        oret = round((op / pc - 1.0) * 100.0, 2)
        hret = round((hi / pc - 1.0) * 100.0, 2)
        lret = round((lo / pc - 1.0) * 100.0, 2)
        is_zt = cur >= zt_p - 0.001
        is_dt = cur <= dt_p + 0.001
        was_zha = (hi >= zt_p - 0.001) and (not is_zt)
        tot_io = (q.get("outer_vol", 0) + q.get("inner_vol", 0))
        outer_pct = round(q.get("outer_vol", 0) / tot_io * 100.0, 1) if tot_io > 0 else 50.0

        # Real-time intraday tape character
        if is_zt:
            tape_state, tape_tone = f"★ 封死漲停 (封單 {v52.fmt_amt(q.get('seal_amt', 0))})", "zt"
        elif is_dt:
            tape_state, tape_tone = f"!! 封死跌停 (封單 {v52.fmt_amt(q.get('dt_seal_amt', 0))})", "dt"
        elif was_zha:
            tape_state, tape_tone = "⚠ 盤中炸板分歧", "warn"
        elif ret <= -6.0:
            tape_state, tape_tone = "!! 深水核按鈕", "dt"
        elif cur > op and ret >= 3.0:
            tape_state, tape_tone = "↑ 開盤走強承接", "up"
        elif cur < op and (hret - ret) >= 2.5:
            tape_state, tape_tone = "↓ 衝高回落兌現", "dn"
        elif ret >= 0:
            tape_state, tape_tone = "→ 紅盤換手震盪", "flat"
        else:
            tape_state, tape_tone = "→ 綠盤水下整理", "dn"

        info = focus_tags[code]
        extra = info["extra"]
        focus_rows.append({
            "code": code,
            "name": q["name"] or meta.get("name", code),
            "ind": meta.get("ind", "未知"),
            "roles": info["roles"],
            "cur": round(cur, 2),
            "open": round(op, 2),
            "high": round(hi, 2),
            "low": round(lo, 2),
            "pc": round(pc, 2),
            "zt_p": zt_p,
            "dt_p": dt_p,
            "ret": ret,
            "oret": oret,
            "hret": hret,
            "lret": lret,
            "amt": q["amt"],
            "turn": round(q["turn"], 1),
            "seal_amt": q.get("seal_amt", 0.0) if is_zt else 0.0,
            "outer_pct": outer_pct,
            "is_zt": is_zt,
            "is_dt": is_dt,
            "was_zha": was_zha,
            "tape_state": tape_state,
            "tape_tone": tape_tone,
            "extra": extra,
        })

        # Generate instant live alerts for holdings & custom watchlist structural levels
        if "實盤持倉" in info["roles"]:
            if is_dt:
                alerts.append({"prio": "P0", "code": code, "name": q["name"], "msg": f"持倉封死跌停 {cur:.2f}！掛賣排隊"})
            elif oret <= -6.0 and is_live_new_day:
                alerts.append({"prio": "P0", "code": code, "name": q["name"], "msg": f"持倉觸發 -6% 核按鈕（開 {oret:+.1f}%），立刻賣出！"})
            elif live_time >= "14:44:00" and is_live_new_day and not is_zt:
                alerts.append({"prio": "P0", "code": code, "name": q["name"], "msg": f"臨近尾盤未封漲停（現 {cur:.2f} < {zt_p:.2f}），14:50 無條件清倉！"})
            elif was_zha and is_live_new_day:
                alerts.append({"prio": "P1", "code": code, "name": q["name"], "msg": f"持倉盤中漲停炸開（現 {cur:.2f}），盯緊能否回封！"})

        res_p = float(extra.get("res_price") or 0)
        sup_p = float(extra.get("sup_price") or 0)
        if res_p > 0 and cur >= res_p:
            alerts.append({"prio": "P1", "code": code, "name": q["name"], "msg": f"觸及/突破壓力位 {res_p:.2f}（現價 {cur:.2f}，{ret:+.2f}%）— 留意放量突破或減倉預案"})
        elif sup_p > 0 and cur <= sup_p:
            alerts.append({"prio": "P1", "code": code, "name": q["name"], "msg": f"跌破支撐防守位 {sup_p:.2f}（現價 {cur:.2f}，{ret:+.2f}%）— 注意風控！"})

    wire_kb = round(v52.WIRE_BYTES / 1024.0, 2)
    return {
        "live_date": live_date,
        "live_time": live_time,
        "is_live_new_day": is_live_new_day,
        "wire_kb": wire_kb,
        "indices": [idx_row("上證", sh_q), idx_row("深成", sz_q), idx_row("創指", cyb_q)],
        "volume": {
            "cur_amt": cur_mkt_amt,
            "est_full_amt": est_full_amt,
            "yest_amt": yest_amt,
            "vol_chg_pct": vol_chg_pct,
            "regime": "增量市" if vol_chg_pct >= 15 else ("縮量存量市" if vol_chg_pct <= -10 else "存量平量市"),
        },
        "water_temp": {
            "score": temp_score,
            "label": temp_label,
            "tone": temp_tone,
            "yest_zt_avg": yest_zt_avg,
            "yest_zt_red_pct": yest_zt_red_pct,
            "zt_prom": zt_prom,
            "zt_zha_today": zt_zha_today,
            "zt_nukes": zt_nukes,
            "sample_cnt": len(zt_rets),
        },
        "focus": focus_rows,
        "alerts": alerts,
    }


def fetch_minute_tape(code):
    """Fetch real-time 1-minute intraday tape + VWAP curve (~1-4 KB) for any stock."""
    radar.WIRE_TRACK["bytes"] = 0
    v52.WIRE_BYTES = 0
    c = str(code).strip()
    ind_map = _get_cached_ind_map()
    meta = ind_map.get(c, {})
    sym = meta.get("sym") or (("sh" if c.startswith(("6", "9")) else "sz") + c)
    qmap = v52.fetch_qt_batch([sym])
    q = qmap.get(sym) or {}

    url = f"https://web.ifzq.gtimg.cn/appstock/app/minute/query?code={sym}"
    d = radar.http_get_json(url, timeout=8, retries=2)
    node = (d.get("data") or {}).get(sym) or {}
    rows = ((node.get("data") or {}).get("data")) or []
    pts = []
    prev_v = 0.0
    for r in rows:
        parts = r.split()
        if len(parts) < 4:
            continue
        t_raw, p, cum_v, cum_amt = parts[0], float(parts[1]), float(parts[2]), float(parts[3])
        t_fmt = f"{t_raw[:2]}:{t_raw[2:]}" if len(t_raw) == 4 else t_raw
        vwap = (cum_amt / (cum_v * 100.0)) if cum_v > 0 else p
        bar_v = max(0.0, cum_v - prev_v)
        prev_v = cum_v
        pts.append({"time": t_fmt, "price": round(p, 2), "vwap": round(vwap, 3), "vol": bar_v})

    pc = q.get("pc") or (pts[0]["price"] if pts else 0.0)
    last_p = pts[-1]["price"] if pts else q.get("cur", 0.0)
    last_vwap = pts[-1]["vwap"] if pts else last_p
    above_vwap = last_p >= last_vwap * 0.999 if last_vwap > 0 else True

    # Detect 一瞬流光 straight-line sneak spike
    straight_line = False
    open_p = pts[0]["price"] if pts else pc
    for i in range(2, len(pts)):
        if pts[i - 2]["price"] > 0 and open_p > 0:
            if (pts[i]["price"] / pts[i - 2]["price"] - 1.0) * 100.0 >= 6.5 and (pts[i]["price"] / open_p - 1.0) * 100.0 >= 7.0:
                straight_line = True
                break

    wire_kb = round((radar.WIRE_TRACK["bytes"] + v52.WIRE_BYTES) / 1024.0, 2)
    return {
        "code": c,
        "name": q.get("name") or meta.get("name", c),
        "ind": meta.get("ind", "未知"),
        "date": q.get("date", ""),
        "time": q.get("time", ""),
        "pc": round(pc, 2),
        "cur": round(last_p, 2),
        "vwap": round(last_vwap, 2),
        "zt_p": q.get("zt_p") or v52.r2(pc * 1.10),
        "dt_p": q.get("dt_p") or v52.r2(pc * 0.90),
        "above_vwap": above_vwap,
        "straight_line": straight_line,
        "seal_amt": q.get("seal_amt", 0.0),
        "amt": q.get("amt", 0.0),
        "turn": round(q.get("turn", 0.0), 1),
        "points": pts,
        "wire_kb": wire_kb,
    }
