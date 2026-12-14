#!/usr/bin/env python3
"""
《法：09:25 競價雙王 v5.2（退學熔斷矛）× 盤中實時監控合一系統》
====================================================================
唯一統一實戰腳本（純 Python 標準庫，Mac / Windows 零依賴，超省流量）：
  1. 買入／賣出核心引擎：100% 鎖定經過 4 年檢驗的最高收益模式【v5.2 退學熔斷矛】
     （養家極端熔斷 + 退學 12% 單級半倉防線 + 09:25 非漲停先手雙王 + 次日 -6% 核按鈕/14:50 不板清倉）
  2. 盤中實時監控雷達：實時盯總量（增量 vs 存量）、昨日漲停走勢、存量板塊「此消彼長」、
     板塊真龍頭三角色（空間龍/換手龍/容量中軍）＋ 持倉實時風控與 14:48 封板/清倉警報
     （徹底移除虧錢的機械盤中追漲停打板建議！）

四條極簡命令：
  python3 ashare_v52_live.py eod [--news "消費旅遊,AI"]       # 15:05 盤後更新 + 週期 + 明日 09:25 候選池 (~0.35 MB)
  python3 ashare_v52_live.py auction                          # 09:25:05 v5.2 先手買賣指令表 (~1 KB)
  python3 ashare_v52_live.py watch --interval 60 --notify     # 盤中實時板塊雷達 + 持倉警報 (~55 KB/次)
  python3 ashare_v52_live.py account status / buy / sell      # 2 萬實盤帳本與自動 12% 回撤防線
"""

import argparse
import concurrent.futures
import json
import os
import sys
import time
from collections import defaultdict

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import live_spear_v52 as v52  # noqa: E402
import intraday_monitor_92kobe as radar  # noqa: E402


def cmd_eod(args):
    """Run v5.2 EOD update & watchlist + also refresh intraday sector/midcap radar context."""
    # Step 1: Run v5.2 EOD (syncs DB once if needed, prints dynamic cycle + v5.2 watchlist)
    ns_v52 = argparse.Namespace(offline=args.offline, force=args.force, date=args.date)
    v52.cmd_eod(ns_v52)
    # Step 2: Quietly refresh intraday_context.json (0.3 KB index turnover check if online!) so `watch` is exact!
    ns_prep = argparse.Namespace(offline=args.offline, force=False, date=args.date, news=args.news or "")
    print("\n[同步建構盤中實時板塊與容量中軍雷達上下文...]")
    radar.cmd_prep(ns_prep)


def cmd_auction(args):
    """Run v5.2 09:25 exact non-limit-up early-entry order table + sector tag context."""
    v52.cmd_auction(args)


def run_v52_watch_sweep(ctx, ind_map, prev_alerts, notify=False):
    """
    Live Intraday Radar Sweep (~55 KB):
      - Layer 1: Volume regime (增量 vs 存量) + 92科比昨日漲停走勢 + 去水份廣度 + 養家崩潰紅燈
      - Layer 2: Stock-of-funds sector seesaw (長吸金行業/概念 vs 消老主線中軍失血)
      - Layer 3: Who is the sector dragon (空間身位龍 / 換手人氣龍 / 容量中軍 + 低反哺高/中位股提示)
      - Layer 4: v5.2 Account & Live Holdings Guard (核按鈕 -6% / 中軍破位 / 封板鬆動 / 14:48 漲停續抱或不板清倉)
      - ZERO mechanical intraday limit-up chasing buy cards!
    """
    radar.WIRE_TRACK["bytes"] = 0
    v52.WIRE_BYTES = 0
    acc = v52.load_account()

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
    for p in acc["positions"]:
        meta = ind_map.get(p["code"])
        sym_set.add(meta["sym"] if meta else (("sh" if p["code"].startswith(("6", "9")) else "sz") + p["code"]))

    syms = sorted(sym_set)
    chunks = [syms[i: i + 85] for i in range(0, len(syms), 85)]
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
    cyb_ret = ((cyb_q.get("cur", 0) / cyb_q.get("pc", 1)) - 1.0) * 100.0 if cyb_q.get("pc") else 0.0
    cur_mkt_amt = sh_q.get("amt", 0.0) + sz_q.get("amt", 0.0)
    est_full_amt = radar.estimate_full_day_turnover(cur_mkt_amt, live_time) if is_live_new_day else cur_mkt_amt
    yest_amt = ctx.get("yest_total_amt") or cur_mkt_amt or 1.0
    vol_chg_pct = (est_full_amt / yest_amt - 1.0) * 100.0 if yest_amt > 0 else 0.0

    if vol_chg_pct >= 15.0:
        vol_regime = "【增量市】資金充裕"
    elif vol_chg_pct >= -10.0:
        vol_regime = "【存量平量市】總資金守恆，嚴盯板塊此消彼長"
    else:
        vol_regime = "【縮量存量市】嚴防電風扇互掏"

    # Yesterday ZT live performance
    zt_rets, zt_red, zt_prom, zt_nukes = [], 0, 0, 0
    if is_live_new_day:
        for x in ctx["yest_zt"]:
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

    # Clean live ZTs & DTs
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
            y_m = next((y for y in ctx["yest_zt"] if y["code"] == code), None)
            streak_now = (y_m["streak"] + 1) if (y_m and is_live_new_day) else (y_m["streak"] if y_m else 1)
            rec = {
                "code": code, "name": name, "board": board, "ind": ind,
                "zdf": zdf, "price": radar.fnum(item.get("zxj")),
                "amt": radar.fnum(item.get("turnover")) * 10000.0, "turn": turn, "streak": streak_now,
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
            live_dts.append({"code": code, "name": name, "zdf": zdf})

    max_b_live = max((x["streak"] for x in live_zts if x["board"] == "main"), default=0)
    long_dn_bleed = [b for b in hy_dn if radar.fnum(b.get("zdf_d60")) <= -3.0 and radar.fnum(b.get("zdf")) <= -1.5]
    storm_watch = len(live_dts) >= 30 or yest_zt_avg >= 8.0

    # Sector seesaw & mid-cap anchors
    bleeding_midcaps = []
    midcap_by_ind = defaultdict(list)
    for m in ctx["midcaps"]:
        q = quotes.get(m["sym"])
        if not q or q["pc"] <= 0:
            continue
        ret = (q["cur"] / q["pc"] - 1.0) * 100.0
        rec = {**m, "live_ret": ret, "live_amt": q["amt"]}
        midcap_by_ind[m["ind"]].append(rec)
        if ret <= -5.0 and q["amt"] >= 10e8:
            bleeding_midcaps.append(rec)
    bleeding_midcaps.sort(key=lambda x: x["live_ret"])
    bleed_inds = {m["ind"] for m in bleeding_midcaps}

    sec_scores = []
    for ind, zlist in live_zts_by_ind.items():
        if ind == "未知":
            continue
        cnt = len(zlist)
        ms = max(x["streak"] for x in zlist)
        mids = midcap_by_ind.get(ind, [])
        mid_avg = sum(x["live_ret"] for x in mids) / len(mids) if mids else 0.0
        sc = cnt * 3.0 + ms * 1.5 + (2.0 if mid_avg >= 1.5 else (-2.0 if mid_avg <= -3.0 else 0.0))
        sec_scores.append({"ind": ind, "zt_cnt": cnt, "max_streak": ms, "mids": mids, "zts": zlist, "score": sc})
    sec_scores.sort(key=lambda x: (-x["score"], -x["zt_cnt"]))

    # Holdings real-time v5.2 exit guard
    pos_mtm = 0.0
    hold_rows = []
    alerts = []
    for p in acc["positions"]:
        meta = ind_map.get(p["code"], {})
        sym = meta.get("sym") or (("sh" if p["code"].startswith(("6", "9")) else "sz") + p["code"])
        q = quotes.get(sym)
        if q and q["cur"] > 0:
            cur_p = q["cur"]
            pc = q["pc"] if q["pc"] > 0 else p.get("last_p", p["buy_p"])
            op = q["open"] if q["open"] > 0 else cur_p
            zt = q["zt_p"] if q["zt_p"] > 0 else v52.r2(pc * 1.10)
            dt = q["dt_p"] if q["dt_p"] > 0 else v52.r2(pc * 0.90)
            hi = q["high"]
        else:
            cur_p = p.get("last_p", p["buy_p"])
            pc, op, zt, dt, hi = cur_p, cur_p, v52.r2(cur_p * 1.10), v52.r2(cur_p * 0.90), cur_p
        pos_mtm += p["shares"] * cur_p
        oret = (op / pc - 1.0) * 100.0 if pc > 0 else 0.0
        dret = (cur_p / pc - 1.0) * 100.0 if pc > 0 else 0.0
        pnl_pct = (cur_p / p["buy_p"] - 1.0) * 100.0 if p["buy_p"] > 0 else 0.0
        is_zt = cur_p >= zt - 0.001
        is_dt = cur_p <= dt + 0.001
        was_zt_now_open = (hi >= zt - 0.001) and (not is_zt)
        ind = meta.get("ind", "未知")
        hold_rows.append((p, ind, cur_p, oret, dret, pnl_pct, zt, is_zt, is_dt))

        # Exact v5.2 exit alerts + live risk alerts
        if is_dt:
            alerts.append(("P0", p["code"], p["name"], f"封死跌停({cur_p:.2f})，掛賣排隊並鎖倉順延次日"))
        elif oret <= -6.0 and is_live_new_day:
            alerts.append(("P0", p["code"], p["name"], f"觸發 v5.2 早盤核按鈕(開盤 {oret:+.1f}% <= -6%) -> 立即掛賣逃命！"))
        elif live_time >= "14:44:00" and is_live_new_day and not is_zt:
            alerts.append(("P0", p["code"], p["name"], f"已到 {live_time} 未封死漲停(現價 {cur_p:.2f} < 漲停 {zt:.2f}) -> 14:50 無條件清倉！"))
        elif was_zt_now_open and is_live_new_day:
            alerts.append(("P1", p["code"], p["name"], f"盤中漲停炸板鬆動(現價 {cur_p:.2f}, {dret:+.1f}%) -> 密切留意 14:50 能否回封"))
        elif ind in bleed_inds and not is_zt and is_live_new_day:
            alerts.append(("P2", p["code"], p["name"], f"所屬板塊[{ind}]容量中軍大跌破位 -> 提高警覺，14:50 不封板準時走"))

    cur_eq = acc["cash"] + pos_mtm
    dd_now, scale, max_tot, mode_str = v52.get_shield_state(cur_eq, acc["peak_eq"])

    total_kb = (radar.WIRE_TRACK["bytes"] + v52.WIRE_BYTES) / 1024.0
    day_tag = f"實盤 {live_date} {live_time}" if is_live_new_day else f"休市預覽 {live_date} {live_time}"
    print("\n" + "=" * 92)
    print(f"【v5.2 退學熔斷矛 × 盤中實時監控雷達】{day_tag} ｜ 本次流量 {total_kb:.1f} KB")
    print("=" * 92)
    print(f"[1. 總量與情緒氣象台] 上證 {sh_ret:+.2f}% ｜ 創指 {cyb_ret:+.2f}% ｜ 預估全日量 {est_full_amt/1e8:,.0f}億 ({vol_chg_pct:+.1f}% vs 昨)")
    print(f"    總量判性：{vol_regime}")
    print(f"    昨漲停實時走勢：均幅 {yest_zt_avg:+.2f}% ｜ 紅盤率 {yest_zt_red_pct:.0f}% ｜ 晉級 {zt_prom} 家 ｜ 核按鈕 {zt_nukes} 家")
    print(f"    去水份盤面廣度：真實漲停 {len(live_zts)} 家 ｜ 跌停 {len(live_dts)} 家 (熔斷線>=35) ｜ 最高 {max_b_live} 板")
    if storm_watch:
        print("    !!! 【明日養家熔斷預警】今日跌停或昨漲停溢價逼近極端線，收盤後留意明日是否熔斷空倉！")
    elif long_dn_bleed:
        b_s = "、".join(f"{b['name']}({b['zdf']}%)" for b in long_dn_bleed[:3])
        print(f"    [風險觀察] 長週期領跌板塊({b_s})續跌，留意存量情緒壓制。")
    if ctx.get("news_catalysts"):
        print(f"    今日人工催化備忘：{', '.join(ctx['news_catalysts'])}")

    print("\n[2. 存量板塊「此消彼長」蹺蹺板]")
    up_hy = " ｜ ".join(f"{b['name']}({radar.fnum(b.get('zdf')):+.2f}%,{(b.get('lzg') or {}).get('name','')})" for b in hy_up[:4])
    dn_hy = " ｜ ".join(f"{b['name']}({radar.fnum(b.get('zdf')):+.2f}%)" for b in hy_dn[:4])
    up_gn = " ｜ ".join(f"{b['name']}({radar.fnum(b.get('zdf')):+.2f}%,{(b.get('lzg') or {}).get('name','')})" for b in gn_up[:4])
    print(f"    【長・吸金行業】：{up_hy}")
    print(f"    【長・最強概念】：{up_gn}")
    print(f"    【消・失血行業】：{dn_hy}")
    if bleeding_midcaps:
        bm_s = "、".join(f"{m['code']}{m['name']}[{m['ind']}]({m['live_ret']:+.1f}%/{v52.fmt_amt(m['live_amt'])})" for m in bleeding_midcaps[:4])
        print(f"    【老主線中軍失血】：{bm_s}")

    print("\n[3. 當前板塊真龍頭透視（空間身位龍 / 換手人氣龍 / 容量中軍）]")
    for sec in sec_scores[:3]:
        zts = sec["zts"]
        pool = [x for x in zts if x["board"] == "main"] or zts
        sd = sorted(pool, key=lambda x: (-x["streak"], -x["amt"]))[0]
        relays = [x for x in pool if 6.0 <= x["turn"] < 70.0 and x["amt"] >= 4e8]
        rd = sorted(relays, key=lambda x: (-x["streak"], -x["amt"]))[0] if relays else sd
        ma = sorted(sec["mids"], key=lambda x: -x["live_amt"])[0] if sec["mids"] else None
        ma_s = f"{ma['code']}{ma['name']}({ma['live_ret']:+.1f}%/{v52.fmt_amt(ma['live_amt'])})" if ma else "無≥12億中軍"
        line = f"  ★ 【{sec['ind']}】({sec['zt_cnt']}漲停) 空間龍:{sd['code']}{sd['name']}({sd['streak']}B/{v52.fmt_amt(sd['amt'])})"
        if rd["code"] != sd["code"]:
            line += f" ｜ 換手龍:{rd['code']}{rd['name']}({rd['streak']}B/{rd['turn']:.0f}%)"
        line += f" ｜ 中軍:{ma_s}"
        print(line)

    print(f"\n[4. v5.2 帳戶防線與實時持倉守護] 總資產≈{cur_eq:,.0f}元 ｜ 現金 {acc['cash']:,.0f} ｜ 回撤 -{dd_now*100:.1f}% ｜ {mode_str}")
    if not hold_rows:
        print("    目前空倉。紀律提醒：買入僅限 09:25 執行 `auction` 先手指令，盤中不追漲停打板、管住小明！")
    else:
        for p, ind, cur_p, oret, dret, pnl_pct, zt, is_zt, is_dt in hold_rows:
            st = "★封死漲停(續抱)" if is_zt else ("!!封死跌停" if is_dt else f"未封板(漲停{zt:.2f}，14:50不板走)")
            print(f"    持倉：{p['code']} {p['name']}[{ind}] {p['shares']}股 | 現價 {cur_p:.2f} (開{oret:+.1f}%/日{dret:+.1f}%/浮盈{pnl_pct:+.1f}%) | {st}")
    if alerts:
        print("  >>> 【實時持倉警報】")
        for prio, code, name, msg in alerts:
            full = f"[{prio}] {code} {name}: {msg}"
            print(f"      {full}")
            key = f"{code}:{prio}:{msg[:12]}"
            if notify and key not in prev_alerts:
                radar.send_macos_notify("v5.2 持倉警報", full)
                prev_alerts.add(key)
    print("=" * 92)


def cmd_watch(args):
    if not os.path.exists(radar.CONTEXT_PATH):
        ns = argparse.Namespace(offline=True, force=False, date=None, news="")
        radar.cmd_prep(ns)
    with open(radar.CONTEXT_PATH, "r", encoding="utf-8") as f:
        ctx = json.load(f)
    ind_map = radar.load_stock_ind_map()
    prev_alerts = set()
    if args.once:
        run_v52_watch_sweep(ctx, ind_map, prev_alerts, notify=args.notify)
        return
    print(f"啟動 v5.2 盤中實時監控雷達（每 {args.interval} 秒刷新，按 Ctrl+C 停止）...")
    try:
        while True:
            run_v52_watch_sweep(ctx, ind_map, prev_alerts, notify=args.notify)
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print("\n已安全停止盤中監控。")


def main():
    parser = argparse.ArgumentParser(description="《v5.2 退學熔斷矛 × 盤中實時板塊與持倉監控合一系統》")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_eod = sub.add_parser("eod", help="15:05 盤後增量更新 + 週期板塊 + 明日 09:25 v5.2 候選名單")
    p_eod.add_argument("--offline", action="store_true")
    p_eod.add_argument("--force", action="store_true")
    p_eod.add_argument("--date", type=str, default=None)
    p_eod.add_argument("--news", type=str, default="", help="人工新聞催化備忘，逗號分隔")

    p_auc = sub.add_parser("auction", help="09:25:05 v5.2 非漲停先手買賣指令表 (~1 KB)")
    p_auc.add_argument("--offline", action="store_true")
    p_auc.add_argument("--prices", type=str, default=None, help="手動填開盤價，如 002786:8.18,600749:13.95")

    p_w = sub.add_parser("watch", help="盤中實時監控雷達（總量/板塊此消彼長/龍頭/持倉警報，無打板盲買）")
    p_w.add_argument("--once", action="store_true")
    p_w.add_argument("--interval", type=int, default=60)
    p_w.add_argument("--notify", action="store_true")

    p_cls = sub.add_parser("close", help="14:48 尾盤單次快速檢查持倉是否封死漲停 (~1 KB)")
    p_cls.add_argument("--offline", action="store_true")
    p_cls.add_argument("--prices", type=str, default=None)

    p_acc = sub.add_parser("account", help="管理 2 萬實盤帳本與 12%% 退學防線")
    asub = p_acc.add_subparsers(dest="acct_cmd", required=True)
    pa_init = asub.add_parser("init")
    pa_init.add_argument("--cash", type=float, default=20000.0)
    pa_init.add_argument("--min-comm", type=float, default=5.0)
    asub.add_parser("status")
    pa_buy = asub.add_parser("buy")
    pa_buy.add_argument("code", type=str)
    pa_buy.add_argument("price", type=float)
    pa_buy.add_argument("shares", type=int)
    pa_buy.add_argument("--engine", type=str, default="AUCT_ZHA")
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
    if args.cmd == "eod":
        cmd_eod(args)
    elif args.cmd == "auction":
        cmd_auction(args)
    elif args.cmd == "watch":
        cmd_watch(args)
    elif args.cmd == "close":
        v52.cmd_close(args)
    elif args.cmd == "account":
        v52.cmd_account(args)


if __name__ == "__main__":
    main()
