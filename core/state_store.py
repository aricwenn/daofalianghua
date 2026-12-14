#!/usr/bin/env python3
"""
Sidecar SQLite State Store (`quant_platform/state/quant_state.db`):
  - watchlist: user custom holdings / tracked stocks (managed via UI, never committed to Git)
  - auction_snapshots: proprietary 09:25 auction history captured every trading morning!
  - daily_notes: user news catalysts & post-market reflections
  - paper_account & paper_trades: shadow Paper Trading track for testing strategies & slippage
  - discipline_log: tracks "system" vs "violation" execution discipline & real slippage
"""

import json
import os
import sqlite3
import time

from config import STATE_DB_PATH, STATE_DIR


def _connect():
    os.makedirs(STATE_DIR, exist_ok=True)
    conn = sqlite3.connect(STATE_DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    return conn


def init_state_db():
    conn = _connect()
    cur = conn.cursor()
    cur.executescript(
        """
        CREATE TABLE IF NOT EXISTS watchlist (
            code TEXT PRIMARY KEY,
            name TEXT NOT NULL DEFAULT '',
            cost_price REAL DEFAULT 0.0,
            shares INTEGER DEFAULT 0,
            res_price REAL DEFAULT 0.0,
            sup_price REAL DEFAULT 0.0,
            tag TEXT DEFAULT '自選觀察',
            note TEXT DEFAULT '',
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS auction_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            trade_date TEXT NOT NULL,
            captured_at TEXT NOT NULL,
            code TEXT NOT NULL,
            name TEXT NOT NULL,
            engine TEXT NOT NULL,
            prev_close REAL NOT NULL,
            open_price REAL NOT NULL,
            open_ret REAL NOT NULL,
            zt_price REAL NOT NULL,
            trig_lo REAL NOT NULL,
            trig_hi REAL NOT NULL,
            decision TEXT NOT NULL,
            reason TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT 'live',
            UNIQUE(trade_date, code, engine, source)
        );

        CREATE TABLE IF NOT EXISTS daily_notes (
            trade_date TEXT PRIMARY KEY,
            catalysts_json TEXT NOT NULL DEFAULT '[]',
            review_note TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS paper_state (
            key TEXT PRIMARY KEY,
            value_json TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS paper_trades (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date TEXT NOT NULL,
            action TEXT NOT NULL,
            code TEXT NOT NULL,
            name TEXT NOT NULL,
            engine TEXT NOT NULL,
            price REAL NOT NULL,
            shares INTEGER NOT NULL,
            amount REAL NOT NULL,
            fee REAL NOT NULL,
            net_ret_pct REAL DEFAULT 0.0,
            pnl REAL DEFAULT 0.0,
            discipline TEXT NOT NULL DEFAULT 'system',
            theoretical_price REAL DEFAULT 0.0,
            note TEXT DEFAULT '',
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS trade_meta (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date TEXT NOT NULL,
            action TEXT NOT NULL,
            code TEXT NOT NULL,
            discipline TEXT NOT NULL DEFAULT 'system',
            theoretical_price REAL DEFAULT 0.0,
            actual_price REAL DEFAULT 0.0,
            slip_bps REAL DEFAULT 0.0,
            note TEXT DEFAULT '',
            created_at TEXT NOT NULL
        );
        """
    )

    now = time.strftime("%Y-%m-%d %H:%M:%S")

    # Initialize Paper Account (20,000 RMB mirror) if missing
    p_row = cur.execute("SELECT value_json FROM paper_state WHERE key='account'").fetchone()
    if not p_row:
        paper_acc = {
            "strategy": "模擬盤鏡像 · 退學熔斷矛 v5.2",
            "init_cap": 20000.0,
            "cash": 20000.0,
            "peak_eq": 20000.0,
            "buy_comm_rate": 0.0002,
            "sell_comm_rate": 0.0002,
            "stamp_rate": 0.0005,
            "min_comm": 5.0,
            "positions": [],
            "updated_at": now,
        }
        cur.execute(
            "INSERT INTO paper_state(key, value_json, updated_at) VALUES (?, ?, ?)",
            ("account", json.dumps(paper_acc, ensure_ascii=False), now),
        )

    conn.commit()
    conn.close()


# ---- Watchlist CRUD ----

def list_watchlist():
    init_state_db()
    conn = _connect()
    rows = conn.execute("SELECT * FROM watchlist ORDER BY tag DESC, updated_at DESC").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_watchlist_item(code):
    init_state_db()
    conn = _connect()
    row = conn.execute("SELECT * FROM watchlist WHERE code=?", (code,)).fetchone()
    conn.close()
    return dict(row) if row else None


def upsert_watchlist(code, name="", cost_price=0.0, shares=0, res_price=0.0, sup_price=0.0, tag="自選觀察", note=""):
    init_state_db()
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    conn = _connect()
    conn.execute(
        """
        INSERT INTO watchlist (code, name, cost_price, shares, res_price, sup_price, tag, note, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(code) DO UPDATE SET
            name=CASE WHEN excluded.name != '' THEN excluded.name ELSE watchlist.name END,
            cost_price=excluded.cost_price,
            shares=excluded.shares,
            res_price=excluded.res_price,
            sup_price=excluded.sup_price,
            tag=excluded.tag,
            note=excluded.note,
            updated_at=excluded.updated_at
        """,
        (code.strip(), name.strip(), float(cost_price or 0), int(shares or 0),
         float(res_price or 0), float(sup_price or 0), tag.strip() or "自選觀察", note.strip(), now),
    )
    conn.commit()
    conn.close()
    return get_watchlist_item(code.strip())


def delete_watchlist(code):
    init_state_db()
    conn = _connect()
    conn.execute("DELETE FROM watchlist WHERE code=?", (code.strip(),))
    conn.commit()
    conn.close()


# ---- Auction Snapshots (Proprietary Historical 09:25 Dataset!) ----

def save_auction_snapshots(trade_date, rows, source="live"):
    if not rows:
        return 0
    init_state_db()
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    conn = _connect()
    saved = 0
    for r in rows:
        conn.execute(
            """
            INSERT OR REPLACE INTO auction_snapshots
            (trade_date, captured_at, code, name, engine, prev_close, open_price, open_ret,
             zt_price, trig_lo, trig_hi, decision, reason, source)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                trade_date,
                now,
                r["code"],
                r["name"],
                r["engine"],
                float(r["prev_close"]),
                float(r["open_price"]),
                float(r["open_ret"]),
                float(r["zt_price"]),
                float(r["trig_lo"]),
                float(r["trig_hi"]),
                r["decision"],
                r["reason"],
                source,
            ),
        )
        saved += 1
    conn.commit()
    conn.close()
    return saved


def get_auction_snapshot_stats(limit=30):
    init_state_db()
    conn = _connect()
    total = conn.execute("SELECT COUNT(*) FROM auction_snapshots WHERE source='live'").fetchone()[0]
    days = conn.execute("SELECT COUNT(DISTINCT trade_date) FROM auction_snapshots WHERE source='live'").fetchone()[0]
    recent = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM auction_snapshots ORDER BY trade_date DESC, id DESC LIMIT ?", (limit,)
        ).fetchall()
    ]
    conn.close()
    return {"total_live_rows": total, "live_days": days, "recent": recent}


# ---- Daily Catalysts & Review Notes ----

def get_daily_note(trade_date):
    init_state_db()
    conn = _connect()
    row = conn.execute("SELECT * FROM daily_notes WHERE trade_date=?", (trade_date,)).fetchone()
    conn.close()
    if not row:
        return {"trade_date": trade_date, "catalysts": [], "review_note": "", "updated_at": ""}
    d = dict(row)
    try:
        cats = json.loads(d["catalysts_json"] or "[]")
    except Exception:
        cats = []
    return {
        "trade_date": d["trade_date"],
        "catalysts": cats,
        "review_note": d["review_note"],
        "updated_at": d["updated_at"],
    }


def save_daily_note(trade_date, catalysts, review_note):
    init_state_db()
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    clean_cats = [c.strip() for c in catalysts if c and c.strip()]
    conn = _connect()
    conn.execute(
        """
        INSERT INTO daily_notes (trade_date, catalysts_json, review_note, updated_at)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(trade_date) DO UPDATE SET
            catalysts_json=excluded.catalysts_json,
            review_note=excluded.review_note,
            updated_at=excluded.updated_at
        """,
        (trade_date, json.dumps(clean_cats, ensure_ascii=False), review_note or "", now),
    )
    conn.commit()
    conn.close()
    return get_daily_note(trade_date)


# ---- Paper Account & Trades ----

def load_paper_account():
    init_state_db()
    conn = _connect()
    row = conn.execute("SELECT value_json FROM paper_state WHERE key='account'").fetchone()
    conn.close()
    return json.loads(row["value_json"])


def save_paper_account(acc):
    init_state_db()
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    acc["updated_at"] = now
    conn = _connect()
    conn.execute(
        "INSERT OR REPLACE INTO paper_state(key, value_json, updated_at) VALUES ('account', ?, ?)",
        (json.dumps(acc, ensure_ascii=False), now),
    )
    conn.commit()
    conn.close()


def append_paper_trade(row):
    init_state_db()
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    conn = _connect()
    conn.execute(
        """
        INSERT INTO paper_trades
        (date, action, code, name, engine, price, shares, amount, fee, net_ret_pct, pnl,
         discipline, theoretical_price, note, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            row["date"], row["action"], row["code"], row["name"], row.get("engine", "AUCT_ZHA"),
            float(row["price"]), int(row["shares"]), float(row["amount"]), float(row["fee"]),
            float(row.get("net_ret_pct", 0.0) or 0.0), float(row.get("pnl", 0.0) or 0.0),
            row.get("discipline", "system"), float(row.get("theoretical_price", 0.0) or 0.0),
            row.get("note", ""), now,
        ),
    )
    conn.commit()
    conn.close()


def list_paper_trades(limit=200):
    init_state_db()
    conn = _connect()
    rows = [
        dict(r)
        for r in conn.execute("SELECT * FROM paper_trades ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    ]
    conn.close()
    return rows


# ---- Live Trade Discipline & Slippage Meta ----

def log_trade_meta(date, action, code, discipline="system", theoretical_price=0.0, actual_price=0.0, note=""):
    init_state_db()
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    slip_bps = 0.0
    if theoretical_price and theoretical_price > 0 and actual_price and actual_price > 0:
        if action.upper() == "BUY":
            slip_bps = (actual_price / theoretical_price - 1.0) * 10000.0
        else:
            slip_bps = (theoretical_price / actual_price - 1.0) * 10000.0
    conn = _connect()
    conn.execute(
        """
        INSERT INTO trade_meta
        (date, action, code, discipline, theoretical_price, actual_price, slip_bps, note, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (date, action.upper(), code, discipline, float(theoretical_price or 0),
         float(actual_price or 0), round(slip_bps, 2), note or "", now),
    )
    conn.commit()
    conn.close()


def list_trade_meta():
    init_state_db()
    conn = _connect()
    rows = [dict(r) for r in conn.execute("SELECT * FROM trade_meta ORDER BY id ASC").fetchall()]
    conn.close()
    return rows
