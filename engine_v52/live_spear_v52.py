#!/usr/bin/env python3
"""
《心法 09:25 競價雙王 v5.2 · 退學熔斷矛》每日實盤作戰助手
==========================================================
純 Python 標準庫（零第三方依賴，Mac / Windows 通用），超省流量設計：
  - 盤後 eod 更新全市場 4,491 股日線：~0.35 MB / 3 秒（週末或當日已更新則 0 MB）
  - 早盤 09:25 auction 競價決策：僅抓候選池與持倉，< 3 KB / 0.2 秒
  - 尾盤 14:48 close 持倉去留判斷：僅抓持倉，< 1 KB / 0.2 秒

核心參數（與 4 年 +3,284.5% / 年化 +144.1% / Calmar 3.79 回測 1:1 完全對齊）：
  - 熔斷閘門 (storm_guard)：前日跌停 >= 35 家 或 昨漲停平均溢價 >= +8.0% -> 空倉不買
  - 退學單級防線：帳戶當前回撤 >= 12.0% -> 總倉位與單筆倉位降至 55%；回到 <12% 恢復滿血
  - 引擎一 空間獨龍 (AUCT_SOLE)：昨主板唯一最高連板(>=3B)、連一字<2、額>=5億、換手<40%、
      今 09:25 開盤未漲停、股價<=40元、開幅 +3.5% ~ +7.0% -> 目標倉位 80% * scale
  - 引擎二 炸板強修復 (AUCT_ZHA Rank #1)：昨主板炸板、前日(T-2)漲停、額>=5億、換手<40%、
      昨收>=MA5、今 09:25 開盤未漲停、股價<=25元、開幅 +1.5% ~ +6.5%，全池只取最強第 1 名！
      A+ 級(前日>=2B 或 開幅>=3.5%)目標 90% * scale；A 級目標 60% * scale
  - 機械離場：09:25 開盤 <= -6.0% 核按鈕立即砍倉；否則 14:50 未封死漲停清倉，封死漲停續抱。
"""

import argparse
import concurrent.futures
import csv
import datetime
import gzip
import http.client
import json
import os
import sqlite3
import ssl
import sys
import threading
import time
import urllib.request
from collections import Counter, defaultdict

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("DAOFALIANGHUA_DATA_DIR") or os.path.join(os.path.dirname(BASE_DIR), "data")
os.makedirs(DATA_DIR, exist_ok=True)
DB_PATH = os.path.join(DATA_DIR, "market_cache.db")
ACCOUNT_PATH = os.path.join(DATA_DIR, "live_account.json")
PLAN_PATH = os.path.join(DATA_DIR, "next_day_plan.json")
JOURNAL_PATH = os.path.join(DATA_DIR, "trade_journal.csv")

# Exact v5.2 退學熔斷矛 (2W_TUIXUE_STORM) configuration — 1:1 parity with backtest
CFG = {
    "name": "退學熔斷矛 v5.2 (高進攻檔)",
    "storm_max_dt": 35,
    "storm_max_pzt": 8.0,
    "dd_trigger": 0.12,
    "def_scale": 0.55,
    "def_max_total": 0.55,
    "base_max_total": 0.98,
    "max_slots": 2,
    "w_sole": 0.80,
    "w_zha_aplus": 0.90,
    "w_zha_a": 0.60,
    "sole_min_board": 3,
    "sole_max_yizi": 2,       # strictly < 2
    "sole_min_amt": 5e8,
    "sole_max_turn": 40.0,
    "sole_max_price": 40.0,
    "sole_oret_lo": 3.5,
    "sole_oret_hi": 7.0,
    "zha_min_amt": 5e8,
    "zha_max_turn": 40.0,
    "zha_max_price": 25.0,
    "zha_oret_lo": 1.5,
    "zha_oret_hi": 6.5,
    "nuke_oret": -6.0,
    "buy_slip_buf": 0.0015,
    "min_alloc_ratio": 0.10,
}

SSL_CTX = ssl._create_unverified_context()
WIRE_BYTES = 0
WIRE_LOCK = threading.Lock()


def add_wire(n):
    global WIRE_BYTES
    with WIRE_LOCK:
        WIRE_BYTES += n


def r2(x):
    return round(float(x) + 1e-9, 2)


def is_st_name(name):
    if not name:
        return False
    u = name.upper()
    return ("ST" in u) or ("退" in u)


def fmt_amt(v):
    if v >= 1e8:
        return f"{v / 1e8:.2f}億"
    return f"{v / 1e4:.0f}萬"


# ---------------------------------------------------------------------------
# Lightweight Network Fetchers (Tencent qt.gtimg.cn + proxy.finance.qq.com)
# ---------------------------------------------------------------------------

def fetch_qt_batch(symbols, timeout=10, retries=3):
    """Fetch real-time / EOD snapshot for up to ~200 symbols in ONE compressed HTTP call (~0.1s)."""
    if not symbols:
        return {}
    path = "/q=" + ",".join(symbols)
    hdrs = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)",
        "Referer": "https://gu.qq.com/",
        "Accept-Encoding": "gzip, deflate",
    }
    raw = None
    last_err = None
    for attempt in range(retries + 1):
        conn = None
        try:
            if attempt < retries:
                conn = http.client.HTTPConnection("qt.gtimg.cn", timeout=timeout)
            else:
                conn = http.client.HTTPSConnection("qt.gtimg.cn", timeout=timeout, context=SSL_CTX)
            conn.request("GET", path, headers=hdrs)
            resp = conn.getresponse()
            raw = resp.read()
            add_wire(len(raw))
            if resp.getheader("Content-Encoding") == "gzip":
                raw = gzip.decompress(raw)
            break
        except Exception as e:
            last_err = e
            if attempt < retries:
                time.sleep(0.25 * (attempt + 1))
            else:
                raise last_err
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
    text = raw.decode("gbk", errors="ignore")
    out = {}
    for line in text.strip().splitlines():
        if '="' not in line:
            continue
        lhs, rhs = line.split('="', 1)
        sym = lhs.replace("v_", "").strip()
        body = rhs.rstrip('";')
        parts = body.split("~")
        if len(parts) < 49:
            continue
        try:
            ts = parts[30]
            date_s = f"{ts[0:4]}-{ts[4:6]}-{ts[6:8]}" if len(ts) >= 8 else ""
            time_s = f"{ts[8:10]}:{ts[10:12]}:{ts[12:14]}" if len(ts) >= 14 else ""
            cur = float(parts[3] or 0)
            pc = float(parts[4] or 0)
            op = float(parts[5] or 0)
            vol = float(parts[6] or 0)
            outer_vol = float(parts[7] or 0)
            inner_vol = float(parts[8] or 0)
            bid1_p = float(parts[9] or 0)
            bid1_v = float(parts[10] or 0)
            ask1_p = float(parts[19] or 0)
            ask1_v = float(parts[20] or 0)
            hi = float(parts[33] or 0)
            lo = float(parts[34] or 0)
            amt_wan = float(parts[37] or 0)
            turn = float(parts[38] or 0)
            fmcap_yi = float(parts[44] or 0)
            zt_p = float(parts[47] or 0)
            dt_p = float(parts[48] or 0)
            out[sym] = {
                "sym": sym,
                "code": parts[2],
                "name": parts[1],
                "cur": cur,
                "pc": pc,
                "open": op,
                "high": hi,
                "low": lo,
                "vol": vol,
                "outer_vol": outer_vol,
                "inner_vol": inner_vol,
                "bid1_p": bid1_p,
                "bid1_v": bid1_v,
                "ask1_p": ask1_p,
                "ask1_v": ask1_v,
                "seal_amt": bid1_p * bid1_v * 100.0,
                "dt_seal_amt": ask1_p * ask1_v * 100.0,
                "amt": amt_wan * 10000.0,
                "turn": turn,
                "float_mcap": fmcap_yi * 1e8,
                "zt_p": zt_p,
                "dt_p": dt_p,
                "date": date_s,
                "time": time_s,
            }
        except ValueError:
            continue
    return out


def fetch_qq_qfq_recent(symbol, count=30, timeout=10):
    """Refetch last N qfq daily bars ONLY for stocks that had a dividend/split."""
    path = f"/ifzqgtimg/appstock/app/newfqkline/get?param={symbol},day,,,{count},qfq"
    conn = http.client.HTTPSConnection("proxy.finance.qq.com", timeout=timeout, context=SSL_CTX)
    try:
        conn.request(
            "GET",
            path,
            headers={
                "User-Agent": "Mozilla/5.0",
                "Referer": "https://gu.qq.com/",
                "Accept-Encoding": "gzip, deflate",
            },
        )
        r = conn.getresponse()
        raw = r.read()
        add_wire(len(raw))
        if r.getheader("Content-Encoding") == "gzip":
            raw = gzip.decompress(raw)
        d = json.loads(raw.decode("utf-8", errors="ignore"))
        node = (d.get("data") or {}).get(symbol) or {}
        bars = node.get("qfqday") or node.get("day") or []
        out = []
        for b in bars:
            if len(b) < 6:
                continue
            dt_s = b[0]
            o, cl, h, l, v = float(b[1]), float(b[2]), float(b[3]), float(b[4]), float(b[5])
            amt = v * 100.0 * ((o + cl + h + l) / 4.0)
            out.append((dt_s, o, cl, h, l, v, amt))
        return out
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Incremental EOD DB Sync (~0.35 MB per trading day!)
# ---------------------------------------------------------------------------

def sync_eod_db(offline=False, force=False):
    """Incrementally append latest trading day into local SQLite DB using <0.4 MB traffic."""
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA journal_mode=WAL;")
    db_max_date = conn.execute("SELECT MAX(date) FROM daily_bars WHERE code='IDX_SH'").fetchone()[0]

    if offline:
        conn.close()
        return db_max_date, False

    probe = fetch_qt_batch(["sh000001", "sz399001", "sz399006"])
    sh_q = probe.get("sh000001")
    if not sh_q or not sh_q["date"]:
        conn.close()
        print("  [警告] 無法取得行情時間戳，自動改用本地最新數據。")
        return db_max_date, False

    live_date = sh_q["date"]
    live_time = sh_q["time"]
    if live_date <= db_max_date and not force:
        conn.close()
        print(f"  [數據已最新] 本地庫最新交易日={db_max_date}（行情最新={live_date} {live_time}），本次零全市場下載。")
        return db_max_date, False

    # Warn if market is still open today!
    if live_date > db_max_date and live_time < "15:00:00" and not force:
        conn.close()
        print(f"  [提示] 目前行情時間為 {live_date} {live_time}（尚未收盤 15:00），請於 15:05 後再執行 eod，或加 --force。")
        return db_max_date, False

    print(f"  [增量更新] 發現新交易日 {live_date}（本地最新={db_max_date}），正批次拉取全市場日線...")
    t0 = time.time()

    # Check if there is a gap of >1 trading day (e.g. user didn't run for several days)
    # Detect by checking sh000001 recent qfq dates!
    sh_recent = fetch_qq_qfq_recent("sh000001", count=15)
    missing_dates = [b[0] for b in sh_recent if b[0] > db_max_date]
    if len(missing_dates) > 1:
        print(f"  [補齊缺口] 發現本地落後 {len(missing_dates)} 個交易日 ({missing_dates[0]} -> {missing_dates[-1]})，啟動精準近 {len(missing_dates)+5} 日補齊...")
        rows = conn.execute(
            "SELECT code, market FROM stocks WHERE board IN ('main', 'chinext') ORDER BY code"
        ).fetchall()
        # Update indices first
        for ic, isym in [("IDX_SH", "sh000001"), ("IDX_SZ", "sz399001"), ("IDX_CYB", "sz399006")]:
            ibars = fetch_qq_qfq_recent(isym, count=len(missing_dates) + 5)
            conn.executemany(
                "INSERT OR REPLACE INTO daily_bars(code, date, open, close, high, low, vol, amount) VALUES (?,?,?,?,?,?,?,?)",
                [(ic, *b) for b in ibars if b[0] > db_max_date],
            )
        batch_ins = []
        n_count = len(missing_dates) + 5

        def _fetch_one(item):
            c, m = item
            try:
                return c, fetch_qq_qfq_recent(f"{m}{c}", count=n_count), None
            except Exception as e:
                return c, [], str(e)

        with concurrent.futures.ThreadPoolExecutor(max_workers=14) as ex:
            for c, bars, err in ex.map(_fetch_one, rows):
                if not err:
                    for b in bars:
                        if b[0] > db_max_date:
                            batch_ins.append((c, *b))
        conn.executemany(
            "INSERT OR REPLACE INTO daily_bars(code, date, open, close, high, low, vol, amount) VALUES (?,?,?,?,?,?,?,?)",
            batch_ins,
        )
        conn.commit()
        conn.close()
        print(f"  [補齊完成] 補入 {len(batch_ins)} 筆日線 ({missing_dates[0]}->{missing_dates[-1]})，耗時 {time.time()-t0:.1f}s，流量 {WIRE_BYTES/1024/1024:.2f} MB。")
        return missing_dates[-1], True

    # Single-day ultra-lightweight snapshot update (~0.35 MB total!)
    for ic, isym in [("IDX_SH", "sh000001"), ("IDX_SZ", "sz399001"), ("IDX_CYB", "sz399006")]:
        q = probe.get(isym)
        if q and q["date"] == live_date and q["cur"] > 0:
            conn.execute(
                "INSERT OR REPLACE INTO daily_bars(code, date, open, close, high, low, vol, amount) VALUES (?,?,?,?,?,?,?,?)",
                (ic, live_date, q["open"], q["cur"], q["high"], q["low"], q["vol"], q["amt"]),
            )

    rows = conn.execute(
        "SELECT code, market, name, float_mcap FROM stocks WHERE board IN ('main', 'chinext') ORDER BY code"
    ).fetchall()
    prev_closes = dict(
        conn.execute(
            "SELECT code, close FROM daily_bars WHERE date = ? AND code NOT LIKE 'IDX_%'",
            (db_max_date,),
        ).fetchall()
    )

    chunks = []
    cur_chunk = []
    sym_to_code = {}
    for code, mkt, _, _ in rows:
        sym = f"{mkt}{code}"
        sym_to_code[sym] = code
        cur_chunk.append(sym)
        if len(cur_chunk) >= 200:
            chunks.append(cur_chunk)
            cur_chunk = []
    if cur_chunk:
        chunks.append(cur_chunk)

    all_quotes = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        for res in ex.map(fetch_qt_batch, chunks):
            all_quotes.update(res)

    bar_inserts = []
    stock_updates = []
    split_repair = []

    for sym, q in all_quotes.items():
        code = sym_to_code.get(sym)
        if not code:
            continue
        st_flag = 1 if is_st_name(q["name"]) else 0
        if q["name"]:
            stock_updates.append((q["name"], q["float_mcap"] if q["float_mcap"] > 0 else None, st_flag, code))
        if q["date"] == live_date and q["vol"] > 0 and q["open"] > 0 and q["cur"] > 0:
            bar_inserts.append((code, live_date, q["open"], q["cur"], q["high"], q["low"], q["vol"], q["amt"]))
            pc_db = prev_closes.get(code)
            if pc_db and q["pc"] > 0 and abs(pc_db - q["pc"]) / q["pc"] > 0.008:
                split_repair.append((code, sym))

    conn.executemany(
        "INSERT OR REPLACE INTO daily_bars(code, date, open, close, high, low, vol, amount) VALUES (?,?,?,?,?,?,?,?)",
        bar_inserts,
    )
    for nm, fm, stf, code in stock_updates:
        if fm is not None:
            conn.execute("UPDATE stocks SET name=?, float_mcap=?, is_st=? WHERE code=?", (nm, fm, stf, code))
        else:
            conn.execute("UPDATE stocks SET name=?, is_st=? WHERE code=?", (nm, stf, code))

    # Auto-repair qfq history for any stock that went ex-dividend/split today (~1 KB each)
    if split_repair:
        repaired = []
        for code, sym in split_repair:
            try:
                bars = fetch_qq_qfq_recent(sym, count=25)
                for b in bars:
                    repaired.append((code, *b))
            except Exception:
                pass
        if repaired:
            conn.executemany(
                "INSERT OR REPLACE INTO daily_bars(code, date, open, close, high, low, vol, amount) VALUES (?,?,?,?,?,?,?,?)",
                repaired,
            )

    conn.commit()
    conn.close()
    print(
        f"  [增量完成] 寫入 {live_date} 共 {len(bar_inserts)} 股日線（自動除權校正 {len(split_repair)} 股），"
        f"耗時 {time.time()-t0:.1f}s，本次流量 {WIRE_BYTES/1024:.0f} KB。"
    )
    return live_date, True


# ---------------------------------------------------------------------------
# Fast Rolling Window Feature Engine (Exact 1:1 Parity with heart_mode_lab.py)
# ---------------------------------------------------------------------------

def load_recent_features(asof_date=None, lookback_days=35):
    """Load ONLY the last `lookback_days` trading days (~0.5s!) with exact backtest formulas."""
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()

    if asof_date is None:
        asof_date = cur.execute("SELECT MAX(date) FROM daily_bars WHERE code='IDX_SH'").fetchone()[0]

    dates_desc = [
        r[0]
        for r in cur.execute(
            "SELECT date FROM daily_bars WHERE code='IDX_SH' AND date <= ? ORDER BY date DESC LIMIT ?",
            (asof_date, lookback_days),
        ).fetchall()
    ]
    dates = list(reversed(dates_desc))
    start_d = dates[0]

    stocks = {}
    for code, mkt, board, name, ind, mcap, is_st in cur.execute(
        "SELECT code, market, board, name, industry, float_mcap, is_st FROM stocks"
    ):
        if is_st == 0 and (not is_st_name(name)) and board in ("main", "chinext"):
            stocks[code] = {
                "market": mkt,
                "sym": f"{mkt}{code}",
                "name": name,
                "board": board,
                "ind": ind or "未知",
                "mcap": mcap or 0.0,
                "lim": 0.20 if board == "chinext" else 0.10,
            }

    rows = cur.execute(
        "SELECT code, date, open, close, high, low, amount FROM daily_bars "
        "WHERE code NOT LIKE 'IDX_%' AND date BETWEEN ? AND ? ORDER BY code, date",
        (start_d, asof_date),
    ).fetchall()
    conn.close()

    by_code = defaultdict(list)
    for r in rows:
        if r[0] in stocks:
            by_code[r[0]].append(r[1:])

    daily = defaultdict(dict)
    for code, bars in by_code.items():
        st = stocks[code]
        lim = st["lim"]
        zt_th = 1.1965 if st["board"] == "chinext" else 1.0970
        dt_th = 0.8035 if st["board"] == "chinext" else 0.9030
        streak = 0
        yizi_streak = 0
        closes = []
        for i, (d, o, c, h, l, amt) in enumerate(bars):
            pc = bars[i - 1][2] if i > 0 else o
            amt = amt or 0.0
            if pc <= 0 or o <= 0 or c <= 0:
                streak = 0
                yizi_streak = 0
                closes.append(c)
                continue
            zt_p = r2(pc * (1.0 + lim))
            dt_p = r2(pc * (1.0 - lim))
            oret = (o / pc - 1.0) * 100.0
            cret = (c / pc - 1.0) * 100.0
            hit_zt = (h / pc) >= zt_th or (h >= zt_p - 0.001)
            is_zt = ((c / pc) >= zt_th and c >= h * 0.9985) or (c >= zt_p - 0.001)
            is_dt = ((c / pc) <= dt_th and c <= l * 1.0015) or (c <= dt_p + 0.001)
            is_ow_zt = is_zt and ((l / pc) >= zt_th or l >= zt_p - 0.001)
            is_ow_dt = is_dt and ((h / pc) <= dt_th or h <= dt_p + 0.001)
            was_zha = hit_zt and (not is_zt)

            prev_streak = streak
            streak = streak + 1 if is_zt else 0
            yizi_streak = yizi_streak + 1 if is_ow_zt else 0
            closes.append(c)
            n = len(closes)
            ma5 = sum(closes[max(0, n - 5): n]) / min(5, n)
            turn = (amt / st["mcap"] * 100.0) if st["mcap"] > 0 else 0.0

            daily[d][code] = {
                "o": o, "c": c, "h": h, "l": l, "pc": pc,
                "amt": amt, "turn": turn,
                "zt_p": zt_p, "dt_p": dt_p,
                "oret": oret, "cret": cret,
                "is_zt": is_zt, "is_dt": is_dt, "hit_zt": hit_zt,
                "is_ow_zt": is_ow_zt, "is_ow_dt": is_ow_dt,
                "was_zha": was_zha,
                "streak": streak, "prev_streak": prev_streak,
                "yizi_streak": yizi_streak,
                "ma5": ma5,
            }

    return stocks, dates, daily


def classify_dynamic_cycle(dates, stocks, daily):
    """Lightweight rolling 10-day dynamic cycle classifier (92科比 + 養家 + 涅槃重升)."""
    state = "ICE_RESET"
    peak_b = 0
    trail = []
    for i, d in enumerate(dates):
        dm = daily[d]
        p1m = daily[dates[i - 1]] if i > 0 else {}
        zt = sum(1 for v in dm.values() if v["is_zt"])
        dt = sum(1 for v in dm.values() if v["is_dt"])
        zha = sum(1 for v in dm.values() if v["was_zha"])
        max_b = max((v["streak"] for c, v in dm.items() if stocks[c]["board"] == "main"), default=0)
        n3b = sum(1 for c, v in dm.items() if stocks[c]["board"] == "main" and v["streak"] >= 3)
        pzt_rets = [dm[c]["cret"] for c, pv in p1m.items() if pv["is_zt"] and c in dm]
        zha_rets = [dm[c]["cret"] for c, pv in p1m.items() if pv["was_zha"] and c in dm]
        pzt_avg = sum(pzt_rets) / len(pzt_rets) if pzt_rets else 0.0
        zha_avg = sum(zha_rets) / len(zha_rets) if zha_rets else 0.0

        # Post-high-board feedback (T-1 >= 3B)
        hb_nukes = 0
        hb_breaks = 0
        for c, pv in p1m.items():
            if stocks[c]["board"] == "main" and pv["streak"] >= 3 and c in dm and not dm[c]["is_zt"]:
                hb_breaks += 1
                if dm[c]["is_dt"] or dm[c]["cret"] <= -7.0:
                    hb_nukes += 1

        if i >= 2:
            if dt >= 25 or (pzt_avg <= -1.5 and hb_nukes >= 1) or (peak_b >= 5 and max_b <= peak_b - 2 and dt >= 15):
                state = "MAIN_DOWN"
            elif state == "MAIN_DOWN":
                if dt <= 10 and pzt_avg >= 1.5 and hb_nukes == 0:
                    state = "ICE_RESET"
                    peak_b = max_b
            elif state == "ICE_RESET":
                if max_b >= 5 and n3b >= 5 and pzt_avg >= 2.5 and zha_avg >= 0.0 and dt <= 8:
                    state = "MAIN_UP"
                    peak_b = max_b
                elif dt >= 20 or pzt_avg <= -1.0:
                    state = "MAIN_DOWN"
            elif state == "MAIN_UP":
                peak_b = max(peak_b, max_b)
                if dt >= 18 or pzt_avg <= 0.0 or hb_nukes >= 2:
                    state = "HIGH_SHAKE"
            elif state == "HIGH_SHAKE":
                if dt >= 25 or pzt_avg <= -1.0:
                    state = "MAIN_DOWN"
                elif max_b >= peak_b and pzt_avg >= 2.5 and dt <= 6:
                    state = "MAIN_UP"

        trail.append({
            "date": d, "zt": zt, "dt": dt, "zha": zha, "max_b": max_b, "n3b": n3b,
            "pzt_avg": round(pzt_avg, 2), "zha_avg": round(zha_avg, 2),
            "hb_nukes": hb_nukes, "state": state,
        })
    return trail


def build_next_day_plan(asof_date=None):
    """Build exact next-trading-day EOD briefing & candidate watchlist."""
    stocks, dates, daily = load_recent_features(asof_date=asof_date, lookback_days=35)
    d1 = dates[-1]
    d2 = dates[-2]
    p1_all = daily[d1]
    p2_all = daily[d2]
    cycle_trail = classify_dynamic_cycle(dates, stocks, daily)
    cur_stage = cycle_trail[-1]["state"]

    # Sector heat (top sectors by >=2B echelon & total ZT today)
    ind_zt = Counter(stocks[c]["ind"] for c, v in p1_all.items() if v["is_zt"]).most_common(4)
    ind_2b = Counter(stocks[c]["ind"] for c, v in p1_all.items() if stocks[c]["board"] == "main" and v["streak"] >= 2).most_common(4)

    # Benchmark watch anchors (空間錨 / 換手連板錨 / 風險虧錢效應錨)
    echelon_3b = sorted(
        [
            {"code": c, "name": stocks[c]["name"], "ind": stocks[c]["ind"], "streak": v["streak"],
             "amt": v["amt"], "yizi": v["yizi_streak"], "c": v["c"]}
            for c, v in p1_all.items() if stocks[c]["board"] == "main" and v["streak"] >= 3
        ],
        key=lambda x: (-x["streak"], -x["amt"]),
    )
    risk_nukes = sorted(
        [
            {"code": c, "name": stocks[c]["name"], "ind": stocks[c]["ind"], "cret": round(v["cret"], 2), "amt": v["amt"]}
            for c, v in p1_all.items() if (v["is_dt"] or v["cret"] <= -8.0) and v["amt"] >= 10e8
        ],
        key=lambda x: -x["amt"],
    )[:5]
    hb_feedback = []
    for c, pv in p2_all.items():
        if stocks[c]["board"] == "main" and pv["streak"] >= 3 and c in p1_all:
            v1 = p1_all[c]
            hb_feedback.append({
                "code": c, "name": stocks[c]["name"], "prev_b": pv["streak"],
                "status": "晉級" if v1["is_zt"] else ("炸板" if v1["was_zha"] else ("跌停" if v1["is_dt"] else "斷板")),
                "cret": round(v1["cret"], 2), "amt": v1["amt"],
            })
    hb_feedback.sort(key=lambda x: (-x["prev_b"], -x["amt"]))

    zt_cnt = sum(1 for v in p1_all.values() if v["is_zt"])
    dt_cnt = sum(1 for v in p1_all.values() if v["is_dt"])
    zha_cnt = sum(1 for v in p1_all.values() if v["was_zha"])
    pzt_rets = [p1_all[c]["cret"] for c, pv in p2_all.items() if pv["is_zt"] and c in p1_all]
    pzt_avg = sum(pzt_rets) / len(pzt_rets) if pzt_rets else 0.0

    max_b = max((v["streak"] for c, v in p1_all.items() if stocks[c]["board"] == "main"), default=0)
    top_main = sorted(
        [c for c, v in p1_all.items() if stocks[c]["board"] == "main" and v["streak"] == max_b and max_b >= 2],
        key=lambda c: -p1_all[c]["amt"],
    )

    # Storm guard check
    storm_reasons = []
    if dt_cnt >= CFG["storm_max_dt"]:
        storm_reasons.append(f"昨跌停 {dt_cnt} 家 >= {CFG['storm_max_dt']} 家（極端股災恐慌熔斷）")
    if pzt_avg >= CFG["storm_max_pzt"]:
        storm_reasons.append(f"昨漲停溢價 {pzt_avg:+.2f}% >= +{CFG['storm_max_pzt']:.1f}%（史詩高潮次日熔斷）")
    storm_blocked = len(storm_reasons) > 0

    # Engine 1: AUCT_SOLE candidate (if sole highest mainboard >= 3B)
    sole_cands = []
    sole_notes = []
    if max_b >= CFG["sole_min_board"]:
        if len(top_main) == 1:
            c = top_main[0]
            p1d = p1_all[c]
            st = stocks[c]
            reasons = []
            if p1d["yizi_streak"] >= CFG["sole_max_yizi"]:
                reasons.append(f"連一字={p1d['yizi_streak']}>=2")
            if p1d["amt"] < CFG["sole_min_amt"]:
                reasons.append(f"額={fmt_amt(p1d['amt'])}<5億")
            if p1d["turn"] >= CFG["sole_max_turn"]:
                reasons.append(f"換手={p1d['turn']:.1f}%>=40%")
            next_zt = r2(p1d["c"] * 1.10)
            p_lo = r2(p1d["c"] * (1.0 + CFG["sole_oret_lo"] / 100.0))
            p_hi = min(r2(next_zt - 0.01), r2(p1d["c"] * (1.0 + CFG["sole_oret_hi"] / 100.0)), CFG["sole_max_price"])
            if p_lo > CFG["sole_max_price"]:
                reasons.append(f"預計開盤下限 {p_lo:.2f} > 40元")
            if not reasons:
                sole_cands.append({
                    "code": c, "sym": st["sym"], "name": st["name"], "ind": st["ind"],
                    "engine": "AUCT_SOLE",
                    "prev_close": p1d["c"], "next_zt": next_zt, "next_dt": r2(p1d["c"] * 0.90),
                    "streak": p1d["streak"], "yizi_streak": p1d["yizi_streak"],
                    "amt": p1d["amt"], "turn": round(p1d["turn"], 2),
                    "trig_lo": p_lo, "trig_hi": p_hi,
                    "oret_lo": CFG["sole_oret_lo"], "oret_hi": CFG["sole_oret_hi"],
                    "max_price": CFG["sole_max_price"],
                })
            else:
                sole_notes.append(f"最高獨龍 {c} {st['name']}({max_b}板) 不合規：{', '.join(reasons)}")
        else:
            names = ", ".join(f"{c}{stocks[c]['name']}" for c in top_main[:5])
            sole_notes.append(f"主板最高 {max_b} 板有 {len(top_main)} 隻並列（{names}），非獨龍 -> 空間引擎休戰")
    else:
        sole_notes.append(f"主板最高連板僅 {max_b} 板 (<3板) -> 空間獨龍引擎休戰")

    # Engine 2: AUCT_ZHA candidates (filter <= T-1 conditions; 09:25 picks Rank #1!)
    zha_cands = []
    for c, p1d in p1_all.items():
        if stocks[c]["board"] != "main":
            continue
        if not p1d["was_zha"]:
            continue
        if c not in p2_all or p2_all[c]["streak"] < 1:
            continue
        if p1d["amt"] < CFG["zha_min_amt"] or p1d["turn"] >= CFG["zha_max_turn"]:
            continue
        if p1d["c"] < p1d["ma5"]:
            continue
        p_lo = r2(p1d["c"] * (1.0 + CFG["zha_oret_lo"] / 100.0))
        if p_lo > CFG["zha_max_price"]:
            continue
        st = stocks[c]
        next_zt = r2(p1d["c"] * 1.10)
        p_hi = min(r2(next_zt - 0.01), r2(p1d["c"] * (1.0 + CFG["zha_oret_hi"] / 100.0)), CFG["zha_max_price"])
        zha_cands.append({
            "code": c, "sym": st["sym"], "name": st["name"], "ind": st["ind"],
            "engine": "AUCT_ZHA",
            "prev_close": p1d["c"], "next_zt": next_zt, "next_dt": r2(p1d["c"] * 0.90),
            "p2_streak": p2_all[c]["streak"],
            "amt": p1d["amt"], "turn": round(p1d["turn"], 2), "ma5": round(p1d["ma5"], 2),
            "cret": round(p1d["cret"], 2),
            "trig_lo": p_lo, "trig_hi": p_hi,
            "oret_lo": CFG["zha_oret_lo"], "oret_hi": CFG["zha_oret_hi"],
            "max_price": CFG["zha_max_price"],
        })
    zha_cands.sort(key=lambda x: (-x["p2_streak"], -x["amt"]))

    plan = {
        "asof_date": d1,
        "prev_date": d2,
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "market": {
            "zt_cnt": zt_cnt,
            "dt_cnt": dt_cnt,
            "zha_cnt": zha_cnt,
            "pzt_avg": round(pzt_avg, 2),
            "zha_avg": cycle_trail[-1]["zha_avg"],
            "max_b": max_b,
            "stage": cur_stage,
            "trail_5d": cycle_trail[-5:],
            "top_sectors_zt": ind_zt,
            "top_sectors_2b": ind_2b,
            "echelon_3b": echelon_3b[:6],
            "hb_feedback": hb_feedback[:6],
            "risk_nukes": risk_nukes,
            "top_main": [{"code": c, "name": stocks[c]["name"], "streak": p1_all[c]["streak"]} for c in top_main],
        },
        "storm_blocked": storm_blocked,
        "storm_reasons": storm_reasons,
        "sole_notes": sole_notes,
        "sole_cands": sole_cands,
        "zha_cands": zha_cands,
    }
    with open(PLAN_PATH, "w", encoding="utf-8") as f:
        json.dump(plan, f, ensure_ascii=False, indent=2)
    return plan


# ---------------------------------------------------------------------------
# Local Real Account Ledger (Tracks Cash, Peak Equity, DD12% Shield, Holdings)
# ---------------------------------------------------------------------------

def default_account(cash=20000.0):
    return {
        "strategy": CFG["name"],
        "init_cap": float(cash),
        "cash": float(cash),
        "peak_eq": float(cash),
        "buy_comm_rate": 0.0002,
        "sell_comm_rate": 0.0002,
        "stamp_rate": 0.0005,
        "min_comm": 5.0,
        "positions": [],
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }


def load_account():
    if not os.path.exists(ACCOUNT_PATH):
        acc = default_account(20000.0)
        save_account(acc)
        return acc
    with open(ACCOUNT_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def save_account(acc):
    acc["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    with open(ACCOUNT_PATH, "w", encoding="utf-8") as f:
        json.dump(acc, f, ensure_ascii=False, indent=2)


def calc_buy_cost(acc, shares, price):
    g = shares * price
    return g + max(acc["min_comm"], g * acc["buy_comm_rate"])


def calc_sell_proceeds(acc, shares, price):
    g = shares * price
    return g - max(acc["min_comm"], g * acc["sell_comm_rate"]) - g * acc["stamp_rate"]


def get_shield_state(cur_eq, peak_eq):
    eff_peak = max(peak_eq, cur_eq)
    dd = (eff_peak - cur_eq) / eff_peak if eff_peak > 0 else 0.0
    if dd >= CFG["dd_trigger"]:
        return dd, CFG["def_scale"], CFG["def_max_total"], "退學防線檔 (55% 降倉止血)"
    return dd, 1.0, CFG["base_max_total"], "滿血進攻檔 (100% 全速複利)"


def lookup_stock_meta(code):
    conn = sqlite3.connect(DB_PATH)
    row = conn.execute("SELECT market, name FROM stocks WHERE code=?", (code,)).fetchone()
    conn.close()
    if row:
        return row[0], row[1]
    mkt = "sh" if code.startswith(("6", "9")) else "sz"
    return mkt, code


def append_journal(row_dict):
    exists = os.path.exists(JOURNAL_PATH)
    cols = ["date", "action", "code", "name", "engine", "price", "shares", "amount", "fee", "net_ret_pct", "pnl", "note"]
    with open(JOURNAL_PATH, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        if not exists:
            w.writeheader()
        w.writerow(row_dict)


# ---------------------------------------------------------------------------
# Commands: eod / auction / close / account
# ---------------------------------------------------------------------------

def cmd_eod(args):
    print("=" * 78)
    print(f"【盤後作戰簡報】{CFG['name']}")
    print("=" * 78)
    asof, _ = sync_eod_db(offline=args.offline, force=args.force)
    if args.date:
        asof = args.date
    plan = build_next_day_plan(asof_date=asof)
    acc = load_account()

    m = plan["market"]
    stage_guide = {
        "ICE_RESET": (
            "冰點修復 / 新舊切換試錯期 (ICE_RESET)",
            "只做最強活口弱轉強（09:25 獨龍或炸板 Rank#1），嚴格次日不封死漲停就走，不格局。",
            "絕不抄底老週期放量補跌大票、絕不追無辨識度後排雜毛、絕不買盤中縮量無換手的一字跟風。",
        ),
        "MAIN_UP": (
            "主升賺錢效應期 (MAIN_UP)",
            "敢於順勢滿血出擊，緊盯空間獨龍與最強炸板反包，封死漲停堅定鎖倉讓利潤奔跑。",
            "絕不畏高踏空去買低位滯漲股、絕不在封死漲停時賣飛龍頭。",
        ),
        "HIGH_SHAKE": (
            "高位震盪分歧期 (HIGH_SHAKE)",
            "嚴格去弱留強，只留最高辨識度活口；早盤開盤 <= -6% 核按鈕必須秒砍。",
            "絕不接力高位縮量加速板、絕不在中位跟風股上死扛回撤。",
        ),
        "MAIN_DOWN": (
            "主跌退潮風險期 (MAIN_DOWN)",
            "收手管住手！多看少動，若跌停 >=35 或昨漲停大幅負溢價則堅決空倉等下一次冰點出清。",
            "絕不抄底跌停老龍、絕不在退潮中段幻想「反包龍」重倉接飛刀。",
        ),
    }
    st_title, do_str, dont_str = stage_guide.get(m.get("stage", "ICE_RESET"), stage_guide["ICE_RESET"])

    print(f"\n[1] 動態情緒週期定位與養家熔斷閘門（截至 {plan['asof_date']} 收盤 -> 指導下個交易日）")
    print(f"    當前所處階段：【{st_title}】")
    print(f"    今日快照：漲停 {m['zt_cnt']} 家 ｜ 跌停 {m['dt_cnt']} 家 (熔斷線>=35) ｜ 炸板 {m['zha_cnt']} 家 ｜ 最高 {m['max_b']} 板")
    print(f"    賺錢效應：昨漲停溢價 {m['pzt_avg']:+.2f}% (熔斷線>=+8%) ｜ 昨炸板溢價 {m.get('zha_avg', 0.0):+.2f}%")
    if m.get("trail_5d"):
        print("    近5日演變：" + "  ->  ".join(
            f"{x['date'][5:]}(漲{x['zt']}/跌{x['dt']}/{x['max_b']}B/{x['pzt_avg']:+.1f}%)" for x in m["trail_5d"]
        ))
    if m.get("top_sectors_2b"):
        sec_2b = "、".join(f"{k}({v}隻)" for k, v in m["top_sectors_2b"])
        sec_zt = "、".join(f"{k}({v}隻)" for k, v in m.get("top_sectors_zt", []))
        print(f"    連板集中方向：{sec_2b} ｜ 今日漲停板塊：{sec_zt}")
    if m.get("echelon_3b"):
        ech_s = "、".join(f"{x['code']}{x['name']}({x['streak']}B/{fmt_amt(x['amt'])})" for x in m["echelon_3b"])
        print(f"    空間與梯隊錨（明日重點觀察承接）：{ech_s}")
    if m.get("risk_nukes"):
        rk_s = "、".join(f"{x['code']}{x['name']}({x['cret']:+.1f}%/{fmt_amt(x['amt'])})" for x in m["risk_nukes"])
        print(f"    虧錢效應風險錨（老週期出清指標）：{rk_s}")
    print(f"    ✓ 該做什麼：{do_str}")
    print(f"    ✗ 不該做什麼：{dont_str}")
    if plan["storm_blocked"]:
        print("    >>> 【紅色熔斷警報】下個交易日嚴禁開新倉！觸發原因：")
        for r in plan["storm_reasons"]:
            print(f"        - {r}")
    else:
        print("    >>> 【閘門綠燈】未觸發股災/高潮熔斷，下個交易日 09:25 依規則正常出擊！")

    # Account shield status
    pos_val = sum(p["shares"] * p.get("last_p", p["buy_p"]) for p in acc["positions"])
    cur_eq = acc["cash"] + pos_val
    dd, scale, max_tot, mode_str = get_shield_state(cur_eq, acc["peak_eq"])
    print(f"\n[2] 帳戶風控檔位（{ACCOUNT_PATH}）")
    print(f"    現金: {acc['cash']:,.2f} ｜ 持倉估算: {pos_val:,.2f} ｜ 總資產: {cur_eq:,.2f} ｜ 歷史峰值: {acc['peak_eq']:,.2f}")
    print(f"    當前回撤: -{dd*100:.2f}% ｜ 當前檔位: {mode_str}")
    print(
        f"    明日單筆目標倉位 -> 獨龍: {CFG['w_sole']*scale*100:.0f}% ({cur_eq*CFG['w_sole']*scale:,.0f}元) ｜ "
        f"炸板A+: {CFG['w_zha_aplus']*scale*100:.0f}% ({cur_eq*CFG['w_zha_aplus']*scale:,.0f}元) ｜ "
        f"炸板A: {CFG['w_zha_a']*scale*100:.0f}% ({cur_eq*CFG['w_zha_a']*scale:,.0f}元) ｜ 總上限: {max_tot*100:.0f}%"
    )

    # Holdings exit plan
    print(f"\n[3] 當前持倉明日處置預案（目前持有 {len(acc['positions'])} / {CFG['max_slots']} 隻）")
    if not acc["positions"]:
        print("    空倉，無需處置。")
    else:
        for p in acc["positions"]:
            lp = p.get("last_p", p["buy_p"])
            nuke_p = r2(lp * 0.94)
            zt_p = r2(lp * 1.10)
            print(
                f"    - {p['code']} {p['name']} ({p['shares']}股, 成本 {p['buy_p']:.2f}) | "
                f"09:25 開盤 <= {nuke_p:.2f} (-6%) 核按鈕立即賣 | 否則 14:50 未封死 {zt_p:.2f} 漲停則清倉"
            )

    # Watchlist
    print("\n[4] 明日 09:25 唯一監控候選名單（全市場只看這些，其餘一律忽略！）")
    if plan["storm_blocked"]:
        print("    [熔斷空倉日] 僅列作觀察參考，明日禁止買入。")

    print("\n  ★ 引擎一：空間獨龍 (AUCT_SOLE · 最高優先級)")
    if plan["sole_cands"]:
        for c in plan["sole_cands"]:
            print(
                f"    {c['code']} {c['name']} [{c['ind']}] | {c['streak']}連板(一字{c['yizi_streak']}) | "
                f"昨收 {c['prev_close']:.2f} | 額 {fmt_amt(c['amt'])} | 換手 {c['turn']:.1f}%"
            )
            print(
                f"      -> 09:25 開盤價落在 [{c['trig_lo']:.2f} ~ {c['trig_hi']:.2f}] 元 (+3.5%~+7.0% 且未漲停 {c['next_zt']:.2f}) 即買入！"
            )
    else:
        for n in plan["sole_notes"]:
            print(f"    （無）{n}")

    print(f"\n  ★ 引擎二：炸板強修復候選池 (AUCT_ZHA · 09:25 只買觸發池開幅最強第 1 名！共 {len(plan['zha_cands'])} 隻預選)")
    if plan["zha_cands"]:
        print(f"    {'代碼':<8}{'名稱':<10}{'前日板':>5}{'昨收':>8}{'昨額':>9}{'換手':>7}{'MA5':>8}  {'09:25 觸發開盤區間 (+1.5%~+6.5%)':<30}")
        for c in plan["zha_cands"]:
            tier_hint = "必A+" if c["p2_streak"] >= 2 else "開>=3.5%A+/否則A"
            print(
                f"    {c['code']:<8}{c['name']:<10}{c['p2_streak']:>4}B{c['prev_close']:>8.2f}{fmt_amt(c['amt']):>9}"
                f"{c['turn']:>6.1f}%{c['ma5']:>8.2f}  [{c['trig_lo']:.2f} ~ {c['trig_hi']:.2f}] ({tier_hint})"
            )
    else:
        print("    （無符合昨炸板+前日漲停+額>=5億+換手<40%+站上MA5+價<=25元之候選）")

    print("\n" + "-" * 78)
    print(f"已寫入明日作戰計畫：{PLAN_PATH}")
    print("明早 09:25:05 執行：python3 live_spear_v52.py auction")
    print("=" * 78)


def parse_manual_prices(spec):
    out = {}
    if not spec:
        return out
    for item in spec.split(","):
        if ":" in item:
            k, v = item.split(":", 1)
            out[k.strip()] = float(v.strip())
    return out


def cmd_auction(args):
    if not os.path.exists(PLAN_PATH):
        print("找不到 next_day_plan.json，請先執行：python3 live_spear_v52.py eod")
        sys.exit(1)
    with open(PLAN_PATH, "r", encoding="utf-8") as f:
        plan = json.load(f)
    acc = load_account()

    manual = parse_manual_prices(args.prices)
    symbols = set()
    for p in acc["positions"]:
        mkt, _ = lookup_stock_meta(p["code"])
        symbols.add(f"{mkt}{p['code']}")
    for c in plan["sole_cands"] + plan["zha_cands"]:
        symbols.add(c["sym"])

    quotes = {}
    if symbols and not args.offline:
        quotes = fetch_qt_batch(sorted(symbols))

    def get_open_info(code, sym, fallback_pc):
        if code in manual:
            op = manual[code]
            pc = fallback_pc
            return op, pc, r2(pc * 1.10), r2(pc * 0.90), "手動輸入"
        q = quotes.get(sym)
        if q:
            pc = q["pc"] if q["pc"] > 0 else fallback_pc
            # At 09:25:05+, q["open"] is the exact auction price; before 09:25, q["cur"] is last close
            op = q["open"] if q["open"] > 0 else q["cur"]
            zt = q["zt_p"] if q["zt_p"] > 0 else r2(pc * 1.10)
            dt = q["dt_p"] if q["dt_p"] > 0 else r2(pc * 0.90)
            return op, pc, zt, dt, f"{q['date']} {q['time']}"
        return 0.0, fallback_pc, r2(fallback_pc * 1.10), r2(fallback_pc * 0.90), "無數據"

    print("=" * 82)
    print(f"【09:25 競價實盤下單決策】{CFG['name']}（基準收盤日：{plan['asof_date']}）")
    if not args.offline:
        print(f"  本次實時行情流量：{WIRE_BYTES/1024:.1f} KB")
    print("=" * 82)

    # STEP 1: Check holdings open equity & 09:30 nuke exit!
    est_cash = acc["cash"]
    rem_positions = []
    sold_today = set()
    open_pos_val = 0.0
    hold_rows = []
    for p in acc["positions"]:
        mkt, _ = lookup_stock_meta(p["code"])
        op, pc, zt, dt, ts = get_open_info(p["code"], f"{mkt}{p['code']}", p.get("last_p", p["buy_p"]))
        oret = (op / pc - 1.0) * 100.0 if pc > 0 and op > 0 else 0.0
        open_pos_val += p["shares"] * (op if op > 0 else pc)
        if op > 0:
            p = dict(p)
            p["last_p"] = op
        hold_rows.append((p, op, pc, zt, dt, oret, ts))

    # Warn if live quotes haven't rolled to the next trading day yet (e.g. weekend or before 09:25)
    stale_dates = {q["date"] for q in quotes.values() if q.get("date") and q["date"] <= plan["asof_date"]}
    if stale_dates and not manual:
        print(f"  [注意] 實時行情日期仍停留在 {plan['asof_date']}（尚未進入下個交易日 09:25 競價結束），結果僅供預覽！")

    open_eq = acc["cash"] + open_pos_val
    dd_now, pos_scale, max_total, mode_str = get_shield_state(open_eq, acc["peak_eq"])
    print(f"\n[帳戶即時狀態] 總資產≈{open_eq:,.0f}元 ｜ 歷史峰值 {acc['peak_eq']:,.0f}元 ｜ 回撤 -{dd_now*100:.2f}% ｜ {mode_str}")

    print("\n[STEP 1] 持倉早盤核按鈕檢查（<= -6.0% 立即逃命）")
    if not hold_rows:
        print("  無持倉。")
    else:
        for p, op, pc, zt, dt, oret, ts in hold_rows:
            if oret <= CFG["nuke_oret"]:
                if op <= dt + 0.001:
                    print(f"  !! {p['code']} {p['name']} 開盤一字跌停 ({op:.2f}, {oret:+.2f}%) -> 跌停價掛賣排隊，暫鎖倉！")
                    rem_positions.append(p)
                else:
                    sell_p = max(dt, r2(op * (1.0 - CFG["buy_slip_buf"])))
                    est_cash += calc_sell_proceeds(acc, p["shares"], sell_p)
                    sold_today.add(p["code"])
                    print(
                        f"  >>> 【立刻賣出】{p['code']} {p['name']} {p['shares']}股 | 開盤 {op:.2f} ({oret:+.2f}% <= -6%) | "
                        f"建議市價/掛 {sell_p:.2f} 立即逃命！"
                    )
            else:
                rem_positions.append(p)
                print(f"  [續持等14:50] {p['code']} {p['name']} {p['shares']}股 | 開盤 {op:.2f} ({oret:+.2f}%) [{ts}]")

    # STEP 2: Evaluate buy triggers!
    print("\n[STEP 2] 09:25 雙引擎開倉掃描")
    if plan["storm_blocked"]:
        print("  >>> 【熔斷空倉】昨觸發極端股災/史詩高潮熔斷，今日禁止任何新開倉！")
        return

    held_codes = {p["code"] for p in rem_positions}
    cur_used_val = sum(p["shares"] * p.get("last_p", p["buy_p"]) for p in rem_positions)
    cur_eq = est_cash + cur_used_val
    used_ratio = 1.0 - (est_cash / cur_eq) if cur_eq > 0 else 1.0
    avail_ratio = max(0.0, max_total - used_ratio)

    if len(rem_positions) >= CFG["max_slots"] or avail_ratio < CFG["min_alloc_ratio"]:
        print(f"  倉位已達上限（持倉 {len(rem_positions)}/{CFG['max_slots']}，可用倉位 {avail_ratio*100:.1f}%），今日不開新倉。")
        return

    buy_signals = []

    # Check Engine 1: AUCT_SOLE
    for c in plan["sole_cands"]:
        if c["code"] in sold_today or c["code"] in held_codes:
            continue
        op, pc, zt, dt, ts = get_open_info(c["code"], c["sym"], c["prev_close"])
        oret = (op / pc - 1.0) * 100.0 if pc > 0 and op > 0 else -99.0
        ok = (op > 0) and (op < zt - 0.001) and (op <= CFG["sole_max_price"]) and (CFG["sole_oret_lo"] <= oret <= CFG["sole_oret_hi"])
        status = "★ 觸發買點!" if ok else "未達標"
        print(f"  [獨龍] {c['code']} {c['name']} | 開盤 {op:.2f} ({oret:+.2f}%) | 區間 [{c['trig_lo']:.2f}~{c['trig_hi']:.2f}] | {status} [{ts}]")
        if ok:
            bp = min(r2(zt - 0.01), r2(op * (1.0 + CFG["buy_slip_buf"])))
            buy_signals.append((300, oret, c["code"], c["name"], "AUCT_SOLE", "獨龍", op, bp, zt, CFG["w_sole"] * pos_scale))

    # Check Engine 2: AUCT_ZHA -> Rank #1 ONLY!
    zha_hits = []
    for c in plan["zha_cands"]:
        if c["code"] in sold_today or c["code"] in held_codes:
            continue
        op, pc, zt, dt, ts = get_open_info(c["code"], c["sym"], c["prev_close"])
        oret = (op / pc - 1.0) * 100.0 if pc > 0 and op > 0 else -99.0
        ok = (op > 0) and (op < zt - 0.001) and (op <= CFG["zha_max_price"]) and (CFG["zha_oret_lo"] <= oret <= CFG["zha_oret_hi"])
        status = "入圍候選" if ok else "淘汰"
        print(f"  [炸板] {c['code']} {c['name']} ({c['p2_streak']}B炸) | 開盤 {op:.2f} ({oret:+.2f}%) | 區間 [{c['trig_lo']:.2f}~{c['trig_hi']:.2f}] | {status} [{ts}]")
        if ok:
            is_aplus = (c["p2_streak"] >= 2) or (oret >= 3.5)
            bp = min(r2(zt - 0.01), r2(op * (1.0 + CFG["buy_slip_buf"])))
            zha_hits.append((oret, c["p2_streak"], c["amt"], c["code"], c["name"], op, bp, zt, is_aplus))

    if zha_hits:
        zha_hits.sort(key=lambda x: (-x[0], -x[1], -x[2]))
        oret, p2s, _, code, name, op, bp, zt, is_aplus = zha_hits[0]
        tier = "A+" if is_aplus else "A"
        w_base = CFG["w_zha_aplus"] if is_aplus else CFG["w_zha_a"]
        buy_signals.append((200, oret, code, name, "AUCT_ZHA", f"炸板Rank#1({tier})", op, bp, zt, w_base * pos_scale))
        if len(zha_hits) > 1:
            skipped = ", ".join(f"{x[3]}{x[4]}({x[0]:+.2f}%)" for x in zha_hits[1:])
            print(f"  [優中選優] 炸板入圍 {len(zha_hits)} 隻，嚴格只取最強第 1 名 {code} {name}({oret:+.2f}%)；放棄：{skipped}")

    # STEP 3: Exact Tonghuashun Order Table!
    print("\n" + "=" * 82)
    print("【09:25 同花順下單指令表】")
    print("=" * 82)
    if not buy_signals:
        print("  今日 09:25 無觸發信號 -> 【空倉觀望，管住手！】")
        print("=" * 82)
        return

    buy_signals.sort(key=lambda x: (-x[0], -x[1]))
    slots_left = CFG["max_slots"] - len(rem_positions)
    sim_cash = est_cash
    orders = 0

    for _, oret, code, name, eng, label, op, bp, zt, target_w in buy_signals:
        if slots_left <= 0:
            break
        used_now = 1.0 - (sim_cash / cur_eq) if cur_eq > 0 else 1.0
        rem_w = max(0.0, max_total - used_now)
        alloc_w = min(target_w, rem_w)
        if alloc_w < CFG["min_alloc_ratio"]:
            continue
        alloc_amt = min(sim_cash, cur_eq * alloc_w)
        shares = int(alloc_amt / (bp * (1.0 + acc["buy_comm_rate"])) // 100) * 100
        cost = calc_buy_cost(acc, shares, bp) if shares >= 100 else 0.0
        while shares >= 100 and cost > sim_cash:
            shares -= 100
            cost = calc_buy_cost(acc, shares, bp)
        if shares < 100:
            print(f"  [資金不足一手] {code} {name} 股價 {bp:.2f}，可用現金 {sim_cash:,.0f} 元不足買 100 股，跳過。")
            continue
        sim_cash -= cost
        slots_left -= 1
        orders += 1
        print(f"  >>> 指令 #{orders}：【買入 {code} {name}】({label} | 開幅 {oret:+.2f}%)")
        print(f"      委託限價：{bp:.2f} 元（開盤 {op:.2f} + 0.15% 滑點保護，嚴格低於漲停 {zt:.2f}）")
        print(f"      買入股數：{shares} 股（{shares//100} 手） ｜ 預計耗資：{cost:,.2f} 元（佔總資金 {cost/cur_eq*100:.1f}%）")
        print(f"      買成後登記指令：python3 live_spear_v52.py account buy {code} <實際成交均價> {shares} --engine {eng}")

    if orders == 0:
        print("  無可執行整手指令 -> 今日觀望。")
    else:
        print(f"\n  下單後預計剩餘現金：{sim_cash:,.2f} 元")
    print("=" * 82)


def cmd_close(args):
    acc = load_account()
    print("=" * 78)
    print(f"【14:48 尾盤漲停鎖倉檢查】{CFG['name']}")
    print("=" * 78)
    if not acc["positions"]:
        print("  目前空倉，無需操作。")
        return

    syms = []
    for p in acc["positions"]:
        mkt, _ = lookup_stock_meta(p["code"])
        syms.append(f"{mkt}{p['code']}")
    quotes = {} if args.offline else fetch_qt_batch(syms)
    manual = parse_manual_prices(args.prices)

    for p in acc["positions"]:
        mkt, _ = lookup_stock_meta(p["code"])
        sym = f"{mkt}{p['code']}"
        q = quotes.get(sym)
        cur = manual.get(p["code"], q["cur"] if q else p.get("last_p", p["buy_p"]))
        pc = q["pc"] if q and q["pc"] > 0 else p.get("last_p", p["buy_p"])
        zt = q["zt_p"] if q and q["zt_p"] > 0 else r2(pc * 1.10)
        dt = q["dt_p"] if q and q["dt_p"] > 0 else r2(pc * 0.90)
        ts = f"{q['date']} {q['time']}" if q else "手動"
        pnl_pct = (cur / p["buy_p"] - 1.0) * 100.0
        if cur >= zt - 0.001:
            print(f"  ★ 【封死漲停 · 續抱格局】{p['code']} {p['name']} {p['shares']}股 | 現價 {cur:.2f} (漲停 {zt:.2f}) | 浮盈 {pnl_pct:+.2f}% [{ts}]")
            p["last_p"] = cur
        elif cur <= dt + 0.001:
            print(f"  !! 【封死跌停 · 暫無法成交】{p['code']} {p['name']} {p['shares']}股 | 現價 {cur:.2f} (跌停 {dt:.2f}) | 浮盈 {pnl_pct:+.2f}% -> 鎖倉順延至次日")
            p["last_p"] = cur
        else:
            print(f"  >>> 【未封漲停 · 14:50 清倉離場！】{p['code']} {p['name']} {p['shares']}股 | 現價 {cur:.2f} (< 漲停 {zt:.2f}) | 浮盈 {pnl_pct:+.2f}% [{ts}]")
            print(f"      賣出後登記：python3 live_spear_v52.py account sell {p['code']} <實際成交均價>")

    # Refresh peak_eq on MTM close
    mtm_eq = acc["cash"] + sum(p["shares"] * p.get("last_p", p["buy_p"]) for p in acc["positions"])
    if mtm_eq > acc["peak_eq"]:
        acc["peak_eq"] = r2(mtm_eq)
    save_account(acc)
    print(f"\n  目前盯市總資產：{mtm_eq:,.2f} 元 ｜ 歷史峰值：{acc['peak_eq']:,.2f} 元")
    print("=" * 78)


def cmd_account(args):
    sub = args.acct_cmd
    if sub == "init":
        acc = default_account(args.cash)
        acc["min_comm"] = args.min_comm
        save_account(acc)
        print(f"已初始化實盤帳本：{ACCOUNT_PATH}")
        print(f"  初始資金={acc['cash']:,.2f} 元 ｜ 歷史峰值={acc['peak_eq']:,.2f} 元 ｜ 最低佣金={acc['min_comm']:.2f} 元")
        return

    acc = load_account()
    if sub == "status":
        pos_val = sum(p["shares"] * p.get("last_p", p["buy_p"]) for p in acc["positions"])
        cur_eq = acc["cash"] + pos_val
        dd, scale, max_tot, mode_str = get_shield_state(cur_eq, acc["peak_eq"])
        tot_ret = (cur_eq / acc["init_cap"] - 1.0) * 100.0 if acc["init_cap"] > 0 else 0.0
        print("=" * 72)
        print(f"【實盤帳本狀態】{CFG['name']}")
        print(f"  初始本金：{acc['init_cap']:,.2f} ｜ 當前總資產：{cur_eq:,.2f} ({tot_ret:+.2f}%)")
        print(f"  可用現金：{acc['cash']:,.2f} ｜ 持倉市值：{pos_val:,.2f} ｜ 歷史峰值：{acc['peak_eq']:,.2f}")
        print(f"  當前回撤：-{dd*100:.2f}% ｜ 風控狀態：{mode_str} (總倉上限 {max_tot*100:.0f}%)")
        if acc["positions"]:
            print("  當前持倉：")
            for p in acc["positions"]:
                print(f"    - {p['code']} {p['name']} | {p['shares']}股 | 買價 {p['buy_p']:.2f} | 成本 {p['cost']:,.2f} | 買日 {p['buy_date']} ({p['engine']})")
        else:
            print("  當前持倉：空倉")
        print("=" * 72)
    elif sub == "buy":
        code = args.code.zfill(6)
        _, name = lookup_stock_meta(code)
        cost = calc_buy_cost(acc, args.shares, args.price)
        fee = cost - args.shares * args.price
        if cost > acc["cash"] + 1e-2:
            print(f"[警告] 耗資 {cost:,.2f} 大於帳面現金 {acc['cash']:,.2f}，仍照實際成交記錄（請核對現金）。")
        acc["cash"] = round(acc["cash"] - cost, 2)
        acc["positions"].append({
            "code": code, "name": name, "engine": args.engine,
            "buy_date": args.date or time.strftime("%Y-%m-%d"),
            "buy_p": float(args.price), "shares": int(args.shares),
            "cost": round(cost, 2), "last_p": float(args.price),
        })
        save_account(acc)
        append_journal({
            "date": args.date or time.strftime("%Y-%m-%d"),
            "action": "BUY", "code": code, "name": name, "engine": args.engine,
            "price": args.price, "shares": args.shares, "amount": round(args.shares * args.price, 2),
            "fee": round(fee, 2), "net_ret_pct": "", "pnl": "", "note": "09:25競價買入",
        })
        print(f"已登記買入：{code} {name} {args.shares}股 @ {args.price:.2f}（耗資 {cost:,.2f}，剩餘現金 {acc['cash']:,.2f}）")
    elif sub == "sell":
        code = args.code.zfill(6)
        idx = next((i for i, p in enumerate(acc["positions"]) if p["code"] == code), None)
        if idx is None:
            print(f"帳本中找不到持倉 {code}！")
            sys.exit(1)
        p = acc["positions"].pop(idx)
        sh = args.shares or p["shares"]
        proceeds = calc_sell_proceeds(acc, sh, args.price)
        gross = sh * args.price
        fee = gross - proceeds
        cost_part = p["cost"] * (sh / p["shares"])
        pnl = proceeds - cost_part
        net_ret = (proceeds / cost_part - 1.0) * 100.0 if cost_part > 0 else 0.0
        if sh < p["shares"]:
            p["shares"] -= sh
            p["cost"] = round(p["cost"] - cost_part, 2)
            acc["positions"].insert(idx, p)
        acc["cash"] = round(acc["cash"] + proceeds, 2)
        cur_eq = acc["cash"] + sum(x["shares"] * x.get("last_p", x["buy_p"]) for x in acc["positions"])
        if cur_eq > acc["peak_eq"]:
            acc["peak_eq"] = round(cur_eq, 2)
        save_account(acc)
        append_journal({
            "date": args.date or time.strftime("%Y-%m-%d"),
            "action": "SELL", "code": code, "name": p["name"], "engine": p["engine"],
            "price": args.price, "shares": sh, "amount": round(gross, 2),
            "fee": round(fee, 2), "net_ret_pct": round(net_ret, 2), "pnl": round(pnl, 2), "note": args.note or "規則離場",
        })
        print(f"已登記賣出：{code} {p['name']} {sh}股 @ {args.price:.2f} | 淨盈虧 {pnl:+,.2f} 元 ({net_ret:+.2f}%) | 當前現金 {acc['cash']:,.2f} | 峰值 {acc['peak_eq']:,.2f}")
    elif sub == "sync":
        if args.cash is not None:
            acc["cash"] = round(float(args.cash), 2)
        if args.peak is not None:
            acc["peak_eq"] = round(float(args.peak), 2)
        cur_eq = acc["cash"] + sum(x["shares"] * x.get("last_p", x["buy_p"]) for x in acc["positions"])
        if cur_eq > acc["peak_eq"]:
            acc["peak_eq"] = round(cur_eq, 2)
        save_account(acc)
        print(f"已校準帳本：現金={acc['cash']:,.2f} ｜ 峰值={acc['peak_eq']:,.2f} ｜ 總資產={cur_eq:,.2f}")


def main():
    parser = argparse.ArgumentParser(description="《退學熔斷矛 v5.2》每日實盤作戰助手")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_eod = sub.add_parser("eod", help="盤後 15:05 增量更新並生成明日 09:25 作戰清單")
    p_eod.add_argument("--offline", action="store_true", help="純離線使用本地庫（0 流量）")
    p_eod.add_argument("--force", action="store_true", help="強制刷新今日行情")
    p_eod.add_argument("--date", type=str, default=None, help="指定歷史收盤日回放 (YYYY-MM-DD)")

    p_auc = sub.add_parser("auction", help="早盤 09:25 抓取候選池競價並輸出精確下單股數")
    p_auc.add_argument("--offline", action="store_true", help="不連網，搭配 --prices 模擬演練")
    p_auc.add_argument("--prices", type=str, default=None, help="手動指定開盤價，如 000001:12.50,600000:9.80")

    p_cls = sub.add_parser("close", help="尾盤 14:48 檢查持倉是否封死漲停（續抱或清倉）")
    p_cls.add_argument("--offline", action="store_true", help="不連網，搭配 --prices 模擬演練")
    p_cls.add_argument("--prices", type=str, default=None, help="手動指定現價")

    p_acc = sub.add_parser("account", help="管理實盤 2 萬帳本與自動回撤防線")
    asub = p_acc.add_subparsers(dest="acct_cmd", required=True)

    pa_init = asub.add_parser("init", help="初始化本金")
    pa_init.add_argument("--cash", type=float, default=20000.0)
    pa_init.add_argument("--min-comm", type=float, default=5.0)

    asub.add_parser("status", help="查看帳本與回撤防線狀態")

    pa_buy = asub.add_parser("buy", help="登記實際買入成交")
    pa_buy.add_argument("code", type=str)
    pa_buy.add_argument("price", type=float)
    pa_buy.add_argument("shares", type=int)
    pa_buy.add_argument("--engine", type=str, default="AUCT_ZHA")
    pa_buy.add_argument("--date", type=str, default=None)

    pa_sell = asub.add_parser("sell", help="登記實際賣出成交")
    pa_sell.add_argument("code", type=str)
    pa_sell.add_argument("price", type=float)
    pa_sell.add_argument("shares", type=int, nargs="?", default=None)
    pa_sell.add_argument("--date", type=str, default=None)
    pa_sell.add_argument("--note", type=str, default=None)

    pa_sync = asub.add_parser("sync", help="手動校準券商現金/歷史峰值")
    pa_sync.add_argument("--cash", type=float, default=None)
    pa_sync.add_argument("--peak", type=float, default=None)

    args = parser.parse_args()
    if args.cmd == "eod":
        cmd_eod(args)
    elif args.cmd == "auction":
        cmd_auction(args)
    elif args.cmd == "close":
        cmd_close(args)
    elif args.cmd == "account":
        cmd_account(args)


if __name__ == "__main__":
    main()
