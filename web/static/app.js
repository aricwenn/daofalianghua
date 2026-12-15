/* 《道法量化平台 v1.0 · 前端交互引擎》 — 零外部依賴，純原生 JS + High-DPI Canvas */

const STATE = {
  bootstrap: null,
  accountMode: 'manual', // 'manual' | 'paper'
  activeTab: 'eod',
  auctionData: null,
  whatIfPrices: {},
  simTimer: null,
  currentKline: null,
  currentCode: '000001',
  klineHoverIdx: -1,
  radarTimer: null,
  monitorRunning: false,
  monitorTickTimer: null,
  monitorSectorTimer: null,
  monitorMinuteTimer: null,
  tickInFlight: false,
  radarInFlight: false,
  minuteInFlight: false,
  prevPrices: {},
  waterHistory: [],
  lastTickData: null,
  minuteCode: '',
  minuteData: null,
  seenAlertKeys: new Set(),
  curveView: 'bench', // 'bench' | 'live'
  searchTimer: null,
};

// ---------------- UTILS ----------------

function fmtAmt(v) {
  const n = Number(v || 0);
  if (Math.abs(n) >= 1e8) return (n / 1e8).toFixed(2) + '億';
  if (Math.abs(n) >= 1e4) return (n / 1e4).toFixed(0) + '萬';
  return n.toFixed(0);
}

function fmtPct(v, digits = 2) {
  const n = Number(v || 0);
  return (n > 0 ? '+' : '') + n.toFixed(digits) + '%';
}

function fmtMoney(v) {
  return Number(v || 0).toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function retCls(v) {
  const n = Number(v || 0);
  if (n > 0.001) return 'up';
  if (n < -0.001) return 'dn';
  return '';
}

function esc(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function showToast(msg, ms = 3200) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.classList.remove('hidden');
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.add('hidden'), ms);
}

async function apiGet(url) {
  const r = await fetch(url, { cache: 'no-store' });
  const j = await r.json();
  if (!j.ok) throw new Error(j.error || '請求失敗');
  return j.data;
}

async function apiPost(url, payload) {
  const r = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload || {}),
  });
  const j = await r.json();
  if (!j.ok) throw new Error(j.error || '提交失敗');
  return j.data;
}

function updateWireKb(kb) {
  if (kb != null) {
    document.getElementById('wire-kb').textContent = `${Number(kb).toFixed(1)} KB`;
  }
}

function activeAccountBundle() {
  if (!STATE.bootstrap) return null;
  return STATE.accountMode === 'paper' ? STATE.bootstrap.account_paper : STATE.bootstrap.account_live;
}

// ---------------- CLOCK & SESSION PULSE ----------------

function updateClockAndSession() {
  const now = new Date();
  const hh = String(now.getHours()).padStart(2, '0');
  const mm = String(now.getMinutes()).padStart(2, '0');
  const ss = String(now.getSeconds()).padStart(2, '0');
  document.getElementById('live-clock').textContent = `${hh}:${mm}:${ss}`;

  const day = now.getDay();
  const mins = now.getHours() * 60 + now.getMinutes();
  let phase = '盤後復盤時段 · 檢視情緒週期與明日預演';
  if (day === 0 || day === 6) {
    phase = '週末休市 · 適合系統復盤與策略研究';
  } else if (mins >= 555 && mins < 565) {
    phase = '09:15–09:25 集合競價觀察（等待 09:25:05 鎖定開盤價）';
  } else if (mins >= 565 && mins < 570) {
    phase = '★ 09:25–09:30 黃金決策窗口！立即點擊「09:25 刷競價」';
  } else if ((mins >= 570 && mins <= 690) || (mins >= 780 && mins < 884)) {
    phase = '盤中交易時段 · 嚴禁追漲停打板，僅用雷達守護持倉';
  } else if (mins >= 884 && mins <= 895) {
    phase = '★ 14:44–14:55 尾盤決策窗口！檢核持倉封死漲停續抱，不板清倉';
  } else if (mins > 895 && mins < 905) {
    phase = '15:00 收盤撮合 · 15:05 後點擊「盤後同步 EOD」';
  }
  document.getElementById('session-phase-text').textContent = phase;
}

// ---------------- NAVIGATION & ACCOUNT MODE ----------------

function switchTab(tab) {
  STATE.activeTab = tab;
  document.querySelectorAll('.tab-btn').forEach(b => b.classList.toggle('active', b.dataset.tab === tab));
  document.querySelectorAll('.tab-panel').forEach(p => p.classList.toggle('active', p.id === `tab-${tab}`));
  if (tab === 'eod') {
    setTimeout(() => drawEmotionChart(), 30);
  } else if (tab === 'kline') {
    loadStockKline(STATE.currentCode || '000001');
  } else if (tab === 'radar') {
    setTimeout(() => { drawWaterTempChart(); drawMinuteChart(); }, 30);
  } else if (tab === 'ledger') {
    renderLedgerTab();
    setTimeout(() => drawEquityChart(), 30);
  }
}

function setAccountMode(mode) {
  STATE.accountMode = mode;
  document.querySelectorAll('.topbar .mode-btn').forEach(b => b.classList.toggle('active', b.dataset.mode === mode));
  renderTopbarStatus();
  renderLedgerTab();
  // Re-simulate premarket with newly selected account
  runWhatIfSimulation();
  showToast(mode === 'paper' ? '已切換至【模擬盤鏡像帳本】' : '已切換至【實盤 2 萬帳本】');
}

// ---------------- BOOTSTRAP ----------------

async function initPlatform() {
  updateClockAndSession();
  setInterval(updateClockAndSession, 1000);
  window.addEventListener('resize', () => {
    if (STATE.activeTab === 'eod') drawEmotionChart();
    if (STATE.activeTab === 'kline') drawKlineChart();
    if (STATE.activeTab === 'radar') { drawWaterTempChart(); drawMinuteChart(); }
    if (STATE.activeTab === 'ledger') drawEquityChart();
  });

  try {
    const data = await apiGet('/api/bootstrap');
    STATE.bootstrap = data;
    STATE.auctionData = data.auction_preview;
    initWhatIfFromPlan(data.eod.plan);
    renderAll();
    // Auto-pick first watchlist item, else first v5.2 candidate, else 000001
    const firstCand = (data.eod.plan.sole_cands && data.eod.plan.sole_cands[0])
      || (data.eod.plan.zha_cands && data.eod.plan.zha_cands[0]);
    STATE.currentCode = (data.watchlist && data.watchlist[0])
      ? data.watchlist[0].code
      : (firstCand ? firstCand.code : '000001');
  } catch (e) {
    showToast('初始化失敗：' + e.message, 5000);
  }
}

function initWhatIfFromPlan(plan) {
  STATE.whatIfPrices = {};
  (plan.sole_cands || []).forEach(c => { STATE.whatIfPrices[c.code] = c.prev_close; });
  (plan.zha_cands || []).forEach(c => { STATE.whatIfPrices[c.code] = c.prev_close; });
}

function renderAll() {
  renderTopbarStatus();
  renderEodTab();
  renderPremarketTab();
  renderKlineSidebars();
  renderLedgerTab();
}

function renderTopbarStatus() {
  const eod = STATE.bootstrap.eod;
  const bundle = activeAccountBundle();
  const shield = bundle.health.shield;

  document.getElementById('pill-date').textContent = `基準日 ${eod.asof_date}`;
  const pStage = document.getElementById('pill-stage');
  pStage.textContent = `${eod.stage.code} · ${eod.stage.title.split(' ')[0]}`;
  pStage.className = `pill ${eod.stage.badge_tone === 'hot' ? 'hot' : (eod.stage.badge_tone === 'danger' ? 'gate-stop' : 'warn')}`;

  const pGate = document.getElementById('pill-gate');
  if (eod.storm_blocked) {
    pGate.textContent = '熔斷紅燈 · 嚴禁開倉';
    pGate.className = 'pill gate-stop';
  } else {
    pGate.textContent = '閘門綠燈 · 允許出擊';
    pGate.className = 'pill gate-ok';
  }

  document.getElementById('shield-label').textContent =
    `回撤 -${shield.dd_pct.toFixed(1)}% / 12% (${shield.in_defense ? '55%防守' : '滿血'})`;
  const fill = document.getElementById('shield-bar');
  fill.style.width = `${Math.min(100, (shield.dd_pct / 12.0) * 100)}%`;
  fill.style.background = shield.in_defense ? '#ef4444' : (shield.dd_pct > 7 ? '#f5a623' : '#22c55e');

  const candCnt = (eod.plan.sole_cands || []).length + (eod.plan.zha_cands || []).length;
  document.getElementById('badge-cand-cnt').textContent = candCnt;
  updateWireKb(STATE.bootstrap.platform_info.session_wire_kb);
}

// ---------------- TAB 1: EOD REVIEW ----------------

function renderEodTab() {
  const eod = STATE.bootstrap.eod;
  const b = eod.breadth;
  const tv = eod.turnover;

  const idxHtml = eod.indices.map(x => `
    <div class="kpi-card">
      <div class="kpi-label">${esc(x.label)}</div>
      <div class="kpi-val ${retCls(x.ret_pct)}">${x.close.toFixed(2)}</div>
      <div class="kpi-sub ${retCls(x.ret_pct)}">${fmtPct(x.ret_pct)}</div>
    </div>
  `).join('');

  const extraKpis = `
    <div class="kpi-card">
      <div class="kpi-label">兩市總成交 / 量能判性</div>
      <div class="kpi-val">${(tv.total_amt / 1e8).toFixed(0)}億</div>
      <div class="kpi-sub ${retCls(tv.vol_chg_pct)}">較昨 ${fmtPct(tv.vol_chg_pct, 1)} · ${esc(tv.regime)}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">個股漲跌 / 中位數</div>
      <div class="kpi-val ${retCls(b.median_ret)}">${fmtPct(b.median_ret)}</div>
      <div class="kpi-sub"><span class="up">漲 ${b.up}</span> / <span class="dn">跌 ${b.down}</span></div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">漲停 / 跌停 / 炸板率</div>
      <div class="kpi-val"><span class="up">${b.zt_cnt}</span> / <span class="dn">${b.dt_cnt}</span></div>
      <div class="kpi-sub">炸板 ${b.zha_cnt} 家 (${b.bomb_rate_pct}%) · 最高 <b class="gold-txt">${b.max_b}B</b></div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">92 科比賺錢效應（溢價）</div>
      <div class="kpi-val ${retCls(b.pzt_avg)}">${fmtPct(b.pzt_avg)}</div>
      <div class="kpi-sub">昨炸板均幅 <span class="${retCls(b.zha_avg)}">${fmtPct(b.zha_avg)}</span> · 熔斷線 +8%</div>
    </div>
  `;
  document.getElementById('eod-kpi-grid').innerHTML = idxHtml + extraKpis;

  document.getElementById('eod-guidance-bar').innerHTML = `
    <div class="guide-box do">
      <strong style="color:#4ade80;">✓ 當前階段該做什麼（${esc(eod.stage.title)}）</strong>
      ${esc(eod.stage.do)}
    </div>
    <div class="guide-box dont">
      <strong class="up">✗ 當前階段絕對不該做什麼</strong>
      ${esc(eod.stage.dont)}
    </div>
  `;

  // Daily note
  document.getElementById('note-date-label').textContent = eod.asof_date;
  document.getElementById('input-catalysts').value = (eod.daily_note.catalysts || []).join(', ');
  document.getElementById('input-review-note').value = eod.daily_note.review_note || '';
  document.getElementById('note-saved-at').textContent = eod.daily_note.updated_at ? `上次保存：${eod.daily_note.updated_at}` : '尚未保存';

  // Seesaw UP
  document.getElementById('seesaw-up-chips').innerHTML = (eod.seesaw.top_zt_inds || [])
    .map(x => `<span class="chip"><b class="up">${esc(x.ind)}</b> ${x.count}漲停</span>`).join('');
  document.querySelector('#table-top-inds tbody').innerHTML = (eod.seesaw.top_inds || []).map(x => `
    <tr class="clickable" onclick="jumpToKline('${esc(x.leader_code)}')">
      <td><b>${esc(x.ind)}</b> <span class="muted">(${x.count})</span></td>
      <td class="${retCls(x.avg_ret)}">${fmtPct(x.avg_ret)}</td>
      <td>${fmtAmt(x.total_amt)}</td>
      <td>${esc(x.leader_name)} <span class="${retCls(x.leader_ret)}">${fmtPct(x.leader_ret, 1)}</span></td>
    </tr>
  `).join('');

  // Seesaw DOWN & Bleeding Midcaps
  document.getElementById('seesaw-dn-chips').innerHTML = (eod.seesaw.worst_inds || []).slice(0, 6)
    .map(x => `<span class="chip">${esc(x.ind)} <b class="dn">${fmtPct(x.avg_ret)}</b></span>`).join('');
  document.querySelector('#table-bleed-midcaps tbody').innerHTML = (eod.seesaw.bleed_midcaps || []).map(x => `
    <tr class="clickable" onclick="jumpToKline('${esc(x.code)}')">
      <td><span class="muted">${esc(x.code)}</span> <b>${esc(x.name)}</b></td>
      <td>${esc(x.ind)}</td>
      <td>${x.close.toFixed(2)}</td>
      <td class="dn"><b>${fmtPct(x.ret_pct)}</b></td>
      <td>${fmtAmt(x.amt)}</td>
      <td>${x.turn.toFixed(1)}%</td>
    </tr>
  `).join('') || '<tr><td colspan="6" class="muted">今日無 ≥10 億大跌風險中軍</td></tr>';

  // Ladder
  const ladderEl = document.getElementById('ladder-container');
  ladderEl.innerHTML = (eod.ladder || []).map(row => `
    <div class="ladder-row">
      <div class="ladder-num">${row.boards}B</div>
      <div class="ladder-stocks">
        ${row.stocks.map(s => `
          <div class="stock-chip" onclick="jumpToKline('${esc(s.code)}')">
            <b>${esc(s.name)}</b>
            <span class="code">${esc(s.code)}</span>
            <span class="pill-tag">${esc(s.ind)}</span>
            <span class="muted">${fmtAmt(s.amt)} / ${s.turn}%${s.yizi > 0 ? ` / ${s.yizi}一字` : ''}</span>
          </div>
        `).join('')}
      </div>
    </div>
  `).join('') || '<div class="muted">今日無 2 連板以上梯隊</div>';

  setTimeout(() => drawEmotionChart(), 30);
}

async function saveDailyNote() {
  const eod = STATE.bootstrap.eod;
  try {
    const res = await apiPost('/api/notes/save', {
      trade_date: eod.asof_date,
      catalysts: document.getElementById('input-catalysts').value,
      review_note: document.getElementById('input-review-note').value,
    });
    STATE.bootstrap.eod.daily_note = res;
    document.getElementById('note-saved-at').textContent = `已保存：${res.updated_at}`;
    showToast('復盤筆記與催化標籤已保存！');
  } catch (e) {
    showToast('保存失敗：' + e.message);
  }
}

async function triggerEodSync() {
  const btn = document.getElementById('btn-sync-eod');
  btn.disabled = true;
  btn.textContent = '同步中...';
  try {
    const cats = document.getElementById('input-catalysts')?.value || '';
    const res = await apiPost('/api/eod/sync', { force: false, news: cats });
    STATE.bootstrap.eod = res.eod;
    STATE.auctionData = res.auction_preview;
    initWhatIfFromPlan(res.eod.plan);
    updateWireKb(res.session_wire_kb);
    renderAll();
    showToast(`盤後同步完成（基準日 ${res.sync.asof_date}，本次耗流量 ${res.sync.wire_kb} KB）`);
  } catch (e) {
    showToast('盤後同步失敗：' + e.message, 5000);
  } finally {
    btn.disabled = false;
    btn.textContent = '盤後同步 EOD';
  }
}

// ---------------- TAB 2: 09:25 PREMARKET WAR ROOM ----------------

function renderPremarketTab() {
  const d = STATE.auctionData;
  if (!d) return;

  const banner = document.getElementById('auction-verdict-banner');
  banner.className = 'verdict-banner ' + (d.verdict === 'ACTION_BUY' ? 'buy' : (d.verdict === 'MELTDOWN_CASH' ? 'blocked' : ''));
  const modeLabel = d.mode === 'live'
    ? (d.is_live_new_day ? '★ 09:25 實盤競價即時判決' : '實盤報價查詢（尚未進入下個交易日 09:25，僅供預覽）')
    : (d.mode === 'simulate' ? '互動模擬預演（拖動滑桿測試明早各種開盤劇本 · 0 KB）' : '基準預覽（目前顯示昨收價，拖動滑桿即可預演）');
  document.getElementById('auction-mode-tag').textContent = `${modeLabel} · 當前軌道：${STATE.accountMode === 'paper' ? '模擬盤' : '實盤 2 萬'}`;
  document.getElementById('auction-verdict-title').textContent = d.verdict_text;
  document.getElementById('auction-verdict-sub').textContent =
    `開盤總資產估算 ${fmtMoney(d.open_eq)} 元 ｜ 執行後預估剩餘現金 ${fmtMoney(d.est_cash_after)} 元 ｜ 檔位：${d.shield.label}`;

  // Holdings
  document.getElementById('premarket-eq-info').textContent = `目前持倉 ${d.holdings.length} / 2 隻`;
  const hEl = document.getElementById('premarket-holdings-list');
  if (!d.holdings.length) {
    hEl.innerHTML = '<div class="muted">當前空倉，無需處理老倉離場。</div>';
  } else {
    hEl.innerHTML = d.holdings.map(h => `
      <div class="dragon-row" style="justify-content:space-between;">
        <div>
          <b>${esc(h.code)} ${esc(h.name)}</b>（${h.shares} 股｜成本 ${h.buy_p.toFixed(2)}｜核按鈕線 <span class="dn">${h.nuke_p.toFixed(2)}</span>｜漲停鎖倉 <span class="up">${h.zt_p.toFixed(2)}</span>）
          <div class="muted" style="margin-top:3px;">${esc(h.reason)}</div>
        </div>
        <button class="btn ${h.action === 'SELL_NUKE' ? 'btn-danger' : 'btn-outline'} btn-sm"
          onclick="openOrderModal('SELL','${esc(h.code)}',${h.sell_price},${h.shares},'EXIT',${h.sell_price})">
          ${h.action === 'SELL_NUKE' ? '核按鈕立即記賣出' : '登記賣出'}
        </button>
      </div>
    `).join('');
  }

  // Sole candidates
  const soleWrap = document.getElementById('sole-cards-wrap');
  if (!d.sole_results.length) {
    soleWrap.innerHTML = `<div class="muted">今日無符合空間獨龍候選：${esc((d.sole_notes || []).join('；') || '無')}</div>`;
  } else {
    soleWrap.innerHTML = d.sole_results.map(c => buildCandCardHtml(c)).join('');
  }

  // Zha candidates
  const zhaWrap = document.getElementById('zha-cards-wrap');
  if (!d.zha_results.length) {
    zhaWrap.innerHTML = '<div class="muted">今日無符合炸板強修復候選。</div>';
  } else {
    zhaWrap.innerHTML = d.zha_results.map(c => buildCandCardHtml(c)).join('');
  }
}

function buildCandCardHtml(c) {
  const isBuy = c.decision === 'BUY';
  const isBlk = c.decision === 'BLOCKED';
  const badgeCls = isBuy ? 'buy' : (isBlk ? 'blocked' : 'reject');
  const badgeTxt = isBuy ? '★ BUY 唯一執行' : (isBlk ? '✕ 熔斷禁止' : '✕ REJECT 淘汰');
  const minP = (c.prev_close * 0.90).toFixed(2);
  const maxP = (c.prev_close * 1.10).toFixed(2);
  const curP = (STATE.whatIfPrices[c.code] != null ? STATE.whatIfPrices[c.code] : c.open_price).toFixed(2);
  const metaExtra = c.engine === 'AUCT_SOLE'
    ? `${c.streak}連板 · 一字${c.yizi}`
    : `前日${c.p2_streak}B炸 · MA5 ${Number(c.ma5 || 0).toFixed(2)}`;

  const orderBar = isBuy && c.order ? `
    <div class="order-strip">
      <div>
        限價 <b>${c.order.limit_price.toFixed(2)}</b> × <b>${c.order.shares}股</b>
        <span class="muted">(${c.order.weight_pct}% ≈ ${fmtMoney(c.order.est_cost)}元)</span>
      </div>
      <button class="btn btn-primary btn-sm"
        onclick="openOrderModal('BUY','${esc(c.code)}',${c.order.limit_price},${c.order.shares},'${esc(c.engine)}',${c.order.limit_price})">
        預檢確認 &amp; 記帳
      </button>
    </div>
  ` : '';

  return `
    <div class="cand-card ${isBuy ? 'is-buy' : ''}">
      <div class="cand-top">
        <div>
          <span class="cand-name" onclick="jumpToKline('${esc(c.code)}')">${esc(c.name)}</span>
          <span class="muted" style="font-family:var(--mono);margin-left:5px;">${esc(c.code)}</span>
          <span class="pill-tag" style="margin-left:5px;">${esc(c.ind)}</span>
        </div>
        <span class="pill-tag ${badgeCls}">${badgeTxt}</span>
      </div>
      <div class="cand-meta">
        <span>${metaExtra}</span>
        <span>昨收 ${c.prev_close.toFixed(2)}</span>
        <span>額 ${fmtAmt(c.amt)}</span>
        <span>換手 ${c.turn.toFixed(1)}%</span>
        <span class="gold-txt">觸發 [${c.trig_lo.toFixed(2)}~${c.trig_hi.toFixed(2)}]</span>
      </div>
      <div class="slider-row">
        <div class="slider-head">
          <span class="muted">開盤價預演 / 實時價 (${esc(c.ts)})</span>
          <b class="${retCls(c.open_ret)}" style="font-family:var(--mono);">
            ${c.open_price.toFixed(2)} (${fmtPct(c.open_ret)})
          </b>
        </div>
        <input type="range" min="${minP}" max="${maxP}" step="0.01" value="${curP}"
          oninput="onSliderChange('${esc(c.code)}', this.value)" />
      </div>
      <div class="reason-box ${isBuy ? 'buy' : (isBlk ? 'blocked' : '')}">
        ${esc(c.reason)}
      </div>
      ${orderBar}
    </div>
  `;
}

function onSliderChange(code, val) {
  STATE.whatIfPrices[code] = parseFloat(val);
  clearTimeout(STATE.simTimer);
  STATE.simTimer = setTimeout(() => runWhatIfSimulation(), 70);
}

async function runWhatIfSimulation() {
  try {
    const res = await apiPost('/api/auction/simulate', {
      account_mode: STATE.accountMode,
      prices: STATE.whatIfPrices,
    });
    STATE.auctionData = res;
    renderPremarketTab();
  } catch (e) {
    showToast('預演計算失敗：' + e.message);
  }
}

function resetWhatIfSliders() {
  initWhatIfFromPlan(STATE.bootstrap.eod.plan);
  runWhatIfSimulation();
  showToast('已重置回昨日收盤基準價');
}

function presetIdealScenario() {
  const plan = STATE.bootstrap.eod.plan;
  STATE.whatIfPrices = {};
  (plan.sole_cands || []).forEach(c => {
    STATE.whatIfPrices[c.code] = Number(((c.trig_lo + c.trig_hi) / 2).toFixed(2));
  });
  (plan.zha_cands || []).forEach((c, idx) => {
    const ratio = idx === 0 ? 1.042 : (idx === 1 ? 1.028 : 0.99);
    STATE.whatIfPrices[c.code] = Number((c.prev_close * ratio).toFixed(2));
  });
  runWhatIfSimulation();
  showToast('已載入情境：空間獨龍中軌觸發 + 炸板首選強開');
}

async function triggerLiveAuction() {
  const btn = document.getElementById('btn-live-auction');
  btn.disabled = true;
  btn.textContent = '抓取競價...';
  try {
    const res = await apiPost('/api/auction/live', { account_mode: STATE.accountMode });
    STATE.auctionData = res;
    (res.sole_results || []).concat(res.zha_results || []).forEach(r => {
      STATE.whatIfPrices[r.code] = r.open_price;
    });
    if (res.snapshot_stats) STATE.bootstrap.snapshot_stats = res.snapshot_stats;
    updateWireKb(res.session_wire_kb);
    switchTab('premarket');
    renderPremarketTab();
    showToast(`已抓取實時競價（僅耗 ${res.wire_kb} KB，已自動存入 ${res.snapshots_saved} 筆競價快照！）`);
  } catch (e) {
    showToast('競價抓取失敗：' + e.message, 5000);
  } finally {
    btn.disabled = false;
    btn.textContent = '09:25 刷競價';
  }
}

// ---------------- TAB 3: KLINE & WATCHLIST ----------------

function jumpToKline(code) {
  STATE.currentCode = code;
  switchTab('kline');
}

function renderKlineSidebars() {
  const plan = STATE.bootstrap.eod.plan;
  const v52Items = []
    .concat((plan.sole_cands || []).map(c => ({ code: c.code, name: c.name, tag: `獨龍 ${c.streak}B`, cls: 'gold' })))
    .concat((plan.zha_cands || []).map(c => ({ code: c.code, name: c.name, tag: `炸板 ${c.p2_streak}B`, cls: 'cyan' })));

  document.getElementById('side-v52-list').innerHTML = v52Items.map(x => `
    <div class="side-item ${x.code === STATE.currentCode ? 'active' : ''}" onclick="loadStockKline('${esc(x.code)}')">
      <div><b>${esc(x.name)}</b> <span class="muted" style="font-family:var(--mono);">${esc(x.code)}</span></div>
      <span class="pill-tag ${x.cls}">${esc(x.tag)}</span>
    </div>
  `).join('') || '<div class="muted">無明日候選</div>';

  const wl = STATE.bootstrap.watchlist || [];
  document.getElementById('side-watchlist').innerHTML = wl.map(x => `
    <div class="side-item ${x.code === STATE.currentCode ? 'active' : ''}" onclick="loadStockKline('${esc(x.code)}')">
      <div>
        <b>${esc(x.name)}</b> <span class="muted" style="font-family:var(--mono);">${esc(x.code)}</span>
        <div class="muted">${esc(x.tag)}${x.cost_price > 0 ? ` · 成本 ${Number(x.cost_price).toFixed(2)}` : ''}</div>
      </div>
      <div style="text-align:right;font-family:var(--mono);">
        <div>${Number(x.close || 0).toFixed(2)}</div>
        <div class="${retCls(x.pnl_pct != null ? x.pnl_pct : x.cret)}" style="font-size:11px;">
          ${x.pnl_pct != null ? '盈虧 ' + fmtPct(x.pnl_pct, 1) : fmtPct(x.cret, 1)}
        </div>
      </div>
    </div>
  `).join('') || '<div class="muted">尚無自選</div>';
}

function onSearchInput(q) {
  clearTimeout(STATE.searchTimer);
  const dd = document.getElementById('search-dropdown');
  if (!q || !q.trim()) {
    dd.classList.add('hidden');
    return;
  }
  STATE.searchTimer = setTimeout(async () => {
    try {
      const list = await apiGet('/api/search?q=' + encodeURIComponent(q.trim()));
      if (!list.length) {
        dd.innerHTML = '<div class="search-item muted">查無相符股票</div>';
      } else {
        dd.innerHTML = list.map(x => `
          <div class="search-item" onclick="selectSearchStock('${esc(x.code)}')">
            <span><b>${esc(x.name)}</b> <span class="muted">${esc(x.code)}</span></span>
            <span class="muted">${esc(x.ind)}</span>
          </div>
        `).join('');
      }
      dd.classList.remove('hidden');
    } catch (_) {}
  }, 150);
}

function selectSearchStock(code) {
  document.getElementById('search-dropdown').classList.add('hidden');
  document.getElementById('stock-search-input').value = '';
  loadStockKline(code);
}

async function loadStockKline(code) {
  STATE.currentCode = code;
  renderKlineSidebars();
  try {
    const data = await apiGet('/api/kline?code=' + encodeURIComponent(code));
    STATE.currentKline = data;
    STATE.klineHoverIdx = -1;
    renderKlineMeta();
    drawKlineChart();
  } catch (e) {
    showToast('載入 K 線失敗：' + e.message);
  }
}

function renderKlineMeta() {
  const k = STATE.currentKline;
  if (!k) return;
  const m = k.meta;
  const l = k.latest || {};
  document.getElementById('kl-title').innerHTML =
    `${esc(m.name)} <span style="font-family:var(--mono);color:var(--muted);font-size:15px;">${esc(m.code)}</span> ` +
    `<span class="${retCls(l.cret)}" style="font-family:var(--mono);">${Number(l.close || 0).toFixed(2)} (${fmtPct(l.cret)})</span>`;
  document.getElementById('kl-ind').textContent = `${m.ind} · 流通 ${fmtAmt(m.float_mcap)}`;

  const v52b = document.getElementById('kl-v52-badge');
  if (k.v52_overlay) {
    v52b.textContent = `${k.v52_overlay.label} ｜ 觸發 [${k.v52_overlay.trig_lo.toFixed(2)}~${k.v52_overlay.trig_hi.toFixed(2)}]`;
    v52b.classList.remove('hidden');
  } else {
    v52b.classList.add('hidden');
  }

  updateKlineOhlcBar(l);

  const wl = k.watchlist;
  const levels = [
    { lbl: 'MA5 / MA20 / MA60', val: `${l.ma5 ?? '--'} / ${l.ma20 ?? '--'} / ${l.ma60 ?? '--'}` },
    { lbl: '明日漲停參考價', val: m.next_zt.toFixed(2), cls: 'up' },
    { lbl: '明日 -6% 核按鈕線', val: m.next_nuke.toFixed(2), cls: 'dn' },
    { lbl: '最新成交額 / 換手', val: `${fmtAmt(l.amt)} / ${Number(l.turn || 0).toFixed(1)}%` },
  ];
  if (wl && wl.cost_price > 0) {
    const diff = ((l.close / wl.cost_price - 1) * 100).toFixed(2);
    levels.push({ lbl: `持倉成本 (${wl.tag})`, val: `${Number(wl.cost_price).toFixed(2)} (${diff > 0 ? '+' : ''}${diff}%)`, cls: retCls(diff) });
  }
  if (wl && (wl.res_price > 0 || wl.sup_price > 0)) {
    levels.push({ lbl: '自訂壓力 / 支撐位', val: `壓 ${wl.res_price || '--'} / 撐 ${wl.sup_price || '--'}`, cls: 'gold-txt' });
  }
  if (wl && wl.note) {
    levels.push({ lbl: '操作預案備忘', val: wl.note });
  }
  document.getElementById('kl-levels-grid').innerHTML = levels.map(x => `
    <div class="level-box">
      <div class="kpi-label">${esc(x.lbl)}</div>
      <div class="${x.cls || ''}" style="font-weight:700;font-size:12.5px;">${esc(x.val)}</div>
    </div>
  `).join('');
}

function updateKlineOhlcBar(b) {
  if (!b || !b.date) return;
  const tags = [];
  if (b.is_zt) tags.push('<span class="up">[漲停]</span>');
  if (b.was_zha) tags.push('<span class="gold-txt">[炸板]</span>');
  if (b.is_dt) tags.push('<span class="dn">[跌停]</span>');
  document.getElementById('kl-ohlc-bar').innerHTML =
    `${b.date} ｜ 開 ${b.open.toFixed(2)} 高 ${b.high.toFixed(2)} 低 ${b.low.toFixed(2)} 收 <b class="${retCls(b.cret)}">${b.close.toFixed(2)} (${fmtPct(b.cret)})</b> ｜ 額 ${fmtAmt(b.amt)} ｜ 換手 ${b.turn}% ${tags.join(' ')}`;
}

async function refreshSingleQuote() {
  if (!STATE.currentCode) return;
  try {
    const res = await apiGet('/api/quote?code=' + encodeURIComponent(STATE.currentCode));
    updateWireKb(res.session_wire_kb);
    if (res.quote) {
      const q = res.quote;
      const pct = q.pc > 0 ? ((q.cur / q.pc - 1) * 100) : 0;
      showToast(`${q.name} 最新價 ${q.cur.toFixed(2)} (${fmtPct(pct)}) · 成交 ${fmtAmt(q.amt)} [${q.date} ${q.time}] (${res.wire_kb} KB)`, 4500);
    }
  } catch (e) {
    showToast('刷新報價失敗：' + e.message);
  }
}

function openWatchlistEditor(prefill = null) {
  const card = document.getElementById('watchlist-editor-card');
  card.classList.remove('hidden');
  document.getElementById('wl-code').value = prefill ? prefill.code : (STATE.currentCode || '');
  document.getElementById('wl-tag').value = prefill?.tag || '舊倉追蹤';
  document.getElementById('wl-cost').value = prefill?.cost_price || 0;
  document.getElementById('wl-res').value = prefill?.res_price || 0;
  document.getElementById('wl-sup').value = prefill?.sup_price || 0;
  document.getElementById('wl-note').value = prefill?.note || '';
}

function editCurrentInWatchlist() {
  const k = STATE.currentKline;
  openWatchlistEditor(k?.watchlist || { code: STATE.currentCode, tag: '自選觀察', cost_price: 0, res_price: k?.latest?.ma60 || 0, sup_price: k?.latest?.ma20 || 0, note: '' });
}

function closeWatchlistEditor() {
  document.getElementById('watchlist-editor-card').classList.add('hidden');
}

async function saveWatchlistForm() {
  try {
    const code = document.getElementById('wl-code').value.trim();
    const wl = await apiPost('/api/watchlist/upsert', {
      code,
      tag: document.getElementById('wl-tag').value,
      cost_price: parseFloat(document.getElementById('wl-cost').value || 0),
      res_price: parseFloat(document.getElementById('wl-res').value || 0),
      sup_price: parseFloat(document.getElementById('wl-sup').value || 0),
      note: document.getElementById('wl-note').value,
    });
    STATE.bootstrap.watchlist = wl;
    closeWatchlistEditor();
    await loadStockKline(code);
    showToast(`已更新 ${code} 結構價位與追蹤列表`);
  } catch (e) {
    showToast('儲存失敗：' + e.message);
  }
}

async function deleteWatchlistCurrent() {
  const code = document.getElementById('wl-code').value.trim();
  if (!code) return;
  try {
    const wl = await apiPost('/api/watchlist/delete', { code });
    STATE.bootstrap.watchlist = wl;
    closeWatchlistEditor();
    await loadStockKline(code);
    showToast(`已從自選列表移除 ${code}`);
  } catch (e) {
    showToast('移除失敗：' + e.message);
  }
}

// ---------------- TAB 4: REAL-TIME INTRADAY MONITOR CENTER ----------------

function playAlertBeep() {
  if (!document.getElementById('chk-sound-alert')?.checked) return;
  try {
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) return;
    const ctx = new AudioCtx();
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = 'sine';
    osc.frequency.setValueAtTime(880, ctx.currentTime);
    osc.frequency.setValueAtTime(1174, ctx.currentTime + 0.12);
    gain.gain.setValueAtTime(0.08, ctx.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.35);
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start();
    osc.stop(ctx.currentTime + 0.36);
  } catch (_) {}
}

function toggleLiveMonitor() {
  if (STATE.monitorRunning) {
    stopLiveMonitor();
  } else {
    startLiveMonitor();
  }
}

function startLiveMonitor() {
  STATE.monitorRunning = true;
  const sec = parseInt(document.getElementById('mon-interval')?.value || '2', 10);
  const btn = document.getElementById('btn-toggle-monitor');
  btn.textContent = '⏸ 暫停實時監控';
  btn.className = 'btn btn-danger';
  const pill = document.getElementById('mon-status-pill');
  pill.textContent = `● LIVE 極速 ${sec} 秒/跳`;
  pill.className = 'pill-tag buy';
  document.getElementById('badge-monitor-live')?.classList.remove('hidden');

  clearTimeout(STATE.monitorTickTimer);
  clearInterval(STATE.monitorSectorTimer);
  clearInterval(STATE.monitorMinuteTimer);

  // Recursive self-paced tick loop (never piles up requests even at 1s!)
  const scheduleNextTick = () => {
    if (!STATE.monitorRunning) return;
    STATE.monitorTickTimer = setTimeout(async () => {
      await triggerFastTick(true);
      scheduleNextTick();
    }, sec * 1000);
  };
  triggerFastTick(true).then(scheduleNextTick);
  triggerLiveRadar(true);

  STATE.monitorMinuteTimer = setInterval(() => {
    if (STATE.monitorRunning && STATE.minuteCode) loadMinuteTape(STATE.minuteCode, true);
  }, 5000);
  STATE.monitorSectorTimer = setInterval(() => {
    if (STATE.monitorRunning) triggerLiveRadar(true);
  }, 15000);
  showToast(`已啟動秒級實時監控（盤口 ${sec}s / 分時VWAP 5s / 全市場板塊 15s）`);
}

function stopLiveMonitor() {
  STATE.monitorRunning = false;
  clearTimeout(STATE.monitorTickTimer);
  clearInterval(STATE.monitorSectorTimer);
  clearInterval(STATE.monitorMinuteTimer);
  const btn = document.getElementById('btn-toggle-monitor');
  btn.textContent = '▶ 啟動實時監控';
  btn.className = 'btn btn-gold';
  const pill = document.getElementById('mon-status-pill');
  pill.textContent = '已暫停';
  pill.className = 'pill-tag';
  document.getElementById('badge-monitor-live')?.classList.add('hidden');
  showToast('已暫停實時監控');
}

function onMonitorIntervalChange() {
  if (STATE.monitorRunning) {
    startLiveMonitor();
  }
}

async function triggerFastTick(silent = false) {
  if (STATE.tickInFlight) return;
  STATE.tickInFlight = true;
  try {
    const d = await apiPost('/api/monitor/tick', { account_mode: STATE.accountMode });
    STATE.lastTickData = d;
    updateWireKb(d.session_wire_kb);
    renderFastTick(d);
    if (!STATE.minuteCode && d.focus && d.focus.length) {
      loadMinuteTape(d.focus[0].code, true);
    }
    if (!silent) showToast(`盤口刷新 (${d.live_time} · ${d.wire_kb} KB)`);
  } catch (e) {
    if (!silent) showToast('盤口刷新失敗：' + e.message, 4000);
  } finally {
    STATE.tickInFlight = false;
  }
}

function renderFastTick(d) {
  const wt = d.water_temp;
  const vol = d.volume;
  document.getElementById('mon-tick-time').textContent = `最新 ${d.live_date} ${d.live_time}（本次 ${d.wire_kb} KB）`;
  const badge = document.getElementById('mon-temp-badge');
  badge.textContent = `水溫 ${wt.score} 分 · ${wt.label}`;
  badge.className = `temp-score-badge ${wt.tone}`;

  const idxHtml = d.indices.map(x => `
    <div class="kpi-card">
      <div class="kpi-label">${esc(x.label)}</div>
      <div class="kpi-val ${retCls(x.ret)}">${Number(x.close || 0).toFixed(2)}</div>
      <div class="kpi-sub ${retCls(x.ret)}">${fmtPct(x.ret)}</div>
    </div>
  `).join('');

  document.getElementById('mon-kpi-grid').innerHTML = idxHtml + `
    <div class="kpi-card">
      <div class="kpi-label">預估全日量 · ${esc(vol.regime)}</div>
      <div class="kpi-val">${(vol.est_full_amt / 1e8).toFixed(0)}億</div>
      <div class="kpi-sub ${retCls(vol.vol_chg_pct)}">較昨 ${fmtPct(vol.vol_chg_pct, 1)}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">昨漲停實時均幅 (${wt.sample_cnt}隻)</div>
      <div class="kpi-val ${retCls(wt.yest_zt_avg)}">${fmtPct(wt.yest_zt_avg)}</div>
      <div class="kpi-sub">紅盤率 <b>${wt.yest_zt_red_pct}%</b></div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">昨漲停晉級 / 炸板 / 核按鈕</div>
      <div class="kpi-val"><span class="up">${wt.zt_prom}</span> / <span class="gold-txt">${wt.zt_zha_today}</span> / <span class="dn">${wt.zt_nukes}</span></div>
      <div class="kpi-sub">連板晉級 · 今日炸板 · 深水≤-7%</div>
    </div>
  `;

  // Push to real-time water-temp history curve (cap 240 points)
  const lastH = STATE.waterHistory[STATE.waterHistory.length - 1];
  const tLabel = (d.live_time || '').slice(0, 5) || '--:--';
  if (!lastH || lastH.fullTime !== d.live_time) {
    STATE.waterHistory.push({
      time: tLabel,
      fullTime: d.live_time,
      avg: wt.yest_zt_avg,
      red: wt.yest_zt_red_pct,
      score: wt.score,
    });
    if (STATE.waterHistory.length > 240) STATE.waterHistory.shift();
  }
  document.getElementById('mon-tick-cnt').textContent = `${STATE.waterHistory.length} 跳`;
  drawWaterTempChart();

  // Alerts with sound trigger on new alert
  const alertBox = document.getElementById('radar-alerts-box');
  if (d.alerts && d.alerts.length) {
    alertBox.classList.remove('hidden');
    alertBox.innerHTML = `<h3 class="up" style="margin-bottom:8px;">⚠ 實時盤中警報（持倉 / 自選價位觸發）</h3>` +
      d.alerts.map(a => `<div class="reason-box blocked" style="margin-bottom:6px;">[${esc(a.prio)}] <b>${esc(a.code)} ${esc(a.name)}</b>：${esc(a.msg)}</div>`).join('');
    let hasNew = false;
    d.alerts.forEach(a => {
      const k = `${a.code}:${a.prio}:${a.msg.slice(0, 12)}`;
      if (!STATE.seenAlertKeys.has(k)) {
        STATE.seenAlertKeys.add(k);
        hasNew = true;
      }
    });
    if (hasNew) playAlertBeep();
  } else {
    alertBox.classList.add('hidden');
  }

  // Focus live tape table with live up/down tick flash!
  document.querySelector('#table-focus-tape tbody').innerHTML = (d.focus || []).map(r => {
    const prevP = STATE.prevPrices[r.code];
    let flashCls = '';
    if (prevP != null && r.cur > prevP) flashCls = 'flash-up';
    else if (prevP != null && r.cur < prevP) flashCls = 'flash-dn';
    STATE.prevPrices[r.code] = r.cur;
    return `
    <tr class="clickable ${r.code === STATE.minuteCode ? 'row-selected' : ''} ${flashCls}" onclick="loadMinuteTape('${esc(r.code)}')">
      <td><b>${esc(r.name)}</b> <span class="muted">${esc(r.code)}</span><div class="muted">${esc(r.ind)}</div></td>
      <td>${r.roles.map(t => `<span class="pill-tag ${t.includes('獨龍') ? 'gold' : (t.includes('持倉') ? 'buy' : (t.includes('炸板') ? 'cyan' : ''))}" style="margin-right:3px;">${esc(t)}</span>`).join('')}</td>
      <td class="${retCls(r.ret)}"><b>${r.cur.toFixed(2)}</b></td>
      <td class="${retCls(r.ret)}"><b>${fmtPct(r.ret)}</b></td>
      <td class="${retCls(r.oret)}">${fmtPct(r.oret)}</td>
      <td>${fmtAmt(r.amt)} <span class="muted">${r.turn}%</span></td>
      <td class="${r.outer_pct >= 55 ? 'up' : (r.outer_pct <= 45 ? 'dn' : '')}">${r.outer_pct}%</td>
      <td><span class="tape-pill ${r.tape_tone}">${esc(r.tape_state)}</span></td>
    </tr>
  `;
  }).join('');
}

async function loadMinuteTape(code, silent = false) {
  if (STATE.minuteInFlight && silent) return;
  STATE.minuteInFlight = true;
  STATE.minuteCode = code;
  if (STATE.lastTickData) renderFastTick(STATE.lastTickData);
  try {
    const m = await apiGet('/api/monitor/minute?code=' + encodeURIComponent(code));
    STATE.minuteData = m;
    updateWireKb(m.session_wire_kb);
    document.getElementById('min-chart-title').innerHTML =
      `${esc(m.name)} <span class="muted" style="font-family:var(--mono);">${esc(m.code)}</span> <span class="${retCls(m.cur - m.pc)}">${m.cur.toFixed(2)} (${m.pc > 0 ? fmtPct((m.cur / m.pc - 1) * 100) : '0%'})</span>`;
    document.getElementById('min-chart-sub').textContent =
      `${m.date} ${m.time} ｜ 均價 VWAP ${m.vwap.toFixed(2)} ｜ 成交 ${fmtAmt(m.amt)} ｜ 換手 ${m.turn}%`;

    const badges = [];
    badges.push(`<span class="chip ${m.above_vwap ? 'up' : 'dn'}">${m.above_vwap ? '★ 站穩分時均價線 (承接強)' : '⚠ 跌破分時均價線 (偏弱派發)'}</span>`);
    if (m.straight_line) badges.push('<span class="chip gold-txt">⚠ 偵測到「直線偷襲拉升」(一瞬流光濾網警示)</span>');
    if (m.cur >= m.zt_p - 0.001) badges.push(`<span class="chip up">★ 封死漲停 · 買一封單 ${fmtAmt(m.seal_amt)}</span>`);
    badges.push(`<button class="link-btn" onclick="jumpToKline('${esc(m.code)}')">查看日K線結構 →</button>`);
    document.getElementById('min-chart-badges').innerHTML = badges.join('');

    drawMinuteChart();
    if (!silent) showToast(`已載入 ${m.name} 1 分鐘分時圖 (${m.wire_kb} KB)`);
  } catch (e) {
    if (!silent) showToast('分時圖載入失敗：' + e.message);
  } finally {
    STATE.minuteInFlight = false;
  }
}

function refreshCurrentMinute() {
  if (STATE.minuteCode) loadMinuteTape(STATE.minuteCode, false);
}

async function triggerLiveRadar(silent = false) {
  if (STATE.radarInFlight) return;
  STATE.radarInFlight = true;
  const btn = document.getElementById('btn-run-radar');
  btn.disabled = true;
  btn.textContent = '掃描板塊...';
  try {
    const d = await apiPost('/api/radar/live', { account_mode: STATE.accountMode });
    updateWireKb(d.session_wire_kb);
    renderRadar(d);
    if (!silent) showToast(`全市場板塊掃描完成 (${d.live_date} ${d.live_time}，耗 ${d.wire_kb} KB)`);
  } catch (e) {
    if (!silent) showToast('板塊掃描失敗：' + e.message, 4500);
  } finally {
    STATE.radarInFlight = false;
    btn.disabled = false;
    btn.textContent = '掃全市場板塊 (~55 KB)';
  }
}

function renderRadar(d) {
  document.getElementById('radar-content').classList.remove('hidden');
  const tsEl = document.getElementById('radar-sector-ts');
  if (tsEl) tsEl.textContent = `更新：${d.live_date} ${d.live_time} ｜ 漲停 ${d.emotion.live_zt_cnt} / 跌停 ${d.emotion.live_dt_cnt}`;

  document.getElementById('radar-up-boards').innerHTML = `
    <div class="side-section-title" style="margin-top:0;">領漲行業</div>
    <div class="chip-row">${d.boards.hy_up.map(b => `<span class="chip"><b>${esc(b.name)}</b> <span class="up">${fmtPct(b.ret)}</span> <span class="muted">${esc(b.leader)}</span></span>`).join('')}</div>
    <div class="side-section-title">最強概念</div>
    <div class="chip-row">${d.boards.gn_up.map(b => `<span class="chip"><b>${esc(b.name)}</b> <span class="up">${fmtPct(b.ret)}</span> <span class="muted">${esc(b.leader)}</span></span>`).join('')}</div>
  `;

  document.getElementById('radar-dn-boards').innerHTML = `
    <div class="side-section-title" style="margin-top:0;">領跌失血行業</div>
    <div class="chip-row">${d.boards.hy_dn.map(b => `<span class="chip"><b>${esc(b.name)}</b> <span class="dn">${fmtPct(b.ret)}</span></span>`).join('')}</div>
    <div class="side-section-title">老主線容量中軍失血</div>
    ${d.bleeding_midcaps.length ? d.bleeding_midcaps.map(m => `
      <div class="side-item" style="margin-bottom:6px;" onclick="loadMinuteTape('${esc(m.code)}')">
        <span><b>${esc(m.name)}</b> <span class="muted">${esc(m.code)} [${esc(m.ind)}]</span></span>
        <span class="dn" style="font-family:var(--mono);">${fmtPct(m.live_ret)} / ${fmtAmt(m.live_amt)}</span>
      </div>
    `).join('') : '<div class="muted">目前無 ≥10 億大幅失血中軍</div>'}
  `;

  document.getElementById('radar-dragons').innerHTML = d.sector_dragons.map(s => `
    <div class="dragon-row">
      <span class="pill-tag gold">${esc(s.ind)} (${s.zt_cnt}漲停)</span>
      <span class="stock-chip" onclick="loadMinuteTape('${esc(s.space_dragon.code)}')">
        空間龍：<b>${esc(s.space_dragon.name)}</b> ${s.space_dragon.streak}B / ${fmtAmt(s.space_dragon.amt)}
      </span>
      ${s.relay_dragon ? `<span class="stock-chip" onclick="loadMinuteTape('${esc(s.relay_dragon.code)}')">換手龍：<b>${esc(s.relay_dragon.name)}</b> ${s.relay_dragon.streak}B / ${s.relay_dragon.turn}%</span>` : ''}
      ${s.midcap_anchor ? `<span class="stock-chip" onclick="loadMinuteTape('${esc(s.midcap_anchor.code)}')">中軍：<b>${esc(s.midcap_anchor.name)}</b> <span class="${retCls(s.midcap_anchor.live_ret)}">${fmtPct(s.midcap_anchor.live_ret, 1)}</span> / ${fmtAmt(s.midcap_anchor.live_amt)}</span>` : ''}
    </div>
  `).join('') || '<div class="muted">目前無成規模漲停板塊</div>';
}

function drawWaterTempChart() {
  const c = setupCanvas('water-temp-canvas', 175);
  if (!c) return;
  const { ctx, w, h } = c;
  ctx.fillStyle = '#0c121e';
  ctx.fillRect(0, 0, w, h);

  const pts = STATE.waterHistory;
  if (!pts.length) {
    ctx.fillStyle = '#8b9bb8';
    ctx.font = '12px sans-serif';
    ctx.textAlign = 'center';
    ctx.fillText('啟動實時監控後，自動繪製今日昨漲停均幅與紅盤率動態曲線', w / 2, h / 2);
    return;
  }
  const pad = { l: 38, r: 38, t: 16, b: 22 };
  const pw = w - pad.l - pad.r;
  const ph = h - pad.t - pad.b;
  const minA = Math.min(-2, ...pts.map(p => p.avg)) - 0.5;
  const maxA = Math.max(4, ...pts.map(p => p.avg)) + 0.5;
  const yA = v => pad.t + ph * (1 - (v - minA) / (maxA - minA));
  const yR = v => pad.t + ph * (1 - v / 100);
  const xI = i => pts.length === 1 ? pad.l + pw / 2 : pad.l + (pw * i) / (pts.length - 1);

  // Zero line
  const y0 = yA(0);
  ctx.strokeStyle = 'rgba(139,155,184,0.22)';
  ctx.setLineDash([3, 3]);
  ctx.beginPath(); ctx.moveTo(pad.l, y0); ctx.lineTo(w - pad.r, y0); ctx.stroke();
  ctx.setLineDash([]);

  // Red ratio line (cyan)
  ctx.strokeStyle = 'rgba(56,189,248,0.85)';
  ctx.lineWidth = 1.6;
  ctx.beginPath();
  pts.forEach((p, i) => { const x = xI(i), y = yR(p.red); if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y); });
  ctx.stroke();

  // Avg return line (gold)
  ctx.strokeStyle = '#f5a623';
  ctx.lineWidth = 2.1;
  ctx.beginPath();
  pts.forEach((p, i) => { const x = xI(i), y = yA(p.avg); if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y); });
  ctx.stroke();

  if (pts.length <= 25) {
    pts.forEach((p, i) => {
      ctx.fillStyle = '#f5a623';
      ctx.beginPath(); ctx.arc(xI(i), yA(p.avg), 2.8, 0, Math.PI * 2); ctx.fill();
    });
  }

  ctx.font = '10px monospace';
  ctx.textAlign = 'right'; ctx.fillStyle = '#f5a623';
  ctx.fillText(`+${maxA.toFixed(1)}%`, pad.l - 4, pad.t + 8);
  ctx.fillText(`${minA.toFixed(1)}%`, pad.l - 4, pad.t + ph);
  ctx.textAlign = 'left'; ctx.fillStyle = '#38bdf8';
  ctx.fillText('100%', w - pad.r + 4, pad.t + 8);
  ctx.fillText('0%', w - pad.r + 4, pad.t + ph);
  ctx.fillStyle = '#8b9bb8';
  ctx.textAlign = 'left'; ctx.fillText(pts[0].time, pad.l, h - 6);
  ctx.textAlign = 'right'; ctx.fillText(pts[pts.length - 1].time, w - pad.r, h - 6);
}

function drawMinuteChart() {
  const c = setupCanvas('minute-canvas', 260);
  if (!c) return;
  const { ctx, w, h } = c;
  ctx.fillStyle = '#0c121e';
  ctx.fillRect(0, 0, w, h);

  const m = STATE.minuteData;
  if (!m || !m.points || !m.points.length) {
    ctx.fillStyle = '#8b9bb8';
    ctx.font = '12px sans-serif';
    ctx.textAlign = 'center';
    ctx.fillText('點擊左側焦點股票，顯示實時 1 分鐘走勢與黃色分時均價線 (VWAP)', w / 2, h / 2);
    return;
  }

  const pts = m.points;
  const pc = m.pc || pts[0].price;
  const pad = { l: 10, r: 56, t: 16, b: 22 };
  const priceH = 172;
  const volTop = pad.t + priceH + 10;
  const volH = h - volTop - pad.b;
  const pw = w - pad.l - pad.r;

  const prices = pts.flatMap(p => [p.price, p.vwap]).concat([pc]);
  const maxDev = Math.max(pc * 0.015, ...prices.map(p => Math.abs(p - pc)));
  const maxP = pc + maxDev * 1.12;
  const minP = pc - maxDev * 1.12;
  const yP = p => pad.t + priceH * (1 - (p - minP) / (maxP - minP));
  const maxV = Math.max(1, ...pts.map(p => p.vol));
  const yV = v => volTop + volH * (1 - v / maxV);
  const totalSlots = Math.max(240, pts.length);
  const xI = i => pad.l + (pw * i) / (totalSlots - 1);

  // Horizontal grid + prev close line
  ctx.strokeStyle = 'rgba(139,155,184,0.12)';
  [0, 0.25, 0.5, 0.75, 1].forEach(f => {
    const y = pad.t + priceH * f;
    ctx.beginPath(); ctx.moveTo(pad.l, y); ctx.lineTo(w - pad.r, y); ctx.stroke();
  });

  const yPc = yP(pc);
  ctx.save();
  ctx.setLineDash([4, 4]);
  ctx.strokeStyle = 'rgba(139,155,184,0.6)';
  ctx.beginPath(); ctx.moveTo(pad.l, yPc); ctx.lineTo(w - pad.r, yPc); ctx.stroke();
  ctx.restore();

  // ZT reference line if within range
  if (m.zt_p <= maxP && m.zt_p >= minP) {
    const yZt = yP(m.zt_p);
    ctx.strokeStyle = 'rgba(242,85,90,0.5)';
    ctx.beginPath(); ctx.moveTo(pad.l, yZt); ctx.lineTo(w - pad.r, yZt); ctx.stroke();
  }

  // Volume bars
  const bw = Math.max(1.2, pw / totalSlots * 0.75);
  pts.forEach((p, i) => {
    const prev = i > 0 ? pts[i - 1].price : pc;
    ctx.fillStyle = p.price >= prev ? 'rgba(242,85,90,0.55)' : 'rgba(31,194,129,0.55)';
    ctx.fillRect(xI(i), yV(p.vol), bw, volTop + volH - yV(p.vol));
  });

  // Yellow VWAP line
  ctx.strokeStyle = '#f5a623';
  ctx.lineWidth = 1.5;
  ctx.beginPath();
  pts.forEach((p, i) => { const x = xI(i), y = yP(p.vwap); if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y); });
  ctx.stroke();

  // Real-time price line (cyan)
  ctx.strokeStyle = '#38bdf8';
  ctx.lineWidth = 1.8;
  ctx.beginPath();
  pts.forEach((p, i) => { const x = xI(i), y = yP(p.price); if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y); });
  ctx.stroke();

  // Right labels
  ctx.font = '10px monospace';
  ctx.textAlign = 'left';
  ctx.fillStyle = '#f2555a';
  ctx.fillText(maxP.toFixed(2), w - pad.r + 4, pad.t + 8);
  ctx.fillStyle = '#8b9bb8';
  ctx.fillText(pc.toFixed(2), w - pad.r + 4, yPc + 3);
  ctx.fillStyle = '#1fc281';
  ctx.fillText(minP.toFixed(2), w - pad.r + 4, pad.t + priceH);

  // Time axis labels
  ctx.fillStyle = '#8b9bb8';
  ctx.textAlign = 'left'; ctx.fillText('09:30', pad.l, h - 6);
  ctx.textAlign = 'center'; ctx.fillText('11:30/13:00', pad.l + pw / 2, h - 6);
  ctx.textAlign = 'right'; ctx.fillText('15:00', w - pad.r, h - 6);
}

// ---------------- TAB 5: LEDGER & QUANT HEALTH ----------------

function renderLedgerTab() {
  const bundle = activeAccountBundle();
  if (!bundle) return;
  const h = bundle.health;
  const acc = bundle.account;
  const bm = h.benchmark_4y;

  document.getElementById('ledger-title').textContent = `${bundle.adapter_name} · 退學 12% 動態防線`;
  document.getElementById('ledger-subtitle').textContent = `最近更新：${acc.updated_at || '--'} ｜ 當前檔位：${h.shield.label}`;

  document.getElementById('ledger-kpi-grid').innerHTML = `
    <div class="kpi-card">
      <div class="kpi-label">總資產估算</div>
      <div class="kpi-val">${fmtMoney(h.cur_eq)}</div>
      <div class="kpi-sub ${retCls(h.total_ret_pct)}">累計 ${fmtPct(h.total_ret_pct)} (本金 ${fmtMoney(h.init_cap)})</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">可用現金 / 持倉市值</div>
      <div class="kpi-val">${fmtMoney(h.cash)}</div>
      <div class="kpi-sub">持倉估算 ${fmtMoney(h.pos_val)} 元 (${acc.positions.length} 隻)</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">歷史峰值 / 當前回撤</div>
      <div class="kpi-val ${h.shield.in_defense ? 'dn' : ''}">-${h.shield.dd_pct.toFixed(2)}%</div>
      <div class="kpi-sub">峰值 ${fmtMoney(h.peak_eq)} · 警戒線 -12.0%</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">實盤平均滑點（vs 系統價）</div>
      <div class="kpi-val">${h.avg_slip_bps > 0 ? '+' : ''}${h.avg_slip_bps} bps</div>
      <div class="kpi-sub">樣本 ${h.slip_samples} 筆 (10 bps = 0.10%)</div>
    </div>
  `;

  // Positions
  const posWrap = document.getElementById('ledger-positions-wrap');
  if (!acc.positions.length) {
    posWrap.innerHTML = '<div class="muted">目前空倉。</div>';
  } else {
    posWrap.innerHTML = `
      <table class="data-table">
        <thead><tr><th>代碼 / 名稱</th><th>引擎</th><th>買入日</th><th>成本價</th><th>股數</th><th>持倉成本</th><th>操作</th></tr></thead>
        <tbody>
          ${acc.positions.map(p => `
            <tr>
              <td class="clickable" onclick="jumpToKline('${esc(p.code)}')"><b>${esc(p.code)} ${esc(p.name)}</b></td>
              <td><span class="pill-tag">${esc(p.engine || '')}</span></td>
              <td>${esc(p.buy_date || '')}</td>
              <td>${Number(p.buy_p).toFixed(2)}</td>
              <td>${p.shares}</td>
              <td>${fmtMoney(p.cost)}</td>
              <td><button class="btn btn-danger btn-sm" onclick="openOrderModal('SELL','${esc(p.code)}',${Number(p.last_p || p.buy_p)},${p.shares},'EXIT',${Number(p.last_p || p.buy_p)})">平倉記帳</button></td>
            </tr>
          `).join('')}
        </tbody>
      </table>
    `;
  }

  // Quant Health Table
  document.getElementById('stat-sig-note').textContent = h.stat_note;
  const rows = [
    ['已平倉樣本數', `${h.closed_trades} 筆 (${h.win_count}勝 / ${h.loss_count}負)`, '4 年全樣本'],
    ['勝率 (Win Rate)', `${h.win_rate_pct}%`, `${bm.win_rate_pct}%`],
    ['盈虧比 (Payoff Ratio)', `${h.payoff_ratio.toFixed(2)}`, `${bm.payoff_ratio.toFixed(2)}`],
    ['單筆淨期望值 (Expectancy)', fmtPct(h.expectancy_pct), '+2.4% / 筆'],
    ['獲利因子 (Profit Factor)', h.profit_factor.toFixed(2), '> 1.90'],
    ['半凱利倉位參考 (Half-Kelly)', `${h.half_kelly_pct}%`, 'v5.2 動態 55%~90%'],
    ['估算夏普 / t-檢定值', `${h.sharpe_est.toFixed(2)} (t=${h.t_stat.toFixed(2)}, p=${h.p_value})`, `Sharpe ${bm.sharpe}`],
    ['最大回撤 (Max DD)', `${h.max_dd_pct.toFixed(2)}%`, `${bm.max_dd_pct}% (CAGR +${bm.cagr_pct}%)`],
  ];
  document.querySelector('#table-quant-health tbody').innerHTML = rows.map(r => `
    <tr><td><b>${r[0]}</b></td><td>${r[1]}</td><td class="muted">${r[2]}</td></tr>
  `).join('');

  // Discipline & Snapshots
  const disc = h.discipline;
  document.getElementById('discipline-summary').innerHTML = `
    <div class="level-box">
      <div class="kpi-label">★ 嚴格按系統執行</div>
      <div class="kpi-val ${retCls(disc.system_pnl)}" style="font-size:17px;">${disc.system_pnl >= 0 ? '+' : ''}${fmtMoney(disc.system_pnl)} 元</div>
      <div class="kpi-sub">共 ${disc.system_trades} 筆平倉</div>
    </div>
    <div class="level-box">
      <div class="kpi-label">⚠ 小明手癢違規單</div>
      <div class="kpi-val ${retCls(disc.violation_pnl)}" style="font-size:17px;">${disc.violation_pnl >= 0 ? '+' : ''}${fmtMoney(disc.violation_pnl)} 元</div>
      <div class="kpi-sub">共 ${disc.violation_trades} 筆平倉</div>
    </div>
  `;

  const ss = STATE.bootstrap.snapshot_stats || { total_live_rows: 0, live_days: 0 };
  document.getElementById('snapshot-stats-box').innerHTML =
    `已自動沉澱 <b>${ss.live_days}</b> 個交易日、共 <b>${ss.total_live_rows}</b> 筆實時 09:25 競價快照（存放於 <code>quant_state.db</code>，持續累積成你的獨家短線量化數據庫）。`;

  // Platform Architecture Status
  const pi = STATE.bootstrap.platform_info;
  document.getElementById('platform-arch-box').innerHTML =
    pi.strategies.map(s => `
      <div class="arch-item">
        <div class="arch-head">
          <span>[策略] ${esc(s.name)}</span>
          <span class="pill-tag ${s.status === 'ACTIVE' ? 'buy' : ''}">${esc(s.status)}</span>
        </div>
        <div class="muted">${esc(s.desc)}</div>
      </div>
    `).join('') +
    pi.adapters.map(a => `
      <div class="arch-item">
        <div class="arch-head">
          <span>[執行] ${esc(a.name)}</span>
          <span class="pill-tag ${a.status === 'ACTIVE' ? 'cyan' : (a.status === 'READY' ? 'gold' : '')}">${esc(a.status)}</span>
        </div>
        ${a.detail ? `<div class="muted">階段三條件：Windows + 券商 MiniQMT (xtquant) · 內建單筆上限 ${a.detail.safety_locks.max_single_order_yuan} 元與防重發鎖</div>` : ''}
      </div>
    `).join('');

  // Trade Journal
  document.getElementById('journal-count').textContent = `${bundle.trades.length} 筆`;
  document.querySelector('#table-journal tbody').innerHTML = bundle.trades.map(t => `
    <tr>
      <td>${esc(t.date)}</td>
      <td><span class="pill-tag ${t.action === 'BUY' ? 'gold' : 'cyan'}">${esc(t.action)}</span></td>
      <td class="clickable" onclick="jumpToKline('${esc(t.code)}')"><b>${esc(t.code)}</b> ${esc(t.name)}</td>
      <td>${esc(t.engine)}</td>
      <td>${Number(t.price).toFixed(2)}</td>
      <td>${t.shares}</td>
      <td>${fmtMoney(t.amount)}</td>
      <td>${Number(t.fee).toFixed(2)}</td>
      <td class="${retCls(t.net_ret_pct)}">${t.action === 'SELL' ? fmtPct(t.net_ret_pct) : '--'}</td>
      <td class="${retCls(t.pnl)}">${t.action === 'SELL' ? (t.pnl >= 0 ? '+' : '') + fmtMoney(t.pnl) : '--'}</td>
      <td><span class="pill-tag ${t.discipline === 'violation' ? 'blocked' : 'buy'}">${t.discipline === 'violation' ? '違規' : '系統'}</span></td>
      <td class="muted">${esc(t.note)}</td>
    </tr>
  `).join('') || '<tr><td colspan="12" class="muted">尚無實盤交易記錄。明早 09:25 觸發並於同花順成交後點「預檢確認 & 記帳」即自動寫入。</td></tr>';
}

function setCurveView(v) {
  STATE.curveView = v;
  document.getElementById('btn-curve-bench').classList.toggle('active', v === 'bench');
  document.getElementById('btn-curve-live').classList.toggle('active', v === 'live');
  drawEquityChart();
}

// ---------------- THSFUND-STYLE DRY-RUN ORDER MODAL ----------------

function openManualTradeModal(action) {
  openOrderModal(action, STATE.currentCode || '', 0, 100, 'MANUAL', 0);
}

function openOrderModal(action, code, price, shares, engine, theoPrice) {
  document.getElementById('ord-account-mode').value = STATE.accountMode;
  document.getElementById('ord-action').value = action;
  document.getElementById('ord-code').value = code;
  document.getElementById('ord-engine').value = engine || 'AUCT_ZHA';
  document.getElementById('ord-price').value = price ? Number(price).toFixed(2) : '';
  document.getElementById('ord-shares').value = shares || 100;
  document.getElementById('ord-theo-price').value = theoPrice ? Number(theoPrice).toFixed(2) : '';
  document.getElementById('ord-discipline').value = 'system';
  document.getElementById('ord-note').value = '';
  document.getElementById('modal-title').textContent =
    action === 'BUY' ? `買入下單預檢確認單（${code} · Dry-Run）` : `賣出離場預檢確認單（${code} · Dry-Run）`;
  document.getElementById('order-modal').classList.remove('hidden');
  runModalPreflight();
}

function closeOrderModal() {
  document.getElementById('order-modal').classList.add('hidden');
}

async function runModalPreflight() {
  const code = document.getElementById('ord-code').value.trim();
  const price = parseFloat(document.getElementById('ord-price').value || 0);
  const shares = parseInt(document.getElementById('ord-shares').value || 0, 10);
  if (!code || price <= 0 || shares <= 0) {
    document.getElementById('ord-preflight-box').innerHTML = '<span class="muted">請填寫完整代碼、成交價與股數以執行預檢...</span>';
    return;
  }
  try {
    const res = await apiPost('/api/order/preflight', {
      account_mode: document.getElementById('ord-account-mode').value,
      action: document.getElementById('ord-action').value,
      code, price, shares,
    });
    document.getElementById('ord-preflight-box').innerHTML =
      `<div><b>${esc(res.action)} ${esc(res.code)} ${esc(res.name)}</b> ｜ 金額合計：<b>${fmtMoney(res.est_total)} 元</b>（手續費 ${Number(res.est_fee).toFixed(2)} 元）</div>` +
      res.checks.map(c => `<div style="margin-top:4px;color:${c.pass ? '#4ade80' : '#fca5a5'};">${c.pass ? '✓' : '✕'} ${esc(c.text)}</div>`).join('');

    document.getElementById('ord-checklist-box').innerHTML = res.human_checklist.map((txt, i) => `
      <label class="chk-item">
        <input type="checkbox" class="ord-human-chk" id="chk-h-${i}" />
        <span>${esc(txt)}</span>
      </label>
    `).join('');
  } catch (e) {
    document.getElementById('ord-preflight-box').innerHTML = `<span class="up">預檢異常：${esc(e.message)}</span>`;
  }
}

async function submitOrderExecution() {
  const chks = Array.from(document.querySelectorAll('.ord-human-chk'));
  if (chks.length && !chks.every(c => c.checked)) {
    showToast('請先勾選所有防雷與紀律核對項目！', 3500);
    return;
  }
  try {
    const res = await apiPost('/api/order/execute', {
      account_mode: document.getElementById('ord-account-mode').value,
      action: document.getElementById('ord-action').value,
      code: document.getElementById('ord-code').value.trim(),
      engine: document.getElementById('ord-engine').value.trim(),
      price: parseFloat(document.getElementById('ord-price').value),
      shares: parseInt(document.getElementById('ord-shares').value, 10),
      theoretical_price: parseFloat(document.getElementById('ord-theo-price').value || 0),
      discipline: document.getElementById('ord-discipline').value,
      note: document.getElementById('ord-note').value,
    });
    STATE.bootstrap.account_live = res.account_live;
    STATE.bootstrap.account_paper = res.account_paper;
    closeOrderModal();
    renderTopbarStatus();
    renderLedgerTab();
    runWhatIfSimulation();
    showToast('成交紀錄已寫入帳本，自動更新 12% 退學防線與量化體檢！');
  } catch (e) {
    showToast('寫入帳本失敗：' + e.message, 4500);
  }
}

// Account Sync Modal
function openAccountSyncModal() {
  const bundle = activeAccountBundle();
  document.getElementById('sync-cash').value = bundle.account.cash;
  document.getElementById('sync-peak').value = bundle.account.peak_eq;
  const isPaper = STATE.accountMode === 'paper';
  document.getElementById('sync-peak-group').classList.toggle('hidden', isPaper);
  document.getElementById('sync-paper-hint').classList.toggle('hidden', !isPaper);
  document.getElementById('sync-modal').classList.remove('hidden');
}

function closeSyncModal() {
  document.getElementById('sync-modal').classList.add('hidden');
}

async function submitAccountSync() {
  try {
    const isPaper = STATE.accountMode === 'paper';
    const res = await apiPost('/api/account/sync', {
      account_mode: STATE.accountMode,
      reset: isPaper,
      cash: parseFloat(document.getElementById('sync-cash').value),
      peak_eq: isPaper ? null : parseFloat(document.getElementById('sync-peak').value),
    });
    STATE.bootstrap.account_live = res.account_live;
    STATE.bootstrap.account_paper = res.account_paper;
    closeSyncModal();
    renderTopbarStatus();
    renderLedgerTab();
    runWhatIfSimulation();
    showToast(isPaper ? '模擬盤已重置！' : '實盤帳本已校準！');
  } catch (e) {
    showToast('校準失敗：' + e.message);
  }
}

// ---------------- HIGH-DPI CANVAS CHARTS (ZERO EXTERNAL CDN) ----------------

function setupCanvas(id, height) {
  const canvas = document.getElementById(id);
  if (!canvas) return null;
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.parentElement.clientWidth || 700;
  canvas.width = Math.floor(w * dpr);
  canvas.height = Math.floor(height * dpr);
  canvas.style.height = height + 'px';
  const ctx = canvas.getContext('2d');
  ctx.scale(dpr, dpr);
  return { canvas, ctx, w, h: height };
}

function drawEmotionChart() {
  const trail = STATE.bootstrap?.eod?.trail_20d;
  if (!trail || !trail.length) return;
  const c = setupCanvas('emotion-canvas', 240);
  if (!c) return;
  const { ctx, w, h } = c;
  ctx.fillStyle = '#0c121e';
  ctx.fillRect(0, 0, w, h);

  const pad = { l: 38, r: 44, t: 24, b: 28 };
  const pw = w - pad.l - pad.r;
  const ph = h - pad.t - pad.b;
  const n = trail.length;
  const step = pw / n;

  const maxCnt = Math.max(45, ...trail.map(d => Math.max(d.zt, d.dt))) * 1.12;
  const minPzt = Math.min(-4, ...trail.map(d => d.pzt_avg));
  const maxPzt = Math.max(9.5, ...trail.map(d => d.pzt_avg));

  const yCnt = v => pad.t + ph * (1 - v / maxCnt);
  const yPzt = v => pad.t + ph * (1 - (v - minPzt) / (maxPzt - minPzt));

  // Horizontal grid
  ctx.strokeStyle = 'rgba(139,155,184,0.12)';
  ctx.lineWidth = 1;
  [0, 0.25, 0.5, 0.75, 1].forEach(f => {
    const y = pad.t + ph * f;
    ctx.beginPath(); ctx.moveTo(pad.l, y); ctx.lineTo(w - pad.r, y); ctx.stroke();
  });

  // 35 DT meltdown line
  const y35 = yCnt(35);
  ctx.save();
  ctx.setLineDash([4, 4]);
  ctx.strokeStyle = 'rgba(31,194,129,0.55)';
  ctx.beginPath(); ctx.moveTo(pad.l, y35); ctx.lineTo(w - pad.r, y35); ctx.stroke();
  ctx.setLineDash([]);
  ctx.fillStyle = 'rgba(12,18,30,0.82)';
  ctx.fillRect(pad.l + 3, y35 - 14, 62, 13);
  ctx.textAlign = 'left';
  ctx.fillStyle = '#1fc281';
  ctx.font = '10px monospace';
  ctx.fillText('跌停35熔斷', pad.l + 5, y35 - 4);

  // +8% PZT meltdown line
  const y8 = yPzt(8.0);
  ctx.setLineDash([4, 4]);
  ctx.strokeStyle = 'rgba(245,166,35,0.6)';
  ctx.beginPath(); ctx.moveTo(pad.l, y8); ctx.lineTo(w - pad.r, y8); ctx.stroke();
  ctx.setLineDash([]);
  ctx.fillStyle = 'rgba(12,18,30,0.82)';
  ctx.fillRect(w - pad.r - 72, y8 - 14, 70, 13);
  ctx.textAlign = 'right';
  ctx.fillStyle = '#f5a623';
  ctx.fillText('溢價+8%熔斷', w - pad.r - 4, y8 - 4);
  ctx.restore();

  // Bars: ZT (red) & DT (green)
  const bw = Math.max(4, step * 0.34);
  trail.forEach((d, i) => {
    const cx = pad.l + (i + 0.5) * step;
    const hZt = pad.t + ph - yCnt(d.zt);
    ctx.fillStyle = 'rgba(242,85,90,0.75)';
    ctx.fillRect(cx - bw - 1, yCnt(d.zt), bw, hZt);

    const hDt = pad.t + ph - yCnt(d.dt);
    ctx.fillStyle = 'rgba(31,194,129,0.8)';
    ctx.fillRect(cx + 1, yCnt(d.dt), bw, hDt);

    // Top max board tag
    ctx.fillStyle = '#e6edf8';
    ctx.font = '10px monospace';
    ctx.textAlign = 'center';
    ctx.fillText(`${d.max_b}B`, cx, 14);

    // X date label
    if (i % Math.max(1, Math.floor(n / 8)) === 0 || i === n - 1) {
      ctx.fillStyle = '#8b9bb8';
      ctx.fillText(d.date.slice(5), cx, h - 8);
    }
  });

  // PZT Avg Line (gold)
  ctx.strokeStyle = '#f5a623';
  ctx.lineWidth = 2;
  ctx.beginPath();
  trail.forEach((d, i) => {
    const cx = pad.l + (i + 0.5) * step;
    const y = yPzt(d.pzt_avg);
    if (i === 0) ctx.moveTo(cx, y); else ctx.lineTo(cx, y);
  });
  ctx.stroke();

  // Dots on PZT line
  trail.forEach((d, i) => {
    const cx = pad.l + (i + 0.5) * step;
    const y = yPzt(d.pzt_avg);
    ctx.fillStyle = '#f5a623';
    ctx.beginPath(); ctx.arc(cx, y, 2.7, 0, Math.PI * 2); ctx.fill();
  });

  // Axis labels
  ctx.textAlign = 'right';
  ctx.fillStyle = '#8b9bb8';
  ctx.font = '10px monospace';
  ctx.fillText(Math.round(maxCnt), pad.l - 5, pad.t + 8);
  ctx.fillText('0', pad.l - 5, pad.t + ph);
  ctx.textAlign = 'left';
  ctx.fillStyle = '#f5a623';
  ctx.fillText(`+${maxPzt.toFixed(0)}%`, w - pad.r + 5, pad.t + 8);
  ctx.fillText(`${minPzt.toFixed(0)}%`, w - pad.r + 5, pad.t + ph);
}

function drawKlineChart() {
  const k = STATE.currentKline;
  if (!k || !k.bars || !k.bars.length) return;
  const c = setupCanvas('kline-canvas', 410);
  if (!c) return;
  const { canvas, ctx, w, h } = c;
  const bars = k.bars;
  const n = bars.length;

  ctx.fillStyle = '#0c121e';
  ctx.fillRect(0, 0, w, h);

  const pad = { l: 12, r: 64, t: 18, b: 24 };
  const priceH = 278;
  const volTop = pad.t + priceH + 14;
  const volH = h - volTop - pad.b;
  const plotW = w - pad.l - pad.r - 28; // leave right space for tomorrow trigger band!

  // Price bounds include overlay lines if reasonably close
  let minP = Math.min(...bars.map(b => b.low));
  let maxP = Math.max(...bars.map(b => b.high));
  const wl = k.watchlist;
  const ov = k.v52_overlay;
  if (ov) {
    maxP = Math.max(maxP, ov.next_zt);
    minP = Math.min(minP, ov.trig_lo);
  }
  if (wl) {
    [wl.cost_price, wl.res_price, wl.sup_price].forEach(p => {
      if (p > 0 && p < maxP * 1.45 && p > minP * 0.65) {
        maxP = Math.max(maxP, p);
        minP = Math.min(minP, p);
      }
    });
  }
  const span = Math.max(0.05, maxP - minP);
  maxP += span * 0.06;
  minP -= span * 0.06;

  const yP = p => pad.t + priceH * (1 - (p - minP) / (maxP - minP));
  const maxAmt = Math.max(1, ...bars.map(b => b.amt));
  const yV = a => volTop + volH * (1 - a / maxAmt);
  const step = plotW / n;
  const cw = Math.max(2.5, step * 0.64);

  // Grid & Right Price Axis
  ctx.strokeStyle = 'rgba(139,155,184,0.1)';
  ctx.font = '10.5px monospace';
  ctx.fillStyle = '#8b9bb8';
  ctx.textAlign = 'left';
  for (let i = 0; i <= 4; i++) {
    const p = minP + (maxP - minP) * (i / 4);
    const y = yP(p);
    ctx.beginPath(); ctx.moveTo(pad.l, y); ctx.lineTo(w - pad.r, y); ctx.stroke();
    ctx.fillText(p.toFixed(2), w - pad.r + 5, y + 3);
  }

  // Trigger Zone Band (Matswm86 style structural zone!)
  if (ov) {
    const yHi = yP(ov.trig_hi);
    const yLo = yP(ov.trig_lo);
    ctx.fillStyle = 'rgba(245,166,35,0.16)';
    ctx.fillRect(pad.l + plotW - step * 3, yHi, step * 3 + 26, Math.max(2, yLo - yHi));
    ctx.strokeStyle = 'rgba(245,166,35,0.8)';
    ctx.setLineDash([3, 3]);
    ctx.beginPath(); ctx.moveTo(pad.l + plotW - step * 3, yHi); ctx.lineTo(w - pad.r, yHi); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(pad.l + plotW - step * 3, yLo); ctx.lineTo(w - pad.r, yLo); ctx.stroke();
    ctx.setLineDash([]);
    ctx.fillStyle = '#f5a623';
    ctx.fillText('觸發帶', w - pad.r + 5, (yHi + yLo) / 2 + 3);
  }

  // Watchlist Cost / Res / Sup horizontal structural lines
  const drawStructLine = (price, color, label) => {
    if (!price || price <= 0 || price > maxP || price < minP) return;
    const y = yP(price);
    ctx.save();
    ctx.setLineDash([5, 4]);
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.2;
    ctx.beginPath(); ctx.moveTo(pad.l, y); ctx.lineTo(w - pad.r, y); ctx.stroke();
    ctx.fillStyle = color;
    ctx.fillRect(w - pad.r + 2, y - 7, 58, 14);
    ctx.fillStyle = '#0a0e17';
    ctx.font = 'bold 10px monospace';
    ctx.fillText(`${label}${price.toFixed(2)}`, w - pad.r + 4, y + 3);
    ctx.restore();
  };
  if (wl) {
    drawStructLine(wl.cost_price, '#f87171', '本');
    drawStructLine(wl.res_price, '#f5a623', '壓');
    drawStructLine(wl.sup_price, '#38bdf8', '撐');
  }

  // Candles & Volume bars
  bars.forEach((b, i) => {
    const cx = pad.l + (i + 0.5) * step;
    const isUp = b.close >= b.open;
    const col = isUp ? '#f2555a' : '#1fc281';

    // Wick
    ctx.strokeStyle = col;
    ctx.lineWidth = 1.1;
    ctx.beginPath(); ctx.moveTo(cx, yP(b.high)); ctx.lineTo(cx, yP(b.low)); ctx.stroke();

    // Body
    const yTop = yP(Math.max(b.open, b.close));
    const yBot = yP(Math.min(b.open, b.close));
    ctx.fillStyle = col;
    ctx.fillRect(cx - cw / 2, yTop, cw, Math.max(1.5, yBot - yTop));

    // ZT / Zha markers
    if (b.is_zt) {
      ctx.fillStyle = '#f2555a';
      ctx.beginPath(); ctx.arc(cx, yP(b.high) - 5, 2.8, 0, Math.PI * 2); ctx.fill();
    } else if (b.was_zha) {
      ctx.strokeStyle = '#f5a623';
      ctx.lineWidth = 1.4;
      ctx.beginPath(); ctx.arc(cx, yP(b.high) - 5, 3.0, 0, Math.PI * 2); ctx.stroke();
    }

    // Volume
    ctx.fillStyle = isUp ? 'rgba(242,85,90,0.45)' : 'rgba(31,194,129,0.45)';
    ctx.fillRect(cx - cw / 2, yV(b.amt), cw, volTop + volH - yV(b.amt));

    // Date ticks (avoid edge clipping & last-tick overlap)
    const tickStep = Math.max(1, Math.floor(n / 5));
    const isTick = (i === 0) || (i === n - 1) || (i % tickStep === 0 && (n - 1 - i) >= Math.ceil(tickStep * 0.6));
    if (isTick) {
      ctx.fillStyle = '#8b9bb8';
      ctx.textAlign = i === 0 ? 'left' : (i === n - 1 ? 'right' : 'center');
      ctx.font = '10px monospace';
      ctx.fillText(b.date.slice(2), i === 0 ? pad.l : cx, h - 7);
    }
  });

  // Moving averages: MA5, MA20, MA60
  const drawMA = (key, color) => {
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.3;
    ctx.beginPath();
    let started = false;
    bars.forEach((b, i) => {
      if (b[key] == null) return;
      const cx = pad.l + (i + 0.5) * step;
      const y = yP(b[key]);
      if (!started) { ctx.moveTo(cx, y); started = true; } else ctx.lineTo(cx, y);
    });
    ctx.stroke();
  };
  drawMA('ma5', '#f8fafc');
  drawMA('ma20', '#c084fc');
  drawMA('ma60', '#38bdf8');

  // Crosshair hover
  if (STATE.klineHoverIdx >= 0 && STATE.klineHoverIdx < n) {
    const i = STATE.klineHoverIdx;
    const b = bars[i];
    const cx = pad.l + (i + 0.5) * step;
    ctx.save();
    ctx.setLineDash([3, 3]);
    ctx.strokeStyle = 'rgba(230,237,248,0.45)';
    ctx.beginPath(); ctx.moveTo(cx, pad.t); ctx.lineTo(cx, h - pad.b); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(pad.l, yP(b.close)); ctx.lineTo(w - pad.r, yP(b.close)); ctx.stroke();
    ctx.restore();
    updateKlineOhlcBar(b);
  }

  // Bind mouse events once
  if (!canvas._bound) {
    canvas._bound = true;
    canvas.addEventListener('mousemove', e => {
      const rect = canvas.getBoundingClientRect();
      const x = e.clientX - rect.left;
      const barsNow = STATE.currentKline?.bars || [];
      if (!barsNow.length) return;
      const plotWNow = rect.width - 12 - 64 - 28;
      const idx = Math.floor((x - 12) / (plotWNow / barsNow.length));
      if (idx >= 0 && idx < barsNow.length && idx !== STATE.klineHoverIdx) {
        STATE.klineHoverIdx = idx;
        drawKlineChart();
      }
    });
    canvas.addEventListener('mouseleave', () => {
      STATE.klineHoverIdx = -1;
      if (STATE.currentKline?.latest) updateKlineOhlcBar(STATE.currentKline.latest);
      drawKlineChart();
    });
  }
}

function drawEquityChart() {
  const c = setupCanvas('equity-canvas', 230);
  if (!c) return;
  const { ctx, w, h } = c;
  ctx.fillStyle = '#0c121e';
  ctx.fillRect(0, 0, w, h);

  const pad = { l: 56, r: 18, t: 20, b: 26 };
  const pw = w - pad.l - pad.r;
  const ph = h - pad.t - pad.b;

  if (STATE.curveView === 'bench' && STATE.bootstrap?.benchmark_curve?.points?.length) {
    const pts = STATE.bootstrap.benchmark_curve.points;
    document.getElementById('eq-chart-title').textContent = 'v5.2 退學熔斷矛 4 年驗證資金曲線（對數坐標 · 2萬→67.7萬 vs 滬深300）';
    const logs = pts.map(p => Math.log10(Math.max(1000, p.v52)));
    const hsLogs = pts.map(p => Math.log10(Math.max(1000, p.hs300)));
    const minL = Math.min(...logs, ...hsLogs) - 0.05;
    const maxL = Math.max(...logs, ...hsLogs) + 0.05;
    const yL = v => pad.t + ph * (1 - (Math.log10(Math.max(1000, v)) - minL) / (maxL - minL));
    const xI = i => pad.l + (pw * i) / Math.max(1, pts.length - 1);

    // Grid
    ctx.strokeStyle = 'rgba(139,155,184,0.12)';
    ctx.fillStyle = '#8b9bb8';
    ctx.font = '10px monospace';
    ctx.textAlign = 'right';
    [20000, 50000, 150000, 500000].forEach(val => {
      if (Math.log10(val) >= minL && Math.log10(val) <= maxL) {
        const y = yL(val);
        ctx.beginPath(); ctx.moveTo(pad.l, y); ctx.lineTo(w - pad.r, y); ctx.stroke();
        ctx.fillText((val / 10000).toFixed(0) + '萬', pad.l - 6, y + 3);
      }
    });

    // HS300
    ctx.strokeStyle = 'rgba(139,155,184,0.5)';
    ctx.lineWidth = 1.4;
    ctx.beginPath();
    pts.forEach((p, i) => { const x = xI(i), y = yL(p.hs300); if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y); });
    ctx.stroke();

    // v5.2 curve
    ctx.strokeStyle = '#f2555a';
    ctx.lineWidth = 2.2;
    ctx.beginPath();
    pts.forEach((p, i) => { const x = xI(i), y = yL(p.v52); if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y); });
    ctx.stroke();

    ctx.fillStyle = '#8b9bb8';
    const xTicks = [
      { idx: 0, align: 'left' },
      { idx: Math.floor(pts.length / 2), align: 'center' },
      { idx: pts.length - 1, align: 'right' },
    ];
    xTicks.forEach(t => {
      ctx.textAlign = t.align;
      ctx.fillText(pts[t.idx].date.slice(0, 7), xI(t.idx), h - 8);
    });
  } else {
    const bundle = activeAccountBundle();
    const pts = bundle?.health?.equity_curve || [];
    document.getElementById('eq-chart-title').textContent = `${bundle.adapter_name} · 資金曲線（含 12% 退學警戒線）`;
    const vals = pts.map(p => p.equity);
    const peak = bundle.health.peak_eq;
    const defLine = peak * 0.88;
    const minV = Math.min(...vals, defLine) * 0.98;
    const maxV = Math.max(...vals, peak) * 1.02;
    const yV = v => pad.t + ph * (1 - (v - minV) / Math.max(1, maxV - minV));
    const xI = i => pad.l + (pw * i) / Math.max(1, pts.length - 1);

    // 12% Tuixue defense line
    const yDef = yV(defLine);
    ctx.save();
    ctx.setLineDash([4, 4]);
    ctx.strokeStyle = 'rgba(245,166,35,0.7)';
    ctx.beginPath(); ctx.moveTo(pad.l, yDef); ctx.lineTo(w - pad.r, yDef); ctx.stroke();
    ctx.fillStyle = '#f5a623';
    ctx.font = '10px monospace';
    ctx.fillText(`12%防線 ${defLine.toFixed(0)}`, pad.l + 4, yDef - 4);
    ctx.restore();

    ctx.strokeStyle = '#38bdf8';
    ctx.lineWidth = 2.2;
    ctx.beginPath();
    pts.forEach((p, i) => { const x = xI(i), y = yV(p.equity); if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y); });
    ctx.stroke();
    pts.forEach((p, i) => {
      ctx.fillStyle = '#38bdf8';
      ctx.beginPath(); ctx.arc(xI(i), yV(p.equity), 3.5, 0, Math.PI * 2); ctx.fill();
    });
    ctx.fillStyle = '#8b9bb8';
    ctx.font = '10px monospace';
    ctx.textAlign = 'right';
    ctx.fillText(maxV.toFixed(0), pad.l - 5, pad.t + 8);
    ctx.fillText(minV.toFixed(0), pad.l - 5, pad.t + ph);
  }
}

// Start!
document.addEventListener('DOMContentLoaded', initPlatform);
