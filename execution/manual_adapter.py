#!/usr/bin/env python3
"""
ManualExecutionAdapter (Stage 1: 20,000 RMB Live Account on Tonghuashun)
- 100% synced with `live_account.json` & `trade_journal.csv`
- Implements ThsFund-Skill style Dry-Run pre-flight checks + human checklist
- Records execution discipline ("system" vs "violation") & real slippage bps
"""

import csv
import os
import sys
import time

from config import ENGINE_DIR, LIVE_JOURNAL_PATH
from core import state_store
from execution.base import ExecutionAdapter

if ENGINE_DIR not in sys.path:
    sys.path.insert(0, ENGINE_DIR)

import live_spear_v52 as v52  # noqa: E402


class ManualExecutionAdapter(ExecutionAdapter):
    adapter_id = "manual"
    display_name = "同花順手動確認模式 (階段一 · 實盤 2 萬)"
    is_automated = False

    def get_account(self):
        return v52.load_account()

    def get_trades(self):
        if not os.path.exists(LIVE_JOURNAL_PATH):
            return []
        meta_rows = state_store.list_trade_meta()
        meta_idx = {}
        for m in meta_rows:
            k = (m["date"], m["action"], m["code"])
            meta_idx[k] = m
        rows = []
        with open(LIVE_JOURNAL_PATH, "r", encoding="utf-8") as f:
            for i, r in enumerate(csv.DictReader(f), 1):
                m = meta_idx.get((r.get("date", ""), r.get("action", ""), r.get("code", "")))
                rows.append({
                    "id": i,
                    "date": r.get("date", ""),
                    "action": r.get("action", ""),
                    "code": r.get("code", ""),
                    "name": r.get("name", ""),
                    "engine": r.get("engine", ""),
                    "price": float(r.get("price") or 0),
                    "shares": int(float(r.get("shares") or 0)),
                    "amount": float(r.get("amount") or 0),
                    "fee": float(r.get("fee") or 0),
                    "net_ret_pct": float(r.get("net_ret_pct") or 0),
                    "pnl": float(r.get("pnl") or 0),
                    "note": r.get("note", ""),
                    "discipline": (m["discipline"] if m else ("violation" if "違規" in (r.get("note") or "") else "system")),
                    "theoretical_price": (m["theoretical_price"] if m else 0.0),
                    "slip_bps": (m["slip_bps"] if m else 0.0),
                })
        return list(reversed(rows))

    def pre_flight_check(self, action, code, price, shares, extra=None):
        acc = self.get_account()
        _, name = v52.lookup_stock_meta(code)
        price = float(price)
        shares = int(shares)
        checks = []
        ok = True

        if action.upper() == "BUY":
            cost = v52.calc_buy_cost(acc, shares, price)
            fee = cost - shares * price
            if shares <= 0 or shares % 100 != 0:
                ok = False
                checks.append({"pass": False, "text": "A 股買入股數必須為 100 股整數倍"})
            else:
                checks.append({"pass": True, "text": f"整手校驗通過：{shares} 股"})
            if cost > acc["cash"] + 1e-6:
                ok = False
                checks.append({"pass": False, "text": f"現金不足：需 {cost:,.2f} 元 > 可用現金 {acc['cash']:,.2f} 元"})
            else:
                checks.append({"pass": True, "text": f"資金充足：預計花費 {cost:,.2f} 元（含佣金 {fee:.2f} 元）"})
            return {
                "ok": ok, "action": "BUY", "code": code, "name": name,
                "price": price, "shares": shares, "est_total": round(cost, 2), "est_fee": round(fee, 2),
                "checks": checks,
                "human_checklist": [
                    "已在同花順掃過昨晚公告與新聞（無立案調查、停牌、重大利空）",
                    "確認當前委託價嚴格低於漲停價（絕不排一字板或追漲停打板）",
                    "承諾次日嚴格遵守 -6% 核按鈕與 14:50 不板清倉紀律",
                ],
            }
        else:
            pos = next((p for p in acc["positions"] if p["code"] == code), None)
            if not pos:
                ok = False
                checks.append({"pass": False, "text": f"當前帳戶未持有 {code}"})
                proceeds = 0.0
                fee = 0.0
            else:
                sh = shares if shares > 0 else pos["shares"]
                proceeds = v52.calc_sell_proceeds(acc, sh, price)
                fee = sh * price - proceeds
                checks.append({"pass": True, "text": f"持倉核對通過：可賣 {pos['shares']} 股，本次賣出 {sh} 股"})
                checks.append({"pass": True, "text": f"預計回籠現金 {proceeds:,.2f} 元（佣金+印花稅 {fee:.2f} 元）"})
                shares = sh
            return {
                "ok": ok, "action": "SELL", "code": code, "name": name,
                "price": price, "shares": shares, "est_total": round(proceeds, 2), "est_fee": round(fee, 2),
                "checks": checks,
                "human_checklist": [
                    "已按紀律核對賣出條件（早盤 <= -6% 核按鈕 或 14:50 未封死漲停）",
                    "去成本思維：賣出後當日絕不因為反彈而回買",
                ],
            }

    def record_buy(self, code, price, shares, engine="AUCT_ZHA", date=None,
                   discipline="system", theoretical_price=0.0, note=""):
        acc = self.get_account()
        code = code.strip()
        price = float(price)
        shares = int(shares)
        if shares <= 0 or shares % 100 != 0:
            raise ValueError("買入股數必須為 100 的正整數倍")
        cost = v52.calc_buy_cost(acc, shares, price)
        if cost > acc["cash"] + 1e-6:
            raise ValueError(f"現金不足：需要 {cost:,.2f} 元，目前僅剩 {acc['cash']:,.2f} 元")
        _, name = v52.lookup_stock_meta(code)
        buy_date = date or time.strftime("%Y-%m-%d")
        fee = cost - shares * price
        acc["cash"] = round(acc["cash"] - cost, 2)
        acc["positions"].append({
            "code": code, "name": name, "engine": engine,
            "buy_date": buy_date, "buy_p": price, "last_p": price,
            "shares": shares, "cost": round(cost, 2),
        })
        v52.save_account(acc)
        v52.append_journal({
            "date": buy_date, "action": "BUY", "code": code, "name": name, "engine": engine,
            "price": f"{price:.2f}", "shares": shares, "amount": f"{shares*price:.2f}",
            "fee": f"{fee:.2f}", "net_ret_pct": "", "pnl": "",
            "note": note or ("按系統執行" if discipline == "system" else "違規手癢單"),
        })
        state_store.log_trade_meta(buy_date, "BUY", code, discipline=discipline,
                                   theoretical_price=theoretical_price, actual_price=price, note=note)
        return acc

    def record_sell(self, code, price, shares=None, date=None,
                    discipline="system", theoretical_price=0.0, note=""):
        acc = self.get_account()
        code = code.strip()
        price = float(price)
        idx = next((i for i, p in enumerate(acc["positions"]) if p["code"] == code), None)
        if idx is None:
            raise ValueError(f"帳戶中找不到持倉 {code}")
        pos = acc["positions"][idx]
        sh = int(shares) if shares else int(pos["shares"])
        if sh <= 0 or sh > pos["shares"]:
            raise ValueError(f"賣出股數不合法（持有 {pos['shares']} 股）")
        proceeds = v52.calc_sell_proceeds(acc, sh, price)
        fee = sh * price - proceeds
        ratio = sh / pos["shares"]
        cost_part = pos["cost"] * ratio
        pnl = proceeds - cost_part
        net_ret = (pnl / cost_part * 100.0) if cost_part > 0 else 0.0
        sell_date = date or time.strftime("%Y-%m-%d")

        acc["cash"] = round(acc["cash"] + proceeds, 2)
        if sh == pos["shares"]:
            acc["positions"].pop(idx)
        else:
            pos["shares"] -= sh
            pos["cost"] = round(pos["cost"] - cost_part, 2)
            pos["last_p"] = price
        cur_eq = acc["cash"] + sum(p["shares"] * p.get("last_p", p["buy_p"]) for p in acc["positions"])
        if cur_eq > acc["peak_eq"]:
            acc["peak_eq"] = round(cur_eq, 2)
        v52.save_account(acc)
        v52.append_journal({
            "date": sell_date, "action": "SELL", "code": code, "name": pos["name"],
            "engine": pos.get("engine", ""), "price": f"{price:.2f}", "shares": sh,
            "amount": f"{sh*price:.2f}", "fee": f"{fee:.2f}",
            "net_ret_pct": f"{net_ret:+.2f}", "pnl": f"{pnl:+.2f}",
            "note": note or ("按系統離場" if discipline == "system" else "違規操作"),
        })
        state_store.log_trade_meta(sell_date, "SELL", code, discipline=discipline,
                                   theoretical_price=theoretical_price, actual_price=price, note=note)
        return acc

    def sync_account(self, cash=None, peak_eq=None, init_cap=None):
        acc = self.get_account()
        if cash is not None:
            acc["cash"] = round(float(cash), 2)
        if init_cap is not None:
            acc["init_cap"] = round(float(init_cap), 2)
        if peak_eq is not None:
            acc["peak_eq"] = round(float(peak_eq), 2)
        else:
            cur_eq = acc["cash"] + sum(p["shares"] * p.get("last_p", p["buy_p"]) for p in acc["positions"])
            if cur_eq > acc["peak_eq"]:
                acc["peak_eq"] = round(cur_eq, 2)
        v52.save_account(acc)
        return acc
