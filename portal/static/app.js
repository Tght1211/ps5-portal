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
let browserSpeedMode = 'internet'; // 'internet' | 'portal'
let eventsCache = [];
let eventFilter = 'all';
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

function toast(message) {
  text('toast', message);
  $('toast').hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { $('toast').hidden = true; }, 4200);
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
  try {
    result = await response.json();
  } catch {
    throw Error('服务返回异常，请稍后重试');
  }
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
  setPasswordVisible(false);
  clearTimeout(toastTimer);
  $('toast').hidden = true;
  $('shell').hidden = true;
  $('login').hidden = false;
  initializedSettings = false;
}

async function signIn() {
  auth = true;
  $('login').hidden = true;
  $('shell').hidden = false;
  $('record-date').value = anchor;
  await refresh();
}

function switchTab(next) {
  tab = next;
  document.querySelectorAll('.view').forEach(x => { x.hidden = x.id !== next; });
  document.querySelectorAll('.side-nav [data-tab], .bottom-nav [data-tab]').forEach(x => {
    const active = x.dataset.tab === next;
    x.classList.toggle('active', active);
    x.setAttribute('aria-current', active ? 'page' : 'false');
  });
  window.scrollTo({ top: 0, behavior: 'instant' });
  if (next === 'records') loadRecords().catch(e => toast(e.message));
  if (next === 'network') {
    loadEvents();
    loadDoctorLatest();
  }
  if (next === 'settings') {
    loadConfigHistory().catch(e => toast(e.message));
    loadConsole();
    resumeConsoleSearch();
    loadAccess();
    if (dashboard?.username && !$('account-username').value) {
      $('account-username').value = dashboard.username;
    }
  }
}

function renderHost(value) {
  const root = $('host-ip');
  root.replaceChildren();
  if (!value) {
    root.textContent = '暂未取得有效公网 IPv6';
    return;
  }
  const parts = value.split(':');
  parts.forEach((part, i) => {
    root.append(document.createTextNode(part + (i < parts.length - 1 ? ':' : '')));
    if (i < parts.length - 1) root.append(document.createElement('wbr'));
  });
}

function setStatusPill(id, label, tone) {
  const el = $(id);
  if (!el) return;
  el.textContent = label;
  el.className = 'status-pill ' + (tone || '');
}

async function refresh() {
  if (!auth) return;
  try {
    const data = await api('/dashboard');
    dashboard = data;
    renderDashboard(data);
    if (Date.now() - homeAt > 30000) {
      await loadHome();
      homeAt = Date.now();
    }
    if (tab === 'records') await loadRecords();
    if (tab === 'settings' && !consoleUI.busy) await loadConsole();
  } catch (e) {
    if (auth) {
      setStatusPill('live-status', '更新中断', 'warn');
      setStatusPill('top-status', '更新中断', 'warn');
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
  text('browser-latency', rec.latencyMs ? `响应时间 ${rec.latencyMs.toFixed(0)} ms · ${when(rec.at)}` : '响应时间 —');
  if (!testing) {
    $('browser-test').disabled = sessions.length > 0 || dashboard.stale;
    text(
      'browser-test-state',
      sessions.length
        ? '当前正在串流，空闲后再测试。'
        : rec.at
          ? `上次：${when(rec.at)} · ${internet ? '直连 Cloudflare 单连接采样' : '浏览器至家中网页线路采样'}`
          : internet
            ? '一次约 12 MB；直接测试本机到 Cloudflare 互联网速度。'
            : '一次约 12 MB；测试本机经隧道到家中网页服务的吞吐与延迟。'
    );
  }
}

function renderDashboard(d) {
  text('player-name', d.username || 'PLAYER');
  text('side-user', d.username || 'PLAYER');
  const r = d.relay || {};
  const ready = r.running && r.addressValid && r.listenersValid && r.ps5Valid && !d.stale && !d.error;
  const statusLabel = ready ? '主机就绪' : d.stale ? '等待采样' : '需要检查';
  const statusTone = ready ? 'good' : 'warn';
  setStatusPill('live-status', statusLabel, statusTone);
  setStatusPill('top-status', statusLabel, statusTone);

  renderHost(r.host);
  $('copy-ip').disabled = !r.host || !r.addressValid;
  const ps5Chip = $('ps5-state');
  ps5Chip.textContent = r.ps5Valid ? `PS5 在线 · ${r.ps5 || ''}` : r.ps5 ? `PS5 暂未响应 · ${r.ps5}` : '主机待核对';
  ps5Chip.className = 'chip ' + (r.ps5Valid ? 'chip-emerald' : '');
  text('updated', d.sampledAt ? '更新于 ' + when(d.sampledAt).split(' ').pop() : '等待更新');
  document.querySelector('.hero-card').classList.toggle('is-ready', !!ready);

  const change = r.addressChange;
  const eventKey = change ? `${change.changedAt}|${change.newHost}` : null;
  const previous = localStorage.getItem('ps5.lastSeenHost');
  const key = eventKey || r.host;
  if (r.host && ((eventKey && localStorage.getItem('ps5.ackHost') !== eventKey) || (previous && previous !== r.host))) {
    $('address-change').hidden = false;
    text('change-detail', `${change ? when(change.changedAt, true) : '刚刚'} 前缀已变更，复制上方新地址填入串流软件即可，无需重新配对。`);
    $('ack-change').onclick = () => {
      localStorage.setItem('ps5.ackHost', key);
      $('address-change').hidden = true;
    };
  }
  if (r.host) localStorage.setItem('ps5.lastSeenHost', r.host);

  const sessions = r.sessions || [];
  $('conn-dot').classList.toggle('live', sessions.length > 0);
  text('connection-title', sessions.length ? `${sessions.length} 个远程会话进行中` : '当前空闲 · 随时可连');
  text('connection-detail', sessions.length ? '正在自动记录时长与流量' : '远端连入后将自动显示');

  const t = d.traffic || {};
  const available = t.available && !d.stale;
  text('live-sent', available ? speed(t.sentMbps) : '—');
  text('live-received', available ? speed(t.receivedMbps) : '—');
  text('traffic-live', available ? (t.partial ? '部分采样' : '实时监测') : '等待采样');

  const hs = d.homeSpeed || {};
  text('home-up', speed(hs.uploadMbps));
  text('home-down', speed(hs.downloadMbps));
  text('overview-home-up', speed(hs.uploadMbps));
  text('overview-home-note', hs.completedAt ? `${when(hs.completedAt)} · 下行 ${speed(hs.downloadMbps)}` : '尚未测速');
  text('home-speed-note', hs.completedAt ? `${when(hs.completedAt, true)} · ${hs.provider}${hs.idleLatencyMs ? ` · ${hs.idleLatencyMs.toFixed(1)}ms` : ''}` : '尚无测速记录');
  text('home-speed-state', d.homeSpeedStatus?.message || '正在串流时不会启动测速。');
  $('home-test').disabled = sessions.length > 0 || d.stale || d.homeSpeedStatus?.state === 'running';

  if (testing && sessions.length) testController?.abort();
  renderBrowserSpeed();

  const advice = d.recommendation || {};
  text('recommended-kbps', advice.bitrateKbps ? advice.bitrateKbps.toLocaleString() : '—');
  text('recommended-resolution', advice.resolution || '—');
  text('recommended-fps', advice.fps || '—');
  text('recommendation-meta', advice.bitrateKbps ? (advice.provisional ? '参考起点（暂无近期测速）' : `基于家中实测上行 · 置信度：${advice.confidence === 'medium' ? '中' : '低'}`) : '等待测速数据');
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
  if (d.bitrate) text('bitrate-saved', '已保存 · ' + when(d.bitrate.savedAt));
}

function drawChart(id, bars, kind, interactive) {
  const root = $(id);
  root.replaceChildren();
  root.classList.toggle('dense', bars.length > 12);
  const max = Math.max(1800, ...bars.map(x => x.seconds || 0));
  bars.forEach((bar, index) => {
    const col = document.createElement('div');
    col.className = 'bar-col';
    const val = document.createElement('span');
    val.className = 'bar-val';
    val.textContent = shortTime(bar.seconds);
    const fill = document.createElement('button');
    fill.type = 'button';
    fill.className = 'bar-fill';
    if (!bar.seconds) fill.classList.add('empty');
    if (bar.key.startsWith(today())) fill.classList.add('current');
    fill.style.height = `${Math.max(bar.seconds ? 6 : 2, ((bar.seconds || 0) / max) * 78)}%`;
    fill.title = `${bar.label} · ${duration(bar.seconds)}`;
    fill.setAttribute('aria-label', fill.title);
    fill.onclick = () => {
      if (interactive && bar.seconds != null && kind !== 'day') {
        anchor = bar.key.slice(0, 10);
        period = kind === 'year' ? 'month' : 'day';
        $('record-date').value = anchor;
        setPeriod();
      } else {
        toast(`${bar.label} · ${duration(bar.seconds)}`);
      }
    };
    const lbl = document.createElement('span');
    lbl.className = 'bar-lbl';
    lbl.textContent = bars.length > 12 ? (index % Math.ceil(bars.length / 7) === 0 ? bar.label : '') : bar.label;
    col.append(val, fill, lbl);
    root.append(col);
  });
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

function renderSchedule(id, data, compact) {
  const root = $(id);
  root.replaceChildren();
  const periods = data.playPeriods || [];
  if (!periods.length) {
    const empty = document.createElement('div');
    empty.className = 'empty-box';
    empty.textContent = data.seconds == null ? '这一天尚未记录。' : '这一天暂未观测到远程游玩连接。';
    root.append(empty);
    return;
  }
  const start = new Date(data.start + 'T00:00:00+08:00').getTime() / 1000;
  const wrap = document.createElement('div');
  wrap.className = 'day-timeline';
  const track = document.createElement('div');
  track.className = 'day-track';
  periods.forEach(row => {
    const mark = document.createElement('button');
    mark.type = 'button';
    mark.className = 'day-period' + (row.ongoing ? ' ongoing' : '');
    mark.style.left = `${Math.max(0, (row.start - start) / 864)}%`;
    mark.style.width = `${Math.min(100, Math.max(0.6, (row.end - row.start) / 864))}%`;
    mark.title = `${timeOfDay(row.start, data.start)} — ${timeOfDay(row.end, data.start, true)} · ${duration(row.seconds)}`;
    mark.onclick = () => toast(mark.title);
    track.append(mark);
  });
  const ticks = document.createElement('div');
  ticks.className = 'day-ticks';
  ['00:00', '06:00', '12:00', '18:00', '24:00'].forEach(t => {
    const s = document.createElement('span');
    s.textContent = t;
    ticks.append(s);
  });
  wrap.append(track, ticks);
  root.append(wrap);

  const list = document.createElement('div');
  list.className = 'period-list';
  const visible = compact ? periods.slice(-4) : periods;
  visible.forEach(row => {
    const item = document.createElement('div');
    item.className = 'period-row';
    const left = document.createElement('div');
    const rng = document.createElement('strong');
    rng.textContent = `${timeOfDay(row.start, data.start)} — ${row.ongoing ? '进行中' : timeOfDay(row.end, data.start, true)}`;
    const sub = document.createElement('small');
    sub.textContent = row.ongoing ? '正在连接' : '已观测游玩区间';
    left.append(rng, sub);
    const dur = document.createElement('span');
    dur.className = 'period-dur';
    dur.textContent = duration(row.seconds);
    item.append(left, dur);
    list.append(item);
  });
  root.append(list);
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
  text('period-label', d.start === d.end ? d.start : `${d.start} — ${d.end}`);
  text('period-time', duration(d.seconds));
  text('period-meta', `${d.sessionCount} 段连接`);
  text('period-sent', bytes(d.sentBytes));
  text('period-received', bytes(d.receivedBytes));
  text('session-count', `${d.sessionCount} 段`);
  drawChart('record-chart', d.bars, period, true);
  $('next').disabled = d.end >= today();
  $('daily-play-card').hidden = period !== 'day';
  if (period === 'day') {
    text('daily-play-title', d.start === today() ? '今天的游玩时段' : `${d.start} 游玩时段`);
    text('daily-play-count', `${(d.playPeriods || []).length} 个时段`);
    renderSchedule('day-schedule', d, false);
  }
  const root = $('sessions');
  root.replaceChildren();
  if (!d.sessions.length) {
    const empty = document.createElement('div');
    empty.className = 'empty-box';
    empty.textContent = d.seconds == null ? '该时段尚未记录。' : '该时段没有观测到连接。';
    root.append(empty);
  } else {
    d.sessions.slice(0, 60).forEach(row => {
      const card = document.createElement('div');
      card.className = 'session-card';
      const top = document.createElement('div');
      top.className = 'session-top';
      const t = document.createElement('strong');
      t.textContent = period === 'day'
        ? `${timeOfDay(row.start, d.start)} — ${timeOfDay(row.end, d.start, true)}`
        : `${when(row.start)} — ${when(row.end)}`;
      const dur = document.createElement('span');
      dur.className = 'period-dur';
      dur.textContent = duration(row.seconds);
      top.append(t, dur);
      card.append(top);
      if (period === 'day') {
        const track = document.createElement('div');
        track.className = 'mini-track';
        const s0 = new Date(d.start + 'T00:00:00+08:00').getTime() / 1000;
        row.segments.forEach(([a, b]) => {
          const seg = document.createElement('div');
          seg.className = 'mini-seg';
          seg.style.left = `${(a - s0) / 864}%`;
          seg.style.width = `${Math.max(0.5, (b - a) / 864)}%`;
          track.append(seg);
        });
        card.append(track);
      }
      const addr = document.createElement('span');
      addr.className = 'session-ip';
      addr.textContent = row.address;
      card.append(addr);
      root.append(card);
    });
  }
  text('coverage-note', `${d.coverageStartedAt ? '记录始于 ' + when(d.coverageStartedAt, true) + ' · ' : ''}保留最近 400 天。`);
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
    text('browser-test-state', '正在测量响应时间…');
    const times = [];
    for (let n = 0; n < 5; n++) {
      const s = performance.now();
      const url = internet ? 'https://speed.cloudflare.com/__down?bytes=0&n=' + n : '/api/speed/ping?sample=' + n;
      const r = await fetch(url, opts);
      if (!r.ok) throw Error('测速节点暂不可用');
      await r.arrayBuffer();
      times.push(performance.now() - s);
    }
    text('browser-test-state', '正在测试下载速度…');
    let s = performance.now();
    let r = await fetch(internet ? 'https://speed.cloudflare.com/__down?bytes=' + setup.downloadBytes : '/api/speed/download', opts);
    if (!r.ok) throw Error('下载测试未完成');
    const buf = await r.arrayBuffer();
    let elapsed = (performance.now() - s) / 1000;
    if (buf.byteLength !== setup.downloadBytes) throw Error('下载数据不完整');
    const down = (buf.byteLength * 8) / elapsed / 1e6;

    text('browser-test-state', '正在测试上传速度…');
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
    if (internet) {
      await r.arrayBuffer();
    } else {
      const accepted = await r.json();
      if (accepted.bytes !== payload.length) throw Error('上传数据不完整');
    }
    elapsed = (performance.now() - s) / 1000;
    const up = (payload.length * 8) / elapsed / 1e6;
    times.sort((a, b) => a - b);
    await api('/speed/result', { downloadMbps: down, uploadMbps: up, latencyMs: times[2], kind }, { headers });
    toast(internet ? '互联网测速已保存' : '网页隧道测速已保存');
  } catch (e) {
    toast(e.name === 'AbortError' ? '测速已取消' : e.message);
  } finally {
    clearTimeout(timeout);
    testing = false;
    testController = null;
    $('browser-cancel').hidden = true;
    await refresh();
  }
}

/* Stream Doctor */
function setTone(id, tone) {
  const el = $(id);
  if (!el) return;
  el.classList.remove('good', 'warn', 'bad');
  if (tone) el.classList.add(tone);
}

function renderDoctor(payload) {
  const r = payload?.result;
  if (!r) {
    setStatusPill('doctor-badge', payload?.running ? '体检中…' : '待体检', payload?.running ? 'warn' : '');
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
    allGood = allGood && good;
    setTone('kpi-ps5', good ? 'good' : bad ? 'bad' : 'warn');
    text('doctor-ps5', `${ps5.avg_ms} ms · ${ps5.loss_pct}%`);
    text('doctor-ps5-detail', `${r.ps5Target || 'PS5'} · P95 ${ps5.p95_ms}ms · 抖动 ${ps5.jitter_ms}ms`);
  } else {
    setTone('kpi-ps5', 'warn');
    allGood = false;
    text('doctor-ps5', '未测得');
    text('doctor-ps5-detail', r.ps5Target ? `目标 ${r.ps5Target} 未响应` : '未配置目标');
  }

  if (gw) {
    const good = gw.loss_pct === 0 && gw.p95_ms < 20;
    allGood = allGood && good;
    setTone('kpi-gw', good ? 'good' : 'warn');
    text('doctor-gw', `${gw.avg_ms} ms · ${gw.loss_pct}%`);
    text('doctor-gw-detail', `P95 ${gw.p95_ms}ms · 最大 ${gw.max_ms}ms`);
  }

  if (wifi.connected) {
    const good = wifi.band === '5GHz' && (wifi.rssi_dbm ?? -99) >= -68;
    setTone('kpi-wifi', good ? 'good' : 'warn');
    text('doctor-wifi', `${wifi.band || ''} CH ${wifi.channel || '-'}`);
    text('doctor-wifi-detail', `${wifi.width_mhz || '-'}MHz · ${wifi.rssi_dbm ?? '-'} dBm · SNR ${wifi.snr_db ?? '-'} dB`);
  } else {
    setTone('kpi-wifi', 'good');
    text('doctor-wifi', '有线连接');
    text('doctor-wifi-detail', '当前未使用 Wi-Fi');
  }

  if (v6First) {
    const good = v6First.loss_pct === 0 && v6First.avg_ms < 40;
    setTone('kpi-v6', good ? 'good' : 'warn');
    text('doctor-v6', `${v6First.avg_ms} ms · ${v6First.loss_pct}%`);
    text('doctor-v6-detail', `阿里 DNSv6 · P95 ${v6First.p95_ms}ms`);
  } else {
    setTone('kpi-v6', 'warn');
    text('doctor-v6', '未测得');
    text('doctor-v6-detail', '基准不可用');
  }

  setStatusPill('doctor-badge', allGood ? '全链路健康' : '发现波动', allGood ? 'good' : 'warn');
  const box = $('doctor-findings');
  box.replaceChildren();
  const findings = [...(r.local?.summary_findings || [])];
  if (r.ps5Diagnose?.fault_attribution?.location) {
    findings.unshift(`[PS5] ${r.ps5Diagnose.fault_attribution.location}：${r.ps5Diagnose.fault_attribution.explanation || ''}`);
  }
  findings.forEach(item => {
    const row = document.createElement('div');
    const bad = item.includes('[严重]') || item.includes('失败');
    const warn = item.includes('[警告]') || item.includes('抖动') || item.includes('丢包');
    row.className = 'finding-item ' + (bad ? 'bad' : warn ? 'warn' : '');
    const dot = document.createElement('span');
    dot.className = 'dot';
    const txt = document.createElement('span');
    txt.textContent = item.replace(/^\[(OK|警告|严重|PS5)\]\s*/, '');
    row.append(dot, txt);
    box.append(row);
  });
  text('doctor-state', `最近体检于 ${when(r.checkedAt, true)}`);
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
  if (!m) return { time: '', kind: '日志', tone: 'neutral', detail: line };
  const [, t, kind, detail = ''] = m;
  let tone = 'neutral';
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
  text('events-count', `${filtered.length} 条`);
  if (!filtered.length) {
    const empty = document.createElement('div');
    empty.className = 'empty-box';
    empty.textContent = eventFilter === 'all' ? '暂无转发事件记录。' : '当前筛选条件下没有记录。';
    root.append(empty);
    return;
  }
  filtered.forEach(ev => {
    const row = document.createElement('div');
    row.className = 'event-row';
    const tm = document.createElement('span');
    tm.className = 'event-time';
    tm.textContent = ev.time || '—';
    const badge = document.createElement('span');
    badge.className = 'ev-tag ' + ev.tone;
    badge.textContent = ev.kind;
    const detail = document.createElement('span');
    detail.className = 'event-detail';
    detail.textContent = ev.detail;
    row.append(tm, badge, detail);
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
    p.className = 'msg-error';
    p.textContent = e.message;
    root.append(p);
  }
}

/* Console Settings */
const consoleUI = { loaded: false, busy: false, dirty: false, hostId: '', name: '', automatic: true, devices: [], scanTimer: null, scanning: false, serial: 0 };

function notice(id, message) {
  text(id, message || '');
  $(id).hidden = !message;
}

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
  text('console-mode-badge', data.automatic ? '自动跟随' : '手动模式');
  const watch = data.watch;
  const detail = !data.automatic ? '自动切换已关闭，当前地址保持不变。' : watch?.message || '已开启自动发现，每 30 秒后台巡检。';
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
  consoleUI.devices.forEach(dev => {
    const selected = dev.hostId === consoleUI.hostId && dev.address === $('console-ip').value.trim();
    const row = document.createElement('div');
    row.className = 'item-row' + (selected ? ' selected' : '');
    const info = document.createElement('div');
    const nm = document.createElement('strong');
    nm.textContent = `${dev.name} · ${dev.state}`;
    const meta = document.createElement('p');
    meta.textContent = `${dev.address} · ID ${dev.hostId}`;
    info.append(nm, meta);
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'btn btn-sm ' + (selected ? 'btn-primary' : 'btn-secondary');
    btn.textContent = selected ? '已选择' : '选择';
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
    data.running
      ? '正在搜索两个网段…'
      : data.error || (!data.finishedAt ? '点击搜索由家中 Mac 探测两个网段。' : consoleUI.devices.length ? `找到 ${consoleUI.devices.length} 台 PS5 · ${when(data.finishedAt)}` : '两个网段内未找到在线或联网待机的 PS5。')
  );
  clearTimeout(consoleUI.scanTimer);
  if (data.running && auth) consoleUI.scanTimer = setTimeout(resumeConsoleSearch, 1200);
}

async function resumeConsoleSearch() {
  if (!auth) return;
  try {
    const result = await api('/console/discovery');
    if (auth) showConsoleScan(result);
  } catch {}
}

async function saveConsole(modeOnly) {
  if (consoleUI.busy || !consoleUI.loaded) return;
  consoleUI.busy = true;
  consoleUI.serial++;
  consoleButtons();
  notice('console-error', '');
  notice('console-message', modeOnly ? '正在切换跟随模式…' : '正在验证 PS5 身份并重载转发…');
  const payload = { automatic: $('console-auto').checked };
  if (!modeOnly) {
    payload.address = $('console-ip').value.trim();
    payload.hostId = consoleUI.hostId;
  }
  try {
    const result = await api(modeOnly ? '/console/mode' : '/console/apply', payload);
    if (!auth) return;
    renderConsole(result, true);
    notice('console-message', modeOnly ? (result.automatic ? '已开启自动发现与跟随。' : '已切换为手动模式。') : '已验证 PS5 身份并应用新目标。');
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
}

function renderAccess(data) {
  accessUI.loaded = true;
  accessUI.openAccess = !!data.openAccess;
  accessUI.devices = data.devices || [];
  setStatusPill('access-mode-badge', accessUI.openAccess ? '开放模式' : '白名单保护', accessUI.openAccess ? 'warn' : 'good');
  text('access-mode-desc', accessUI.openAccess ? '当前允许所有公网 IPv6 连入转发端口，由 PS5 自身账号认证保护。' : '已启用严格白名单，仅下方登记的公网 IPv6 可连入家中 PS5。');
  updateAccessBtns();
  text('access-count', `${accessUI.devices.length} 台`);
  const root = $('access-devices');
  root.replaceChildren();
  if (!accessUI.devices.length) {
    const empty = document.createElement('div');
    empty.className = 'empty-box';
    empty.textContent = '暂未登记白名单设备。';
    root.append(empty);
    return;
  }
  accessUI.devices.forEach(dev => {
    const row = document.createElement('div');
    row.className = 'item-row';
    const info = document.createElement('div');
    const nm = document.createElement('strong');
    nm.textContent = dev.name;
    const ip = document.createElement('p');
    ip.textContent = dev.address;
    info.append(nm, ip);
    const acts = document.createElement('div');
    acts.className = 'item-actions';
    const cp = document.createElement('button');
    cp.type = 'button';
    cp.className = 'btn btn-secondary btn-sm';
    cp.textContent = '复制';
    cp.onclick = async () => {
      try { await navigator.clipboard.writeText(dev.address); toast('已复制白名单 IPv6'); } catch { toast('复制失败'); }
    };
    const rm = document.createElement('button');
    rm.type = 'button';
    rm.className = 'btn btn-danger btn-sm';
    rm.textContent = '移除';
    rm.onclick = async () => {
      if (accessUI.busy) return;
      accessUI.busy = true;
      updateAccessBtns();
      notice('access-error', '');
      notice('access-message', '正在移除并重载转发…');
      try {
        const res = await api('/access/remove', { address: dev.address });
        renderAccess(res);
        notice('access-message', '已移除设备并生效。');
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
    notice('access-error', '白名单为空时切换为受限模式会拒绝全部外部连接，请先添加至少一台设备。');
    return;
  }
  accessUI.busy = true;
  updateAccessBtns();
  notice('access-error', '');
  notice('access-message', '正在切换访问模式并重载转发…');
  try {
    const res = await api('/access/mode', { openAccess: nextOpen });
    renderAccess(res);
    notice('access-message', res.openAccess ? '已切换为开放模式。' : '已切换为白名单保护模式。');
  } catch (e) {
    notice('access-message', '');
    notice('access-error', e.message);
  } finally {
    accessUI.busy = false;
    updateAccessBtns();
  }
}

async function loadConfigHistory() {
  const rows = await api('/bitrate/history');
  const root = $('bitrate-history');
  root.replaceChildren();
  if (!rows.length) {
    const empty = document.createElement('div');
    empty.className = 'empty-box';
    empty.textContent = '暂无已保存的串流参数记录。';
    root.append(empty);
    return;
  }
  rows.forEach(row => {
    const tile = document.createElement('div');
    tile.className = 'history-tile';
    const title = document.createElement('strong');
    title.textContent = `${row.kbps.toLocaleString()} kbps · ${row.resolution} / ${row.fps} FPS`;
    const tm = document.createElement('time');
    tm.textContent = when(row.savedAt, true);
    tile.append(title, tm);
    if (row.note) {
      const note = document.createElement('p');
      note.textContent = row.note;
      tile.append(note);
    }
    root.append(tile);
  });
}

function setPasswordVisible(visible) {
  $('password').type = visible ? 'text' : 'password';
  $('toggle-password').setAttribute('aria-pressed', String(visible));
  $('toggle-password').querySelector('use').setAttribute('href', visible ? '#i-eye-off' : '#i-eye');
}

/* Event Bindings */
$('toggle-password').onclick = () => setPasswordVisible($('password').type === 'password');

$('login-form').onsubmit = async e => {
  e.preventDefault();
  const btn = e.submitter;
  btn.disabled = true;
  text('login-error', '');
  try {
    const res = await api('/login', { username: $('username').value.trim(), password: $('password').value });
    csrf = res.csrf;
    $('password').value = '';
    setPasswordVisible(false);
    await signIn();
  } catch (err) {
    text('login-error', err.message);
  } finally {
    btn.disabled = false;
  }
};

async function doLogout() {
  try {
    await api('/logout', {});
    signedOut();
    const s = await api('/session');
    csrf = s.csrf;
  } catch (e) {
    toast(e.message);
  }
}
$('logout').onclick = doLogout;
$('logout-side').onclick = doLogout;

$('copy-ip').onclick = async () => {
  const btn = $('copy-ip');
  try {
    await navigator.clipboard.writeText(dashboard.relay.host);
    btn.querySelector('span').textContent = '已复制 ✓';
    toast('公网 IPv6 已复制');
    setTimeout(() => { btn.querySelector('span').textContent = '复制地址'; }, 1800);
  } catch {
    toast('复制失败，请长按上方地址复制');
  }
};

document.querySelectorAll('[data-tab]').forEach(el => {
  el.onclick = e => {
    e.preventDefault();
    switchTab(el.dataset.tab);
  };
});

document.querySelectorAll('[data-period]').forEach(btn => {
  btn.onclick = () => {
    period = btn.dataset.period;
    setPeriod();
  };
});

$('record-date').onchange = () => {
  if ($('record-date').value) {
    anchor = $('record-date').value;
    setPeriod();
  }
};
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

$('home-test').onclick = async () => {
  try {
    await api('/home-speed', {});
    toast('已启动家中宽带直连测速');
    $('home-test').disabled = true;
    setTimeout(refresh, 1800);
  } catch (e) {
    toast(e.message);
  }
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
  btn.querySelector('.btn-text').textContent = '探测中…';
  setStatusPill('doctor-badge', '体检中…', 'warn');
  text('doctor-state', '正在并发探测家里 Wi-Fi、网关第一跳、公网 IPv6 与 PS5 内网延迟（约 10–15 秒）…');
  try {
    const data = await api('/doctor/check', {});
    renderDoctor(data);
    toast('串流网络体检完成');
  } catch (e) {
    setStatusPill('doctor-badge', '体检失败', 'bad');
    text('doctor-state', e.message);
    toast(e.message);
  } finally {
    btn.disabled = false;
    btn.classList.remove('loading');
    btn.querySelector('.btn-text').textContent = '开始体检';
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
  text('console-search-state', '正在启动搜索…');
  notice('console-error', '');
  try {
    const res = await api('/console/discover', {});
    if (auth) showConsoleScan(res);
  } catch (e) {
    if (auth) {
      consoleUI.scanning = false;
      consoleButtons();
      notice('console-error', e.message);
    }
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
  notice('access-message', '正在验证并添加设备…');
  try {
    const res = await api('/access/add', { name: $('access-name').value.trim(), address: $('access-ip').value.trim() });
    $('access-name').value = '';
    $('access-ip').value = '';
    renderAccess(res);
    notice('access-message', '已添加白名单设备。');
  } catch (err) {
    notice('access-message', '');
    notice('access-error', err.message);
  } finally {
    accessUI.busy = false;
    btn.disabled = false;
    updateAccessBtns();
  }
};

$('copy-recommendation').onclick = async () => {
  try {
    await navigator.clipboard.writeText(String(dashboard.recommendation.bitrateKbps));
    toast('建议码率已复制');
  } catch {
    toast('复制失败');
  }
};
$('apply-recommendation').onclick = () => {
  const a = dashboard?.recommendation;
  if (!a?.bitrateKbps) return;
  $('bitrate').value = a.bitrateKbps;
  if (a.resolution) $('resolution').value = a.resolution;
  if (a.fps) $('fps').value = String(a.fps);
  toast('已填入右侧表单，可补充备注后保存');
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
    toast('串流参数已保存');
    await refresh();
    await loadConfigHistory();
  } catch (err) {
    toast(err.message);
  } finally {
    btn.disabled = false;
  }
};

$('account-form').onsubmit = async e => {
  e.preventDefault();
  const btn = e.submitter;
  btn.disabled = true;
  notice('account-error', '');
  notice('account-message', '正在保存账号设置…');
  try {
    const res = await api('/account', {
      currentPassword: $('account-current-pw').value,
      username: $('account-username').value.trim(),
      newPassword: $('account-new-pw').value,
    });
    $('account-current-pw').value = '';
    $('account-new-pw').value = '';
    if (res.changed) {
      text('player-name', res.username);
      text('side-user', res.username);
      notice('account-message', '账号设置已更新，其他设备需重新登录。');
      await refresh();
    } else {
      notice('account-message', '账号与密码未发生变化。');
    }
  } catch (err) {
    notice('account-message', '');
    notice('account-error', err.message);
  } finally {
    btn.disabled = false;
  }
};

document.addEventListener('visibilitychange', () => {
  if (document.hidden && testing) testController?.abort();
  if (!document.hidden && auth) refresh();
});
setInterval(() => {
  if (auth && !document.hidden) refresh();
}, 10000);

(async () => {
  try {
    const s = await api('/session');
    csrf = s.csrf;
    if (s.authenticated) await signIn();
  } catch (e) {
    text('login-error', e.message);
  }
})();
