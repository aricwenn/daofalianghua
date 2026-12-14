#!/usr/bin/env python3
"""
Layer 4: Pluggable Execution Adapter ABC (`execution/base.py`)
Clean separation between strategy signals and actual order execution:
  - ManualExecutionAdapter (Stage 1: 20k RMB on Tonghuashun with ThsFund-style pre-flight check)
  - PaperExecutionAdapter  (Stage 1-2: shadow automated paper ledger)
  - MiniQMTExecutionAdapter (Stage 3: Windows xtquant broker integration)
"""

from abc import ABC, abstractmethod


class ExecutionAdapter(ABC):
    adapter_id = "base"
    display_name = "Base Adapter"
    is_automated = False

    @abstractmethod
    def get_account(self):
        raise NotImplementedError

    @abstractmethod
    def get_trades(self):
        raise NotImplementedError

    @abstractmethod
    def pre_flight_check(self, action, code, price, shares, extra=None):
        """ThsFund-Skill style Read & Dry-Run pre-flight validation before execution."""
        raise NotImplementedError

    @abstractmethod
    def record_buy(self, code, price, shares, engine="AUCT_ZHA", date=None,
                   discipline="system", theoretical_price=0.0, note=""):
        raise NotImplementedError

    @abstractmethod
    def record_sell(self, code, price, shares=None, date=None,
                    discipline="system", theoretical_price=0.0, note=""):
        raise NotImplementedError
