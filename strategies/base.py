#!/usr/bin/env python3
"""
Layer 2: Abstract Strategy Base Class (`strategies/base.py`)
Every future strategy (e.g. ETF Momentum Shield, Mean-Reversion Alpha) implements this exact interface
so the Web Workbench, Backtest Lab, and Execution Adapters work identically across all strategies.
"""

from abc import ABC, abstractmethod


class BaseStrategy(ABC):
    strategy_id = "base"
    display_name = "Base Strategy"
    role = "generic"

    @abstractmethod
    def evaluate_auction(self, plan, account, quotes, manual_prices=None, mode="live"):
        """
        Evaluate 09:25 auction triggers and holdings exit rules.
        Must return a Refusal-First structured decision payload explaining BOTH buys AND refusals.
        """
        raise NotImplementedError
