#!/usr/bin/env python3
"""
《道法量化平台 v1.0》統一啟動入口
用法：
  python3 run_platform.py                # 預設監聽 http://127.0.0.1:8520
  python3 run_platform.py --port 8520 --open
"""

import argparse
import os
import sys
import threading
import time
import webbrowser

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from config import SERVER_HOST, SERVER_PORT  # noqa: E402
from web.server import start_server  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description="《道法量化平台 v1.0》本地復盤與盤前作戰台")
    parser.add_argument("--host", default=SERVER_HOST)
    parser.add_argument("--port", type=int, default=SERVER_PORT)
    parser.add_argument("--open", action="store_true", help="啟動後自動打開系統預設瀏覽器")
    args = parser.parse_args()

    if args.open:
        def _open():
            time.sleep(0.8)
            webbrowser.open(f"http://{args.host}:{args.port}")
        threading.Thread(target=_open, daemon=True).start()

    start_server(host=args.host, port=args.port)


if __name__ == "__main__":
    main()
