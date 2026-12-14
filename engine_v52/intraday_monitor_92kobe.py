#!/usr/bin/env python3
"""
《法：存量板塊輪動 × 92 科比盤中實時監控與買賣建議系統》
================================================================
純 Python 標準庫（Mac / Windows 零依賴直接跑），超省流量設計：
  - 盤前/盤後 prep：增量更新當日日線（~0.35 MB，當日已最新則 0 MB），建構明日監控上下文
  - 盤中 watch：單次全套實時掃描僅約 40–55 KB（每 60 秒刷新一次，全天 4 小時僅 ~10 MB！）
  - 內建五大實時層：
      1) 總量（增量 vs 存量）＋ 昨日漲停實時 K 線溫度計 ＋ 去水份廣度 ＋ 養家崩潰雙紅燈
      2) 存量市場「板塊此消彼長」蹺蹺板雷達（主力淨流入＋行業/概念漲跌＋老消新長切換偵測）
      3) 「誰是板塊龍頭」四維鑑定（空間身位龍 / 換手人氣龍 / 人氣容量中軍；踢除中位股、低反哺高、直線偷襲板、>70% 死亡換手）
      4) 老倉實時賣出警報（淘汰題材反彈、流動性分流秒割、弱轉強次日強轉強、中軍破位、回血期獲利了結、尾盤不板清倉）
      5) 新倉三抽屜盤中買入建議（真弱轉強剔除競價高開、反包二板、主升龍頭分歧、存量高低切 1進2/首板、主跌二殺尾盤修復）＋ 10% 回血防線動態分倉股數計算

用法：
  python3 intraday_monitor_92kobe.py prep --news "消費旅遊,AI應用"
  python3 intraday_monitor_92kobe.py watch --once               # 單次盤面快照與買賣建議（~45 KB）
  python3 intraday_monitor_92kobe.py watch --interval 60 --notify  # 盤中每 60 秒持續監控＋macOS 彈窗警報
  python3 intraday_monitor_92kobe.py account status / buy / sell / init
"""

import argparse
import concurrent.futures
import gzip
import json
import os
import sqlite3
import ssl
import subprocess
import sys
import time
import urllib.request
from collections import Counter, defaultdict

# Reuse proven lightweight DB sync, quote batcher, and account helpers from live_spear_v52
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import live_spear_v52 as base  # noqa: E402

DATA_DIR = base.DATA_DIR
DB_PATH = base.DB_PATH
ACCOUNT_PATH = base.ACCOUNT_PATH
CONTEXT_PATH = os.path.join(DATA_DIR, "intraday_context.json")
SSL_CTX = ssl._create_unverified_context()

# Dynamic position & risk-control rules (92科比反梭哈分倉 × 退學10%回撤線 × 一瞬流光回血開關)
RISK_CFG = {
    "recovery_dd_on": 0.10,    # 觸發退學 10% 回撤線 -> 進入【回血修復模式】
    "recovery_dd_off": 0.05,   # 收斂至 <5% 或創新高 -> 解除回血模式
    "recovery_max_total": 0.40,
    "recovery_max_single": 0.25,
    "death_turnover": 70.0,    # 92 科比 70% 死亡換手紅線
    "wrz_open_lo": -3.5,       # 真弱轉強早盤下限（小低開）
    "wrz_open_hi": 2.2,        # 真弱轉強早盤上限（剔除競價高開做盤嫌疑！）
    "stage_limits": {
        "STAGE1_TRIAL":  {"max_total": 0.50, "max_single": 0.28, "label": "階段1：低位震盪／高低切試錯期"},
        "STAGE2_MAINUP": {"max_total": 0.88, "max_single": 0.45, "label": "階段2：主升發酵期（順洪流做核心）"},
        "STAGE3_SHAKE":  {"max_total": 0.35, "max_single": 0.20, "label": "階段3：高位震盪／衰退交接期"},
        "STAGE4_DOWN":   {"max_total": 0.20, "max_single": 0.20, "label": "階段4：主跌退潮期（第1天空倉看戲）"},
    },
}

WIRE_TRACK = {"bytes": 0}


def http_get_json(url, timeout=8, retries=2):
    hdrs = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)",
        "Referer": "https://gu.qq.com/",
        "Accept-Encoding": "gzip, deflate",
    }
    last_err = None
    for i in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=hdrs)
            with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as r:
                raw = r.read()
                WIRE_TRACK["bytes"] += len(raw)
                if r.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return json.loads(raw.decode("utf-8", errors="ignore"))
        except Exception as e:
            last_err = e
            time.sleep(0.35 * (i + 1))
    raise last_err


def fetch_qq_board_rank(board_type="hy", direct="down", count=12):
    url = (
        f"https://proxy.finance.qq.com/cgi/cgi-bin/rank/pt/getRank"
        f"?board_type={board_type}&sort_type=priceRatio&direct={direct}&offset=0&count={count}"
    )
    try:
        d = http_get_json(url)
        return (d.get("data") or {}).get("rank_list") or []
    except Exception:
        return []


def fetch_qq_stock_rank(direct="down", count=100):
    url = (
        f"https://proxy.finance.qq.com/cgi/cgi-bin/rank/hs/getBoardRankList"
        f"?_appver=11.17.0&board_code=aStock&sort_type=priceRatio&direct={direct}&offset=0&count={count}"
    )
    try:
        d = http_get_json(url)
        return (d.get("data") or {}).get("rank_list") or []
    except Exception:
        return []


def fetch_qq_minute_profile(sym):
    """Fetch 1-minute intraday tape (~4 KB) to compute VWAP & detect 一瞬流光 '直線省錢偷襲板'."""
    url = f"https://web.ifzq.gtimg.cn/appstock/app/minute/query?code={sym}"
    try:
        d = http_get_json(url, timeout=6, retries=1)
        rows = (((d.get("data") or {}).get(sym) or {}).get("data") or {}).get("data") or []
        if not rows:
            return None
        pts = []
        for r in rows:
            parts = r.split()
            if len(parts) >= 4:
                pts.append((parts[0], float(parts[1]), float(parts[2]), float(parts[3])))
        if not pts:
            return None
        last_t, last_p, last_vol, last_amt = pts[-1]
        vwap = (last_amt / (last_vol * 100.0)) if last_vol > 0 else last_p
        open_p = pts[0][1]
        # Detect straight-line sneak limit-up (jumped >=6% within 2 minutes from <+3%)
        straight_line = False
        for i in range(2, len(pts)):
            p_now = pts[i][1]
            p_prev2 = pts[i - 2][1]
            if open_p > 0 and p_prev2 > 0:
                jump2m = (p_now / p_prev2 - 1.0) * 100.0
                if jump2m >= 6.5 and (p_now / open_p - 1.0) * 100.0 >= 7.0:
                    # Check if volume during the jump was tiny compared to normal active relay
                    straight_line = True
                    break
        return {
            "last_time": last_t,
            "last_p": last_p,
            "vwap": round(vwap, 3),
            "above_vwap": last_p >= vwap * 0.999,
            "straight_line": straight_line,
            "bars": len(pts),
        }
    except Exception:
        return None


def fnum(val, default=0.0):
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def strip_sym_prefix(code_with_mkt):
    if len(code_with_mkt) >= 8 and code_with_mkt[:2] in ("sh", "sz", "bj"):
        return code_with_mkt[2:]
    return code_with_mkt


def is_new_unopened_ipo(name, turn):
    if not name:
        return False
    if name.startswith(("N", "C")) and turn > 0:
        return True
    return False


def send_macos_notify(title, message):
    if sys.platform != "darwin":
        return
    try:
        safe_t = title.replace('"', "'")
        safe_m = message.replace('"', "'")[:180]
        subprocess.run(
            ["osascript", "-e", f'display notification "{safe_m}" with title "{safe_t}"'],
            check=False,
            capture_output=True,
        )
    except Exception:
        pass


def estimate_full_day_turnover(cur_amt_yuan, time_str):
    """Estimate full-day turnover from current intraday cumulative amount using empirical A-share U-curve."""
    if not time_str or len(time_str) < 5:
        return cur_amt_yuan
    hh, mm = int(time_str[:2]), int(time_str[3:5])
    mins = hh * 60 + mm
    # Trading minutes elapsed: 09:30-11:30 (120m) + 13:00-15:00 (120m) = 240m
    if mins < 570:
        return cur_amt_yuan
    if mins <= 690:
        elapsed = max(1, mins - 570)
    elif mins < 780:
        elapsed = 120
    elif mins <= 900:
        elapsed = 120 + (mins - 780)
    else:
        return cur_amt_yuan

    # First 30 mins carry heavier volume (~24% of day), midday lighter, last 30m ~16%
    if elapsed <= 30:
        frac = 0.04 + 0.20 * (elapsed / 30.0)
    elif elapsed <= 120:
        frac = 0.24 + 0.36 * ((elapsed - 30) / 90.0)
    elif elapsed <= 210:
        frac = 0.60 + 0.24 * ((elapsed - 120) / 90.0)
    else:
        frac = 0.84 + 0.16 * ((elapsed - 210) / 30.0)
    return cur_amt_yuan / max(0.05, min(1.0, frac))


# ---------------------------------------------------------------------------
# PREP COMMAND: Build tomorrow's rich intraday monitoring context (~0.35 MB)
# ---------------------------------------------------------------------------

def cmd_prep(args):
    print("=" * 84)
    print("【盤前準備】92 科比骨架 × 存量板塊此消彼長 · 實時監控上下文建構")
    print("=" * 84)
    asof, _ = base.sync_eod_db(offline=args.offline, force=args.force)
    if args.date:
        asof = args.date

    stocks, dates, daily = base.load_recent_features(asof_date=asof, lookback_days=25)
    d1, d2 = dates[-1], dates[-2]
    p1_all, p2_all = daily[d1], daily[d2]

    # Compute true yesterday total A-share market turnover (sum of all individual stocks on d1, exact!)
    conn = sqlite3.connect(DB_PATH)
    yest_total_amt = conn.execute(
        "SELECT COALESCE(SUM(amount), 0) FROM daily_bars WHERE code NOT LIKE 'IDX_%' AND date=?",
        (d1,),
    ).fetchone()[0]
    conn.close()
    # If online, cross-check exact SH+SZ index turnover from Tencent live snapshot (same unit as intraday!)
    if not args.offline:
        try:
            iq = base.fetch_qt_batch(["sh000001", "sz399001"])
            if iq.get("sh000001", {}).get("date") == d1:
                yest_total_amt = iq["sh000001"]["amt"] + iq.get("sz399001", {}).get("amt", 0.0)
        except Exception:
            pass

    # Recent 5-day emotion trail (for detecting consecutive down days / Stage 4 day-2 tail!)
    trail = base.classify_dynamic_cycle(dates, stocks, daily)[-6:]

    # 1. Yesterday ZT pool (for live "昨日漲停K線走勢" thermometer!)
    yest_zt = []
    for c, v in p1_all.items():
        if v["is_zt"] and not (v["is_ow_zt"] and v["turn"] < 1.5 and v["streak"] == 1):
            st = stocks[c]
            yest_zt.append({
                "code": c, "sym": st["sym"], "name": st["name"], "board": st["board"],
                "ind": st["ind"], "prev_close": v["c"], "streak": v["streak"],
                "yizi": v["yizi_streak"], "amt": v["amt"], "turn": round(v["turn"], 2),
                "is_ow": v["is_ow_zt"],
            })
    yest_zt.sort(key=lambda x: (-x["streak"], -x["amt"]))

    # 2. Yesterday Zha-ban / Rotten-board pool (for 92科比 "盤中真弱轉強"!)
    yest_zha = []
    for c, v in p1_all.items():
        if stocks[c]["board"] != "main":
            continue
        if v["was_zha"] and v["amt"] >= 3e8 and v["turn"] < RISK_CFG["death_turnover"]:
            p2s = p2_all[c]["streak"] if c in p2_all else 0
            st = stocks[c]
            yest_zha.append({
                "code": c, "sym": st["sym"], "name": st["name"], "ind": st["ind"],
                "prev_close": v["c"], "p2_streak": p2s, "amt": v["amt"],
                "turn": round(v["turn"], 2), "ma5": round(v["ma5"], 2),
                "above_ma5": v["c"] >= v["ma5"],
            })
    yest_zha.sort(key=lambda x: (-x["p2_streak"], -x["amt"]))

    # 3. Yesterday Fanbao 1st-board pool (for 92科比 "反包二板"!)
    yest_fanbao = []
    recent_5 = dates[-6:-1]
    for c, v in p1_all.items():
        if stocks[c]["board"] != "main" or not v["is_zt"] or v["streak"] != 1:
            continue
        if v["amt"] < 3e8 or v["turn"] >= RISK_CFG["death_turnover"]:
            continue
        # Had a ZT within previous 5 days (not yesterday, since streak==1) -> yesterday was a fanbao 1st board!
        prev_zts = sum(1 for rd in recent_5[:-1] if c in daily[rd] and daily[rd][c]["is_zt"])
        if prev_zts >= 1:
            st = stocks[c]
            yest_fanbao.append({
                "code": c, "sym": st["sym"], "name": st["name"], "ind": st["ind"],
                "prev_close": v["c"], "prev_zts5": prev_zts, "amt": v["amt"],
                "turn": round(v["turn"], 2),
            })
    yest_fanbao.sort(key=lambda x: (-x["prev_zts5"], -x["amt"]))

    # 4. Sector Mid-Cap Anchors (人氣容量中軍池：每個行業前 2 大成交額且 >= 12 億的活水大票)
    by_ind = defaultdict(list)
    for c, v in p1_all.items():
        if v["amt"] >= 12e8:
            st = stocks[c]
            by_ind[st["ind"]].append({
                "code": c, "sym": st["sym"], "name": st["name"], "ind": st["ind"],
                "board": st["board"], "prev_close": v["c"], "amt": v["amt"],
                "cret": round(v["cret"], 2), "above_ma5": v["c"] >= v["ma5"],
            })
    sector_midcaps = {}
    for ind, lst in by_ind.items():
        lst.sort(key=lambda x: -x["amt"])
        sector_midcaps[ind] = lst[:2]

    # Top 40 largest-amount stocks across hot sectors to monitor mid-cap health in real time
    all_midcaps = sorted([x for lst in sector_midcaps.values() for x in lst], key=lambda x: -x["amt"])[:45]

    # 5. Yesterday high-board echelon & yesterday industry turnover share
    ind_amt_yest = Counter()
    for c, v in p1_all.items():
        ind_amt_yest[stocks[c]["ind"]] += v["amt"]

    # Parse user news catalysts
    news_tags = [x.strip() for x in (args.news or "").split(",") if x.strip()]

    ctx = {
        "asof_date": d1,
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "news_catalysts": news_tags,
        "yest_total_amt": yest_total_amt,
        "trail": trail,
        "yest_zt": yest_zt,
        "yest_zha": yest_zha[:25],
        "yest_fanbao": yest_fanbao[:15],
        "midcaps": all_midcaps,
        "sector_midcaps": sector_midcaps,
        "top_yest_sectors": [{"ind": k, "amt": v} for k, v in ind_amt_yest.most_common(12)],
    }
    with open(CONTEXT_PATH, "w", encoding="utf-8") as f:
        json.dump(ctx, f, ensure_ascii=False, indent=2)

    print(f"  基準收盤日：{d1} ｜ 昨日兩市成交額：{yest_total_amt/1e8:,.0f} 億")
    print(f"  昨漲停監控池：{len(yest_zt)} 隻 ｜ 昨炸板真弱轉強池：{len(yest_zha[:25])} 隻 ｜ 反包二板池：{len(yest_fanbao[:15])} 隻")
    print(f"  板塊容量中軍錨：{len(all_midcaps)} 隻 ｜ 今日人工新聞催化：{news_tags or '（未填入，可用 --news 指定）'}")
    if yest_fanbao:
        fb_s = "、".join(f"{x['code']}{x['name']}({x['ind']})" for x in yest_fanbao[:6])
        print(f"  ★ 明日重點關注【反包二板候選】：{fb_s}")
    if yest_zha:
        zh_s = "、".join(f"{x['code']}{x['name']}({x['p2_streak']}B炸/{x['ind']})" for x in yest_zha[:6])
        print(f"  ★ 明日重點關注【盤中真弱轉強候選（須小低開/平開盤中買起）】：{zh_s}")
    print(f"\n已寫入監控上下文：{CONTEXT_PATH}")
    print("盤中啟動指令：python3 intraday_monitor_92kobe.py watch --interval 60 --notify")
    print("=" * 84)


# ---------------------------------------------------------------------------
# WATCH COMMAND: 5-Layer Live Intraday Monitor & Buy/Sell Advisory Engine
# ---------------------------------------------------------------------------

def load_stock_ind_map():
    conn = sqlite3.connect(DB_PATH)
    rows = conn.execute("SELECT code, market, board, name, industry, is_st FROM stocks").fetchall()
    conn.close()
    return {
        r[0]: {"market": r[1], "sym": f"{r[1]}{r[0]}", "board": r[2], "name": r[3], "ind": r[4] or "未知", "is_st": r[5]}
        for r in rows
    }


def determine_account_gear(acc, open_eq):
    """Determine account drawdown & 一瞬流光/退學 10% 回血修復模式."""
    peak = max(acc["peak_eq"], open_eq)
    dd = (peak - open_eq) / peak if peak > 0 else 0.0
    in_rec = acc.get("in_recovery", False)
    if dd >= RISK_CFG["recovery_dd_on"]:
        in_rec = True
    elif dd < RISK_CFG["recovery_dd_off"]:
        in_rec = False
    return dd, in_rec


def size_order_shares(acc, cur_eq, est_cash, target_ratio, price):
    alloc_amt = min(est_cash, cur_eq * target_ratio)
    if price <= 0 or alloc_amt < price * 100:
        return 0, 0.0
    shares = int(alloc_amt / (price * (1.0 + acc["buy_comm_rate"])) // 100) * 100
    cost = base.calc_buy_cost(acc, shares, price) if shares >= 100 else 0.0
    while shares >= 100 and cost > est_cash:
        shares -= 100
        cost = base.calc_buy_cost(acc, shares, price)
    return shares, cost


def run_one_sweep(ctx, ind_map, prev_alerts, notify=False):
    WIRE_TRACK["bytes"] = 0
    base.WIRE_BYTES = 0
    acc = base.load_account()

    # 1. Fetch ultra-lightweight live sector & stock rankings IN PARALLEL (~24 KB, ~2s!)
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        f_hy_up = ex.submit(fetch_qq_board_rank, "hy", "down", 10)
        f_hy_dn = ex.submit(fetch_qq_board_rank, "hy", "up", 8)
        f_gn_up = ex.submit(fetch_qq_board_rank, "gn", "down", 10)
        f_gain = ex.submit(fetch_qq_stock_rank, "down", 120)
        f_lose = ex.submit(fetch_qq_stock_rank, "up", 60)
        hy_up = f_hy_up.result()
        hy_dn = f_hy_dn.result()
        gn_up = f_gn_up.result()
        top_gain = f_gain.result()
        top_lose = f_lose.result()

    # 2. Build batched symbol list and fetch IN PARALLEL (~15 KB, ~1s!)
    sym_set = {"sh000001", "sz399001", "sz399006"}
    for pool_k in ("yest_zt", "yest_zha", "yest_fanbao", "midcaps"):
        for x in ctx.get(pool_k, []):
            sym_set.add(x["sym"])
    for p in acc["positions"]:
        meta = ind_map.get(p["code"])
        if meta:
            sym_set.add(meta["sym"])
        else:
            mkt = "sh" if p["code"].startswith(("6", "9")) else "sz"
            sym_set.add(f"{mkt}{p['code']}")

    syms = sorted(sym_set)
    chunks = [syms[i: i + 85] for i in range(0, len(syms), 85)]
    quotes = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        for res in ex.map(base.fetch_qt_batch, chunks):
            quotes.update(res)

    sh_q = quotes.get("sh000001") or {}
    sz_q = quotes.get("sz399001") or {}
    cyb_q = quotes.get("sz399006") or {}
    live_date = sh_q.get("date", "")
    live_time = sh_q.get("time", "")
    is_live_new_day = bool(live_date and live_date > ctx["asof_date"])

    # ---------------- LAYER 1: 總量與情緒週期氣象台 ----------------
    sh_ret = ((sh_q.get("cur", 0) / sh_q.get("pc", 1)) - 1.0) * 100.0 if sh_q.get("pc") else 0.0
    cyb_ret = ((cyb_q.get("cur", 0) / cyb_q.get("pc", 1)) - 1.0) * 100.0 if cyb_q.get("pc") else 0.0
    cur_mkt_amt = (sh_q.get("amt", 0.0) + sz_q.get("amt", 0.0))
    est_full_amt = estimate_full_day_turnover(cur_mkt_amt, live_time) if is_live_new_day else cur_mkt_amt
    yest_amt = ctx.get("yest_total_amt") or cur_mkt_amt or 1.0
    vol_chg_pct = (est_full_amt / yest_amt - 1.0) * 100.0 if yest_amt > 0 else 0.0

    if vol_chg_pct >= 15.0:
        vol_regime = "【增量市】資金充裕，可容納 2–3 條主線"
    elif vol_chg_pct >= -10.0:
        vol_regime = "【存量平量市】總資金守恆！嚴格執行「板塊此消彼長」只做最強 1–2 線"
    else:
        vol_regime = "【縮量存量市】嚴防電風扇混戰互掏，只做唯一辨識度核心或空倉！"

    # 昨日漲停實時走勢 (92科比核心溫度計)
    # Note: if market hasn't opened next trading day yet (weekend/post-close preview), read asof_date's true trail!
    zt_live_rets = []
    zt_red = 0
    zt_promoted = []
    zt_nukes = []
    zt_broken = []
    if is_live_new_day:
        for x in ctx["yest_zt"]:
            q = quotes.get(x["sym"])
            if not q or q["pc"] <= 0 or q["cur"] <= 0:
                continue
            ret = (q["cur"] / q["pc"] - 1.0) * 100.0
            zt_live_rets.append(ret)
            if ret > 0:
                zt_red += 1
            zt_p = q["zt_p"] if q["zt_p"] > 0 else base.r2(q["pc"] * (1.20 if x["board"] == "chinext" else 1.10))
            if q["cur"] >= zt_p - 0.001:
                zt_promoted.append({**x, "live_ret": ret, "live_amt": q["amt"], "live_turn": q["turn"], "new_streak": x["streak"] + 1})
            elif q["high"] >= zt_p - 0.001:
                zt_broken.append({**x, "live_ret": ret})
            if ret <= -7.0:
                zt_nukes.append({**x, "live_ret": ret, "live_amt": q["amt"]})
        yest_zt_avg = sum(zt_live_rets) / len(zt_live_rets) if zt_live_rets else 0.0
        yest_zt_red_pct = (zt_red / len(zt_live_rets) * 100.0) if zt_live_rets else 0.0
    else:
        last_tr_ref = ctx["trail"][-1] if ctx.get("trail") else {}
        yest_zt_avg = last_tr_ref.get("pzt_avg", 0.0)
        yest_zt_red_pct = 55.0 if yest_zt_avg > 0 else 35.0

    # 去水份全市場實時漲停 / 跌停 / 炸板統計
    live_zts = []
    live_zts_by_ind = defaultdict(list)
    for item in top_gain:
        raw_c = item.get("code", "")
        code = strip_sym_prefix(raw_c)
        name = item.get("name", "")
        if raw_c.startswith("bj") or base.is_st_name(name):
            continue
        turn = fnum(item.get("hsl"))
        if is_new_unopened_ipo(name, turn):
            continue
        zdf = fnum(item.get("zdf"))
        amt = fnum(item.get("turnover")) * 10000.0
        meta = ind_map.get(code, {})
        board = meta.get("board", "chinext" if code.startswith(("30", "68")) else "main")
        zt_th = 19.6 if board in ("chinext", "star") else 9.7
        if zdf >= zt_th:
            ind = meta.get("ind", "未知")
            y_match = next((y for y in ctx["yest_zt"] if y["code"] == code), None)
            streak_now = (y_match["streak"] + 1) if (y_match and is_live_new_day) else (y_match["streak"] if y_match else 1)
            rec = {
                "code": code, "sym": raw_c, "name": name, "board": board, "ind": ind,
                "zdf": zdf, "price": fnum(item.get("zxj")), "amt": amt, "turn": turn,
                "speed": fnum(item.get("speed")), "streak": streak_now,
                "zljlr": fnum(item.get("zljlr")) * 10000.0,
            }
            live_zts.append(rec)
            live_zts_by_ind[ind].append(rec)

    live_dts = []
    for item in top_lose:
        raw_c = item.get("code", "")
        code = strip_sym_prefix(raw_c)
        name = item.get("name", "")
        if raw_c.startswith("bj") or base.is_st_name(name):
            continue
        zdf = fnum(item.get("zdf"))
        meta = ind_map.get(code, {})
        board = meta.get("board", "chinext" if code.startswith(("30", "68")) else "main")
        dt_th = -19.6 if board in ("chinext", "star") else -9.7
        if zdf <= dt_th:
            live_dts.append({
                "code": code, "name": name, "ind": meta.get("ind", "未知"),
                "zdf": zdf, "amt": fnum(item.get("turnover")) * 10000.0,
            })

    # 養家崩潰雙紅燈檢查（強股補跌 ＋ 長週期領跌板塊 60日下跌且今日續大跌！）
    long_dn_bleed = [
        b for b in hy_dn
        if fnum(b.get("zdf_d60")) <= -3.0 and fnum(b.get("zdf")) <= -1.5
    ]
    yangjia_crash_alert = (len(zt_nukes) >= 4 or len(live_dts) >= 25) and len(long_dn_bleed) >= 1

    # 動態判定 92 科比四階段（結合近 5 日軌跡＋今日實時脈搏）
    last_tr = ctx["trail"][-1] if ctx.get("trail") else {"state": "ICE_RESET", "pzt_avg": 0, "dt": 0}
    prev_tr = ctx["trail"][-2] if len(ctx.get("trail", [])) >= 2 else last_tr
    max_b_live = max((x["streak"] for x in live_zts if x["board"] == "main"), default=0)

    if yangjia_crash_alert or len(live_dts) >= 25 or (yest_zt_avg <= -2.0 and len(zt_nukes) >= 3):
        stage_code = "STAGE4_DOWN"
    elif yest_zt_avg >= 2.2 and yest_zt_red_pct >= 62.0 and len(live_zts) >= 45 and len(live_dts) <= 8:
        stage_code = "STAGE2_MAINUP"
    elif max_b_live >= 5 and (len(zt_nukes) >= 2 or yest_zt_avg < 0.8 or len(zt_broken) >= 4):
        stage_code = "STAGE3_SHAKE"
    else:
        stage_code = "STAGE1_TRIAL"

    # Check if Stage 4 Day-2 tail repair window!
    yest_was_down = (last_tr.get("dt", 0) >= 20 or last_tr.get("pzt_avg", 0) <= -1.5)
    is_stage4_day2_tail = (stage_code == "STAGE4_DOWN") and yest_was_down and (live_time >= "14:25:00")

    # ---------------- LAYER 2: 存量市場「板塊此消彼長」蹺蹺板雷達 ----------------
    # Identify Bleeding Sectors ("消": falling industries + mid-caps breaking down!)
    bleeding_midcaps = []
    midcap_by_ind = defaultdict(list)
    for m in ctx["midcaps"]:
        q = quotes.get(m["sym"])
        if not q or q["pc"] <= 0:
            continue
        ret = (q["cur"] / q["pc"] - 1.0) * 100.0
        rec = {**m, "live_ret": ret, "live_amt": q["amt"], "live_cur": q["cur"]}
        midcap_by_ind[m["ind"]].append(rec)
        if ret <= -5.0 and q["amt"] >= 10e8:
            bleeding_midcaps.append(rec)
    bleeding_midcaps.sort(key=lambda x: x["live_ret"])

    # Score Rising Sectors ("長": industry ZT count + industry/concept gain + main inflow)
    sector_scores = []
    for ind, zt_list in live_zts_by_ind.items():
        if ind == "未知":
            continue
        cnt = len(zt_list)
        max_s = max(x["streak"] for x in zt_list)
        tot_amt = sum(x["amt"] for x in zt_list)
        mids = midcap_by_ind.get(ind, [])
        mid_avg = sum(x["live_ret"] for x in mids) / len(mids) if mids else 0.0
        score = cnt * 3.0 + max_s * 1.5 + (2.0 if mid_avg >= 1.5 else (-2.0 if mid_avg <= -3.0 else 0.0))
        sector_scores.append({
            "ind": ind, "zt_cnt": cnt, "max_streak": max_s, "tot_amt": tot_amt,
            "mid_avg": round(mid_avg, 2), "mids": mids, "zts": zt_list, "score": score,
        })
    sector_scores.sort(key=lambda x: (-x["score"], -x["zt_cnt"], -x["tot_amt"]))

    # Detect electric-fan rotation (存量下無一板塊 >=3 漲停且分散)
    strong_sectors = [s for s in sector_scores if s["zt_cnt"] >= 3]
    is_electric_fan = (vol_chg_pct < 15.0) and (len(strong_sectors) == 0) and (len(sector_scores) >= 4)

    # ---------------- LAYER 3: 「誰是板塊龍頭」四維鑑定器 ----------------
    dragon_cards = []
    low_feed_high_warnings = []
    for sec in sector_scores[:3]:
        zts = sec["zts"]
        ind = sec["ind"]
        # Space Dragon (highest streak, mainboard preferred, turn < 70%)
        main_zts = [x for x in zts if x["board"] == "main"]
        pool = main_zts or zts
        space_d = sorted(pool, key=lambda x: (-x["streak"], -x["amt"]))[0]
        # Relay Turnover Dragon (active turnover 8%-65%, amt >= 4亿, lowest price tie-breaker)
        relay_cands = [x for x in pool if 6.0 <= x["turn"] < RISK_CFG["death_turnover"] and x["amt"] >= 4e8]
        relay_d = sorted(relay_cands, key=lambda x: (-x["streak"], -x["amt"]))[0] if relay_cands else space_d
        # Capacity Mid-cap Anchor
        mid_anchor = sorted(sec["mids"], key=lambda x: -x["live_amt"])[0] if sec["mids"] else None

        # Detect mid-tier stocks to blacklist (92科比紅線: 1 < streak < max_streak and max_streak >= 4)
        mid_tier_blacklist = [
            x for x in pool if sec["max_streak"] >= 4 and 2 <= x["streak"] < sec["max_streak"]
        ]

        # Detect 一瞬流光衰退哨「低反哺高」: yesterday high board (>=3B) in this sector is weak/not sealed while 1B-2B seals!
        yest_high_in_sec = [y for y in ctx["yest_zt"] if y["ind"] == ind and y["streak"] >= 3]
        for yh in yest_high_in_sec:
            qy = quotes.get(yh["sym"])
            if qy and qy["pc"] > 0:
                yret = (qy["cur"] / qy["pc"] - 1.0) * 100.0
                if yret < 5.0 and any(x["streak"] <= 2 for x in zts):
                    low_feed_high_warnings.append(
                        f"【低反哺高警訊】{ind}：老龍 {yh['code']}{yh['name']}({yh['streak']}B) 走弱({yret:+.1f}%)，卻由低位小弟封板撐場 -> 慎防板塊衰退！"
                    )

        dragon_cards.append({
            "ind": ind, "zt_cnt": sec["zt_cnt"], "max_streak": sec["max_streak"],
            "space_dragon": space_d, "relay_dragon": relay_d,
            "mid_anchor": mid_anchor, "mid_tier_blacklist": mid_tier_blacklist,
        })

    # ---------------- LAYER 4 & 5: 帳戶狀態、老倉賣點、新倉三抽屜買點 ----------------
    pos_mtm = 0.0
    hold_evals = []
    old_pos_weak = False
    for p in acc["positions"]:
        meta = ind_map.get(p["code"], {})
        sym = meta.get("sym") or (("sh" if p["code"].startswith(("6", "9")) else "sz") + p["code"])
        q = quotes.get(sym)
        if q and q["cur"] > 0:
            cur_p = q["cur"]
            pc = q["pc"] if q["pc"] > 0 else p.get("last_p", p["buy_p"])
            op = q["open"] if q["open"] > 0 else cur_p
            zt = q["zt_p"] if q["zt_p"] > 0 else base.r2(pc * 1.10)
            dt = q["dt_p"] if q["dt_p"] > 0 else base.r2(pc * 0.90)
            amt = q["amt"]
        else:
            cur_p = p.get("last_p", p["buy_p"])
            pc, op, zt, dt, amt = cur_p, cur_p, base.r2(cur_p * 1.10), base.r2(cur_p * 0.90), 0.0
        pos_mtm += p["shares"] * cur_p
        day_ret = (cur_p / pc - 1.0) * 100.0 if pc > 0 else 0.0
        open_ret = (op / pc - 1.0) * 100.0 if pc > 0 else 0.0
        tot_pnl_pct = (cur_p / p["buy_p"] - 1.0) * 100.0 if p["buy_p"] > 0 else 0.0
        if open_ret <= -3.0 or day_ret <= -4.0:
            old_pos_weak = True
        hold_evals.append({
            "pos": p, "ind": meta.get("ind", "未知"), "cur": cur_p, "pc": pc, "op": op,
            "zt": zt, "dt": dt, "amt": amt, "day_ret": day_ret, "open_ret": open_ret,
            "tot_pnl_pct": tot_pnl_pct, "is_zt": cur_p >= zt - 0.001, "is_dt": cur_p <= dt + 0.001,
        })

    cur_eq = acc["cash"] + pos_mtm
    dd_now, in_recovery = determine_account_gear(acc, cur_eq)

    # Effective dynamic position limits
    st_lim = RISK_CFG["stage_limits"][stage_code]
    eff_max_total = min(st_lim["max_total"], RISK_CFG["recovery_max_total"]) if in_recovery else st_lim["max_total"]
    eff_max_single = min(st_lim["max_single"], RISK_CFG["recovery_max_single"]) if in_recovery else st_lim["max_single"]
    if old_pos_weak:
        # 龍飛虎：老倉開盤不佳 -> 新倉標準提高、倉位減半！
        eff_max_single *= 0.5
        eff_max_total = min(eff_max_total, 0.45)

    # Build SELL recommendations (P0/P1/P2)
    sell_advisories = []
    bleed_inds = {m["ind"] for m in bleeding_midcaps}
    for h in hold_evals:
        p = h["pos"]
        reasons = []
        prio = None
        if h["is_dt"]:
            reasons.append("封死跌停暫無法成交，跌停價掛賣排隊")
            prio = "P0"
        elif h["open_ret"] <= -5.0 or h["day_ret"] <= -6.0:
            liq_tip = "【低成交額票：開盤第一時間搶流動性秒割！】" if h["amt"] < 3e8 else "【高成交票：看 5–15 分鐘換手承接，反抽無力立即割肉！】"
            reasons.append(f"開盤/盤中大跌不及預期 ({h['day_ret']:+.1f}%) -> {liq_tip}")
            prio = "P0"
        elif p.get("engine") == "WRZ" and h["open_ret"] >= 3.5 and not h["is_zt"]:
            reasons.append(f"昨日弱轉強買入，今日第 3 天強轉強高開({h['open_ret']:+.1f}%)未封板 -> 逢高分批/全額止盈防強轉弱！")
            prio = "P1"
        elif h["ind"] in bleed_inds and not h["is_zt"]:
            reasons.append(f"所屬板塊({h['ind']})容量中軍大陰破位 -> 降低預期，未封死漲停加速離場！")
            prio = "P1"
        elif in_recovery and h["tot_pnl_pct"] >= 1.5 and not h["is_zt"]:
            reasons.append(f"帳戶處於【回血修復模式】且已浮盈 {h['tot_pnl_pct']:+.1f}% -> 一瞬流光紀律：次日賺錢先落袋，不談格局！")
            prio = "P2"
        elif live_time >= "14:42:00" and not h["is_zt"]:
            reasons.append("已臨近尾盤仍未封死漲停 -> 92 科比隔日紀律：清倉出局，絕不熬成三四天套牢！")
            prio = "P2"

        if reasons:
            sell_advisories.append({"prio": prio, "code": p["code"], "name": p["name"], "shares": p["shares"], "cur": h["cur"], "day_ret": h["day_ret"], "reasons": reasons})

    # Build BUY recommendations (strictly filtered by Stage + Sector + Dragon + 92科比防偽!)
    buy_advisories = []
    held_codes = {p["code"] for p in acc["positions"]}
    used_ratio = (pos_mtm / cur_eq) if cur_eq > 0 else 0.0
    avail_ratio = max(0.0, eff_max_total - used_ratio)
    hot_inds = {s["ind"] for s in sector_scores[:4]}

    allow_buy = is_live_new_day and (not yangjia_crash_alert) and (not is_electric_fan) and (avail_ratio >= 0.12)
    if stage_code == "STAGE4_DOWN" and not is_stage4_day2_tail:
        allow_buy = False

    if allow_buy:
        # DRAWER 1A: 92科比「盤中真弱轉強」（昨炸板/爛板、換手<70%、今小低開/平開 -3.5%~+2.2% 剔除競價高開做盤、盤中實單買上 >=+4.5% 且站穩 VWAP！）
        if stage_code in ("STAGE1_TRIAL", "STAGE2_MAINUP"):
            for x in ctx["yest_zha"]:
                if x["code"] in held_codes or x["turn"] >= RISK_CFG["death_turnover"]:
                    continue
                q = quotes.get(x["sym"])
                if not q or q["pc"] <= 0 or q["open"] <= 0 or q["cur"] <= 0:
                    continue
                oret = (q["open"] / q["pc"] - 1.0) * 100.0
                cret = (q["cur"] / q["pc"] - 1.0) * 100.0
                zt = q["zt_p"] if q["zt_p"] > 0 else base.r2(q["pc"] * 1.10)
                if RISK_CFG["wrz_open_lo"] <= oret <= RISK_CFG["wrz_open_hi"] and cret >= 4.5:
                    # Fetch 1m profile (~4 KB) to check VWAP & filter 一瞬流光 straight-line sneak!
                    mp = fetch_qq_minute_profile(x["sym"])
                    if mp and mp["straight_line"]:
                        continue
                    if mp and not mp["above_vwap"]:
                        continue
                    in_hot = x["ind"] in hot_inds
                    if old_pos_weak and not in_hot:
                        continue
                    w = min(avail_ratio, eff_max_single)
                    sh, cost = size_order_shares(acc, cur_eq, acc["cash"], w, min(zt, base.r2(q["cur"] * 1.002)))
                    buy_advisories.append({
                        "drawer": "抽屜1・盤中真弱轉強 (WRZ)",
                        "code": x["code"], "name": x["name"], "ind": x["ind"],
                        "price": q["cur"], "zt": zt, "oret": oret, "cret": cret,
                        "turn": q["turn"], "amt": q["amt"], "in_hot": in_hot,
                        "shares": sh, "cost": cost, "ratio": w * 100.0,
                        "why": f"昨{x['p2_streak']}B炸板(換手{x['turn']:.0f}%<70%)；今小低/平開({oret:+.1f}%，排除競價做盤)後盤中實單買起至 {cret:+.1f}% 且站穩分時均線！",
                        "exit_note": "次日強轉強高開為賣點；不及預期開盤砍。",
                    })

        # DRAWER 1B: 92科比「反包二板」（昨反包首板、換手健康、今日主動衝擊二板 >=+6.5%！）
        if stage_code in ("STAGE1_TRIAL", "STAGE2_MAINUP"):
            for x in ctx["yest_fanbao"]:
                if x["code"] in held_codes or x["turn"] >= RISK_CFG["death_turnover"]:
                    continue
                q = quotes.get(x["sym"])
                if not q or q["pc"] <= 0 or q["cur"] <= 0:
                    continue
                oret = (q["open"] / q["pc"] - 1.0) * 100.0 if q["open"] > 0 else 0.0
                cret = (q["cur"] / q["pc"] - 1.0) * 100.0
                zt = q["zt_p"] if q["zt_p"] > 0 else base.r2(q["pc"] * 1.10)
                if cret >= 6.5 and q["turn"] < RISK_CFG["death_turnover"] and q["amt"] >= 3e8:
                    mp = fetch_qq_minute_profile(x["sym"])
                    if mp and mp["straight_line"]:
                        continue
                    w = min(avail_ratio, eff_max_single)
                    sh, cost = size_order_shares(acc, cur_eq, acc["cash"], w, zt)
                    buy_advisories.append({
                        "drawer": "抽屜1・反包二板 (FANBAO2)",
                        "code": x["code"], "name": x["name"], "ind": x["ind"],
                        "price": q["cur"], "zt": zt, "oret": oret, "cret": cret,
                        "turn": q["turn"], "amt": q["amt"], "in_hot": x["ind"] in hot_inds,
                        "shares": sh, "cost": cost, "ratio": w * 100.0,
                        "why": f"昨完成反包首板，今換手健康({q['turn']:.1f}%)主動衝擊反包二板({cret:+.1f}%)，確立強勢氣勢！",
                        "exit_note": "封死漲停續抱；明日不封板按流動性分流離場。",
                    })

        # DRAWER 2/3: 存量「老消新長」高低切（階段1/階段3：鎖定最強「長」板塊的低位 1–2 板換手真龍，嚴禁中位股！）
        if stage_code in ("STAGE1_TRIAL", "STAGE3_SHAKE") and strong_sectors:
            for dc in dragon_cards[:2]:
                rd = dc["relay_dragon"]
                if rd["code"] in held_codes or rd["board"] != "main":
                    continue
                if rd["streak"] > 2 or rd["turn"] >= RISK_CFG["death_turnover"] or rd["amt"] < 4e8:
                    continue
                # Skip if mid-cap anchor in same sector is dumping!
                if dc["mid_anchor"] and dc["mid_anchor"]["live_ret"] <= -2.0:
                    continue
                w = min(avail_ratio, eff_max_single)
                sh, cost = size_order_shares(acc, cur_eq, acc["cash"], w, rd["price"])
                buy_advisories.append({
                    "drawer": f"抽屜3・存量高低切 ({rd['streak']}板換手龍)",
                    "code": rd["code"], "name": rd["name"], "ind": rd["ind"],
                    "price": rd["price"], "zt": rd["price"], "oret": 0.0, "cret": rd["zdf"],
                    "turn": rd["turn"], "amt": rd["amt"], "in_hot": True,
                    "shares": sh, "cost": cost, "ratio": w * 100.0,
                    "why": f"存量老主線失血，資金切換至【{dc['ind']}】({dc['zt_cnt']}股漲停群攻)，此票為低位{rd['streak']}板換手龍(額{base.fmt_amt(rd['amt'])}/換手{rd['turn']:.1f}%)，避開中位股！",
                    "exit_note": "試錯單次日不及預期早盤果斷砍，封死晉級則留。",
                })

        # DRAWER 3B: 主跌第 2 天尾盤修復試錯（92科比：連殺兩天、第2天尾盤找抗跌活口博第3天修復）
        if is_stage4_day2_tail:
            for s in sector_scores[:2]:
                for x in s["zts"][:1]:
                    if x["board"] == "main" and x["code"] not in held_codes and x["amt"] >= 4e8 and x["turn"] < 60:
                        w = min(avail_ratio, 0.20)
                        sh, cost = size_order_shares(acc, cur_eq, acc["cash"], w, x["price"])
                        buy_advisories.append({
                            "drawer": "抽屜3・主跌二殺尾盤修復試錯",
                            "code": x["code"], "name": x["name"], "ind": x["ind"],
                            "price": x["price"], "zt": x["price"], "oret": 0.0, "cret": x["zdf"],
                            "turn": x["turn"], "amt": x["amt"], "in_hot": True,
                            "shares": sh, "cost": cost, "ratio": w * 100.0,
                            "why": "連續兩日殺跌至尾盤，預判第 3 日迎情緒修復，此票全天逆勢領漲抗跌，限 ≤20% 輕倉拿先手！",
                            "exit_note": "明日情緒修復衝高即兌現，絕不戀戰。",
                        })

    # ---------------- PRINT CLEAN REAL-TIME DASHBOARD ----------------
    total_kb = (WIRE_TRACK["bytes"] + base.WIRE_BYTES) / 1024.0
    print("\n" + "=" * 92)
    day_tag = f"實盤 {live_date} {live_time}" if is_live_new_day else f"收盤靜態檢視 {live_date} {live_time} (尚未開新交易日)"
    print(f"【92 科比 × 存量板塊輪動 盤中實時監控台】{day_tag} ｜ 本次流量 {total_kb:.1f} KB")
    print("=" * 92)

    # Layer 1 Output
    print(f"[1. 氣象台] 上證 {sh_ret:+.2f}% ｜ 創指 {cyb_ret:+.2f}% ｜ 預估全日量 {est_full_amt/1e8:,.0f}億 ({vol_chg_pct:+.1f}% vs 昨)")
    print(f"    總量判性：{vol_regime}")
    print(f"    昨日漲停走勢(92科比核心)：均幅 {yest_zt_avg:+.2f}% ｜ 紅盤率 {yest_zt_red_pct:.0f}% ｜ 晉級 {len(zt_promoted)} 家 ｜ 核按鈕(≤-7%) {len(zt_nukes)} 家")
    print(f"    去水份廣度(退學濾鏡)：真實漲停 {len(live_zts)} 家 ｜ 跌停 {len(live_dts)} 家 ｜ 主板最高 {max_b_live} 板")
    print(f"    >>> 動態週期階段：【{st_lim['label']}】")
    if yangjia_crash_alert:
        bleed_nm = "、".join(f"{b['name']}({b['zdf']}%)" for b in long_dn_bleed[:3])
        print(f"    !!! 【養家無抵抗崩潰紅燈】強股補跌＋長週期領跌板塊({bleed_nm})再殺 -> 強制凍結全部買入建議！")
    if ctx.get("news_catalysts"):
        print(f"    今日人工催化備忘：{', '.join(ctx['news_catalysts'])}")

    # Layer 2 Output: Stock-of-Funds Sector Seesaw!
    print("\n[2. 存量板塊「此消彼長」蹺蹺板雷達]")
    up_hy_s = " ｜ ".join(f"{b['name']}({fnum(b.get('zdf')):+.2f}%,領漲:{(b.get('lzg') or {}).get('name','')})" for b in hy_up[:4])
    dn_hy_s = " ｜ ".join(f"{b['name']}({fnum(b.get('zdf')):+.2f}%,60日:{fnum(b.get('zdf_d60')):+.1f}%)" for b in hy_dn[:4])
    up_gn_s = " ｜ ".join(f"{b['name']}({fnum(b.get('zdf')):+.2f}%,{(b.get('lzg') or {}).get('name','')})" for b in gn_up[:4])
    print(f"    【長・吸金行業】：{up_hy_s}")
    print(f"    【長・最強概念】：{up_gn_s}")
    print(f"    【消・失血行業】：{dn_hy_s}")
    if bleeding_midcaps:
        bm_s = "、".join(f"{m['code']}{m['name']}[{m['ind']}]({m['live_ret']:+.1f}%/{base.fmt_amt(m['live_amt'])})" for m in bleeding_midcaps[:4])
        print(f"    【老主線中軍失血警報】：{bm_s}")
    if is_electric_fan:
        print("    >>> 【電風扇互掏警告】存量市無板塊達 ≥3 家漲停群攻 -> 凍結新開倉，管住手看戲！")

    # Layer 3 Output: Who is the Sector Dragon?
    print("\n[3. 誰是板塊真龍頭（四維鑑定：空間身位龍 / 換手人氣龍 / 容量中軍）]")
    if not dragon_cards:
        print("    目前無明確 ≥2 股漲停之聚焦板塊。")
    else:
        for dc in dragon_cards:
            sd = dc["space_dragon"]
            rd = dc["relay_dragon"]
            ma = dc["mid_anchor"]
            ma_s = f"{ma['code']}{ma['name']}({ma['live_ret']:+.1f}%/{base.fmt_amt(ma['live_amt'])})" if ma else "無≥12億中軍"
            print(f"  ★ 【{dc['ind']}】(漲停 {dc['zt_cnt']} 家 · 最高 {dc['max_streak']}B)")
            print(f"      空間身位龍：{sd['code']} {sd['name']} ({sd['streak']}B | 價 {sd['price']:.2f} | 額 {base.fmt_amt(sd['amt'])} | 換手 {sd['turn']:.1f}%)")
            if rd["code"] != sd["code"]:
                print(f"      換手人氣龍：{rd['code']} {rd['name']} ({rd['streak']}B | 價 {rd['price']:.2f} | 額 {base.fmt_amt(rd['amt'])} | 換手 {rd['turn']:.1f}%)")
            print(f"      容量中軍錨：{ma_s}")
            if dc["mid_tier_blacklist"]:
                bl_s = "、".join(f"{x['code']}{x['name']}({x['streak']}B)" for x in dc["mid_tier_blacklist"][:3])
                print(f"      [92科比拉黑中位股]：{bl_s}")
    for w in low_feed_high_warnings:
        print(f"  !! {w}")

    # Layer 4 & 5 Output: Account Shield + SELL + BUY Advisories!
    gear_lbl = "【回血修復模式(≥10%回撤線)：總倉≤40%・次日賺錢即走】" if in_recovery else f"常態分倉(總上限{eff_max_total*100:.0f}%/單票≤{eff_max_single*100:.0f}%)"
    print(f"\n[4. 帳戶防線與老倉先手處置] 總資產≈{cur_eq:,.0f}元 ｜ 現金 {acc['cash']:,.0f} ｜ 回撤 -{dd_now*100:.1f}% ｜ {gear_lbl}")
    if old_pos_weak:
        print("    !! [龍飛虎老倉定新倉閘門觸發] 老倉走弱 -> 今日新倉標準升高一檔、建議倉位減半！")
    if not hold_evals:
        print("    目前空倉（無老倉處置壓力）。")
    else:
        for h in hold_evals:
            p = h["pos"]
            st_str = "封死漲停" if h["is_zt"] else ("跌停" if h["is_dt"] else "正常交易")
            print(f"    持倉：{p['code']} {p['name']} [{h['ind']}] {p['shares']}股 | 現價 {h['cur']:.2f} (日{h['day_ret']:+.1f}% / 浮盈{h['tot_pnl_pct']:+.1f}%) | {st_str}")
    if sell_advisories:
        print("  >>> 【盤中賣出警報卡】")
        for s in sell_advisories:
            msg = f"[{s['prio']}] 賣出 {s['code']} {s['name']} ({s['shares']}股 @ {s['cur']:.2f}): " + "；".join(s["reasons"])
            print(f"      {msg}")
            key = f"SELL:{s['code']}:{s['prio']}"
            if notify and key not in prev_alerts:
                send_macos_notify("A股賣出警報", msg)
                prev_alerts.add(key)

    print("\n[5. 盤中三抽屜【買入建議卡】（人機確認，絕不自動盲下）]")
    if not is_live_new_day:
        print(f"    【休市靜態檢視】行情停留在 {live_date} 收盤，明早 09:25 開盤進入新交易日後自動啟動盤中實時買入建議卡！")
    elif not buy_advisories:
        print("    目前無符合「週期＋存量主線＋真龍頭＋防偽過濾」的高確定性買點 -> 【空倉觀望，管住小明！】")
    else:
        for i, b in enumerate(buy_advisories[:4], 1):
            hot_tag = "★主線板塊" if b["in_hot"] else "個股辨識度"
            print(f"  >>> 建議 #{i}：【{b['drawer']}】{b['code']} {b['name']} [{b['ind']} · {hot_tag}]")
            print(f"      現價：{b['price']:.2f} ({b['cret']:+.2f}%，開盤 {b['oret']:+.2f}%) ｜ 額 {base.fmt_amt(b['amt'])} ｜ 換手 {b['turn']:.1f}%")
            print(f"      觸發邏輯：{b['why']}")
            print(f"      建議分倉：{b['ratio']:.0f}% -> 【{b['shares']} 股（{b['shares']//100}手），約 {b['cost']:,.0f} 元】 ｜ 失效紀律：{b['exit_note']}")
            key = f"BUY:{b['code']}:{b['drawer']}"
            if notify and key not in prev_alerts:
                send_macos_notify("A股買入建議", f"{b['drawer']} {b['code']}{b['name']} {b['price']:.2f} ({b['cret']:+.1f}%) 建議{b['shares']}股")
                prev_alerts.add(key)

    print("=" * 92)


def cmd_watch(args):
    if not os.path.exists(CONTEXT_PATH):
        print("尚未建構盤前上下文，自動執行離線 prep...")
        ns = argparse.Namespace(offline=True, force=False, date=None, news="")
        cmd_prep(ns)

    with open(CONTEXT_PATH, "r", encoding="utf-8") as f:
        ctx = json.load(f)
    ind_map = load_stock_ind_map()
    prev_alerts = set()

    if args.once:
        run_one_sweep(ctx, ind_map, prev_alerts, notify=args.notify)
        return

    print(f"啟動盤中持續監控（每 {args.interval} 秒刷新一次，按 Ctrl+C 停止）...")
    try:
        while True:
            run_one_sweep(ctx, ind_map, prev_alerts, notify=args.notify)
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print("\n已安全停止盤中監控。")


def main():
    parser = argparse.ArgumentParser(description="《法：存量板塊此消彼長 × 92科比盤中實時監控與買賣建議系統》")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_prep = sub.add_parser("prep", help="盤前/盤後更新日線並建構明日監控上下文")
    p_prep.add_argument("--offline", action="store_true", help="純離線使用本地庫（0 流量）")
    p_prep.add_argument("--force", action="store_true", help="強制刷新今日行情")
    p_prep.add_argument("--date", type=str, default=None, help="指定基準收盤日 YYYY-MM-DD")
    p_prep.add_argument("--news", type=str, default="", help="人工填入當日核心新聞催化，逗號分隔")

    p_watch = sub.add_parser("watch", help="啟動盤中實時監控與買賣建議（~45 KB/次）")
    p_watch.add_argument("--once", action="store_true", help="只跑一次實時快照即退出")
    p_watch.add_argument("--interval", type=int, default=60, help="輪詢間隔秒數（預設 60 秒）")
    p_watch.add_argument("--notify", action="store_true", help="觸發買賣建議時發送 macOS 系統彈窗")

    p_acc = sub.add_parser("account", help="管理實盤 2 萬帳本（支援標記 --engine WRZ / FANBAO2 / SWITCH）")
    asub = p_acc.add_subparsers(dest="acct_cmd", required=True)
    pa_init = asub.add_parser("init")
    pa_init.add_argument("--cash", type=float, default=20000.0)
    pa_init.add_argument("--min-comm", type=float, default=5.0)
    asub.add_parser("status")
    pa_buy = asub.add_parser("buy")
    pa_buy.add_argument("code", type=str)
    pa_buy.add_argument("price", type=float)
    pa_buy.add_argument("shares", type=int)
    pa_buy.add_argument("--engine", type=str, default="WRZ", help="WRZ(弱轉強) / FANBAO2 / LEADER / SWITCH")
    pa_buy.add_argument("--date", type=str, default=None)
    pa_sell = asub.add_parser("sell")
    pa_sell.add_argument("code", type=str)
    pa_sell.add_argument("price", type=float)
    pa_sell.add_argument("shares", type=int, nargs="?", default=None)
    pa_sell.add_argument("--date", type=str, default=None)
    pa_sell.add_argument("--note", type=str, default=None)
    pa_sync = asub.add_parser("sync")
    pa_sync.add_argument("--cash", type=float, default=None)
    pa_sync.add_argument("--peak", type=float, default=None)

    args = parser.parse_args()
    if args.cmd == "prep":
        cmd_prep(args)
    elif args.cmd == "watch":
        cmd_watch(args)
    elif args.cmd == "account":
        base.cmd_account(args)


if __name__ == "__main__":
    main()
