#!/usr/bin/env python3
"""
Layer 5: Local Quant Workbench HTTP Server (`web/server.py`)
Pure Python stdlib ThreadingHTTPServer (zero pip deps, zero external CDN).
Tracks exact session network traffic in KB so mobile hotspot users always know exact cost.
"""

import json
import mimetypes
import os
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from config import SERVER_HOST, SERVER_PORT
from core import data_warehouse as dw
from core import risk_math
from core import state_store
from execution import ManualExecutionAdapter, MiniQMTExecutionAdapter, PaperExecutionAdapter
from strategies import REGISTERED_STRATEGIES, SpearV52Strategy

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")

SESSION_LOCK = threading.Lock()
SESSION_STATS = {"wire_kb": 0.0, "started_at": time.strftime("%Y-%m-%d %H:%M:%S")}

STRATEGY_V52 = SpearV52Strategy()
ADAPTER_MANUAL = ManualExecutionAdapter()
ADAPTER_PAPER = PaperExecutionAdapter()
ADAPTER_MINIQMT = MiniQMTExecutionAdapter()


def _add_session_kb(kb):
    with SESSION_LOCK:
        SESSION_STATS["wire_kb"] = round(SESSION_STATS["wire_kb"] + float(kb or 0.0), 2)
        return SESSION_STATS["wire_kb"]


def _get_adapter(mode):
    return ADAPTER_PAPER if str(mode or "manual").lower() == "paper" else ADAPTER_MANUAL


def _enrich_watchlist():
    wl = state_store.list_watchlist()
    enriched = []
    for item in wl:
        k = dw.get_stock_kline(item["code"], limit=5)
        latest = (k or {}).get("latest") or {}
        meta = (k or {}).get("meta") or {}
        close = float(latest.get("close") or 0.0)
        cost = float(item.get("cost_price") or 0.0)
        pnl_pct = round((close / cost - 1.0) * 100.0, 2) if (cost > 0 and close > 0) else None
        enriched.append({
            **item,
            "name": item["name"] or meta.get("name", item["code"]),
            "ind": meta.get("ind", "未知"),
            "close": close,
            "cret": latest.get("cret", 0.0),
            "ma5": latest.get("ma5"),
            "ma20": latest.get("ma20"),
            "ma60": latest.get("ma60"),
            "pnl_pct": pnl_pct,
        })
    return enriched


def _build_account_bundle(mode="manual"):
    adapter = _get_adapter(mode)
    acc = adapter.get_account()
    trades = adapter.get_trades()
    meta_rows = state_store.list_trade_meta() if mode == "manual" else []
    health = risk_math.evaluate_account_health(acc, trades, meta_rows=meta_rows)
    return {
        "mode": mode,
        "adapter_name": adapter.display_name,
        "account": acc,
        "trades": trades,
        "health": health,
    }


def _build_bootstrap():
    state_store.init_state_db()
    eod = dw.get_eod_dashboard()
    live_bundle = _build_account_bundle("manual")
    paper_bundle = _build_account_bundle("paper")
    plan = eod["plan"]
    # Baseline preview evaluation (using yesterday close prices, 0 KB network)
    auction_preview = STRATEGY_V52.evaluate_auction(plan, live_bundle["account"], quotes={}, mode="preview")
    strategies_info = [
        {k: v for k, v in s.items() if k != "cls"} for s in REGISTERED_STRATEGIES
    ]
    return {
        "eod": eod,
        "auction_preview": auction_preview,
        "account_live": live_bundle,
        "account_paper": paper_bundle,
        "watchlist": _enrich_watchlist(),
        "benchmark_curve": risk_math.load_4y_benchmark_curve(),
        "snapshot_stats": state_store.get_auction_snapshot_stats(limit=25),
        "platform_info": {
            "strategies": strategies_info,
            "adapters": [
                {"id": "manual", "name": ADAPTER_MANUAL.display_name, "status": "ACTIVE"},
                {"id": "paper", "name": ADAPTER_PAPER.display_name, "status": "READY"},
                {"id": "miniqmt", "name": ADAPTER_MINIQMT.display_name, "status": "STAGE3_RESERVED", "detail": ADAPTER_MINIQMT.status_info()},
            ],
            "session_wire_kb": SESSION_STATS["wire_kb"],
            "started_at": SESSION_STATS["started_at"],
        },
    }


class QuantHTTPHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        # Quiet clean access logging
        pass

    def _send_json(self, payload, status=200):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, rel_path):
        safe = os.path.normpath(rel_path).lstrip("/")
        full = os.path.join(STATIC_DIR, safe)
        if not os.path.abspath(full).startswith(os.path.abspath(STATIC_DIR)) or not os.path.isfile(full):
            self.send_error(404, "Not Found")
            return
        ctype, _ = mimetypes.guess_type(full)
        if not ctype:
            ctype = "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype += "; charset=utf-8"
        with open(full, "rb") as f:
            data = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def _read_json_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        try:
            if path == "/" or path == "/index.html":
                self._send_file("index.html")
            elif path.startswith("/static/"):
                self._send_file(path[len("/static/"):])
            elif path == "/api/bootstrap":
                self._send_json({"ok": True, "data": _build_bootstrap()})
            elif path == "/api/kline":
                code = (qs.get("code") or [""])[0].strip()
                res = dw.get_stock_kline(code, limit=95)
                if not res:
                    self._send_json({"ok": False, "error": f"找不到股票代碼 {code}"}, status=404)
                else:
                    self._send_json({"ok": True, "data": res})
            elif path == "/api/quote":
                code = (qs.get("code") or [""])[0].strip()
                qmap, kb = dw.fetch_live_quotes([code])
                total_kb = _add_session_kb(kb)
                self._send_json({"ok": True, "data": {"quote": qmap.get(code), "wire_kb": kb, "session_wire_kb": total_kb}})
            elif path == "/api/search":
                q = (qs.get("q") or [""])[0]
                self._send_json({"ok": True, "data": dw.search_stocks(q, limit=15)})
            elif path == "/api/monitor/minute":
                code = (qs.get("code") or [""])[0].strip()
                res = dw.fetch_minute_tape(code)
                res["session_wire_kb"] = _add_session_kb(res["wire_kb"])
                self._send_json({"ok": True, "data": res})
            elif path == "/api/health":
                self._send_json({"ok": True, "status": "running", "port": SERVER_PORT})
            else:
                self.send_error(404, "Not Found")
        except Exception as e:
            self._send_json({"ok": False, "error": str(e)}, status=500)

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        try:
            body = self._read_json_body()

            if path == "/api/eod/sync":
                res = dw.sync_eod_online(force=bool(body.get("force")), news=body.get("news", ""))
                total_kb = _add_session_kb(res["wire_kb"])
                eod = dw.get_eod_dashboard()
                acc = ADAPTER_MANUAL.get_account()
                auction_preview = STRATEGY_V52.evaluate_auction(eod["plan"], acc, quotes={}, mode="preview")
                self._send_json({
                    "ok": True,
                    "data": {
                        "sync": res,
                        "eod": eod,
                        "auction_preview": auction_preview,
                        "session_wire_kb": total_kb,
                    },
                })

            elif path == "/api/notes/save":
                trade_date = body.get("trade_date") or dw.get_latest_db_date()
                catalysts = body.get("catalysts") or []
                if isinstance(catalysts, str):
                    catalysts = [x.strip() for x in catalysts.replace("，", ",").split(",") if x.strip()]
                note = state_store.save_daily_note(trade_date, catalysts, body.get("review_note", ""))
                self._send_json({"ok": True, "data": note})

            elif path == "/api/auction/simulate":
                mode = body.get("account_mode", "manual")
                prices = body.get("prices") or {}
                plan = dw.load_next_day_plan(refresh_if_stale=False)
                acc = _get_adapter(mode).get_account()
                res = STRATEGY_V52.evaluate_auction(plan, acc, quotes={}, manual_prices=prices, mode="simulate")
                self._send_json({"ok": True, "data": res})

            elif path == "/api/auction/live":
                mode = body.get("account_mode", "manual")
                plan = dw.load_next_day_plan(refresh_if_stale=False)
                acc = _get_adapter(mode).get_account()
                codes = [p["code"] for p in acc.get("positions", [])]
                codes += [c["code"] for c in plan.get("sole_cands", [])]
                codes += [c["code"] for c in plan.get("zha_cands", [])]
                quotes, kb = dw.fetch_live_quotes(sorted(set(codes)))
                total_kb = _add_session_kb(kb)
                res = STRATEGY_V52.evaluate_auction(plan, acc, quotes=quotes, mode="live")

                # Persist proprietary 09:25 auction snapshot into quant_state.db!
                all_rows = res["sole_results"] + res["zha_results"]
                snap_date = next(
                    (q.get("date") for q in quotes.values() if q.get("date")),
                    time.strftime("%Y-%m-%d"),
                )
                src = "live" if res["is_live_new_day"] else "preview"
                saved = state_store.save_auction_snapshots(snap_date, all_rows, source=src)
                res["wire_kb"] = kb
                res["session_wire_kb"] = total_kb
                res["snapshots_saved"] = saved
                res["snapshot_stats"] = state_store.get_auction_snapshot_stats(limit=25)
                self._send_json({"ok": True, "data": res})

            elif path == "/api/radar/live":
                mode = body.get("account_mode", "manual")
                acc = _get_adapter(mode).get_account()
                res = dw.fetch_live_radar(acc)
                res["session_wire_kb"] = _add_session_kb(res["wire_kb"])
                self._send_json({"ok": True, "data": res})

            elif path == "/api/monitor/tick":
                mode = body.get("account_mode", "manual")
                acc = _get_adapter(mode).get_account()
                wl = state_store.list_watchlist()
                res = dw.fetch_fast_monitor_tick(acc, watchlist=wl)
                res["session_wire_kb"] = _add_session_kb(res["wire_kb"])
                self._send_json({"ok": True, "data": res})

            elif path == "/api/watchlist/upsert":
                code = str(body.get("code", "")).strip()
                if not code:
                    raise ValueError("請輸入股票代碼")
                k = dw.get_stock_kline(code, limit=2)
                name = body.get("name") or ((k or {}).get("meta") or {}).get("name", "")
                state_store.upsert_watchlist(
                    code=code, name=name,
                    cost_price=body.get("cost_price", 0),
                    shares=body.get("shares", 0),
                    res_price=body.get("res_price", 0),
                    sup_price=body.get("sup_price", 0),
                    tag=body.get("tag", "自選觀察"),
                    note=body.get("note", ""),
                )
                self._send_json({"ok": True, "data": _enrich_watchlist()})

            elif path == "/api/watchlist/delete":
                state_store.delete_watchlist(str(body.get("code", "")).strip())
                self._send_json({"ok": True, "data": _enrich_watchlist()})

            elif path == "/api/order/preflight":
                adapter = _get_adapter(body.get("account_mode", "manual"))
                res = adapter.pre_flight_check(
                    action=body.get("action", "BUY"),
                    code=str(body.get("code", "")).strip(),
                    price=float(body.get("price") or 0),
                    shares=int(body.get("shares") or 0),
                )
                self._send_json({"ok": True, "data": res})

            elif path == "/api/order/execute":
                mode = body.get("account_mode", "manual")
                adapter = _get_adapter(mode)
                action = str(body.get("action", "BUY")).upper()
                code = str(body.get("code", "")).strip()
                price = float(body.get("price") or 0)
                shares = int(body.get("shares") or 0)
                if action == "BUY":
                    adapter.record_buy(
                        code=code, price=price, shares=shares,
                        engine=body.get("engine", "AUCT_ZHA"),
                        date=body.get("date") or None,
                        discipline=body.get("discipline", "system"),
                        theoretical_price=float(body.get("theoretical_price") or 0),
                        note=body.get("note", ""),
                    )
                else:
                    adapter.record_sell(
                        code=code, price=price, shares=shares or None,
                        date=body.get("date") or None,
                        discipline=body.get("discipline", "system"),
                        theoretical_price=float(body.get("theoretical_price") or 0),
                        note=body.get("note", ""),
                    )
                self._send_json({
                    "ok": True,
                    "data": {
                        "account_live": _build_account_bundle("manual"),
                        "account_paper": _build_account_bundle("paper"),
                    },
                })

            elif path == "/api/account/sync":
                mode = body.get("account_mode", "manual")
                if mode == "paper" and body.get("reset"):
                    ADAPTER_PAPER.reset_paper(cash=float(body.get("cash") or 20000.0))
                else:
                    ADAPTER_MANUAL.sync_account(
                        cash=body.get("cash"),
                        peak_eq=body.get("peak_eq"),
                        init_cap=body.get("init_cap"),
                    )
                self._send_json({
                    "ok": True,
                    "data": {
                        "account_live": _build_account_bundle("manual"),
                        "account_paper": _build_account_bundle("paper"),
                    },
                })

            else:
                self._send_json({"ok": False, "error": f"Unknown API endpoint: {path}"}, status=404)
        except Exception as e:
            self._send_json({"ok": False, "error": str(e)}, status=400)


def start_server(host=SERVER_HOST, port=SERVER_PORT):
    state_store.init_state_db()
    server = ThreadingHTTPServer((host, port), QuantHTTPHandler)
    print("=" * 72)
    print(f"  《道法量化平台 v1.0 · 本地復盤與盤前作戰台》已啟動")
    print(f"  瀏覽器打開：http://{host}:{port}")
    print(f"  按 Ctrl+C 安全關閉（純本地運行，點擊按鈕才聯網，零背景偷跑流量）")
    print("=" * 72, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已安全停止量化平台服務。")
    finally:
        server.server_close()
