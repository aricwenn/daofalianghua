#!/usr/bin/env python3
"""
Strategy #1: 《退學熔斷矛 v5.2 · 09:25 非漲停先手雙王》
1:1 mathematical parity with the 4-year verified backtest (+3,284.5% / CAGR +144.1% / Calmar 3.79),
enhanced with Matswm86-style Refusal-First explanations and live/what-if dual mode.
"""

import sys
from config import ENGINE_DIR
from core.risk_math import compute_shield_state
from strategies.base import BaseStrategy

if ENGINE_DIR not in sys.path:
    sys.path.insert(0, ENGINE_DIR)

import live_spear_v52 as v52  # noqa: E402


class SpearV52Strategy(BaseStrategy):
    strategy_id = "spear_v52"
    display_name = "退學熔斷矛 v5.2 (高進攻檔)"
    role = "進攻矛"

    def __init__(self):
        self.cfg = dict(v52.CFG)

    def _size_order(self, acc, open_eq, est_cash, target_ratio, alloc_left, buy_p):
        eff_ratio = min(target_ratio, alloc_left)
        if eff_ratio < self.cfg["min_alloc_ratio"]:
            return 0, 0.0, 0.0, f"剩餘可用總倉位僅 {alloc_left*100:.1f}%（低於最小門檻 {self.cfg['min_alloc_ratio']*100:.0f}%）"
        budget = min(est_cash, open_eq * eff_ratio)
        if buy_p <= 0 or budget < buy_p * 100:
            return 0, 0.0, 0.0, f"可用預算 {budget:,.0f} 元不足買入 1 手（100 股需 {buy_p*100:,.0f} 元）"
        shares = int(budget / (buy_p * (1.0 + acc["buy_comm_rate"])) // 100) * 100
        cost = v52.calc_buy_cost(acc, shares, buy_p) if shares >= 100 else 0.0
        while shares >= 100 and cost > est_cash:
            shares -= 100
            cost = v52.calc_buy_cost(acc, shares, buy_p) if shares >= 100 else 0.0
        if shares < 100:
            return 0, 0.0, 0.0, f"扣除最低佣金後可用現金 {est_cash:,.0f} 元不足 100 股"
        fee = cost - shares * buy_p
        return shares, round(cost, 2), round(fee, 2), ""

    def evaluate_auction(self, plan, account, quotes=None, manual_prices=None, mode="live"):
        quotes = quotes or {}
        manual_prices = manual_prices or {}
        cfg = self.cfg

        def resolve_quote(code, sym, fallback_pc):
            if code in manual_prices and manual_prices[code] is not None and float(manual_prices[code]) > 0:
                op = round(float(manual_prices[code]), 2)
                pc = float(fallback_pc)
                return op, pc, v52.r2(pc * 1.10), v52.r2(pc * 0.90), "模擬預演", True
            q = quotes.get(code) or quotes.get(sym)
            if q:
                pc = float(q["pc"] if q.get("pc", 0) > 0 else fallback_pc)
                op = float(q["open"] if q.get("open", 0) > 0 else q.get("cur", pc))
                zt = float(q["zt_p"] if q.get("zt_p", 0) > 0 else v52.r2(pc * 1.10))
                dt = float(q["dt_p"] if q.get("dt_p", 0) > 0 else v52.r2(pc * 0.90))
                ts = f"{q.get('date', '')} {q.get('time', '')}".strip()
                is_new = bool(q.get("date") and q["date"] > plan.get("asof_date", ""))
                return op, pc, zt, dt, ts, is_new
            pc = float(fallback_pc)
            return pc, pc, v52.r2(pc * 1.10), v52.r2(pc * 0.90), "昨日收盤基準", False

        # Step 1: Evaluate holdings open equity & 09:25 nuke exit
        est_cash = float(account.get("cash", 0.0))
        open_pos_val = 0.0
        holding_decisions = []
        rem_slots_used = 0
        sold_today = set()
        any_live_new_day = False

        for p in account.get("positions", []):
            code = p["code"]
            sym = ("sh" if code.startswith(("6", "9")) else "sz") + code
            op, pc, zt, dt, ts, is_new = resolve_quote(code, sym, p.get("last_p", p["buy_p"]))
            any_live_new_day = any_live_new_day or is_new
            oret = round((op / pc - 1.0) * 100.0, 2) if pc > 0 else 0.0
            open_pos_val += p["shares"] * op
            nuke_p = v52.r2(pc * 0.94)

            if oret <= cfg["nuke_oret"]:
                if op <= dt + 0.001:
                    rem_slots_used += 1
                    holding_decisions.append({
                        "code": code, "name": p["name"], "shares": p["shares"], "buy_p": p["buy_p"],
                        "open_price": op, "prev_close": pc, "open_ret": oret, "nuke_p": nuke_p, "zt_p": zt,
                        "action": "LOCKED_DT", "sell_price": dt, "ts": ts,
                        "reason": f"開盤一字跌停 ({op:.2f}, {oret:+.2f}%)，跌停價掛賣排隊並鎖倉順延次日",
                    })
                else:
                    sell_p = max(dt, v52.r2(op * (1.0 - cfg["buy_slip_buf"])))
                    est_cash += v52.calc_sell_proceeds(account, p["shares"], sell_p)
                    sold_today.add(code)
                    holding_decisions.append({
                        "code": code, "name": p["name"], "shares": p["shares"], "buy_p": p["buy_p"],
                        "open_price": op, "prev_close": pc, "open_ret": oret, "nuke_p": nuke_p, "zt_p": zt,
                        "action": "SELL_NUKE", "sell_price": sell_p, "ts": ts,
                        "reason": f"觸發 v5.2 早盤核按鈕（開盤 {oret:+.2f}% <= -6.0%），立即掛 {sell_p:.2f} 逃命！",
                    })
            else:
                rem_slots_used += 1
                holding_decisions.append({
                    "code": code, "name": p["name"], "shares": p["shares"], "buy_p": p["buy_p"],
                    "open_price": op, "prev_close": pc, "open_ret": oret, "nuke_p": nuke_p, "zt_p": zt,
                    "action": "HOLD_TO_1450", "sell_price": op, "ts": ts,
                    "reason": f"未觸發早盤核按鈕（高於 {nuke_p:.2f}），續持至 14:48：封死漲停 {zt:.2f} 續抱，不板無條件清倉",
                })

        open_eq = float(account.get("cash", 0.0)) + open_pos_val
        shield = compute_shield_state(open_eq, account.get("peak_eq", open_eq),
                                      dd_trigger=cfg["dd_trigger"], def_scale=cfg["def_scale"],
                                      base_max=cfg["base_max_total"])
        pos_scale = shield["scale"]
        max_total = shield["max_total"]
        rem_pos_val = sum(
            h["shares"] * h["open_price"] for h in holding_decisions if h["action"] != "SELL_NUKE"
        )
        cur_invested_ratio = (rem_pos_val / open_eq) if open_eq > 0 else 0.0
        alloc_left = max(0.0, max_total - cur_invested_ratio)
        slots_left = max(0, cfg["max_slots"] - rem_slots_used)

        # Step 2: Evaluate Engine 1 (AUCT_SOLE) & Engine 2 (AUCT_ZHA) with explicit Refusal-First reasons!
        sole_results = []
        zha_results = []
        final_buys = []
        storm_blocked = bool(plan.get("storm_blocked"))

        # --- Engine 1: AUCT_SOLE ---
        for c in plan.get("sole_cands", []):
            op, pc, zt, dt, ts, is_new = resolve_quote(c["code"], c["sym"], c["prev_close"])
            any_live_new_day = any_live_new_day or is_new
            oret = round((op / pc - 1.0) * 100.0, 2) if pc > 0 else 0.0
            base_rec = {
                "code": c["code"], "name": c["name"], "ind": c.get("ind", "未知"),
                "engine": "AUCT_SOLE", "engine_label": "空間獨龍",
                "streak": c["streak"], "yizi": c.get("yizi_streak", 0),
                "prev_close": pc, "amt": c["amt"], "turn": c["turn"],
                "open_price": op, "open_ret": oret, "zt_price": zt,
                "trig_lo": c["trig_lo"], "trig_hi": c["trig_hi"], "ts": ts,
                "decision": "REJECT", "reason": "", "order": None,
            }
            if storm_blocked:
                base_rec["decision"] = "BLOCKED"
                base_rec["reason"] = "養家熔斷紅燈：今日全市場禁止開新倉（" + "；".join(plan.get("storm_reasons", [])) + "）"
            elif c["code"] in sold_today:
                base_rec["reason"] = "同日不回買：今日已賣出此標的"
            elif slots_left <= 0:
                base_rec["reason"] = f"已達最大持股數上限（{cfg['max_slots']} 隻），不再開新倉"
            elif op >= zt - 0.001:
                base_rec["reason"] = f"開盤一字漲停（{op:.2f} = 漲停價 {zt:.2f}），嚴禁排板、無法先手買入"
            elif op > cfg["sole_max_price"]:
                base_rec["reason"] = f"開盤價 {op:.2f} 超過 2 萬小資金獨龍上限 {cfg['sole_max_price']:.0f} 元"
            elif oret < cfg["sole_oret_lo"]:
                base_rec["reason"] = f"開幅 {oret:+.2f}% 低於觸發下限 +{cfg['sole_oret_lo']:.1f}%（低於預期，防弱轉更弱）"
            elif oret > cfg["sole_oret_hi"]:
                base_rec["reason"] = f"開幅 {oret:+.2f}% 超過觸發上限 +{cfg['sole_oret_hi']:.1f}%（過度一致透支，防開盤砸盤）"
            else:
                buy_p = min(v52.r2(zt - 0.01), v52.r2(op * (1.0 + cfg["buy_slip_buf"])))
                target_r = cfg["w_sole"] * pos_scale
                shares, cost, fee, err = self._size_order(account, open_eq, est_cash, target_r, alloc_left, buy_p)
                if err:
                    base_rec["reason"] = f"雖進觸發區，但倉位受限：{err}"
                else:
                    est_cash -= cost
                    alloc_left = max(0.0, alloc_left - (cost / open_eq if open_eq > 0 else 0.0))
                    slots_left -= 1
                    base_rec["decision"] = "BUY"
                    base_rec["reason"] = (
                        f"★ 空間獨龍觸發！開幅 {oret:+.2f}% 精準落在 [+{cfg['sole_oret_lo']:.1f}%~+{cfg['sole_oret_hi']:.1f}%] "
                        f"且未漲停，按最高優先級執行 {min(target_r, shield['max_total'])*100:.0f}% 倉位"
                    )
                    base_rec["order"] = {
                        "code": c["code"], "name": c["name"], "engine": "AUCT_SOLE", "tier": "SOLE",
                        "open_price": op, "limit_price": buy_p, "shares": shares,
                        "est_cost": cost, "est_fee": round(fee, 2),
                        "weight_pct": round((cost / open_eq * 100.0) if open_eq > 0 else 0.0, 1),
                    }
                    final_buys.append(base_rec["order"])
            sole_results.append(base_rec)

        # --- Engine 2: AUCT_ZHA (Strictly Rank #1 among qualified!) ---
        zha_raw = []
        for c in plan.get("zha_cands", []):
            op, pc, zt, dt, ts, is_new = resolve_quote(c["code"], c["sym"], c["prev_close"])
            any_live_new_day = any_live_new_day or is_new
            oret = round((op / pc - 1.0) * 100.0, 2) if pc > 0 else 0.0
            rec = {
                "code": c["code"], "name": c["name"], "ind": c.get("ind", "未知"),
                "engine": "AUCT_ZHA", "engine_label": "炸板強修復",
                "p2_streak": c["p2_streak"], "ma5": c.get("ma5", 0),
                "prev_close": pc, "amt": c["amt"], "turn": c["turn"],
                "open_price": op, "open_ret": oret, "zt_price": zt,
                "trig_lo": c["trig_lo"], "trig_hi": c["trig_hi"], "ts": ts,
                "decision": "REJECT", "reason": "", "order": None,
                "_qualified": False,
            }
            if storm_blocked:
                rec["decision"] = "BLOCKED"
                rec["reason"] = "養家熔斷紅燈：今日全市場禁止開新倉"
            elif c["code"] in sold_today:
                rec["reason"] = "同日不回買：今日已賣出此標的"
            elif op >= zt - 0.001:
                rec["reason"] = f"開盤一字漲停（{op:.2f}），嚴禁排板"
            elif op > cfg["zha_max_price"]:
                rec["reason"] = f"開盤價 {op:.2f} 超過炸板引擎股價上限 {cfg['zha_max_price']:.0f} 元"
            elif oret < cfg["zha_oret_lo"]:
                rec["reason"] = f"開幅 {oret:+.2f}% 低於觸發下限 +{cfg['zha_oret_lo']:.1f}%（修復力道不足，防繼續核按鈕）"
            elif oret > cfg["zha_oret_hi"]:
                rec["reason"] = f"開幅 {oret:+.2f}% 超過觸發上限 +{cfg['zha_oret_hi']:.1f}%（開盤透支，防兌現砸盤）"
            else:
                rec["_qualified"] = True
            zha_raw.append(rec)

        # Rank qualified ZHA candidates strictly by (open_ret DESC, p2_streak DESC, amt DESC) -> ONLY Rank #1!
        qualified = [r for r in zha_raw if r["_qualified"]]
        qualified.sort(key=lambda r: (-r["open_ret"], -r["p2_streak"], -r["amt"]))
        rank_map = {r["code"]: idx + 1 for idx, r in enumerate(qualified)}

        for r in zha_raw:
            if r["_qualified"]:
                rk = rank_map[r["code"]]
                if rk > 1:
                    winner = qualified[0]
                    r["reason"] = (
                        f"雖入圍觸發區（{r['open_ret']:+.2f}%），但排第 {rk} 名；"
                        f"依規則優中選優僅買 Rank #1（{winner['code']} {winner['name']} {winner['open_ret']:+.2f}%）"
                    )
                elif slots_left <= 0:
                    r["reason"] = f"雖為炸板 Rank #1，但已達最大持股數上限（{cfg['max_slots']} 隻）"
                else:
                    is_aplus = (r["p2_streak"] >= 2) or (r["open_ret"] >= 3.5)
                    tier = "A+" if is_aplus else "A"
                    target_r = (cfg["w_zha_aplus"] if is_aplus else cfg["w_zha_a"]) * pos_scale
                    buy_p = min(v52.r2(r["zt_price"] - 0.01), v52.r2(r["open_price"] * (1.0 + cfg["buy_slip_buf"])))
                    shares, cost, fee, err = self._size_order(account, open_eq, est_cash, target_r, alloc_left, buy_p)
                    if err:
                        r["reason"] = f"雖為炸板 Rank #1（{tier} 級），但讓位獨龍後倉位不足：{err}"
                    else:
                        est_cash -= cost
                        alloc_left = max(0.0, alloc_left - (cost / open_eq if open_eq > 0 else 0.0))
                        slots_left -= 1
                        r["decision"] = "BUY"
                        r["reason"] = (
                            f"★ 炸板強修復 Rank #1（{tier} 級）觸發！開幅 {r['open_ret']:+.2f}% "
                            f"落在 [+{cfg['zha_oret_lo']:.1f}%~+{cfg['zha_oret_hi']:.1f}%]，執行目標倉位 {min(target_r, shield['max_total'])*100:.0f}%"
                        )
                        r["order"] = {
                            "code": r["code"], "name": r["name"], "engine": "AUCT_ZHA", "tier": tier,
                            "open_price": r["open_price"], "limit_price": buy_p, "shares": shares,
                            "est_cost": cost, "est_fee": round(fee, 2),
                            "weight_pct": round((cost / open_eq * 100.0) if open_eq > 0 else 0.0, 1),
                        }
                        final_buys.append(r["order"])
            r.pop("_qualified", None)
            zha_results.append(r)

        # Summary banner
        if storm_blocked:
            verdict = "MELTDOWN_CASH"
            verdict_text = "紅色熔斷空倉日：今日嚴禁開新倉，保護本金！"
        elif final_buys:
            verdict = "ACTION_BUY"
            verdict_text = f"觸發 {len(final_buys)} 筆標準先手信號，請於同花順完成公告排雷後在 09:25–09:30 執行！"
        else:
            verdict = "HOLD_CASH"
            verdict_text = "今日 09:25 無觸發信號 → 空倉觀望，管住手！（所有候選淘汰理由均已透明列出）"

        return {
            "mode": mode,
            "asof_date": plan.get("asof_date"),
            "is_live_new_day": any_live_new_day,
            "storm_blocked": storm_blocked,
            "storm_reasons": plan.get("storm_reasons", []),
            "open_eq": round(open_eq, 2),
            "est_cash_after": round(est_cash, 2),
            "shield": shield,
            "verdict": verdict,
            "verdict_text": verdict_text,
            "holdings": holding_decisions,
            "sole_notes": plan.get("sole_notes", []),
            "sole_results": sole_results,
            "zha_results": zha_results,
            "final_buys": final_buys,
        }
