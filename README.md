# 道法量化平台 v1.0 (`daofalianghua`)

> **十九字心法總綱：先活下來，平時低回撤，龍頭主升猛吃。**  
> 一套面向 A 股個人投資者的 **「心法（道）× 規則（法）× 正規 5 層可擴展量化平台（器）」**——純 Python 標準庫（Mac / Windows 零第三方依賴、零外部 CDN、超省手機熱點流量），從小資金手動確認起步，架構原生支援未來多策略組合與券商 **MiniQMT (`xtquant`)** 無縫升級。

---

## 一、核心文檔（道與法）

- **《道：A 股情緒流心法總綱》**：[docs/dao_xinfa.md](docs/dao_xinfa.md)  
  以 92 科比為結構骨架 × 炒股養家為底層氣象台 × 一瞬流光為盤面辨神濾網 × 退學炒股為修心防線，凝練存量市場「板塊此消彼長」與去成本修心原則。
- **《法：09:25 競價雙王 v5.2（退學熔斷矛）× 盤中監控》**：[docs/fa_trading_system.md](docs/fa_trading_system.md)  
  養家極端熔斷（跌停 ≥35 或昨漲停溢價 ≥+8% 空倉）＋ 退學 12% 單級半倉防線 ＋ `09:25` 非漲停先手雙引擎（空間獨龍 `AUCT_SOLE` / 炸板強修復 `AUCT_ZHA` Rank #1）＋ 次日 `-6%` 核按鈕／`14:50` 不板清倉。

---

## 二、5 層正規量化架構（研究、風控、執行徹底解耦）

```text
daofalianghua/
├── run_platform.py              # 一鍵啟動本地 Web 量化控制台（預設 http://127.0.0.1:8520）
├── config.py                    # 統一配置（路徑解析、風控參數、MiniQMT 階段三配置位）
├── core/
│   ├── data_warehouse.py        # 第 1 層：本地 SQLite 行情倉、盤後復盤聚合、K 線結構、盤中雷達
│   ├── state_store.py           # 側車狀態庫：獨家 09:25 競價快照歸檔、自選結構位、模擬盤、復盤筆記
│   └── risk_math.py             # 第 3 層：量化體檢（勝率、盈虧比、期望值、半凱利、夏普 t 檢定、12% 防線）
├── strategies/
│   ├── base.py                  # 第 2 層：統一策略插件基類（預留階段二 ETF 防守盾等低相關策略）
│   └── spear_v52.py             # 策略 1：v5.2 退學熔斷矛（含 Refusal-First 淘汰理由顯性化與互動預演）
├── execution/
│   ├── base.py                  # 第 4 層：可插拔執行適配器基類
│   ├── manual_adapter.py        # 階段一：同花順手動確認模式（Dry-Run 預檢 + 人工排雷勾選 + 滑點審計）
│   ├── paper_adapter.py         # 並行軌：模擬盤鏡像帳本（Paper Trading）
│   └── miniqmt_adapter.py       # 階段三：Windows 券商 MiniQMT (xtquant) 預留接口與三重硬風控鎖
├── engine_v52/
│   ├── ashare_v52_live.py       # CLI 統一命令行工具（eod / auction / watch / close / account）
│   ├── live_spear_v52.py        # 增量同步引擎與 09:25 競價雙王實盤計算
│   └── intraday_monitor_92kobe.py # 盤中存量板塊此消彼長與持倉守護雷達
├── web/
│   ├── server.py                # 第 5 層：純標準庫多線程本地 HTTP JSON API 服務
│   └── static/                  # 零外部 CDN 暗黑量化工作台（Canvas 互動 K 線、情緒溫度計、預演滑桿）
└── docs/                        # 《道》心法與《法》系統規則文檔
```

---

## 三、快速啟動（Mac / Windows 通用）

### 1. 環境需求
- **Python 3.10+**（純標準庫運行，**無需 `pip install` 任何第三方套件**）。

### 2. 準備本地歷史行情庫（`market_cache.db`）
本倉庫不包含大容量 `.db` 行情文件與個人帳本（已在 `.gitignore` 中排除以保護隱私與控制倉庫體積）：
- 若你在另一台電腦（如 Mac）已同步好 `market_cache.db`，直接將該檔案拷貝至本專案下的 `data/market_cache.db` 即可秒開（無需重複下載歷史數據）。
- 若要自訂數據目錄，可設定環境變數：`DAOFALIANGHUA_DATA_DIR=/path/to/data`。

### 3. 啟動本地量化控制台（Web UI）
```bash
python3 run_platform.py --open
```
打開瀏覽器訪問：**http://127.0.0.1:8520**

- **01 盤後復盤**：20 日情緒溫度計、大盤廣度與量能、存量板塊「此消彼長」、連板天梯與每日催化筆記。
- **02 `09:25` 盤前作戰室**：互動開盤價預演滑桿、`09:25` 實時一鍵刷競價（`< 2 KB`）、Refusal-First 明確淘汰理由、防雷預檢確認彈窗（成交後自動更新帳本與 `12%` 退學防線，並自動沉澱每日競價快照）。
- **03 K 線結構 & 自選追蹤**：高分互動 Canvas 日 K 線、MA5/20/60、漲停/炸板標記、明日 `09:25` 金色觸發區間帶、自訂成本／壓力／支撐線。
- **04 盤中一鍵雷達**：按需手動刷新（`~55 KB`，默認不自動輪詢以節省流量），專盯總量、昨日漲停回饋、板塊此消彼長與持倉離場警報，嚴格不發盤中追板建議。
- **05 實盤帳本 & 量化體檢**：實盤／模擬盤雙軌切換、統計體檢對比 4 年基準、系統執行 vs 違規操作分帳審計。

### 4. 純終端 CLI 模式（可選）
```bash
python3 engine_v52/ashare_v52_live.py eod --news "消費旅遊,電力"
python3 engine_v52/ashare_v52_live.py auction
python3 engine_v52/ashare_v52_live.py watch --interval 60 --notify
```

---

## 四、演進路線（Stage 1 → Stage 3）

1. **階段一（當前）**：小資金實盤（`ManualAdapter`）＋ 模擬盤鏡像（`PaperAdapter`），沉澱獨家 `09:25` 競價快照庫與真實滑點紀錄。
2. **階段二（多策略組合）**：在 `strategies/` 下新增低相關防守策略（如場內 ETF 動量輪動盾），與 `v5.2` 進攻矛互補，進一步壓低組合最大回撤。
3. **階段三（合規全自動）**：待資金達券商門檻並通過客戶經理開通 **MiniQMT (`xtquant`)** 後，在 Windows 上啟用 `execution/miniqmt_adapter.py` 即可無縫切換（策略、風控、Web 控制台無需重寫）。

---

> **風險提示**：本專案僅供個人量化研究、歷史復盤與紀律管理使用，不構成任何投資建議。市場有風險，交易須獨立決策並嚴格遵守風控紀律。
