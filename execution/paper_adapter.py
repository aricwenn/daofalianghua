#!/usr/bin/env python3
"""
PaperExecutionAdapter (Shadow Automated Simulation Ledger)
Allows testing real-time 09:25 signals and future strategies without touching the real 20k account.
"""

import sys
import time

from config import ENGINE_DIR
from core import state_store
from execution.base import ExecutionAdapter

if ENGINE_DIR not in sys.path:
    sys.path.insert(0, ENGINE_DIR)

import live_spear_v52 as v52  # noqa: E402


class PaperExecutionAdapter(ExecutionAdapter):
    adapter_id = "paper"
    display_name = "模擬盤鏡像模式 (Paper Trading)"
    is_automated = True

    def get_account(self):
        return state_store.load_paper_account()

    def get_trades(self):
        return state_store.list_paper_trades()

    def pre_flight_check(self, action, code, price, shares, extra=None):
        acc = self.get_account()
        _, name = v52.lookup_stock_meta(code)
        price = float(price)
        shares = int(shares)
        if action.upper() == "BUY":
            cost = v52.calc_buy_cost(acc, shares, price)
            ok = shares >= 100 and shares % 100 == 0 and cost <= acc["cash"] + 1e-6
            return {
                "ok": ok, "action": "BUY", "code": code, "name": name,
                "price": price, "shares": shares, "est_total": round(cost, 2),
                "est_fee": round(cost - shares * price, 2),
                "checks": [{"pass": ok, "text": f"模擬盤資金檢查：需 {cost:,.2f} / 可用 {acc['cash']:,.2f}"}],
                "human_checklist": ["確認寫入模擬盤鏡像帳本（不影響實盤資金）"],
            }
        pos = next((p for p in acc["positions"] if p["code"] == code), None)
        ok = pos is not None
        sh = shares if (shares and shares > 0) else (pos["shares"] if pos else 0)
        proceeds = v52.calc_sell_proceeds(acc, sh, price) if ok else 0.0
        return {
            "ok": ok, "action": "SELL", "code": code, "name": name,
            "price": price, "shares": sh, "est_total": round(proceeds, 2),
            "est_fee": round(sh * price - proceeds, 2) if ok else 0.0,
            "checks": [{"pass": ok, "text": f"模擬盤持倉檢查：持有 {pos['shares'] if pos else 0} 股"}],
            "human_checklist": ["確認平倉模擬盤持倉"],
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
            raise ValueError(f"模擬盤現金不足：需 {cost:,.2f}，可用 {acc['cash']:,.2f}")
        _, name = v52.lookup_stock_meta(code)
        buy_date = date or time.strftime("%Y-%m-%d")
        fee = cost - shares * price
        acc["cash"] = round(acc["cash"] - cost, 2)
        acc["positions"].append({
            "code": code, "name": name, "engine": engine,
            "buy_date": buy_date, "buy_p": price, "last_p": price,
            "shares": shares, "cost": round(cost, 2),
        })
        state_store.save_paper_account(acc)
        state_store.append_paper_trade({
            "date": buy_date, "action": "BUY", "code": code, "name": name, "engine": engine,
            "price": price, "shares": shares, "amount": round(shares * price, 2),
            "fee": round(fee, 2), "discipline": discipline,
            "theoretical_price": theoretical_price, "note": note or "模擬盤系統開倉",
        })
        return acc

    def record_sell(self, code, price, shares=None, date=None,
                    discipline="system", theoretical_price=0.0, note=""):
        acc = self.get_account()
        code = code.strip()
        price = float(price)
        idx = next((i for i, p in enumerate(acc["positions"]) if p["code"] == code), None)
        if idx is None:
            raise ValueError(f"模擬盤未持有 {code}")
        pos = acc["positions"][idx]
        sh = int(shares) if shares else int(pos["shares"])
        proceeds = v52.calc_sell_proceeds(acc, sh, price)
        fee = sh * price - proceeds
        cost_part = pos["cost"] * (sh / pos["shares"])
        pnl = proceeds - cost_part
        net_ret = (pnl / cost_part * 100.0) if cost_part > 0 else 0.0
        sell_date = date or time.strftime("%Y-%m-%d")

        acc["cash"] = round(acc["cash"] + proceeds, 2)
        if sh == pos["shares"]:
            acc["positions"].pop(idx)
        else:
            pos["shares"] -= sh
            pos["cost"] = round(pos["cost"] - cost_part, 2)
        cur_eq = acc["cash"] + sum(p["shares"] * p.get("last_p", p["buy_p"]) for p in acc["positions"])
        if cur_eq > acc["peak_eq"]:
            acc["peak_eq"] = round(cur_eq, 2)
        state_store.save_paper_account(acc)
        state_store.append_paper_trade({
            "date": sell_date, "action": "SELL", "code": code, "name": pos["name"],
            "engine": pos.get("engine", ""), "price": price, "shares": sh,
            "amount": round(sh * price, 2), "fee": round(fee, 2),
            "net_ret_pct": round(net_ret, 2), "pnl": round(pnl, 2),
            "discipline": discipline, "theoretical_price": theoretical_price,
            "note": note or "模擬盤系統離場",
        })
        return acc

    def reset_paper(self, cash=20000.0):
        acc = {
            "strategy": "模擬盤鏡像 · 退學熔斷矛 v5.2",
            "init_cap": float(cash),
            "cash": float(cash),
            "peak_eq": float(cash),
            "buy_comm_rate": 0.0002,
            "sell_comm_rate": 0.0002,
            "stamp_rate": 0.0005,
            "min_comm": 5.0,
            "positions": [],
        }
        state_store.save_paper_account(acc)
        return acc
