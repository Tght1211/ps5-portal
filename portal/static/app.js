'use strict';

const $ = id => document.getElementById(id);
let csrf = '';
let dashboard = null;
let period = 'day';
let anchor = today();
let tab = 'overview';
let auth = false;
let initializedSettings = false;
let testing = false;
let testController = null;
let browserSpeedMode = 'internet';
let eventsCache = [];
let eventFilter = 'all';
let latestRecordData = null;
let homeAt = 0;
let chartRequest = 0;
let toastTimer;

function today() {
  return new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Shanghai',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).format(new Date());
}

function when(value, full = false) {
  if (value == null) return '未记录';
  const d = typeof value === 'number' ? new Date(value * 1000) : new Date(value);
  return d.toLocaleString('zh-CN', {
    timeZone: 'Asia/Shanghai',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    ...(full ? { year: 'numeric' } : {}),
  });
}

function duration(seconds) {
  if (seconds == null) return '—';
  if (seconds === 0) return '0 分钟';
  if (seconds < 60) return '不足 1 分钟';
  const m = Math.floor(seconds / 60);
  return m >= 60 ? `${Math.floor(m / 60)} 小时 ${m % 60} 分` : `${m} 分钟`;
}

function shortTime(seconds) {
  if (seconds == null) return '—';
  if (seconds === 0) return '0';
  return (seconds / 3600).toFixed(seconds >= 3600 ? 1 : 2) + 'h';
}

function bytes(value) {
  if (value == null) return '—';
  if (value >= 1e9) return (value / 1e9).toFixed(2) + ' GB';
  if (value >= 1e6) return (value / 1e6).toFixed(1) + ' MB';
  if (value >= 1e3) return (value / 1e3).toFixed(0) + ' KB';
  return Math.round(value) + ' B';
}

function speed(value) {
  return value == null ? '—' : value.toFixed(value < 10 ? 2 : 1) + ' Mbps';
}

function text(id, value) {
  const el = $(id);
  if (el) el.textContent = value;
}

function setDot(id, tone) {
  const el = $(id);
  if (!el) return;
  el.classList.remove('good', 'warn', 'bad');
  if (tone) el.classList.add(tone);
}

function setValTone(id, tone) {
  const el = $(id);
  if (!el) return;
  el.classList.remove('good', 'warn', 'bad');
  if (tone) el.classList.add(tone);
}

function notice(id, msg) {
  text(id, msg || '');
  $(id).hidden = !msg;
}

function toast(message) {
  text('toast', message);
  $('toast').hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { $('toast').hidden = true; }, 3800);
}

async function api(path, body, options = {}) {
  const method = body === undefined ? 'GET' : 'POST';
  const headers = { ...options.headers };
  if (method === 'POST') {
    headers['X-CSRF-Token'] = csrf;
    headers['Content-Type'] = 'application/json';
  }
  const response = await fetch('/api' + path, {
    ...options,
    method,
    cache: 'no-store',
    credentials: 'same-origin',
    headers,
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
  let result;
  try { result = await response.json(); } catch { throw Error('服务返回异常，请稍后重试'); }
  if (!response.ok) {
    if (response.status === 401 && path !== '/login') {
      signedOut();
      const renewed = await fetch('/api/session', { cache: 'no-store', credentials: 'same-origin' });
      csrf = (await renewed.json()).csrf;
    }
    throw Error(result.error || '请求未完成');
  }
  return result;
}

function signedOut() {
  auth = false;
  resetConsole();
  ddnsUI.loaded = false;
  ddnsUI.busy = false;
  ddnsUI.dirty = false;
  ddnsUI.data = null;
  $('ddns-secret').value = '';
  setPasswordVisible(false);
  clearTimeout(toastTimer);
  $('toast').hidden = true;
  $('guide-modal').hidden = true;
  $('shell').hidden = true;
  $('login').hidden = false;
  initializedSettings = false;
}

async function signIn() {
  auth = true;
  $('login').hidden = true;
  $('shell').hidden = false;
  $('record-date').value = anchor;
  requestAnimationFrame(moveNavSlider);
  await refresh();
}

function moveNavSlider() {
  const slider = $('nav-slider');
  const active = document.querySelector('#top-tabs .top-tab.active');
  if (!slider || !active || !active.offsetWidth) return;
  slider.style.width = `${active.offsetWidth}px`;
  slider.style.transform = `translateX(${active.offsetLeft - 3}px)`;
  slider.classList.add('ready');
}
window.addEventListener('resize', () => { if (auth) moveNavSlider(); });

function switchTab(next) {
  tab = next;
  document.querySelectorAll('.page').forEach(x => {
    const show = x.id === next;
    x.hidden = !show;
    x.classList.remove('entering');
    if (show) {
      void x.offsetWidth;
      x.classList.add('entering');
    }
  });
  document.querySelectorAll('.top-tab, .dock-btn').forEach(x => {
    const active = x.dataset.tab === next;
    x.classList.toggle('active', active);
    x.setAttribute('aria-current', active ? 'page' : 'false');
  });
  requestAnimationFrame(moveNavSlider);
  window.scrollTo({ top: 0, behavior: 'instant' });
  if (next === 'records') loadRecords().catch(e => toast(e.message));
  if (next === 'network') { loadEvents(); loadDoctorLatest(); }
  if (next === 'settings') {
    loadConfigHistory().catch(e => toast(e.message));
    loadConsole();
    resumeConsoleSearch();
    loadAccess();
    loadDdns();
    if (dashboard?.username && !$('account-username').value) $('account-username').value = dashboard.username;
  }
}

function renderHost(targetId, value, emptyText = '暂未取得公网 IPv6') {
  const root = $(targetId);
  root.replaceChildren();
  if (!value) { root.textContent = emptyText; return; }
  if (!value.includes(':')) { root.textContent = value; return; }
  const parts = value.split(':');
  parts.forEach((part, i) => {
    root.append(document.createTextNode(part + (i < parts.length - 1 ? ':' : '')));
    if (i < parts.length - 1) root.append(document.createElement('wbr'));
  });
}

async function refresh() {
  if (!auth) return;
  try {
    const data = await api('/dashboard');
    dashboard = data;
    renderDashboard(data);
    if (Date.now() - homeAt > 30000) { await loadHome(); homeAt = Date.now(); }
    if (tab === 'records') await loadRecords();
    if (tab === 'settings' && !consoleUI.busy) await loadConsole();
  } catch (e) {
    if (auth) {
      setDot('live-dot', 'warn');
      setDot('brand-dot', 'warn');
      text('live-status', '更新中断');
      toast(e.message);
    }
  }
}

function renderBrowserSpeed() {
  if (!dashboard) return;
  const sessions = dashboard.relay?.sessions || [];
  const internet = browserSpeedMode === 'internet';
  const rec = internet ? (dashboard.internetSpeed || {}) : (dashboard.clientSpeed || {});
  text('browser-down', speed(rec.downloadMbps));
  text('browser-up', speed(rec.uploadMbps));
  text('browser-latency', rec.latencyMs ? `响应 ${rec.latencyMs.toFixed(0)} ms · ${when(rec.at)}` : '响应时间 —');
  if (!testing) {
    $('browser-test').disabled = sessions.length > 0 || dashboard.stale;
    text('browser-test-state', sessions.length ? '串流进行中，空闲后再测' : rec.at ? `上次采样 ${when(rec.at)}` : '约 12 MB 短时采样');
  }
}

function renderDashboard(d) {
  text('player-name', d.username || '');
  text('snav-account-sub', d.username || '登录与改密');
  const r = d.relay || {};
  if (r.ps5) text('snav-console-sub', r.ps5);
  const ready = r.running && r.addressValid && r.listenersValid && r.ps5Valid && !d.stale && !d.error;
  const tone = ready ? 'good' : 'warn';
  setDot('live-dot', tone);
  setDot('brand-dot', tone);
  text('live-status', ready ? '主机就绪' : d.stale ? '等待采样' : '需要检查');
  text('updated', d.sampledAt ? when(d.sampledAt).split(' ').pop() : '—');

  text('ps5-state', r.ps5Valid ? 'PlayStation 5 在线' : r.ps5 ? 'PlayStation 5 暂未响应' : 'PlayStation 5 待核对');
  const lanTag = $('ps5-lan-tag');
  if (r.ps5) {
    lanTag.textContent = `内网 ${r.ps5}`;
    lanTag.hidden = false;
  } else {
    lanTag.hidden = true;
  }

  const ddns = d.ddns || null;
  const useDdns = Boolean(ddns && ddns.enabled && ddns.domain);
  const badge = $('hero-ddns-badge');
  if (useDdns) {
    text('hero-addr-hint', '固定远程域名（推荐）· 运营商换 IPv6 自动跟随，直接填入串流软件');
    renderHost('host-primary', ddns.domain);
    badge.textContent = ddns.running ? '自动同步中' : '同步已暂停';
    badge.classList.toggle('warn', !ddns.running);
    badge.hidden = false;
    $('copy-primary').disabled = false;
    $('copy-primary').querySelector('span').textContent = '复制连接地址';
    $('hero-fallback-row').hidden = !r.host;
    if (r.host) renderHost('host-ip', r.host);
    $('copy-ip').disabled = !r.host || !r.addressValid;
  } else {
    text('hero-addr-hint', '公网 IPv6 直连地址 · 直接填入串流软件');
    renderHost('host-primary', r.host);
    badge.hidden = true;
    $('copy-primary').disabled = !r.host || !r.addressValid;
    $('copy-primary').querySelector('span').textContent = '复制 IPv6';
    $('hero-fallback-row').hidden = true;
  }

  const change = r.addressChange;
  const eventKey = change ? `${change.changedAt}|${change.newHost}` : null;
  const previous = localStorage.getItem('ps5.lastSeenHost');
  const key = eventKey || r.host;
  if (r.host && ((eventKey && localStorage.getItem('ps5.ackHost') !== eventKey) || (previous && previous !== r.host))) {
    $('address-change').hidden = false;
    text('change-detail', `${change ? when(change.changedAt, true) : '刚刚'} 前缀变更，复制上方新地址即可，无需重新配对。`);
    $('ack-change').onclick = () => { localStorage.setItem('ps5.ackHost', key); $('address-change').hidden = true; };
  }
  if (r.host) localStorage.setItem('ps5.lastSeenHost', r.host);

  const sessions = r.sessions || [];
  const liveNow = sessions.length > 0;
  $('hero-card').classList.toggle('live', liveNow);
  setDot('conn-dot', liveNow ? 'good' : '');
  text('connection-title', liveNow ? `${sessions.length} 个远程连接进行中` : '当前空闲');
  text('connection-detail', liveNow ? '· 正在记录时长与流量' : '· 随时可连入');

  text('topo-remote-sub', liveNow ? `${sessions.length} 路串流中` : '随时可连');
  text('topo-v6-title', useDdns ? 'DDNS 域名' : '公网 IPv6');
  text('topo-v6-sub', useDdns ? ddns.domain : (r.host ? '直连入口' : '待获取'));
  text('topo-mac-sub', r.running ? 'sing-box 运行中' : '转发未运行');
  text('topo-ps5-sub', r.ps5 ? (r.ps5Valid ? r.ps5 : `${r.ps5} 待响应`) : '未绑定');

  const t = d.traffic || {};
  const available = t.available && !d.stale;
  text('live-sent', available ? speed(t.sentMbps) : '—');
  text('live-received', available ? speed(t.receivedMbps) : '—');
  text('traffic-live', available ? '实时监测' : '等待采样');

  const hs = d.homeSpeed || {};
  text('home-up', speed(hs.uploadMbps));
  text('home-down', speed(hs.downloadMbps));
  text('overview-home-up', speed(hs.uploadMbps));
  text('overview-home-note', hs.completedAt ? `下行 ${speed(hs.downloadMbps)}` : '尚未测速');
  text('home-speed-note', hs.completedAt ? `${when(hs.completedAt, true)} · ${hs.provider}${hs.idleLatencyMs ? ` · ${hs.idleLatencyMs.toFixed(1)} ms` : ''}` : '尚无测速记录');
  text('home-speed-state', d.homeSpeedStatus?.message || '空闲时可测速');
  $('home-test').disabled = sessions.length > 0 || d.stale || d.homeSpeedStatus?.state === 'running';

  if (testing && sessions.length) testController?.abort();
  renderBrowserSpeed();

  const advice = d.recommendation || {};
  text('recommended-kbps', advice.bitrateKbps ? advice.bitrateKbps.toLocaleString() : '—');
  if (advice.bitrateKbps) text('snav-bitrate-sub', `建议 ${(advice.bitrateKbps / 1000).toFixed(1)} Mbps`);
  const arc = $('bitrate-arc');
  if (arc) {
    const ratio = advice.bitrateKbps ? Math.max(0.08, Math.min(1, advice.bitrateKbps / 30000)) : 0;
    arc.style.strokeDashoffset = String(Math.round(245 * (1 - ratio)));
  }
  text('recommended-specs', advice.resolution && advice.fps ? `${advice.resolution} · ${advice.fps} FPS` : '—');
  text('recommendation-meta', advice.bitrateKbps ? (advice.provisional ? '参考起点' : `基于家中实测上行 · 置信度${advice.confidence === 'medium' ? '中' : '低'}`) : '等待测速');
  text('recommendation-reason', advice.reason || '');
  $('copy-recommendation').disabled = !advice.bitrateKbps;
  $('apply-recommendation').disabled = !advice.bitrateKbps;

  if (!initializedSettings && d.bitrate) {
    $('bitrate').value = d.bitrate.kbps;
    $('resolution').value = d.bitrate.resolution;
    $('fps').value = d.bitrate.fps;
    $('bitrate-note').value = d.bitrate.note || '';
    initializedSettings = true;
  }
  if (d.bitrate) text('bitrate-saved', when(d.bitrate.savedAt));
}

/* Theme management: Apple Pure Light (default) / Luminous Titanium Dark */
function applyTheme(mode) {
  const theme = mode === 'dark' ? 'dark' : 'light';
  document.documentElement.setAttribute('data-theme', theme);
  localStorage.setItem('ps5.theme', theme);
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute('content', theme === 'dark' ? '#121316' : '#f5f5f7');
  const iconHref = theme === 'dark' ? '#i-sun' : '#i-moon';
  ['theme-toggle', 'theme-toggle-login'].forEach(id => {
    const btn = $(id);
    if (btn) btn.querySelector('use').setAttribute('href', iconHref);
  });
}
function toggleTheme() {
  applyTheme(document.documentElement.getAttribute('data-theme') === 'dark' ? 'light' : 'dark');
}
applyTheme(localStorage.getItem('ps5.theme') || 'light');

function setGauge(id, pct, tone) {
  const el = $(id);
  if (!el) return;
  el.style.width = `${Math.max(0, Math.min(100, pct))}%`;
  el.className = tone || '';
}

function drawChart(id, bars, kind, interactive) {
  const root = $(id);
  root.replaceChildren();
  const maxRaw = Math.max(...bars.map(x => x.seconds || 0), 0);
  const maxHours = Math.max(1, Math.ceil((maxRaw / 3600) * 1.15));
  const maxSec = maxHours * 3600;

  const grid = document.createElement('div');
  grid.className = 'bars-grid';
  [maxHours, maxHours / 2, 0].forEach(val => {
    const line = document.createElement('div');
    line.className = 'bars-grid-line';
    const lbl = document.createElement('span');
    lbl.textContent = val === 0 ? '0h' : (Number.isInteger(val) ? `${val}h` : `${val.toFixed(1)}h`);
    line.append(lbl);
    grid.append(line);
  });

  const barRow = document.createElement('div');
  barRow.className = 'bars' + (bars.length > 12 ? ' dense' : '');
  const lblRow = document.createElement('div');
  lblRow.className = 'bars-labels';
  const todayStr = today();

  bars.forEach((bar, index) => {
    const col = document.createElement('div');
    col.className = 'bar-col';
    const val = document.createElement('span');
    val.className = 'bar-val';
    val.textContent = bar.seconds ? shortTime(bar.seconds) : '';
    const rail = document.createElement('div');
    rail.className = 'bar-rail';
    const fill = document.createElement('button');
    fill.type = 'button';
    fill.className = 'bar-fill';
    if (!bar.seconds) fill.classList.add('empty');
    if (bar.key.startsWith(todayStr)) fill.classList.add('current');
    fill.style.height = bar.seconds ? `${Math.max(10, Math.round((bar.seconds / maxSec) * 100))}%` : '4px';
    fill.style.animationDelay = `${Math.min(index, 14) * 32}ms`;
    fill.title = `${bar.label} · ${duration(bar.seconds)}`;
    fill.onclick = () => {
      if (interactive && bar.seconds != null && kind !== 'day') {
        anchor = bar.key.slice(0, 10);
        period = kind === 'year' ? 'month' : 'day';
        $('record-date').value = anchor;
        setPeriod();
      } else {
        toast(fill.title);
      }
    };
    rail.append(fill);
    col.append(val, rail);
    barRow.append(col);

    const lbl = document.createElement('span');
    lbl.className = 'bar-lbl' + (bar.key.startsWith(todayStr) ? ' today' : '');
    lbl.textContent = bars.length > 12 ? (index % Math.ceil(bars.length / 7) === 0 ? bar.label : '') : bar.label;
    lblRow.append(lbl);
  });

  grid.append(barRow);
  root.append(grid, lblRow);

  if (id === 'home-chart') {
    const sumEl = $('home-week-summary');
    if (sumEl) {
      const activeBars = bars.filter(x => (x.seconds || 0) > 0);
      const totalSec = activeBars.reduce((s, x) => s + (x.seconds || 0), 0);
      const peak = activeBars.reduce((best, x) => (!best || x.seconds > best.seconds ? x : best), null);
      if (peak) {
        sumEl.replaceChildren();
        const left = document.createElement('span');
        left.textContent = `活跃 ${activeBars.length} 天 · 日均 ${duration(Math.round(totalSec / Math.max(1, activeBars.length)))}`;
        const right = document.createElement('span');
        right.textContent = `峰值 ${peak.label} (${shortTime(peak.seconds)})`;
        sumEl.append(left, right);
      } else {
        sumEl.textContent = '本周暂未产生远程游玩时长';
      }
    }
  }
}

function timeOfDay(value, date, end = false) {
  const start = new Date(date + 'T00:00:00+08:00').getTime() / 1000;
  if (end && value >= start + 86400) return '24:00';
  return new Intl.DateTimeFormat('zh-CN', {
    timeZone: 'Asia/Shanghai',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
  }).format(new Date(value * 1000));
}

/* Merge fragmented short reconnects (gap <= 15m) into clean human play sessions */
function mergePlayPeriods(periods, gapSec = 900) {
  if (!periods || !periods.length) return [];
  const sorted = [...periods].sort((a, b) => a.start - b.start);
  const merged = [];
  for (const row of sorted) {
    const prev = merged[merged.length - 1];
    if (prev && row.start - prev.end <= gapSec) {
      prev.end = Math.max(prev.end, row.end);
      prev.seconds += row.seconds || 0;
      prev.ongoing = prev.ongoing || !!row.ongoing;
      prev.count += 1;
    } else {
      merged.push({
        start: row.start,
        end: row.end,
        seconds: row.seconds || 0,
        ongoing: !!row.ongoing,
        count: 1,
      });
    }
  }
  return merged;
}

function renderSchedule(id, data, compact) {
  const root = $(id);
  root.replaceChildren();
  const periods = data.playPeriods || [];
  const start = new Date(data.start + 'T00:00:00+08:00').getTime() / 1000;
  const nowSec = Date.now() / 1000;
  const isToday = data.start === today();

  const wrap = document.createElement('div');
  wrap.className = 'day-timeline';
  const track = document.createElement('div');
  track.className = 'day-track';
  periods.forEach(row => {
    const mark = document.createElement('button');
    mark.type = 'button';
    mark.className = 'day-period' + (row.ongoing ? ' ongoing' : '');
    mark.style.left = `${Math.max(0, (row.start - start) / 864)}%`;
    mark.style.width = `${Math.min(100, Math.max(0.7, (row.end - row.start) / 864))}%`;
    mark.title = `${timeOfDay(row.start, data.start)} — ${timeOfDay(row.end, data.start, true)} · ${duration(row.seconds)}`;
    mark.onclick = () => toast(mark.title);
    track.append(mark);
  });
  if (isToday && nowSec >= start && nowSec <= start + 86400) {
    const needle = document.createElement('span');
    needle.className = 'day-now-needle';
    needle.style.left = `${((nowSec - start) / 864).toFixed(2)}%`;
    needle.title = `当前时间 ${timeOfDay(nowSec, data.start)}`;
    track.append(needle);
  }
  const ticks = document.createElement('div');
  ticks.className = 'day-ticks';
  ['00:00', '06:00', '12:00', '18:00', '24:00'].forEach(t => {
    const s = document.createElement('span');
    s.textContent = t;
    ticks.append(s);
  });
  wrap.append(track, ticks);

  if (!periods.length) {
    const card = document.createElement('div');
    card.className = 'empty-card';
    const ico = document.createElement('span');
    ico.className = 'empty-card-ico';
    ico.innerHTML = '<svg class="icon"><use href="#i-game"/></svg>';
    const title = document.createElement('strong');
    title.textContent = data.seconds == null ? '这一天尚未记录' : (isToday ? '今日暂未开始远程游玩' : '当日无远程游玩记录');
    const sub = document.createElement('small');
    sub.textContent = isToday ? '随时可在 PXPlay / Chiaki-ng 中唤醒待机 PS5 开玩' : '可切换其他日期查看历史场次';
    card.append(ico, title, sub);
    if (compact && isToday) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'btn-subtle sm';
      btn.textContent = '查看昨日记录';
      btn.onclick = () => {
        const y = new Date(Date.now() - 86400000);
        anchor = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Shanghai' }).format(y);
        period = 'day';
        $('record-date').value = anchor;
        document.querySelectorAll('[data-period]').forEach(x => x.classList.toggle('active', x.dataset.period === 'day'));
        switchTab('records');
      };
      card.append(btn);
    }
    wrap.append(card);
    root.append(wrap);
    return 0;
  }
  root.append(wrap);

  const grouped = mergePlayPeriods(periods);
  const maxDur = Math.max(60, ...grouped.map(g => g.seconds));
  const pills = document.createElement('div');
  pills.className = 'session-pills';
  (compact ? grouped.slice(-4) : grouped).forEach(g => {
    const card = document.createElement('div');
    card.className = 'session-pill';
    const top = document.createElement('div');
    top.className = 'session-pill-top';
    const tm = document.createElement('span');
    tm.className = 'session-pill-time';
    tm.textContent = `${timeOfDay(g.start, data.start)} — ${g.ongoing ? '进行中' : timeOfDay(g.end, data.start, true)}`;
    const dur = document.createElement('span');
    dur.className = 'session-pill-dur' + (g.ongoing ? ' live' : '');
    dur.textContent = duration(g.seconds);
    top.append(tm, dur);

    const bar = document.createElement('div');
    bar.className = 'session-pill-bar';
    const fill = document.createElement('i');
    if (g.ongoing) fill.className = 'live';
    fill.style.width = `${Math.max(8, Math.round((g.seconds / maxDur) * 100))}%`;
    bar.append(fill);

    const meta = document.createElement('span');
    meta.className = 'session-pill-meta';
    meta.textContent = g.ongoing
      ? (g.count > 1 ? `正在游玩 · 含 ${g.count} 次续连` : '正在游玩')
      : (g.count > 1 ? `已合并 ${g.count} 次短重连` : '单次连续游玩');

    card.append(top, bar, meta);
    pills.append(card);
  });
  root.append(pills);
  return grouped.length;
}

function renderRawSessions(d) {
  const root = $('sessions');
  root.replaceChildren();
  const hideShort = $('hide-short-sessions')?.checked;
  const all = d.sessions || [];
  const rows = hideShort ? all.filter(r => (r.seconds || 0) >= 120 || r.ongoing) : all;
  text('raw-sessions-badge', hideShort && rows.length !== all.length ? `显示 ${rows.length} / 共 ${all.length} 段` : `共 ${all.length} 段`);
  if (!rows.length) {
    const empty = document.createElement('p');
    empty.className = 'empty-text';
    empty.textContent = all.length ? '均为不足 2 分钟的短连接，取消勾选上方过滤可查看全部' : '该时段无连接记录';
    root.append(empty);
    return;
  }
  rows.slice(0, 60).forEach(row => {
    const item = document.createElement('div');
    item.className = 'raw-item';
    const left = document.createElement('div');
    const rng = document.createElement('strong');
    rng.textContent = period === 'day'
      ? `${timeOfDay(row.start, d.start)} — ${timeOfDay(row.end, d.start, true)}`
      : `${when(row.start)} — ${when(row.end)}`;
    const ip = document.createElement('small');
    ip.textContent = row.address;
    left.append(rng, ip);
    const dur = document.createElement('span');
    dur.textContent = duration(row.seconds);
    item.append(left, dur);
    root.append(item);
  });
}

async function loadHome() {
  const date = today();
  const [day, week, month] = await Promise.all([
    api(`/stats?kind=day&date=${date}`),
    api(`/stats?kind=week&date=${date}`),
    api(`/stats?kind=month&date=${date}`),
  ]);
  text('today-time', duration(day.seconds));
  text('today-sessions', day.stale ? '更新延迟' : `${day.sessionCount} 段连接`);
  text('week-total', duration(week.seconds));
  text('month-traffic', bytes(month.sentBytes));
  drawChart('home-chart', week.bars, 'week', false);
  renderSchedule('today-schedule', day, true);
}

function setPeriod() {
  document.querySelectorAll('[data-period]').forEach(x => x.classList.toggle('active', x.dataset.period === period));
  loadRecords().catch(e => toast(e.message));
}

async function loadRecords() {
  const serial = ++chartRequest;
  const d = await api(`/stats?kind=${period}&date=${anchor}`);
  if (serial !== chartRequest) return;
  latestRecordData = d;
  text('period-label', d.start === d.end ? d.start : `${d.start} — ${d.end}`);
  text('period-time', duration(d.seconds));
  text('period-meta', `${d.sessionCount} 次原始连接`);
  text('period-sent', bytes(d.sentBytes));
  text('period-received', bytes(d.receivedBytes));
  drawChart('record-chart', d.bars, period, true);
  $('next').disabled = d.end >= today();
  $('daily-play-card').hidden = period !== 'day';
  if (period === 'day') {
    text('daily-play-title', d.start === today() ? '今日游玩场次' : `${d.start} 游玩场次`);
    const mergedCount = renderSchedule('day-schedule', d, false);
    text('daily-play-count', mergedCount ? `合并为 ${mergedCount} 场（原 ${(d.playPeriods || []).length} 段）` : '0 场');
    text('session-count', `${mergedCount} 场`);
    text('session-sub', `原 ${d.sessionCount} 次连接已智能归并`);
  } else {
    text('session-count', `${d.sessionCount} 段`);
    text('session-sub', '保留最近 400 天');
  }
  renderRawSessions(d);
  text('coverage-note', d.coverageStartedAt ? `记录始于 ${when(d.coverageStartedAt, true)} · 保留近 400 天` : '');
}

function movePeriod(step) {
  const d = new Date(anchor + 'T12:00:00Z');
  if (period === 'day') d.setUTCDate(d.getUTCDate() + step);
  if (period === 'week') d.setUTCDate(d.getUTCDate() + 7 * step);
  if (period === 'month') { d.setUTCDate(1); d.setUTCMonth(d.getUTCMonth() + step); }
  if (period === 'year') { d.setUTCDate(1); d.setUTCMonth(0); d.setUTCFullYear(d.getUTCFullYear() + step); }
  anchor = d.toISOString().slice(0, 10);
  $('record-date').value = anchor;
  setPeriod();
}

async function runBrowserSpeed() {
  const internet = browserSpeedMode === 'internet';
  testing = true;
  testController = new AbortController();
  $('browser-test').disabled = true;
  $('browser-cancel').hidden = false;
  const kind = internet ? 'browser-internet' : 'browser-to-portal';
  let timeout;
  try {
    const setup = await api('/speed/start', { kind });
    const headers = { 'X-Test-Token': setup.token };
    const opts = {
      credentials: internet ? 'omit' : 'same-origin',
      cache: 'no-store',
      referrerPolicy: 'no-referrer',
      signal: testController.signal,
      headers: internet ? {} : headers,
    };
    timeout = setTimeout(() => testController.abort(), 60000);
    text('browser-test-state', '正在测量响应…');
    const times = [];
    for (let n = 0; n < 5; n++) {
      const s = performance.now();
      const url = internet ? 'https://speed.cloudflare.com/__down?bytes=0&n=' + n : '/api/speed/ping?sample=' + n;
      const r = await fetch(url, opts);
      if (!r.ok) throw Error('测速节点暂不可用');
      await r.arrayBuffer();
      times.push(performance.now() - s);
    }
    text('browser-test-state', '正在测试下载…');
    let s = performance.now();
    let r = await fetch(internet ? 'https://speed.cloudflare.com/__down?bytes=' + setup.downloadBytes : '/api/speed/download', opts);
    if (!r.ok) throw Error('下载测试未完成');
    const buf = await r.arrayBuffer();
    let elapsed = (performance.now() - s) / 1000;
    if (buf.byteLength !== setup.downloadBytes) throw Error('下载数据不完整');
    const down = (buf.byteLength * 8) / elapsed / 1e6;

    text('browser-test-state', '正在测试上传…');
    const payload = new Uint8Array(setup.uploadBytes);
    for (let n = 0; n < payload.length; n += 65536) {
      crypto.getRandomValues(payload.subarray(n, Math.min(n + 65536, payload.length)));
    }
    s = performance.now();
    r = await fetch(internet ? 'https://speed.cloudflare.com/__up' : '/api/speed/upload', {
      ...opts,
      method: 'POST',
      headers: internet
        ? { 'Content-Type': 'application/octet-stream' }
        : { ...headers, 'X-CSRF-Token': csrf, 'Content-Type': 'application/octet-stream' },
      body: payload,
    });
    if (!r.ok) throw Error('上传测试未完成');
    if (internet) await r.arrayBuffer();
    else { const accepted = await r.json(); if (accepted.bytes !== payload.length) throw Error('上传数据不完整'); }
    elapsed = (performance.now() - s) / 1000;
    const up = (payload.length * 8) / elapsed / 1e6;
    times.sort((a, b) => a - b);
    await api('/speed/result', { downloadMbps: down, uploadMbps: up, latencyMs: times[2], kind }, { headers });
    toast('测速已保存');
  } catch (e) {
    toast(e.name === 'AbortError' ? '已取消测速' : e.message);
  } finally {
    clearTimeout(timeout);
    testing = false;
    testController = null;
    $('browser-cancel').hidden = true;
    await refresh();
  }
}

/* Stream Doctor */
function renderDoctor(payload) {
  const r = payload?.result;
  if (!r) {
    setDot('doctor-dot', payload?.running ? 'warn' : '');
    text('doctor-badge', payload?.running ? '体检中' : '待体检');
    return;
  }
  const ps5 = r.ps5Diagnose?.concurrent_ping_stats?.target_ps5;
  const gw = r.local?.gateway_ping?.stats;
  const wifi = r.local?.wifi || {};
  const v6First = Object.values(r.local?.public_ipv6_baseline || {})[0]?.stats;
  let allGood = true;

  if (ps5) {
    const good = ps5.loss_pct === 0 && ps5.p95_ms < 15;
    const bad = ps5.loss_pct >= 2 || ps5.p95_ms >= 50;
    const tone = good ? 'good' : bad ? 'bad' : 'warn';
    allGood = allGood && good;
    setValTone('doctor-ps5', tone);
    setGauge('gauge-ps5', good ? Math.max(75, 100 - ps5.avg_ms * 2) : bad ? 25 : 55, tone);
    text('doctor-ps5', `${ps5.avg_ms} ms`);
    text('doctor-ps5-detail', `${r.ps5Target || 'PS5'} · 丢包 ${ps5.loss_pct}% · P95 ${ps5.p95_ms}ms`);
  } else {
    setValTone('doctor-ps5', 'warn');
    setGauge('gauge-ps5', 15, 'warn');
    allGood = false;
    text('doctor-ps5', '未测得');
    text('doctor-ps5-detail', r.ps5Target ? `${r.ps5Target} 未响应` : '未配置目标');
  }

  if (gw) {
    const good = gw.loss_pct === 0 && gw.p95_ms < 20;
    const tone = good ? 'good' : 'warn';
    allGood = allGood && good;
    setValTone('doctor-gw', tone);
    setGauge('gauge-gw', good ? Math.max(70, 100 - gw.avg_ms * 2) : 45, tone);
    text('doctor-gw', `${gw.avg_ms} ms`);
    text('doctor-gw-detail', `丢包 ${gw.loss_pct}% · P95 ${gw.p95_ms}ms`);
  }

  if (wifi.connected) {
    const good = wifi.band === '5GHz' && (wifi.rssi_dbm ?? -99) >= -68;
    const tone = good ? 'good' : 'warn';
    setValTone('doctor-wifi', tone);
    const sigPct = Math.max(20, Math.min(100, ((wifi.rssi_dbm ?? -80) + 95) * 2));
    setGauge('gauge-wifi', sigPct, tone);
    text('doctor-wifi', `${wifi.band || ''} CH ${wifi.channel || '-'}`);
    text('doctor-wifi-detail', `${wifi.rssi_dbm ?? '-'} dBm · SNR ${wifi.snr_db ?? '-'} dB`);
  } else {
    setValTone('doctor-wifi', 'good');
    setGauge('gauge-wifi', 100, 'good');
    text('doctor-wifi', '有线');
    text('doctor-wifi-detail', '非无线连接');
  }

  if (v6First) {
    const good = v6First.loss_pct === 0 && v6First.avg_ms < 40;
    const tone = good ? 'good' : 'warn';
    setValTone('doctor-v6', tone);
    setGauge('gauge-v6', good ? Math.max(65, 100 - v6First.avg_ms) : 40, tone);
    text('doctor-v6', `${v6First.avg_ms} ms`);
    text('doctor-v6-detail', `阿里 DNSv6 · 丢包 ${v6First.loss_pct}%`);
  } else {
    setValTone('doctor-v6', 'warn');
    setGauge('gauge-v6', 15, 'warn');
    text('doctor-v6', '—');
    text('doctor-v6-detail', '基准不可用');
  }

  setDot('doctor-dot', allGood ? 'good' : 'warn');
  text('doctor-badge', allGood ? '健康' : '存在波动');

  const box = $('doctor-findings');
  box.replaceChildren();
  const findings = [...(r.local?.summary_findings || [])];
  if (r.ps5Diagnose?.fault_attribution?.location) {
    findings.unshift(`[PS5] ${r.ps5Diagnose.fault_attribution.location}：${r.ps5Diagnose.fault_attribution.explanation || ''}`);
  }
  findings.forEach(item => {
    const row = document.createElement('div');
    row.className = 'finding-row';
    const dot = document.createElement('span');
    const bad = item.includes('[严重]') || item.includes('失败');
    const warn = item.includes('[警告]') || item.includes('抖动') || item.includes('丢包');
    dot.className = 'dot ' + (bad ? 'bad' : warn ? 'warn' : 'good');
    const txt = document.createElement('span');
    txt.textContent = item.replace(/^\[(OK|警告|严重|PS5)\]\s*/, '');
    row.append(dot, txt);
    box.append(row);
  });
  text('doctor-state', `更新于 ${when(r.checkedAt, true)}`);
}

async function loadDoctorLatest() {
  if (!auth) return;
  try {
    const data = await api('/doctor/latest');
    if (auth) renderDoctor(data);
  } catch {}
}

/* Events */
function parseEventLine(line) {
  const m = line.match(/^(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})\s{2,}(\S+)(?:\s{2,}(.*))?$/);
  if (!m) return { time: '', kind: '日志', tone: '', detail: line };
  const [, t, kind, detail = ''] = m;
  let tone = '';
  if (kind.includes('转发')) tone = 'good';
  else if (kind.includes('拒绝') || kind.includes('错误')) tone = 'bad';
  else if (kind.includes('启动')) tone = 'accent';
  return { time: t.slice(5), kind, tone, detail };
}

function renderEvents() {
  const root = $('relay-events');
  root.replaceChildren();
  const parsed = eventsCache.map(parseEventLine);
  const filtered = eventFilter === 'all' ? parsed : parsed.filter(e => e.tone === eventFilter);
  if (!filtered.length) {
    const p = document.createElement('p');
    p.className = 'empty-text';
    p.textContent = eventFilter === 'all' ? '暂无转发事件' : '当前筛选无记录';
    root.append(p);
    return;
  }
  filtered.forEach(ev => {
    const row = document.createElement('div');
    row.className = 'event-row';
    const tm = document.createElement('span');
    tm.className = 'ev-time';
    tm.textContent = ev.time || '—';
    const kd = document.createElement('span');
    kd.className = 'ev-kind ' + ev.tone;
    kd.textContent = ev.kind;
    const dt = document.createElement('span');
    dt.className = 'ev-detail';
    dt.textContent = ev.detail;
    row.append(tm, kd, dt);
    root.append(row);
  });
}

async function loadEvents() {
  if (!auth) return;
  try {
    const data = await api('/events');
    eventsCache = data.events || [];
    renderEvents();
  } catch (e) {
    const root = $('relay-events');
    root.replaceChildren();
    const p = document.createElement('p');
    p.className = 'feedback error';
    p.textContent = e.message;
    root.append(p);
  }
}

/* Console Settings */
const consoleUI = { loaded: false, busy: false, dirty: false, hostId: '', name: '', automatic: true, devices: [], scanTimer: null, scanning: false, serial: 0 };

function resetConsole() {
  clearTimeout(consoleUI.scanTimer);
  consoleUI.scanTimer = null;
  consoleUI.serial++;
  consoleUI.loaded = false;
  consoleUI.dirty = false;
  consoleUI.devices = [];
  consoleUI.scanning = false;
  $('console-controls').disabled = true;
  $('console-devices').replaceChildren();
  $('console-devices').hidden = true;
  notice('console-message', '');
  notice('console-error', '');
}

function consoleButtons() {
  $('console-controls').disabled = consoleUI.busy || !consoleUI.loaded;
  $('console-refresh').disabled = consoleUI.busy;
  $('console-search').disabled = consoleUI.scanning;
  $('console-apply').disabled = !$('console-ip').value.trim() || !consoleUI.hostId;
}

function renderConsole(data, force = false) {
  text('console-current-ip', data.address);
  const watch = data.watch;
  const detail = !data.automatic ? '自动切换已关闭' : watch?.message || '每 30 秒后台巡检两个网段';
  text('console-watch', detail + (watch?.checkedAt && data.automatic ? ' · ' + when(watch.checkedAt) : ''));
  consoleUI.automatic = data.automatic;
  if (force || !consoleUI.dirty) {
    $('console-auto').checked = data.automatic;
    $('console-ip').value = data.address;
    consoleUI.hostId = data.hostId;
    consoleUI.name = data.name;
    consoleUI.dirty = false;
    text('console-selected', `${data.name} · ID ${data.hostId}`);
  }
  consoleUI.loaded = true;
  renderConsoleDevices();
  consoleButtons();
}

async function loadConsole(force = false) {
  if (!auth || consoleUI.busy) return;
  const serial = ++consoleUI.serial;
  try {
    const data = await api('/console');
    if (!auth || serial !== consoleUI.serial) return;
    renderConsole(data, force);
    if (force) notice('console-error', '');
  } catch (e) {
    if (auth && serial === consoleUI.serial) notice('console-error', e.message);
  }
}

function renderConsoleDevices() {
  const root = $('console-devices');
  root.replaceChildren();
  root.hidden = !consoleUI.devices.length;
  consoleUI.devices.forEach(dev => {
    const selected = dev.hostId === consoleUI.hostId && dev.address === $('console-ip').value.trim();
    const row = document.createElement('div');
    row.className = 'list-row';
    const info = document.createElement('div');
    const nm = document.createElement('strong');
    nm.textContent = `${dev.name} · ${dev.state}`;
    const meta = document.createElement('small');
    meta.textContent = `${dev.address} · ID ${dev.hostId}`;
    info.append(nm, meta);
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = (selected ? 'btn-primary' : 'btn-subtle') + ' sm';
    btn.textContent = selected ? '已选' : '选择';
    btn.onclick = () => {
      consoleUI.hostId = dev.hostId;
      consoleUI.name = dev.name;
      $('console-ip').value = dev.address;
      consoleUI.dirty = true;
      text('console-selected', `${dev.name} · ID ${dev.hostId}`);
      renderConsoleDevices();
      consoleButtons();
    };
    row.append(info, btn);
    root.append(row);
  });
}

function showConsoleScan(data) {
  consoleUI.scanning = data.running;
  consoleUI.devices = data.devices || [];
  renderConsoleDevices();
  consoleButtons();
  text(
    'console-search-state',
    data.running ? '正在扫描局域网网段…' : data.error || (!data.finishedAt ? '自动扫描本机已配置局域网网段' : consoleUI.devices.length ? `找到 ${consoleUI.devices.length} 台 PS5 · ${when(data.finishedAt)}` : '未找到在线或联网待机的 PS5')
  );
  clearTimeout(consoleUI.scanTimer);
  if (data.running && auth) consoleUI.scanTimer = setTimeout(resumeConsoleSearch, 1200);
}

async function resumeConsoleSearch() {
  if (!auth) return;
  try {
    const res = await api('/console/discovery');
    if (auth) showConsoleScan(res);
  } catch {}
}

async function saveConsole(modeOnly) {
  if (consoleUI.busy || !consoleUI.loaded) return;
  consoleUI.busy = true;
  consoleUI.serial++;
  consoleButtons();
  notice('console-error', '');
  notice('console-message', modeOnly ? '正在保存…' : '正在验证并应用…');
  const payload = { automatic: $('console-auto').checked };
  if (!modeOnly) { payload.address = $('console-ip').value.trim(); payload.hostId = consoleUI.hostId; }
  try {
    const res = await api(modeOnly ? '/console/mode' : '/console/apply', payload);
    if (!auth) return;
    renderConsole(res, true);
    notice('console-message', modeOnly ? (res.automatic ? '已开启自动跟随' : '已切换为手动模式') : '已应用新目标并重载转发');
    await refresh();
  } catch (e) {
    if (auth) {
      if (modeOnly) $('console-auto').checked = consoleUI.automatic;
      notice('console-message', '');
      notice('console-error', e.message);
    }
  } finally {
    consoleUI.busy = false;
    consoleButtons();
  }
}

/* IPv6 Access Control */
const accessUI = { loaded: false, busy: false, openAccess: true, devices: [] };

function updateAccessBtns() {
  $('access-mode-open').disabled = accessUI.busy || !accessUI.loaded;
  $('access-mode-restricted').disabled = accessUI.busy || !accessUI.loaded;
  $('access-mode-open').classList.toggle('active', accessUI.loaded && accessUI.openAccess);
  $('access-mode-restricted').classList.toggle('active', accessUI.loaded && !accessUI.openAccess);
  if (accessUI.loaded) {
    text('snav-access-sub', accessUI.openAccess ? '开放模式' : `白名单 (${accessUI.devices.length} 台)`);
  }
}

function renderAccess(data) {
  accessUI.loaded = true;
  accessUI.openAccess = !!data.openAccess;
  accessUI.devices = data.devices || [];
  text('access-mode-desc', accessUI.openAccess ? '允许所有公网 IPv6 连入（由 PS5 账号验证保护）' : '仅允许下方白名单中的公网 IPv6 连入');
  updateAccessBtns();
  text('access-count', `${accessUI.devices.length} 台设备`);
  const root = $('access-devices');
  root.replaceChildren();
  if (!accessUI.devices.length) {
    const p = document.createElement('p');
    p.className = 'empty-text';
    p.textContent = '暂无白名单设备';
    root.append(p);
    return;
  }
  accessUI.devices.forEach(dev => {
    const row = document.createElement('div');
    row.className = 'list-row';
    const info = document.createElement('div');
    const nm = document.createElement('strong');
    nm.textContent = dev.name;
    const ip = document.createElement('small');
    ip.textContent = dev.address;
    info.append(nm, ip);
    const acts = document.createElement('div');
    acts.className = 'row-actions';
    const cp = document.createElement('button');
    cp.type = 'button';
    cp.className = 'btn-subtle sm';
    cp.textContent = '复制';
    cp.onclick = async () => { try { await navigator.clipboard.writeText(dev.address); toast('已复制 IPv6'); } catch { toast('复制失败'); } };
    const rm = document.createElement('button');
    rm.type = 'button';
    rm.className = 'btn-danger sm';
    rm.textContent = '移除';
    rm.onclick = async () => {
      if (accessUI.busy) return;
      accessUI.busy = true;
      updateAccessBtns();
      notice('access-error', '');
      notice('access-message', '正在移除…');
      try {
        const res = await api('/access/remove', { address: dev.address });
        renderAccess(res);
        notice('access-message', '已移除设备');
      } catch (e) {
        notice('access-message', '');
        notice('access-error', e.message);
      } finally {
        accessUI.busy = false;
        updateAccessBtns();
      }
    };
    acts.append(cp, rm);
    row.append(info, acts);
    root.append(row);
  });
}

async function loadAccess() {
  if (!auth || accessUI.busy) return;
  try {
    const data = await api('/access');
    if (auth) renderAccess(data);
  } catch (e) {
    if (auth) notice('access-error', e.message);
  }
}

async function switchAccessMode(nextOpen) {
  if (accessUI.busy || !accessUI.loaded || nextOpen === accessUI.openAccess) return;
  if (!nextOpen && !accessUI.devices.length) {
    notice('access-error', '白名单为空，请先添加至少一台设备再切换');
    return;
  }
  accessUI.busy = true;
  updateAccessBtns();
  notice('access-error', '');
  notice('access-message', '正在切换模式并重载转发…');
  try {
    const res = await api('/access/mode', { openAccess: nextOpen });
    renderAccess(res);
    notice('access-message', res.openAccess ? '已切换为开放模式' : '已切换为白名单模式');
  } catch (e) {
    notice('access-message', '');
    notice('access-error', e.message);
  } finally {
    accessUI.busy = false;
    updateAccessBtns();
  }
}

/* Advanced Feature: ddns-go Dynamic DNS */
const ddnsUI = { loaded: false, busy: false, dirty: false, providers: [], data: null };

function updateDdnsProviderFields() {
  const pid = $('ddns-provider').value;
  const p = ddnsUI.providers.find(x => x.id === pid);
  if (!p) return;
  $('ddns-id-wrap').hidden = !p.idRequired;
  text('ddns-id-label', p.idLabel || 'AccessKey ID');
  $('ddns-id').placeholder = p.idRequired ? `输入 ${p.idLabel}` : '留空即可';
  text('ddns-secret-label', p.secretLabel || 'Secret / Token');
  const hasSaved = Boolean(ddnsUI.data && ddnsUI.data.hasSecret && ddnsUI.data.provider === pid);
  $('ddns-secret').placeholder = hasSaved
    ? `已保存（${ddnsUI.data.secretMask || '••••'}），留空保持不变`
    : `输入 ${p.secretLabel || 'Secret / Token'}`;
  $('ddns-ext-wrap').hidden = !p.extLabel;
  if (p.extLabel) text('ddns-ext-label', p.extLabel);
}

function setDdnsBusy(flag) {
  ddnsUI.busy = flag;
  $('ddns-enabled').disabled = flag || !ddnsUI.data?.installed;
  $('ddns-sync-btn').disabled = flag || !ddnsUI.data?.installed || !ddnsUI.data?.configured;
  $('ddns-save-btn').disabled = flag || !ddnsUI.data?.installed;
  $('ddns-refresh').disabled = flag;
}

function renderDdns(data, forceFill = false) {
  ddnsUI.data = data;
  ddnsUI.loaded = true;
  if (Array.isArray(data.providers) && data.providers.length) {
    ddnsUI.providers = data.providers;
    const sel = $('ddns-provider');
    if (sel.options.length !== data.providers.length) {
      sel.replaceChildren();
      data.providers.forEach(p => {
        const opt = document.createElement('option');
        opt.value = p.id;
        opt.textContent = p.name;
        sel.append(opt);
      });
    }
  }

  const verEl = $('ddns-version');
  if (data.version) {
    verEl.textContent = data.version;
    verEl.hidden = false;
  } else {
    verEl.hidden = true;
  }

  $('ddns-enabled').checked = Boolean(data.enabled);
  const summary = !data.installed
    ? '未检测到 ddns-go 程序，请先在 Mac 上安装'
    : data.enabled && data.domain
      ? `${data.providerName} · ${data.domain} · 每 ${data.interval} 秒检查`
      : data.configured
        ? `已配置 ${data.domain}（当前未开启）`
        : '可选高级功能 · 绑定固定子域名，换 IPv6 无需手动改地址';
  text('ddns-summary', summary);
  text('snav-ddns-sub', data.enabled && data.domain ? (data.syncState === 'synced' ? '已同步' : data.domain) : '未开启');

  const showStatus = Boolean(data.installed && (data.configured || data.domain));
  $('ddns-status-row').hidden = !showStatus;
  if (showStatus) {
    const tone = data.syncState === 'synced' ? 'good'
      : (data.syncState === 'mismatch' || data.syncState === 'unresolved') ? 'warn'
      : data.syncState === 'stopped' ? 'bad' : '';
    setDot('ddns-dot', tone);
    text('ddns-sync-msg', data.syncMessage || '—');
    const detailTxt = data.syncState === 'synced' && data.resolvedIpv6?.length
      ? `AAAA 指向：${data.resolvedIpv6[0]}`
      : data.resolvedIpv6?.length
        ? `公网 AAAA：${data.resolvedIpv6[0]}  ·  本机监听：${data.activeIpv6 || '—'}`
        : `本机监听：${data.activeIpv6 || '—'}  ·  暂无公网 AAAA 记录`;
    text('ddns-dns-detail', detailTxt);
    $('ddns-copy-domain').hidden = !data.domain;
  }

  if (forceFill || !ddnsUI.dirty) {
    $('ddns-provider').value = data.provider || 'trafficroute';
    $('ddns-domain').value = data.domain || '';
    $('ddns-id').value = data.id || '';
    $('ddns-ext').value = data.extParam || '';
    $('ddns-ttl').value = data.ttl || '600';
    $('ddns-interval').value = String(data.interval || 120);
    if (forceFill) {
      $('ddns-secret').value = '';
      ddnsUI.dirty = false;
    }
  }
  updateDdnsProviderFields();

  const logs = data.recentLogs || [];
  $('ddns-logs-wrap').hidden = !logs.length;
  if (logs.length) text('ddns-logs', logs.join('\n'));
  setDdnsBusy(ddnsUI.busy);
}

async function loadDdns(forceFill = false) {
  if (!auth || ddnsUI.busy) return;
  try {
    const data = await api('/ddns');
    if (auth) renderDdns(data, forceFill);
  } catch (e) {
    if (auth) notice('ddns-error', e.message);
  }
}

async function copyDomainText(domain) {
  if (!domain) return;
  try {
    await navigator.clipboard.writeText(domain);
    toast('动态域名已复制');
  } catch {
    toast('复制失败，请手动选中复制');
  }
}

async function loadConfigHistory() {
  const rows = await api('/bitrate/history');
  const root = $('bitrate-history');
  root.replaceChildren();
  if (!rows.length) {
    const p = document.createElement('p');
    p.className = 'empty-text';
    p.textContent = '暂无保存记录';
    root.append(p);
    return;
  }
  rows.forEach(row => {
    const item = document.createElement('div');
    item.className = 'list-row';
    const left = document.createElement('div');
    const title = document.createElement('strong');
    title.textContent = `${row.kbps.toLocaleString()} kbps · ${row.resolution} / ${row.fps} FPS`;
    const sub = document.createElement('small');
    sub.textContent = row.note ? `${when(row.savedAt, true)} · ${row.note}` : when(row.savedAt, true);
    left.append(title, sub);
    item.append(left);
    root.append(item);
  });
}

function setPasswordVisible(visible) {
  $('password').type = visible ? 'text' : 'password';
  $('toggle-password').setAttribute('aria-pressed', String(visible));
  $('toggle-password').querySelector('use').setAttribute('href', visible ? '#i-eye-off' : '#i-eye');
}

/* Settings Split-View Sub-Navigation, Presets & Password Strength */
let settingsPane = 'console';
function switchSettingsPane(name) {
  settingsPane = name;
  document.querySelectorAll('[data-snav]').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.snav === name);
  });
  document.querySelectorAll('[data-spane]').forEach(pane => {
    pane.hidden = pane.dataset.spane !== name;
  });
}
document.querySelectorAll('[data-snav]').forEach(btn => {
  btn.onclick = () => switchSettingsPane(btn.dataset.snav);
});

function syncPresetChips() {
  const cur = String($('bitrate').value || '').trim();
  document.querySelectorAll('[data-preset-kbps]').forEach(btn => {
    btn.classList.toggle('active', btn.dataset.presetKbps === cur);
  });
}
document.querySelectorAll('[data-preset-kbps]').forEach(btn => {
  btn.onclick = () => {
    $('bitrate').value = btn.dataset.presetKbps;
    if (btn.dataset.presetRes) $('resolution').value = btn.dataset.presetRes;
    if (btn.dataset.presetFps) $('fps').value = btn.dataset.presetFps;
    syncPresetChips();
  };
});
$('bitrate').addEventListener('input', syncPresetChips);

$('account-new-pw').addEventListener('input', () => {
  const pw = $('account-new-pw').value;
  if (!pw) {
    setGauge('pw-strength-bar', 0, '');
    text('pw-strength-label', '留空则保持原密码');
    return;
  }
  let score = 0;
  if (pw.length >= 8) score += 1;
  if (pw.length >= 12) score += 1;
  if (/[a-z]/.test(pw) && /[A-Z]/.test(pw)) score += 1;
  if (/\d/.test(pw)) score += 1;
  if (/[^A-Za-z0-9]/.test(pw)) score += 1;
  if (pw.length < 8 || score <= 2) {
    setGauge('pw-strength-bar', 30, 'bad');
    text('pw-strength-label', pw.length < 8 ? '至少需要 8 位字符' : '强度较弱，建议混用字母与数字');
  } else if (score === 3) {
    setGauge('pw-strength-bar', 66, 'warn');
    text('pw-strength-label', '密码强度中等');
  } else {
    setGauge('pw-strength-bar', 100, 'good');
    text('pw-strength-label', '密码强度高');
  }
});

/* Connection Guide Modal */
function refreshGuideContent() {
  const ddns = dashboard?.ddns;
  const useDdns = Boolean(ddns && ddns.enabled && ddns.domain);
  const addr = useDdns ? ddns.domain : (dashboard?.relay?.host || '');
  text('guide-addr-label', useDdns ? '当前推荐连接地址（固定动态域名）' : '当前连接地址（公网 IPv6）');
  text('guide-addr-val', addr || '暂未取得连接地址');
  $('guide-copy-addr').disabled = !addr;
  const advice = dashboard?.recommendation;
  if (advice?.bitrateKbps) {
    text('guide-rec-pxplay', `${advice.bitrateKbps.toLocaleString()} kbps（${advice.resolution || '1080p'} / ${advice.fps || 60} FPS）`);
  }
}

function openGuide(pane = 'pxplay') {
  refreshGuideContent();
  document.querySelectorAll('[data-guide]').forEach(b => b.classList.toggle('active', b.dataset.guide === pane));
  document.querySelectorAll('[data-guide-pane]').forEach(p => { p.hidden = p.dataset.guidePane !== pane; });
  $('guide-modal').hidden = false;
}

$('guide-open').onclick = () => openGuide('pxplay');
$('guide-close').onclick = () => { $('guide-modal').hidden = true; };
$('guide-modal').onclick = e => { if (e.target === $('guide-modal')) $('guide-modal').hidden = true; };
document.addEventListener('keydown', e => { if (e.key === 'Escape' && !$('guide-modal').hidden) $('guide-modal').hidden = true; });
document.querySelectorAll('[data-guide]').forEach(btn => {
  btn.onclick = () => {
    const key = btn.dataset.guide;
    document.querySelectorAll('[data-guide]').forEach(b => b.classList.toggle('active', b === btn));
    document.querySelectorAll('[data-guide-pane]').forEach(p => { p.hidden = p.dataset.guidePane !== key; });
  };
});
$('guide-copy-addr').onclick = async () => {
  const ddns = dashboard?.ddns;
  const addr = (ddns && ddns.enabled && ddns.domain) ? ddns.domain : dashboard?.relay?.host;
  if (!addr) return;
  try {
    await navigator.clipboard.writeText(addr);
    toast('连接地址已复制');
  } catch { toast('复制失败'); }
};

/* Bindings */
$('theme-toggle').onclick = toggleTheme;
$('theme-toggle-login').onclick = toggleTheme;
$('toggle-password').onclick = () => setPasswordVisible($('password').type === 'password');

$('login-form').onsubmit = async e => {
  e.preventDefault();
  const btn = e.submitter;
  btn.disabled = true;
  notice('login-error', '');
  try {
    const res = await api('/login', { username: $('username').value.trim(), password: $('password').value });
    csrf = res.csrf;
    $('password').value = '';
    setPasswordVisible(false);
    await signIn();
  } catch (err) {
    notice('login-error', err.message);
  } finally {
    btn.disabled = false;
  }
};

$('logout').onclick = async () => {
  try {
    await api('/logout', {});
    signedOut();
    const s = await api('/session');
    csrf = s.csrf;
  } catch (e) { toast(e.message); }
};

$('copy-primary').onclick = async () => {
  const btn = $('copy-primary');
  const ddns = dashboard?.ddns;
  const useDdns = Boolean(ddns && ddns.enabled && ddns.domain);
  const value = useDdns ? ddns.domain : dashboard?.relay?.host;
  if (!value) return;
  const label = useDdns ? '复制连接地址' : '复制 IPv6';
  try {
    await navigator.clipboard.writeText(value);
    btn.classList.add('copied');
    btn.querySelector('span').textContent = '已复制 ✓';
    toast(useDdns ? '固定域名已复制，直接填入串流软件即可' : '公网 IPv6 已复制');
    setTimeout(() => { btn.classList.remove('copied'); btn.querySelector('span').textContent = label; }, 1600);
  } catch { toast('复制失败，请长按地址复制'); }
};

$('copy-ip').onclick = async () => {
  const host = dashboard?.relay?.host;
  if (!host) return;
  try {
    await navigator.clipboard.writeText(host);
    toast('备用公网 IPv6 已复制');
  } catch { toast('复制失败，请长按地址复制'); }
};

document.querySelectorAll('[data-tab]').forEach(el => {
  el.onclick = e => { e.preventDefault(); switchTab(el.dataset.tab); };
});
document.querySelectorAll('[data-period]').forEach(btn => {
  btn.onclick = () => { period = btn.dataset.period; setPeriod(); };
});
$('record-date').onchange = () => { if ($('record-date').value) { anchor = $('record-date').value; setPeriod(); } };
$('previous').onclick = () => movePeriod(-1);
$('next').onclick = () => movePeriod(1);
function openToday() {
  anchor = today();
  period = 'day';
  $('record-date').value = anchor;
  document.querySelectorAll('[data-period]').forEach(x => x.classList.toggle('active', x.dataset.period === 'day'));
  switchTab('records');
}
$('go-today').onclick = openToday;
$('open-today').onclick = openToday;
$('hide-short-sessions').onchange = () => { if (latestRecordData) renderRawSessions(latestRecordData); };

$('home-test').onclick = async () => {
  try {
    await api('/home-speed', {});
    toast('已发起家中宽带测速');
    $('home-test').disabled = true;
    setTimeout(refresh, 1800);
  } catch (e) { toast(e.message); }
};

$('tab-speed-cf').onclick = () => {
  if (testing) return;
  browserSpeedMode = 'internet';
  $('tab-speed-cf').classList.add('active');
  $('tab-speed-portal').classList.remove('active');
  renderBrowserSpeed();
};
$('tab-speed-portal').onclick = () => {
  if (testing) return;
  browserSpeedMode = 'portal';
  $('tab-speed-portal').classList.add('active');
  $('tab-speed-cf').classList.remove('active');
  renderBrowserSpeed();
};
$('browser-test').onclick = runBrowserSpeed;
$('browser-cancel').onclick = () => testController?.abort();

$('doctor-run').onclick = async () => {
  const btn = $('doctor-run');
  btn.disabled = true;
  btn.classList.add('loading');
  $('doctor-card').classList.add('scanning');
  btn.querySelector('.btn-text').textContent = '体检中…';
  setDot('doctor-dot', 'warn');
  text('doctor-badge', '探测中');
  text('doctor-state', '正在并发探测 Wi-Fi、网关第一跳、公网 IPv6 与 PS5 内网…');
  try {
    const data = await api('/doctor/check', {});
    renderDoctor(data);
    toast('串流网络体检完成');
  } catch (e) {
    setDot('doctor-dot', 'bad');
    text('doctor-badge', '失败');
    text('doctor-state', e.message);
    toast(e.message);
  } finally {
    btn.disabled = false;
    btn.classList.remove('loading');
    $('doctor-card').classList.remove('scanning');
    btn.querySelector('.btn-text').textContent = '一键体检';
  }
};

document.querySelectorAll('[data-ev-filter]').forEach(btn => {
  btn.onclick = () => {
    eventFilter = btn.dataset.evFilter;
    document.querySelectorAll('[data-ev-filter]').forEach(x => x.classList.toggle('active', x === btn));
    renderEvents();
  };
});
$('events-refresh').onclick = () => loadEvents();

$('console-auto').onchange = () => saveConsole(true);
$('console-ip').oninput = () => { consoleUI.dirty = true; renderConsoleDevices(); consoleButtons(); };
$('console-refresh').onclick = () => { loadConsole(true); resumeConsoleSearch(); };
$('console-search').onclick = async () => {
  if (consoleUI.scanning || consoleUI.busy) return;
  consoleUI.scanning = true;
  consoleButtons();
  text('console-search-state', '正在搜索…');
  notice('console-error', '');
  try {
    const res = await api('/console/discover', {});
    if (auth) showConsoleScan(res);
  } catch (e) {
    if (auth) { consoleUI.scanning = false; consoleButtons(); notice('console-error', e.message); }
  }
};
$('console-apply').onclick = () => saveConsole(false);

$('access-refresh').onclick = () => { notice('access-error', ''); notice('access-message', ''); loadAccess(); };
$('access-mode-open').onclick = () => switchAccessMode(true);
$('access-mode-restricted').onclick = () => switchAccessMode(false);
$('access-add-form').onsubmit = async e => {
  e.preventDefault();
  if (accessUI.busy) return;
  const btn = e.submitter;
  btn.disabled = true;
  accessUI.busy = true;
  updateAccessBtns();
  notice('access-error', '');
  notice('access-message', '正在添加…');
  try {
    const res = await api('/access/add', { name: $('access-name').value.trim(), address: $('access-ip').value.trim() });
    $('access-name').value = '';
    $('access-ip').value = '';
    renderAccess(res);
    notice('access-message', '已添加白名单设备');
  } catch (err) {
    notice('access-message', '');
    notice('access-error', err.message);
  } finally {
    accessUI.busy = false;
    btn.disabled = false;
    updateAccessBtns();
  }
};

/* DDNS Controls */
$('ddns-refresh').onclick = () => { notice('ddns-error', ''); notice('ddns-message', ''); loadDdns(false); };
$('ddns-copy-domain').onclick = () => copyDomainText(ddnsUI.data?.domain);
$('ddns-provider').onchange = () => { ddnsUI.dirty = true; updateDdnsProviderFields(); };
['ddns-domain', 'ddns-id', 'ddns-secret', 'ddns-ext', 'ddns-ttl', 'ddns-interval'].forEach(id => {
  $(id).oninput = () => { ddnsUI.dirty = true; };
});
$('toggle-ddns-secret').onclick = () => {
  const inp = $('ddns-secret');
  const visible = inp.type === 'password';
  inp.type = visible ? 'text' : 'password';
  $('toggle-ddns-secret').setAttribute('aria-pressed', String(visible));
  $('toggle-ddns-secret').querySelector('use').setAttribute('href', visible ? '#i-eye-off' : '#i-eye');
};
$('ddns-enabled').onchange = async () => {
  if (ddnsUI.busy) return;
  const nextEnabled = $('ddns-enabled').checked;
  if (nextEnabled && !ddnsUI.data?.configured) {
    $('ddns-enabled').checked = false;
    $('ddns-details').open = true;
    notice('ddns-error', '');
    notice('ddns-message', '请先在下方填写子域名与 DNS 服务商凭据，点击「保存并应用」即可自动开启。');
    $('ddns-domain').focus();
    return;
  }
  setDdnsBusy(true);
  notice('ddns-error', '');
  notice('ddns-message', nextEnabled ? '正在启动 ddns-go 并触发首次同步…' : '正在停止 ddns-go 后台同步…');
  try {
    const res = await api('/ddns/config', { enabled: nextEnabled });
    renderDdns(res, false);
    notice('ddns-message', res.enabled ? 'ddns-go 后台自动同步已开启' : '已停止 ddns-go 后台同步');
    await refresh();
  } catch (err) {
    $('ddns-enabled').checked = !nextEnabled;
    notice('ddns-message', '');
    notice('ddns-error', err.message);
  } finally {
    setDdnsBusy(false);
  }
};
$('ddns-form').onsubmit = async e => {
  e.preventDefault();
  if (ddnsUI.busy) return;
  setDdnsBusy(true);
  notice('ddns-error', '');
  notice('ddns-message', '正在保存配置并触发同步…');
  try {
    const payload = {
      enabled: true,
      provider: $('ddns-provider').value,
      domain: $('ddns-domain').value.trim(),
      id: $('ddns-id').value.trim(),
      secret: $('ddns-secret').value.trim(),
      extParam: $('ddns-ext').value.trim(),
      ttl: $('ddns-ttl').value.trim() || '600',
      interval: Number($('ddns-interval').value) || 120,
    };
    const res = await api('/ddns/config', payload);
    renderDdns(res, true);
    notice('ddns-message', res.syncState === 'synced' ? '已保存并完成公网 DNS AAAA 同步' : '配置已保存并启动 ddns-go（DNS 生效通常需数秒，可稍后点刷新校验）');
    await refresh();
  } catch (err) {
    notice('ddns-message', '');
    notice('ddns-error', err.message);
  } finally {
    setDdnsBusy(false);
  }
};
$('ddns-sync-btn').onclick = async () => {
  if (ddnsUI.busy) return;
  setDdnsBusy(true);
  notice('ddns-error', '');
  notice('ddns-message', '正在强制触发 ddns-go 同步并校验公网 AAAA…');
  try {
    const res = await api('/ddns/sync', {});
    renderDdns(res, false);
    notice('ddns-message', res.syncState === 'synced' ? '同步成功，公网 AAAA 已指向本机当前 IPv6' : (res.syncMessage || '已触发同步，请查看下方日志'));
    await refresh();
  } catch (err) {
    notice('ddns-message', '');
    notice('ddns-error', err.message);
  } finally {
    setDdnsBusy(false);
  }
};

$('copy-recommendation').onclick = async () => {
  try { await navigator.clipboard.writeText(String(dashboard.recommendation.bitrateKbps)); toast('已复制建议码率'); }
  catch { toast('复制失败'); }
};
$('apply-recommendation').onclick = () => {
  const a = dashboard?.recommendation;
  if (!a?.bitrateKbps) return;
  $('bitrate').value = a.bitrateKbps;
  if (a.resolution) $('resolution').value = a.resolution;
  if (a.fps) $('fps').value = String(a.fps);
  syncPresetChips();
  toast('已填入参数表单');
};

$('bitrate-form').onsubmit = async e => {
  e.preventDefault();
  const btn = e.submitter;
  btn.disabled = true;
  try {
    await api('/bitrate', {
      kbps: Number($('bitrate').value),
      resolution: $('resolution').value,
      fps: Number($('fps').value),
      note: $('bitrate-note').value.trim(),
    });
    initializedSettings = true;
    toast('已保存参数记录');
    await refresh();
    await loadConfigHistory();
  } catch (err) { toast(err.message); }
  finally { btn.disabled = false; }
};

$('account-form').onsubmit = async e => {
  e.preventDefault();
  const btn = e.submitter;
  btn.disabled = true;
  notice('account-error', '');
  notice('account-message', '正在保存…');
  try {
    const res = await api('/account', {
      currentPassword: $('account-current-pw').value,
      username: $('account-username').value.trim(),
      newPassword: $('account-new-pw').value,
    });
    $('account-current-pw').value = '';
    $('account-new-pw').value = '';
    setGauge('pw-strength-bar', 0, '');
    text('pw-strength-label', '留空则保持原密码');
    if (res.changed) {
      text('player-name', res.username);
      notice('account-message', '已更新，其他设备需重新登录');
      await refresh();
    } else {
      notice('account-message', '账号与密码未变更');
    }
  } catch (err) {
    notice('account-message', '');
    notice('account-error', err.message);
  } finally { btn.disabled = false; }
};

document.addEventListener('visibilitychange', () => {
  if (document.hidden && testing) testController?.abort();
  if (!document.hidden && auth) refresh();
});
setInterval(() => { if (auth && !document.hidden) refresh(); }, 10000);

(async () => {
  try {
    const s = await api('/session');
    csrf = s.csrf;
    if (s.authenticated) await signIn();
  } catch (e) { notice('login-error', e.message); }
})();
