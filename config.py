#!/usr/bin/env python3
"""
《道法量化平台 · 統一配置》
Layer 0: Single source of truth for paths, ports, strategy params, and broker adapter mode.
Cross-platform (Mac / Windows) & self-contained when cloned from GitHub.
"""

import os

PLATFORM_DIR = os.path.dirname(os.path.abspath(__file__))
SCRATCH_ROOT = os.path.dirname(PLATFORM_DIR)

# Self-contained v5.2 strategy & intraday radar engine bundled inside this repository
ENGINE_DIR = os.path.join(PLATFORM_DIR, "engine_v52")

# Smart DATA_DIR resolution:
#   1. Explicit env override DAOFALIANGHUA_DATA_DIR
#   2. Local repo `./data/market_cache.db` (standard for fresh Mac/Windows clones)
#   3. Sibling `../ashare_youzi_system/data/market_cache.db` (reuses existing local 4Y DB without duplicating 904 MB)
_local_data_dir = os.path.join(PLATFORM_DIR, "data")
_sibling_data_dir = os.path.join(SCRATCH_ROOT, "ashare_youzi_system", "data")
if os.environ.get("DAOFALIANGHUA_DATA_DIR"):
    DATA_DIR = os.environ["DAOFALIANGHUA_DATA_DIR"]
elif os.path.exists(os.path.join(_local_data_dir, "market_cache.db")):
    DATA_DIR = _local_data_dir
elif os.path.exists(os.path.join(_sibling_data_dir, "market_cache.db")):
    DATA_DIR = _sibling_data_dir
else:
    DATA_DIR = _local_data_dir
    os.makedirs(DATA_DIR, exist_ok=True)

# Propagate resolved DATA_DIR to bundled engine_v52 modules
os.environ.setdefault("DAOFALIANGHUA_DATA_DIR", DATA_DIR)

MARKET_DB_PATH = os.path.join(DATA_DIR, "market_cache.db")
LIVE_ACCOUNT_PATH = os.path.join(DATA_DIR, "live_account.json")
LIVE_JOURNAL_PATH = os.path.join(DATA_DIR, "trade_journal.csv")
NEXT_DAY_PLAN_PATH = os.path.join(DATA_DIR, "next_day_plan.json")
INTRADAY_CONTEXT_PATH = os.path.join(DATA_DIR, "intraday_context.json")
BENCHMARK_CURVES_PATH = os.path.join(DATA_DIR, "curves_clean_3gears.json")

# Sidecar state directory for Quant Platform specific tables (auction history DB, watchlist, notes, paper ledger)
STATE_DIR = os.path.join(PLATFORM_DIR, "state")
STATE_DB_PATH = os.path.join(STATE_DIR, "quant_state.db")

# Web Workbench server defaults
SERVER_HOST = "127.0.0.1"
SERVER_PORT = 8520

# Execution mode: "manual" (Stage 1) | "paper" (Shadow Sim) | "miniqmt" (Stage 3 Windows xtquant)
DEFAULT_EXECUTION_MODE = "manual"

# MiniQMT Stage-3 placeholder settings (activated when capital reaches broker threshold)
MINIQMT_CFG = {
    "enabled": False,
    "userdata_mini_path": r"C:\QMT\userdata_mini",
    "account_id": "",
    "session_id": 123456,
    "max_single_order_yuan": 20000.0,
    "max_daily_loss_pct": 0.06,
    "require_human_confirm": True,
}

# Verified 4-year out-of-sample benchmark for v5.2 退學熔斷矛
V52_BENCHMARK_4Y = {
    "name": "退學熔斷矛 v5.2 (4年基準 2022–2026)",
    "total_ret_pct": 3284.5,
    "cagr_pct": 144.1,
    "max_dd_pct": -38.0,
    "sharpe": 2.23,
    "calmar": 3.79,
    "win_rate_pct": 54.4,
    "payoff_ratio": 1.62,
    "avg_buy_day_cushion_pct": 0.83,
}
