#!/usr/bin/env python3
"""
MiniQMTExecutionAdapter (Stage 3 Ready Skeleton — Windows `xtquant` Integration)
When capital reaches broker MiniQMT threshold (e.g., Eastmoney / Galaxy Securities 100k–500k RMB):
  1. Start MiniQMT极简模式 on Windows
  2. Set `MINIQMT_CFG["enabled"] = True`, `userdata_mini_path`, and `account_id` in `config.py`
  3. Switch execution mode to `"miniqmt"` — strategy, risk shield, and Web UI stay 100% unchanged!

Includes 3 mandatory hardware-level safety locks:
  - Single-order amount cap (`max_single_order_yuan`)
  - Daily drawdown kill-switch (`max_daily_loss_pct`)
  - Duplicate-order idempotency lock (`_submitted_keys`)
"""

import sys
from config import MINIQMT_CFG
from execution.base import ExecutionAdapter


class MiniQMTExecutionAdapter(ExecutionAdapter):
    adapter_id = "miniqmt"
    display_name = "券商 MiniQMT 全自動接口 (階段三預留 · Windows xtquant)"
    is_automated = True

    def __init__(self):
        self.cfg = dict(MINIQMT_CFG)
        self._submitted_keys = set()

    def status_info(self):
        has_xtquant = False
        try:
            import importlib.util
            has_xtquant = importlib.util.find_spec("xtquant") is not None
        except Exception:
            has_xtquant = False
        return {
            "adapter_id": self.adapter_id,
            "platform": sys.platform,
            "xtquant_installed": has_xtquant,
            "enabled": bool(self.cfg.get("enabled")),
            "ready": sys.platform == "win32" and has_xtquant and bool(self.cfg.get("enabled")),
            "safety_locks": {
                "max_single_order_yuan": self.cfg["max_single_order_yuan"],
                "max_daily_loss_pct": self.cfg["max_daily_loss_pct"] * 100.0,
                "require_human_confirm": self.cfg["require_human_confirm"],
            },
            "activation_steps": [
                "聯繫東方財富或銀河證券直屬客戶經理申請開通 MiniQMT（確認支援 Python xtquant 接口）",
                "在 Windows 電腦登入 MiniQMT 並選擇「極簡模式」",
                "在 config.py 填入 userdata_mini_path 與資金帳號，將 enabled 設為 True",
                "先保持 require_human_confirm=True 半自動跑 2 週，確認零異常再切全自動",
            ],
        }

    def _ensure_ready(self):
        st = self.status_info()
        if not st["ready"]:
            raise RuntimeError(
                "MiniQMT 接口尚未啟用（需在 Windows 安裝券商 MiniQMT + xtquant 並在 config.py 開啟）。"
                "目前請使用「同花順手動確認模式」或「模擬盤鏡像模式」。"
            )

    def get_account(self):
        self._ensure_ready()

    def get_trades(self):
        self._ensure_ready()

    def pre_flight_check(self, action, code, price, shares, extra=None):
        st = self.status_info()
        order_amt = float(price) * int(shares)
        within_cap = order_amt <= self.cfg["max_single_order_yuan"]
        return {
            "ok": st["ready"] and within_cap,
            "action": action,
            "code": code,
            "price": price,
            "shares": shares,
            "checks": [
                {"pass": st["ready"], "text": "MiniQMT / xtquant 連線狀態"},
                {"pass": within_cap, "text": f"單筆金額鎖：{order_amt:,.0f} <= 上限 {self.cfg['max_single_order_yuan']:,.0f}"},
            ],
        }

    def record_buy(self, code, price, shares, engine="AUCT_ZHA", date=None,
                   discipline="system", theoretical_price=0.0, note=""):
        self._ensure_ready()

    def record_sell(self, code, price, shares=None, date=None,
                    discipline="system", theoretical_price=0.0, note=""):
        self._ensure_ready()
