/* 自更新入口：版本徽章 → GitHub 检测 / zip 导入 / 源目录暂存。2026-11-06 v2 */
(function () {
  'use strict';

  var BADGE_ID = 'jmTopVer';
  var LS_KEY = 'jm_update_source';
  var busy = false;
  var lastCheck = null;
  var savedRepo = '';
  var badgeBuild = '';
  var badgeUpdateTag = '';
  var badgeCheckMsg = '';
  var badgeCheckBusy = false;
  var badgeCheckAt = 0;

  function $(id) { return document.getElementById(id); }

  function badge() { return $(BADGE_ID); }

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function setBadge(text, title, color) {
    var el = badge();
    if (!el) return;
    el.textContent = text;
    el.title = title || '';
    el.style.cursor = 'pointer';
    el.style.color = color || '#9ba3ad';
  }

  async function api(path, body, timeoutMs) {
    var opt = { credentials: 'same-origin', headers: {} };
    if (body !== undefined) {
      opt.method = 'POST';
      opt.headers['Content-Type'] = 'application/json';
      opt.body = JSON.stringify(body);
    }
    var ctrl = new AbortController();
    var waitMs = Number(timeoutMs) > 0 ? Number(timeoutMs) : 60000;
    var timer = setTimeout(function () { ctrl.abort(); }, waitMs);
    opt.signal = ctrl.signal;
    try {
      var r = await fetch(path, opt);
      var d = await r.json().catch(function () { return {}; });
      return { ok: r.ok, status: r.status, data: d };
    } finally {
      clearTimeout(timer);
    }
  }

  function fmtSize(n) {
    if (!n) return '0 B';
    if (n < 1024) return n + ' B';
    if (n < 1024 * 1024) return (n / 1024).toFixed(1) + ' KB';
    return (n / 1024 / 1024).toFixed(1) + ' MB';
  }

  function fmtTime(s) {
    if (!s) return '';
    var d = new Date(s);
    if (isNaN(d.getTime())) return String(s);
    var p = function (n) { return (n < 10 ? '0' : '') + n; };
    return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate()) + ' ' +
      p(d.getHours()) + ':' + p(d.getMinutes());
  }

  /* ---------- 更新进度环 ---------- */
  var ringC = 2 * Math.PI * 56;
  var prog = { cur: 0, target: 0, raf: 0, active: false, lastTs: 0, waiters: [], creep: 0 };
  var progressBusy = false;
  var progressPctShown = -1;
  var pendingVersionCold = false;
  var LS_AUTO = 'jm_upd_auto';
  var LS_FREQ = 'jm_upd_freq';
  var LS_READY = 'jm_upd_ready';
  var LS_CLOSE = 'jm_upd_close_plan';
  var LS_LAST = 'jm_upd_last_result';
  var FREQ_OPTIONS = [
    { m: 15, label: '每 15 分钟' },
    { m: 30, label: '每 30 分钟' },
    { m: 60, label: '每 1 小时' },
    { m: 180, label: '每 3 小时' },
    { m: 360, label: '每 6 小时' },
    { m: 720, label: '每 12 小时' },
    { m: 1440, label: '每 24 小时' }
  ];
  var autoEnabled = true;
  var autoFreqMin = 60;
  var autoTimer = 0;
  var autoBusy = false;
  var autoBackendMissing = false;
  var autoBlockedTag = '';
  var prepared = null;
  var closePlan = null;
  var pendingInstallMode = null;
  var preparePromise = null;
  var lastCheckData = null;
  var mainWidgetState = 'hidden';
  var mainWidgetHideTimer = 0;
  var mainProg = { cur: 0, target: 0, raf: 0, active: false, lastTs: 0, waiters: [] };
  var mainRingC = 2 * Math.PI * 21;
  var mainProgPctShown = -1;
  var mainRingCreep = 0;

  function sleep(ms) { return new Promise(function (resolve) { setTimeout(resolve, ms); }); }

  function setCloseLocked(locked) {
    var c = $('jmUpdClose');
    if (c) c.classList.toggle('locked', !!locked);
  }

  function stopProgressCreep() {
    if (prog.creep) { clearInterval(prog.creep); prog.creep = 0; }
  }

  function startProgressCreep(cap) {
    stopProgressCreep();
    var limit = Math.max(0, Math.min(100, Number(cap) || 0));
    prog.creep = setInterval(function () {
      if (!progressBusy || !$('jmUpdProgress')) return;
      if (prog.target >= limit) return;
      setProgressTarget(Math.min(limit, prog.target + Math.max(0.35, (limit - prog.target) * 0.075)));
    }, 160);
  }

  function applyProgressUI(pct) {
    var bar = $('jmUpdRingBar');
    var num = $('jmUpdPct');
    pct = Math.max(0, Math.min(100, pct));
    if (bar) bar.setAttribute('stroke-dashoffset', (ringC * (1 - pct / 100)).toFixed(3));
    var shown = pct >= 99.995 ? 100 : Math.floor(pct + 0.0001);
    if (num && shown !== progressPctShown) {
      progressPctShown = shown;
      num.textContent = String(shown);
    }
  }

  function flushProgressWaiters() {
    var list = prog.waiters;
    prog.waiters = [];
    list.forEach(function (fn) {
      try { fn(); } catch (e) {}
    });
  }

  function progressTick(ts) {
    if (!prog.active) return;
    if (!prog.lastTs) prog.lastTs = ts;
    var dt = Math.max(0, Math.min(80, ts - prog.lastTs));
    prog.lastTs = ts;
    var diff = prog.target - prog.cur;
    if (Math.abs(diff) > 0.001) {
      var step = diff * (1 - Math.exp(-dt / 130));
      var maxStep = dt * 0.16;
      if (step > maxStep) step = maxStep;
      if (step < -maxStep) step = -maxStep;
      if (Math.abs(step) > Math.abs(diff)) step = diff;
      prog.cur += step;
      if (Math.abs(prog.target - prog.cur) < 0.025) prog.cur = prog.target;
      applyProgressUI(prog.cur);
    }
    if (Math.abs(prog.target - prog.cur) <= 0.026) {
      prog.cur = prog.target;
      applyProgressUI(prog.cur);
      prog.active = false;
      prog.raf = 0;
      prog.lastTs = 0;
      flushProgressWaiters();
      return;
    }
    prog.raf = requestAnimationFrame(progressTick);
  }

  function startProgressLoop() {
    if (prog.active) return;
    prog.active = true;
    prog.lastTs = 0;
    prog.raf = requestAnimationFrame(progressTick);
  }

  function stopProgressAnimation() {
    if (prog.raf) cancelAnimationFrame(prog.raf);
    prog.raf = 0;
    prog.active = false;
    prog.lastTs = 0;
    prog.waiters = [];
  }

  function setProgressText(title, sub, foot) {
    if (title !== null && title !== undefined) {
      var t = $('jmUpdProgTitle');
      if (t) t.textContent = title;
    }
    if (sub !== null && sub !== undefined) {
      var s = $('jmUpdProgSub');
      if (s) s.textContent = sub;
    }
    if (foot !== null && foot !== undefined) {
      var f = $('jmUpdProgFoot');
      if (f) f.textContent = foot;
    }
  }

  function setProgressTarget(pct) {
    var p = Number(pct);
    if (!isFinite(p)) return;
    p = Math.max(0, Math.min(100, p));
    if (p > prog.target) prog.target = p;
    if (!$('jmUpdProgress')) return;
    startProgressLoop();
  }

  function waitProgressAtLeast(pct, timeoutMs) {
    pct = Math.max(0, Math.min(100, Number(pct) || 0));
    return new Promise(function (resolve) {
      if (!$('jmUpdProgress') || prog.cur >= pct - 0.2) return resolve(true);
      var done = false;
      var timer = setTimeout(function () { finish(false); }, timeoutMs || 3500);
      function finish(v) {
        if (done) return;
        done = true;
        clearTimeout(timer);
        resolve(v);
      }
      prog.waiters.push(function () {
        if (prog.cur >= pct - 0.25) finish(true);
      });
    });
  }

  function finishProgressBusy() {
    stopProgressCreep();
    stopProgressAnimation();
    progressBusy = false;
    busy = false;
    setCloseLocked(false);
  }

  function renderProgress(title, sub, foot) {
    ensureStyle();
    stopProgressAnimation();
    stopProgressCreep();
    progressBusy = true;
    busy = true;
    setCloseLocked(true);
    progressPctShown = -1;
    prog.cur = 0;
    prog.target = 0;
    var body = $('jmUpdBody');
    if (!body) return;
    body.innerHTML = ''
      + '<div class="jm-upd-progress" id="jmUpdProgress">'
      + '  <div class="jm-upd-ringwrap">'
      + '    <svg class="jm-upd-ring" viewBox="0 0 140 140" aria-hidden="true">'
      + '      <defs><linearGradient id="jmUpdRingGrad" x1="0%" y1="0%" x2="100%" y2="100%">'
      + '        <stop offset="0%" stop-color="#22c55e"/><stop offset="55%" stop-color="#2dd4bf"/><stop offset="100%" stop-color="#38bdf8"/>'
      + '      </linearGradient></defs>'
      + '      <circle class="jm-upd-ring-track" cx="70" cy="70" r="56"></circle>'
      + '      <circle id="jmUpdRingBar" class="jm-upd-ring-bar" cx="70" cy="70" r="56" transform="rotate(-90 70 70)" stroke-dasharray="' + ringC.toFixed(3) + '" stroke-dashoffset="' + ringC.toFixed(3) + '"></circle>'
      + '    </svg>'
      + '    <div class="jm-upd-ringcore"></div>'
      + '    <div class="jm-upd-ringnum"><span id="jmUpdPct">0</span><small>%</small></div>'
      + '  </div>'
      + '  <div class="jm-upd-progress-title" id="jmUpdProgTitle"></div>'
      + '  <div class="jm-upd-progress-sub" id="jmUpdProgSub"></div>'
      + '  <div class="jm-upd-progress-foot" id="jmUpdProgFoot"></div>'
      + '  <div class="jm-upd-progress-actions" id="jmUpdProgActions" style="display:none"></div>'
      + '</div>';
    setProgressText(title || '正在更新', sub || '', foot || '');
    applyProgressUI(0);
  }

  function showProgressError(title, detail, btnLabel, action) {
    stopProgressCreep();
    window.__jmUpdatingServer = false;
    window._serverRestarting = false;
    pendingVersionCold = false;
    var box = $('jmUpdProgress');
    if (box) box.classList.add('err');
    var frozen = prog.cur;
    stopProgressAnimation();
    prog.cur = frozen;
    applyProgressUI(frozen);
    setProgressText(title || '更新失败', detail || '', '');
    progressBusy = false;
    busy = false;
    setCloseLocked(false);
    var actions = $('jmUpdProgActions');
    if (actions && btnLabel && typeof action === 'function') {
      actions.innerHTML = '<button type="button" class="jm-upd-btn" id="jmUpdProgBack"></button>';
      actions.style.display = 'flex';
      var b = $('jmUpdProgBack');
      b.textContent = btnLabel;
      b.addEventListener('click', function () {
        stopProgressAnimation();
        action();
      });
    }
  }

  /* ---------- 自动更新、主界面进度与下载暂存 ---------- */
  function isGuest() { return !!(document.body && document.body.classList.contains('jm-guest')); }
  function stripV(tag) { tag = String(tag || '').trim(); return /^v/i.test(tag) ? tag.slice(1) : tag; }
  function normVer(tag) { var t = String(tag || '').trim(); if (!t) return ''; return /^v/i.test(t) ? t : ('v' + t); }
  function latestTagOf(d) {
    if (!d || !d.latest) return '';
    var t = String(d.latest.tag || '').trim();
    if (!t && d.latest.version) t = 'v' + String(d.latest.version).trim();
    return normVer(t);
  }
  function versionPairHtml(oldBuild, tag) {
    var a = oldBuild ? ('v' + String(oldBuild).replace(/^v/i, '')) : 'v?';
    return '<b>' + esc(a) + '</b> → <b>' + esc(normVer(tag)) + '</b>';
  }
  function freqLabel(m) {
    for (var i = 0; i < FREQ_OPTIONS.length; i++) if (FREQ_OPTIONS[i].m === m) return FREQ_OPTIONS[i].label;
    return '每 ' + m + ' 分钟';
  }
  function loadPrefs() {
    autoEnabled = true; autoFreqMin = 60;
    try {
      var a = localStorage.getItem(LS_AUTO);
      if (a !== null) autoEnabled = (a === '1');
      var f = parseInt(localStorage.getItem(LS_FREQ) || '60', 10);
      for (var i = 0; i < FREQ_OPTIONS.length; i++) if (FREQ_OPTIONS[i].m === f) { autoFreqMin = f; break; }
    } catch (e) {}
  }
  function savePrefs() {
    try { localStorage.setItem(LS_AUTO, autoEnabled ? '1' : '0'); localStorage.setItem(LS_FREQ, String(autoFreqMin)); } catch (e) {}
  }
  function saveReadyMarker() { try { if (prepared) localStorage.setItem(LS_READY, JSON.stringify(prepared)); } catch (e) {} }
  function loadReadyMarker() { try { var s = localStorage.getItem(LS_READY); if (!s) return null; var o = JSON.parse(s); return (o && o.tag) ? o : null; } catch (e) { return null; } }
  function saveClosePlan() { try { if (closePlan) localStorage.setItem(LS_CLOSE, JSON.stringify(closePlan)); else localStorage.removeItem(LS_CLOSE); } catch (e) {} }
  function loadClosePlan() { try { var s = localStorage.getItem(LS_CLOSE); if (!s) return null; var o = JSON.parse(s); return (o && o.tag) ? o : null; } catch (e) { return null; } }
  function notifyShellClosePlan(enabled) {
    try {
      if (window.chrome && window.chrome.webview && window.chrome.webview.postMessage) {
        window.chrome.webview.postMessage(enabled ? 'jm-update-close-plan:1' : 'jm-update-close-plan:0');
      }
    } catch (e) {}
  }
  function clearPreparedState() {
    prepared = null; closePlan = null;
    try { localStorage.removeItem(LS_READY); localStorage.removeItem(LS_CLOSE); } catch (e) {}
    notifyShellClosePlan(false);
  }
  function restorePreparedState(info) {
    var m = loadReadyMarker();
    var cp = loadClosePlan();
    if (!m) {
      if (cp) { closePlan = null; saveClosePlan(); }
      notifyShellClosePlan(false);
      return;
    }
    var target = stripV(m.tag);
    if (badgeBuild && badgeBuild === target) { clearPreparedState(); return; }
    if (badgeBuild && m.oldBuild && m.oldBuild !== badgeBuild) { clearPreparedState(); return; }
    var us = (info && typeof info.update_state !== 'undefined') ? String(info.update_state || '') : null;
    if (us !== null) {
      if (us === 'failed' || us === 'done' || us === '') { clearPreparedState(); return; }
      if (us !== 'staged' && us !== 'applied_static') { clearPreparedState(); return; }
    }
    prepared = m;
    if (us === 'applied_static' && !prepared.applied) { prepared.applied = true; saveReadyMarker(); }
    if (us === 'staged' && prepared.applied) { prepared.applied = false; saveReadyMarker(); }
    if (cp && cp.tag === m.tag) { closePlan = cp; notifyShellClosePlan(cp.need_restart !== false); }
    else { closePlan = null; saveClosePlan(); notifyShellClosePlan(false); }
    if (!isGuest()) showMainReady(prepared, !!closePlan);
  }
  function buildPrepared(tag, oldBuild, d, stage) {
    var L = (d && d.latest) || {};
    return {
      tag: normVer(tag), oldBuild: String(oldBuild || ''), name: L.name || '', html_url: L.html_url || '',
      body: L.body || '', published_at: L.published_at || '', zip_name: L.zip_name || '', zip_size: L.zip_size || 0,
      stageBuild: (stage && stage.build) || '', file_count: (stage && stage.file_count) || 0,
      hot_count: (stage && stage.hot_count) || 0, cold_count: (stage && stage.cold_count) || 0,
      total_bytes: (stage && stage.total_bytes) || 0, version_build: String((stage && stage.version_build) || '').trim(),
      cold_files: [], applied: false, need_restart: true, at: Date.now()
    };
  }

  /* ---------- 主界面圆环 ---------- */
  function clearMainHideTimer() { if (mainWidgetHideTimer) { clearTimeout(mainWidgetHideTimer); mainWidgetHideTimer = 0; } }
  function mainProgApply(pct) {
    var bar = $('jmMainRingBar'), num = $('jmMainPct');
    pct = Math.max(0, Math.min(100, pct));
    if (bar) bar.setAttribute('stroke-dashoffset', (mainRingC * (1 - pct / 100)).toFixed(3));
    var shown = pct >= 99.995 ? 100 : Math.floor(pct + 0.0001);
    if (num && shown !== mainProgPctShown) { mainProgPctShown = shown; num.textContent = String(shown); }
  }
  function mainProgFlush(ok) {
    var ws = mainProg.waiters; mainProg.waiters = [];
    ws.forEach(function (fn) { try { fn(ok); } catch (e) {} });
  }
  function mainProgTick(ts) {
    if (!mainProg.active) return;
    if (!mainProg.lastTs) mainProg.lastTs = ts;
    var dt = Math.max(0, Math.min(80, ts - mainProg.lastTs));
    mainProg.lastTs = ts;
    var diff = mainProg.target - mainProg.cur;
    if (Math.abs(diff) > 0.001) {
      var step = diff * (1 - Math.exp(-dt / 130));
      var maxStep = dt * 0.16;
      if (step > maxStep) step = maxStep;
      if (step < -maxStep) step = -maxStep;
      if (Math.abs(step) > Math.abs(diff)) step = diff;
      mainProg.cur += step;
      if (Math.abs(mainProg.target - mainProg.cur) < 0.025) mainProg.cur = mainProg.target;
      mainProgApply(mainProg.cur);
    }
    if (Math.abs(mainProg.target - mainProg.cur) <= 0.026) {
      mainProg.cur = mainProg.target; mainProgApply(mainProg.cur);
      mainProg.active = false; mainProg.raf = 0; mainProg.lastTs = 0;
      mainProgFlush(true); return;
    }
    mainProg.raf = requestAnimationFrame(mainProgTick);
  }
  function mainProgStart() {
    if (mainProg.active) return;
    mainProg.active = true; mainProg.lastTs = 0; mainProg.raf = requestAnimationFrame(mainProgTick);
  }
  function mainProgStop() {
    if (mainProg.raf) cancelAnimationFrame(mainProg.raf);
    mainProg.raf = 0; mainProg.active = false; mainProg.lastTs = 0;
    mainProgFlush(false);
  }
  function mainProgReset(pct) {
    mainProgStop();
    var p = Math.max(0, Math.min(100, Number(pct) || 0));
    mainProg.cur = p; mainProg.target = p; mainProgPctShown = -1; mainProgApply(p);
  }
  function mainProgSetTarget(pct) {
    var p = Number(pct); if (!isFinite(p)) return;
    p = Math.max(0, Math.min(100, p));
    if (p > mainProg.target) mainProg.target = p;
    if (!$('jmAutoUpdCard')) return;
    mainProgStart();
  }
  function mainProgWait(pct, timeoutMs) {
    pct = Math.max(0, Math.min(100, Number(pct) || 0));
    return new Promise(function (resolve) {
      if (mainProg.cur >= pct - 0.25) return resolve(true);
      var done = false;
      function finish(v) { if (done) return; done = true; clearTimeout(timer); resolve(v); }
      var timer = setTimeout(function () { finish(mainProg.cur >= pct - 0.3); }, timeoutMs || 3500);
      mainProg.waiters.push(function (ok) { if (ok && mainProg.cur >= pct - 0.3) finish(true); });
    });
  }
  function mainCreepStop() { if (mainRingCreep) { clearInterval(mainRingCreep); mainRingCreep = 0; } }
  function mainCreepStart(cap) {
    mainCreepStop();
    var limit = Math.max(0, Math.min(100, Number(cap) || 0));
    mainRingCreep = setInterval(function () {
      if (!autoBusy || !$('jmAutoUpdCard')) { mainCreepStop(); return; }
      if (mainProg.target < limit) mainProgSetTarget(Math.min(99, Math.min(limit, mainProg.target + Math.max(0.35, (limit - mainProg.target) * 0.075))));
    }, 160);
  }
  function ensureMainWidget() {
    ensureStyle();
    var el = $('jmAutoUpdCard');
    if (el) return el;
    el = document.createElement('div');
    el.id = 'jmAutoUpdCard';
    el.setAttribute('role', 'button');
    el.setAttribute('tabindex', '0');
    el.title = '点击打开更新界面，查看更新内容或选择安装方式';
    el.innerHTML = ''
      + '<div id="jmAutoUpdRingWrap">'
      + '  <svg viewBox="0 0 52 52" aria-hidden="true"><defs><linearGradient id="jmMainRingGrad" x1="0%" y1="0%" x2="100%" y2="100%">'
      + '    <stop offset="0%" stop-color="#22c55e"/><stop offset="55%" stop-color="#2dd4bf"/><stop offset="100%" stop-color="#38bdf8"/>'
      + '  </linearGradient></defs>'
      + '  <circle class="jm-au-track" cx="26" cy="26" r="21"></circle>'
      + '  <circle id="jmMainRingBar" class="jm-au-bar" cx="26" cy="26" r="21" transform="rotate(-90 26 26)" stroke-dasharray="' + mainRingC.toFixed(3) + '" stroke-dashoffset="' + mainRingC.toFixed(3) + '"></circle>'
      + '  </svg>'
      + '  <div class="jm-au-core"></div>'
      + '  <div class="jm-au-pct"><span id="jmMainPct">0</span><small>%</small></div>'
      + '</div>'
      + '<div id="jmAutoUpdText"><div id="jmAutoUpdTitle"></div><div id="jmAutoUpdSub"></div><div id="jmAutoUpdFoot"></div></div>';
    document.body.appendChild(el);
    el.addEventListener('click', function () { openModal(); });
    el.addEventListener('keydown', function (e) {
      if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openModal(); }
    });
    return el;
  }
  function setMainProgressText(title, subHtml, foot) {
    var t = $('jmAutoUpdTitle'), sb = $('jmAutoUpdSub'), ft = $('jmAutoUpdFoot');
    if (t) t.textContent = title || '';
    if (sb) sb.innerHTML = subHtml || '';
    if (ft) ft.textContent = foot || '';
  }
  function showMainProgress(title, subHtml, pct, reset) {
    if (isGuest()) return;
    var el = ensureMainWidget();
    clearMainHideTimer();
    mainWidgetState = 'progress';
    el.className = '';
    el.style.display = 'flex';
    setMainProgressText(title, subHtml, '点击可在更新界面查看详情和安装选项');
    if (reset) mainProgReset(0);
    mainProgSetTarget(pct);
  }
  function showMainReady(prep, closeMode) {
    if (isGuest() || !prep) return;
    var el = ensureMainWidget();
    clearMainHideTimer();
    mainProgStop(); mainCreepStop();
    mainWidgetState = 'ready';
    el.className = 'jm-ready';
    el.style.display = 'flex';
    mainProg.cur = 100; mainProg.target = 100; mainProg.active = false;
    var bar = $('jmMainRingBar'); if (bar) bar.setAttribute('stroke-dashoffset', '0.000');
    var num = $('jmMainPct'); if (num) num.textContent = '✓';
    setMainProgressText(closeMode ? '关闭工具箱时自动安装' : '更新已就绪', versionPairHtml(prep.oldBuild, prep.tag),
      closeMode ? '关闭窗口后自动安装；点击可改为现在安装' : '点击选择现在安装或关闭 app 时自动安装');
  }
  function showMainSuccess(oldBuild, tag) {
    if (isGuest()) return;
    var el = ensureMainWidget();
    clearMainHideTimer();
    mainProgStop(); mainCreepStop();
    mainWidgetState = 'success';
    el.className = 'jm-success';
    el.style.display = 'flex';
    mainProg.cur = 100; mainProg.target = 100; mainProg.active = false;
    var bar = $('jmMainRingBar'); if (bar) bar.setAttribute('stroke-dashoffset', '0.000');
    var num = $('jmMainPct'); if (num) num.textContent = '✓';
    setMainProgressText('更新完成', versionPairHtml(oldBuild, tag), '已更新到最新版本，点击查看更新内容');
    mainWidgetHideTimer = setTimeout(function () { if (mainWidgetState === 'success') hideMainWidget(); }, 8000);
  }
  function showMainError(title, detail) {
    if (isGuest()) return;
    window.__jmUpdatingServer = false;
    window._serverRestarting = false;
    var el = ensureMainWidget();
    clearMainHideTimer(); mainCreepStop(); mainProgStop();
    mainWidgetState = 'error';
    el.className = 'jm-err';
    el.style.display = 'flex';
    mainProgApply(mainProg.cur);
    setMainProgressText(title || '更新失败', esc(String(detail || '')), '点击打开更新界面重试');
    mainWidgetHideTimer = setTimeout(function () { if (mainWidgetState === 'error') hideMainWidget(); }, 18000);
  }
  function hideMainWidget() {
    clearMainHideTimer(); mainCreepStop(); mainProgStop();
    mainWidgetState = 'hidden';
    var el = $('jmAutoUpdCard');
    if (el) el.style.display = 'none';
  }
  function showLastSuccessIfAny() {
    try {
      var raw = localStorage.getItem(LS_LAST); if (!raw) return false;
      var o = JSON.parse(raw);
      if (!o || !o.newBuild || String(o.newBuild) !== String(badgeBuild)) return false;
      if (Date.now() - Number(o.at || 0) > 10 * 60 * 1000) { localStorage.removeItem(LS_LAST); return false; }
      localStorage.removeItem(LS_LAST);
      showMainSuccess(o.oldBuild, o.tag || ('v' + o.newBuild));
      return true;
    } catch (e) { return false; }
  }

  /* ---------- 下载并暂存 release ---------- */
  function downloadAndStageRelease(d, onProgress) {
    var L = (d && d.latest) || {};
    var url = String(L.zip_url || '').trim();
    if (!url) return Promise.reject(new Error('这个 Release 没有 zip 更新包，可以用“导入更新包（zip）”手动更新'));
    return fetch('/app/update/download', {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ url: url, filename: L.zip_name || '' })
    }).then(function (resp) {
      var ct = (resp.headers.get('content-type') || '').toLowerCase();
      if (resp.status === 404) {
        var er = new Error('当前后台服务还没有“自动下载”接口，请先重启一次工具箱');
        er.code = 'route-missing';
        throw er;
      }
      if (!resp.ok) {
        return resp.json().catch(function () { return {}; }).then(function (x) {
          throw new Error((x && (x.msg || x.detail)) || ('下载更新失败 HTTP ' + resp.status));
        });
      }
      if (ct.indexOf('ndjson') < 0 || !resp.body || !resp.body.getReader) {
        return resp.json().then(function (x) {
          if (x && x.type === 'done' && x.data) return x.data;
          if (x && x.data && x.data.ok) return x.data;
          throw new Error((x && x.msg) || '下载接口返回格式不对');
        });
      }
      return readNdjsonStream(resp.body, onProgress);
    });
  }
  function readNdjsonStream(body, onProgress) {
    return new Promise(function (resolve, reject) {
      var reader = body.getReader();
      var dec = new TextDecoder();
      var buf = '';
      var doneFlag = false;
      function handleLine(line) {
        line = line.trim(); if (!line || doneFlag) return;
        var ev; try { ev = JSON.parse(line); } catch (e) { return; }
        if (ev.type === 'progress') {
          if (typeof onProgress === 'function') { try { onProgress(ev); } catch (e) {} }
        } else if (ev.type === 'done' && ev.ok) {
          doneFlag = true;
          try { reader.cancel(); } catch (e) {}
          resolve(ev.data || {});
        } else if (ev.type === 'error' || ev.ok === false) {
          doneFlag = true;
          try { reader.cancel(); } catch (e) {}
          reject(new Error(ev.msg || '下载更新失败'));
        }
      }
      function pump() {
        if (doneFlag) return;
        reader.read().then(function (r) {
          if (doneFlag) return;
          if (r.done) {
            if (!doneFlag) { doneFlag = true; reject(new Error('下载连接中断，没有收到完成结果')); }
            return;
          }
          buf += dec.decode(r.value, { stream: true });
          var idx;
          while ((idx = buf.indexOf('\n')) >= 0) {
            var line = buf.slice(0, idx); buf = buf.slice(idx + 1);
            handleLine(line);
            if (doneFlag) return;
          }
          pump();
        }).catch(function (err) {
          if (!doneFlag) { doneFlag = true; reject(err); }
        });
      }
      pump();
    });
  }

  /* ---------- 自动检查与安装流程 ---------- */
  function rescheduleAuto() {
    if (autoTimer) { clearTimeout(autoTimer); autoTimer = 0; }
    if (!autoEnabled || isGuest()) return;
    autoTimer = setTimeout(function () {
      autoTimer = 0;
      if (!autoEnabled) return;
      if (!document.hidden) refreshBadgeUpdate();
      rescheduleAuto();
    }, Math.max(1, autoFreqMin) * 60000);
  }
  function renderAutoState() {
    var el = $('jmUpdAutoState'); if (!el) return;
    el.textContent = autoEnabled ? ('已开启 · ' + freqLabel(autoFreqMin)) : '已关闭（仅手动检查）';
    el.style.color = autoEnabled ? '#7ee2a8' : '#6f7a85';
    if (autoBackendMissing) el.textContent += ' · 后台待重启';
  }
  function isUpdateModalOpen() {
    var m = $('jmUpdateModal');
    return !!(m && getComputedStyle(m).display !== 'none');
  }
  function syncManualButtons() {
    var up = $('jmUpdUploadBtn'); if (up) up.disabled = !!autoBusy;
    var st = $('jmUpdStage'); if (st) st.disabled = !!autoBusy;
    var ck = $('jmUpdCheck'); if (ck) ck.disabled = false;
  }
  function syncModalActions() {
    if (isUpdateModalOpen()) { renderUpdateActions(); renderAutoState(); }
    syncManualButtons();
  }
  function renderUpdateActions() {
    var box = $('jmUpdActions'); if (!box) return;
    var d = lastCheckData;
    var hasCheckUpdate = !!(d && d.ok && d.configured && d.has_update && d.latest);
    if (!autoBusy && !prepared) {
      if (!hasCheckUpdate) { box.innerHTML = ''; return; }
    }
    var tag = prepared ? prepared.tag : (hasCheckUpdate ? latestTagOf(d) : '');
    if (!tag) { box.innerHTML = ''; return; }
    var oldB = (prepared && prepared.oldBuild) || badgeBuild || ((d && d.current && d.current.build) || '');
    var pair = versionPairHtml(oldB, tag);
    var checkFailNote = (prepared && (!d || !d.ok || !d.configured || d.ok === false))
      ? '<div class="jm-upd-action-note" style="color:#8b98a5">当前检查更新失败或未联网，已下载的更新仍可直接安装。</div>' : '';
    var html = '';
    if (autoBusy) {
      html += '<div class="jm-upd-action-card"><div class="jm-upd-action-title">正在后台处理更新…</div>'
        + '<div class="jm-upd-action-sub">' + pair + '</div>'
        + '<div class="jm-upd-note" style="margin-top:6px">进度显示在主界面右下角；完成后可选择现在安装或关闭 app 时自动安装。</div></div>';
    } else if (prepared) {
      var cm = !!(closePlan && closePlan.tag === prepared.tag);
      html += '<div class="jm-upd-action-card ready"><div class="jm-upd-action-title">' + (cm ? '已设置：关闭 app 时自动安装' : '更新已就绪') + '</div>'
        + '<div class="jm-upd-action-sub">' + pair + '</div>'
        + '<div class="jm-upd-action-btns">'
        + '<button type="button" id="jmUpdInstallNow" class="jm-upd-btn primary">现在安装</button>'
        + (cm
            ? '<button type="button" id="jmUpdCloseCancel" class="jm-upd-btn">暂不关窗自动安装</button>'
            : '<button type="button" id="jmUpdInstallClose" class="jm-upd-btn">关闭 app 时自动安装</button>')
        + '</div>'
        + (cm ? '<div class="jm-upd-action-note">只取消关闭窗口时的自动重启；已应用的网页更新不会回退，下次重启后台时仍会完成更新。</div>' : checkFailNote)
        + '</div>';
    } else {
      html += '<div class="jm-upd-action-card"><div class="jm-upd-action-title">发现新版本</div>'
        + '<div class="jm-upd-action-sub">' + pair + '</div>'
        + '<div class="jm-upd-action-btns">'
        + '<button type="button" id="jmUpdInstallNow" class="jm-upd-btn primary">现在安装</button>'
        + '<button type="button" id="jmUpdInstallClose" class="jm-upd-btn">关闭 app 时自动安装</button>'
        + '</div>'
        + (autoBackendMissing ? '<div class="jm-upd-action-note">当前后台服务还没加载自动下载接口，请先重启一次工具箱；也可以用下面的“导入更新包（zip）”手动更新。</div>' : '')
        + '</div>';
    }
    box.innerHTML = html;
    var nowBtn = $('jmUpdInstallNow'); if (nowBtn) nowBtn.addEventListener('click', function () { startInstallFromModal('now'); });
    var closeBtn = $('jmUpdInstallClose'); if (closeBtn) closeBtn.addEventListener('click', function () { startInstallFromModal('close'); });
    var cancelBtn = $('jmUpdCloseCancel'); if (cancelBtn) cancelBtn.addEventListener('click', cancelClosePlan);
    syncManualButtons();
  }
  function cancelClosePlan() {
    closePlan = null; saveClosePlan(); notifyShellClosePlan(false);
    if (prepared) showMainReady(prepared, false);
    syncModalActions();
  }
  function startInstallFromModal(mode) {
    if (progressBusy || busy || autoBusy) return;
    var d = lastCheckData;
    if (!d || !d.ok || !d.configured || !d.has_update || !d.latest) return;
    var tag = latestTagOf(d);
    var m = $('jmUpdateModal'); if (m) m.style.display = 'none';
    setCloseLocked(false);
    if (prepared && prepared.tag === tag) { continuePreparedFlow(mode); return; }
    autoBackendMissing = false;
    runPrepare(d, mode);
  }
  function runPrepare(d, intentMode) {
    if (intentMode) pendingInstallMode = intentMode;
    if (preparePromise) {
      if (pendingInstallMode) setMainProgressText($('jmAutoUpdTitle') ? $('jmAutoUpdTitle').textContent : '正在下载更新', $('jmAutoUpdSub') ? $('jmAutoUpdSub').innerHTML : '', pendingInstallMode === 'now' ? '下载完成后将立即安装' : '下载完成后将设置为关闭时自动安装');
      return preparePromise;
    }
    if (autoBusy || progressBusy || busy || isGuest()) return Promise.resolve(null);
    var tag = latestTagOf(d); if (!tag) return Promise.resolve(null);
    if (prepared && prepared.tag === tag) { showMainReady(prepared, !!(closePlan && closePlan.tag === tag)); return Promise.resolve(prepared); }
    autoBusy = true;
    var oldB = badgeBuild || ((d.current && d.current.build) || '');
    var pair = versionPairHtml(oldB, tag);
    var startedWithIntent = !!pendingInstallMode;
    showMainProgress('正在下载更新', pair, 1, true);
    mainCreepStart(12);
    syncModalActions();
    preparePromise = downloadAndStageRelease(d, function (ev) {
      if (!autoBusy) return;
      if (ev && ev.phase === 'extract') {
        var p = Math.max(82, Math.min(99, Number(ev.percent) || 82));
        mainCreepStop();
        setMainProgressText('正在校验更新包', pair, '正在解压并校验文件，请稍候…');
        mainProgSetTarget(p);
      } else {
        var p2 = Math.max(1, Math.min(78, Number(ev.percent) || 1));
        setMainProgressText('正在下载更新', pair, pendingInstallMode ? (pendingInstallMode === 'now' ? '下载完成后将立即安装' : '下载完成后将设置为关闭时自动安装') : '点击可在更新界面查看详情和安装选项');
        mainProgSetTarget(p2);
      }
    }).then(async function (stage) {
      var vb = String((stage && stage.version_build) || '').trim();
      var hasVb = !!(stage && Object.prototype.hasOwnProperty.call(stage, 'version_build'));
      if (hasVb && (!vb || vb !== stripV(tag))) {
        autoBlockedTag = tag;
        throw new Error('更新包 version.json 版本（' + (vb || '缺失') + '）与 Release 标签 ' + tag + ' 不一致，已停止安装');
      }
      prepared = buildPrepared(tag, oldB, d, stage);
      saveReadyMarker();
      mainCreepStop();
      mainProgSetTarget(100);
      await mainProgWait(100, 1800);
      await sleep(160);
      autoBusy = false; preparePromise = null;
      var mode = pendingInstallMode; pendingInstallMode = null;
      if (mode) return continuePreparedFlow(mode);
      showMainReady(prepared, false);
      syncModalActions();
      return prepared;
    }).catch(function (err) {
      autoBusy = false; preparePromise = null; pendingInstallMode = null;
      var emsg = String((err && err.message) || err || '下载失败');
      if (err && err.code === 'route-missing') {
        autoBackendMissing = true;
        if (startedWithIntent) showMainError('后台服务尚未就绪', '请重启一次工具箱后台后再试。');
        else hideMainWidget();
        syncModalActions();
        return null;
      }
      showMainError('下载更新失败', emsg);
      syncModalActions();
      return null;
    });
    return preparePromise;
  }
  async function continuePreparedFlow(mode) {
    if (!prepared) { autoBusy = false; return; }
    autoBusy = true;
    if (mode !== 'close' && closePlan) { closePlan = null; saveClosePlan(); notifyShellClosePlan(false); }
    if (prepared.applied) {
      var vr = await api('/app/version', undefined, 5000).catch(function () { return null; });
      var us = vr && vr.data && typeof vr.data.update_state !== 'undefined' ? String(vr.data.update_state || '') : null;
      if (us !== null) {
        if (us === 'staged') {
          prepared.applied = false;
          saveReadyMarker();
        } else if (us !== 'applied_static') {
          clearPreparedState();
          autoBusy = false;
          showMainError('更新状态已失效', '后台没有待应用的更新（状态：' + (us || '空') + '），请点击更新卡片重新下载安装。');
          syncModalActions();
          return;
        }
      }
    }
    if (!prepared.applied) {
      var ok = await applyPreparedFlow();
      if (!ok) return;
    }
    if (mode === 'now') { await restartPreparedFlow(); return; }
    closePlan = { tag: prepared.tag, oldBuild: prepared.oldBuild, need_restart: prepared.need_restart !== false, at: Date.now() };
    saveClosePlan();
    notifyShellClosePlan(prepared.need_restart !== false);
    showMainReady(prepared, true);
    autoBusy = false;
    syncModalActions();
  }
  async function applyPreparedFlow() {
    if (!prepared) { autoBusy = false; return false; }
    var oldB = prepared.oldBuild, tag = prepared.tag, pair = versionPairHtml(oldB, tag);
    showMainProgress('正在应用更新', pair, 1, true);
    mainCreepStart(86);
    try {
      var vr = await api('/app/version', undefined, 5000).catch(function () { return null; });
      var us = vr && vr.data && typeof vr.data.update_state !== 'undefined' ? String(vr.data.update_state || '') : null;
      if (us === 'failed') { clearPreparedState(); throw new Error('上次更新应用失败已回滚，请重新下载更新'); }
      if (us === 'applied_static') {
        prepared.applied = true; saveReadyMarker();
        mainCreepStop(); mainProgSetTarget(100); await mainProgWait(100, 3000); await sleep(220);
        return true;
      }
      if (us === '' || us === 'done') { clearPreparedState(); throw new Error('后台没有待应用的更新，请重新下载更新'); }
      var r = await api('/app/update/apply', {}, 120000);
      if (!r.ok || !r.data.ok) {
        var errMsg = String((r.data && r.data.msg) || ('HTTP ' + r.status));
        var vr2 = await api('/app/version', undefined, 5000).catch(function () { return null; });
        var us2 = vr2 && vr2.data && typeof vr2.data.update_state !== 'undefined' ? String(vr2.data.update_state || '') : null;
        if (us2 === 'applied_static') {
          prepared.applied = true; saveReadyMarker();
          mainCreepStop(); mainProgSetTarget(100); await mainProgWait(100, 3000); await sleep(220);
          return true;
        }
        if (us2 === 'failed') { clearPreparedState(); throw new Error('后端更新应用失败，已回滚：' + String((vr2.data && vr2.data.update_error) || errMsg)); }
        if (us2 === 'staged' || us2 === '' || /没有待应用|暂存目录|暂存状态/.test(errMsg)) {
          clearPreparedState();
          throw new Error('暂存状态已失效，请返回更新界面重新安装：' + errMsg);
        }
        throw new Error(errMsg);
      }
      var d = r.data || {};
      prepared.applied = true;
      prepared.cold_files = d.cold_files || [];
      prepared.need_restart = !!d.need_restart;
      saveReadyMarker();
      mainCreepStop(); mainProgSetTarget(100);
      await mainProgWait(100, 3000);
      await sleep(220);
      return true;
    } catch (e) {
      mainCreepStop(); autoBusy = false;
      showMainError('应用更新失败', String((e && e.message) || e));
      syncModalActions();
      return false;
    }
  }
  async function restartPreparedFlow() {
    if (!prepared) { autoBusy = false; return; }
    var oldB = prepared.oldBuild, tag = prepared.tag, pair = versionPairHtml(oldB, tag);
    if (prepared.need_restart === false) {
      showMainProgress('更新完成', pair, 100, true);
      await mainProgWait(100, 2000); await sleep(250);
      finishSuccessAndReload(oldB, tag);
      return;
    }
    // 交给主界面进度环接管重启等待与刷新，暂停 app.js 的全局断线探测/密码清空刷新
    window.__jmUpdatingServer = true;
    window._serverRestarting = true;
    showMainProgress('正在重启服务', pair, 2, true);
    mainCreepStart(93);
    try {
      var before = await api('/app/version', undefined, 8000);
      if (!before || !before.ok || !before.data || !before.data.boot_id) throw new Error('读取当前版本失败，请稍后重试');
      var oldBoot = String(before.data.boot_id || '');
      var beforeBuild = String(before.data.build || oldB || '');
      var r = await api('/app/update/restart', {}, 30000);
      if (!r.ok || !r.data.ok) throw new Error((r.data && r.data.msg) || ('HTTP ' + r.status));
      var expected = String(prepared.version_build || stripV(tag) || '').trim();
      pollMainReboot(oldBoot, beforeBuild || oldB, tag, pair, expected);
    } catch (e) {
      mainCreepStop(); autoBusy = false;
      showMainError('重启失败', String((e && e.message) || e));
      syncModalActions();
    }
  }
  function pollMainReboot(oldBoot, oldBuild, targetTag, pair, expectedBuild) {
    if (!oldBoot) {
      autoBusy = false;
      showMainError('重启失败', '没有读到重启前的进程标识，请稍后重试。');
      syncModalActions();
      return;
    }
    var started = Date.now(), hits = 0, grace = 0;
    var tick = async function () {
      var timeUp = Date.now() - started > 120000;
      try {
        var r = await api('/app/version', undefined, 1500);
        var d = r.data || {};
        if (r.ok && d.boot_id && d.boot_id !== oldBoot) {
          hits++;
          if (hits >= 2) {
            if (d.update_state === 'failed') {
              mainCreepStop(); autoBusy = false; clearPreparedState();
              showMainError('更新没有生效', '启动应用更新时失败，已保留旧版本：' + String(d.update_error || '请检查 update_restart.log'));
              syncModalActions(); return;
            }
            var exp = String(expectedBuild || '').trim();
            if ((oldBuild && d.build === oldBuild) || (exp && d.build !== exp)) {
              mainCreepStop(); autoBusy = false; clearPreparedState();
              showMainError('更新没有生效', '服务已重启，但版本号是 v' + String(d.build || '未知') + '，期望 v' + (exp || '新版本') + '。后端文件可能被占用或校验失败。');
              syncModalActions(); return;
            }
            mainCreepStop();
            setMainProgressText('更新完成', pair, '正在刷新页面…');
            mainProgSetTarget(100);
            await mainProgWait(100, 3000);
            await sleep(350);
            finishSuccessAndReload(oldBuild, targetTag || ('v' + d.build));
            return;
          }
          mainProgSetTarget(Math.max(mainProg.target, 86));
          setMainProgressText('服务已就绪', pair, '正在确认新版本，马上刷新页面…');
        }
      } catch (e) {}
      if (timeUp) {
        if (hits > 0 && grace < 1) { grace++; setTimeout(tick, 500); return; }
        mainCreepStop(); autoBusy = false;
        showMainError('重启超时', '等待新服务超时，请检查日志或手动重新打开工具箱。');
        syncModalActions(); return;
      }
      setTimeout(tick, 500);
    };
    setTimeout(tick, 500);
  }
  function finishSuccessAndReload(oldBuild, tag) {
    try {
      localStorage.setItem(LS_LAST, JSON.stringify({ oldBuild: String(oldBuild || ''), newBuild: stripV(tag), tag: normVer(tag), at: Date.now() }));
    } catch (e) {}
    clearPreparedState();
    autoBusy = false;
    // 重启会按现行策略清空访问密码；清掉旧验证缓存，避免新页面 checkPasswordStatus 再触发第二次刷新吃掉成功卡片
    try {
      localStorage.removeItem('jm_chat_unread_boot');
      sessionStorage.removeItem('jm_pwd');
      sessionStorage.removeItem('jm_verified');
    } catch (e) {}
    location.reload();
  }

  /* ---------- 样式 ---------- */
  function ensureStyle() {
    if ($('jmUpdStyle')) return;
    var st = document.createElement('style');
    st.id = 'jmUpdStyle';
    st.textContent = [
      '#jmUpdateModal .jm-upd-card{width:min(660px,100%);max-height:88vh;display:flex;flex-direction:column;' +
        'background:#12161b;border:1px solid #252b33;border-radius:12px;padding:18px;box-sizing:border-box;' +
        'box-shadow:0 24px 70px rgba(0,0,0,.6)}',
      '#jmUpdateModal .jm-upd-head{display:flex;align-items:center;gap:8px;margin-bottom:12px;flex:0 0 auto}',
      '#jmUpdateModal .jm-upd-body{overflow:auto;font-size:12.5px;color:#9ba3ad;line-height:1.75;min-height:0}',
      '#jmUpdateModal .jm-upd-ver{background:#0b0e11;border:1px solid #1f262e;border-radius:8px;padding:9px 12px;' +
        'color:#d7dbe0;font-size:13px;line-height:1.6;margin-bottom:10px}',
      '#jmUpdateModal .jm-upd-link{color:#38bdf8;cursor:pointer;text-decoration:underline}',
      '#jmUpdateModal button.jm-upd-btn{display:inline-flex !important;align-items:center !important;justify-content:center !important;' +
        'height:32px !important;min-height:32px !important;padding:0 14px !important;line-height:1 !important;' +
        'box-sizing:border-box !important;vertical-align:middle;white-space:nowrap;font-family:inherit !important;' +
        'font-size:13px !important;text-align:center;border:1px solid #343b45;background:#171d24;color:#cbd5e1;' +
        'border-radius:8px;cursor:pointer}',
      '#jmUpdateModal button.jm-upd-btn.primary{background:#22c55e !important;color:#07110a !important;border:0 !important;font-weight:700}',
      '#jmUpdateModal button.jm-upd-btn:disabled{opacity:.5;cursor:default}',
      '#jmUpdateModal input[type=text],#jmUpdateModal input[type=password]{width:100%;box-sizing:border-box;' +
        'background:#0b0e11;border:1px solid #343b45;color:#e8eaed;border-radius:8px;padding:9px;font-size:12.5px;' +
        'outline:none;margin-top:6px}',
      '#jmUpdateModal input[type=text]:focus,#jmUpdateModal input[type=password]:focus{border-color:#22c55e}',
      '#jmUpdateModal .jm-upd-row{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-top:10px}',
      '#jmUpdateModal .jm-upd-note{font-size:11.5px;color:#5f6b78;line-height:1.65;margin-top:10px}',
      '#jmUpdateModal .jm-upd-release{margin-top:10px;border:1px solid #1f262e;border-radius:8px;padding:10px 12px;' +
        'background:#0d1117}',
      '#jmUpdateModal .jm-upd-release b{color:#e8eaed}',
      '#jmUpdateModal .jm-upd-body-text{white-space:pre-wrap;max-height:170px;overflow:auto;background:#0b0e11;' +
        'border:1px solid #1a212a;border-radius:6px;padding:8px;font-size:11.5px;color:#9ba3ad;line-height:1.6;' +
        'margin-top:8px}',
      '#jmUpdateModal details{margin-top:14px;border-top:1px solid #1f262e;padding-top:10px}',
      '#jmUpdateModal summary{cursor:pointer;color:#8b98a5;font-size:12px;outline:none}',
      '#jmUpdateModal .jm-upd-badge{display:inline-block;border-radius:10px;padding:1px 8px;font-size:11px;' +
        'margin-left:6px;vertical-align:1px}',
      '#jmUpdateModal .jm-upd-badge.new{background:#0f2418;border:1px solid #1f6f43;color:#7ee2a8}',
      '#jmUpdateModal .jm-upd-badge.same{background:#141a20;border:1px solid #2a3441;color:#7f8b98}',
      '#jmUpdateModal .jm-upd-close{margin-left:auto;cursor:pointer;color:#8b95a1;font-size:20px;line-height:1}',
      '#jmUpdateModal .jm-upd-close.locked{opacity:.25;pointer-events:none;cursor:default}',
      '#jmUpdateModal .jm-upd-progress{display:flex;flex-direction:column;align-items:center;justify-content:center;min-height:292px;padding:4px 4px 2px;text-align:center}',
      '#jmUpdateModal .jm-upd-ringwrap{position:relative;width:148px;height:148px;display:flex;align-items:center;justify-content:center;margin:2px 0 14px;flex:0 0 auto}',
      '#jmUpdateModal .jm-upd-ring{position:absolute;inset:0;width:148px;height:148px;display:block;overflow:visible}',
      '#jmUpdateModal .jm-upd-ring-track{fill:none;stroke:#1f262e;stroke-width:9}',
      '#jmUpdateModal .jm-upd-ring-bar{fill:none;stroke:url(#jmUpdRingGrad);stroke-width:9;stroke-linecap:round;filter:drop-shadow(0 0 7px rgba(34,197,94,.32))}',
      '#jmUpdateModal .jm-upd-ringcore{position:absolute;inset:21px;border-radius:50%;background:radial-gradient(circle at 50% 30%,#18212a 0,#0c1014 72%);border:1px solid #1d2630;box-shadow:inset 0 1px 0 rgba(255,255,255,.04)}',
      '#jmUpdateModal .jm-upd-ringnum{position:relative;z-index:2;display:flex;align-items:baseline;justify-content:center;color:#f1f5f9;' +
        'font-family:Consolas,"SFMono-Regular",monospace;font-size:34px;font-weight:700;line-height:1;letter-spacing:-1px;' +
        'font-variant-numeric:tabular-nums;text-shadow:0 0 18px rgba(34,197,94,.25)}',
      '#jmUpdateModal .jm-upd-ringnum small{font-size:15px;font-weight:600;color:#7ee2a8;margin-left:2px;letter-spacing:0}',
      '#jmUpdateModal .jm-upd-progress-title{font-size:14px;color:#e8eaed;font-weight:600;line-height:1.45}',
      '#jmUpdateModal .jm-upd-progress-sub{margin-top:5px;font-size:12px;color:#8b98a5;line-height:1.6;min-height:19px;max-width:100%;word-break:break-all}',
      '#jmUpdateModal .jm-upd-progress-foot{margin-top:9px;font-size:11.5px;color:#5f6b78;line-height:1.6;min-height:18px}',
      '#jmUpdateModal .jm-upd-progress-actions{display:flex;gap:8px;justify-content:center;flex-wrap:wrap;margin-top:12px}',
      '#jmUpdateModal .jm-upd-progress.err .jm-upd-ring-bar{stroke:#ef4444;filter:drop-shadow(0 0 6px rgba(239,68,68,.35))}',
      '#jmUpdateModal .jm-upd-progress.err .jm-upd-ringnum{color:#fecaca;text-shadow:none}',
      '#jmUpdateModal .jm-upd-progress.err .jm-upd-ringnum small{color:#fca5a5}',
      '#jmUpdateModal .jm-upd-auto-box{background:#0b0e11;border:1px solid #1f262e;border-radius:8px;padding:10px 12px;margin-bottom:10px}',
      '#jmUpdateModal .jm-upd-auto-row{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:5px}',
      '#jmUpdateModal .jm-upd-auto-row:last-child{margin-bottom:0}',
      '#jmUpdateModal .jm-upd-auto-switch{display:inline-flex;align-items:center;gap:8px;color:#e8eaed;font-size:12.5px;cursor:pointer;user-select:none}',
      '#jmUpdateModal .jm-upd-auto-switch input{margin:0}',
      '#jmUpdateModal .jm-upd-auto-tip{font-size:11.5px;color:#6f7a85;line-height:1.5;flex:1;min-width:150px}',
      '#jmUpdateModal .jm-upd-freq-label{font-size:12px;color:#9ba3ad}',
      '#jmUpdateModal select.jm-upd-freq{height:30px !important;min-height:30px !important;padding:0 8px !important;border-radius:6px;border:1px solid #343b45;background:#12161b;color:#d7dbe0;font-size:12px;outline:none;box-sizing:border-box}',
      '#jmUpdateModal .jm-upd-auto-state{font-size:11.5px;color:#7ee2a8;margin-left:auto;white-space:nowrap}',
      '#jmUpdateModal .jm-upd-action-card{margin-bottom:10px;border:1px solid #1f6f43;border-radius:8px;padding:10px 12px;background:rgba(15,36,24,.55)}',
      '#jmUpdateModal .jm-upd-action-card.ready{border-color:#256b45;background:rgba(15,36,24,.8)}',
      '#jmUpdateModal .jm-upd-action-title{font-size:13px;font-weight:700;color:#e8eaed}',
      '#jmUpdateModal .jm-upd-action-sub{font-size:12px;color:#7ee2a8;margin-top:3px;font-family:Consolas,"SFMono-Regular",monospace;letter-spacing:.2px}',
      '#jmUpdateModal .jm-upd-action-btns{display:flex;gap:8px;flex-wrap:wrap;margin-top:10px}',
      '#jmUpdateModal .jm-upd-action-note{margin-top:8px;font-size:11.5px;color:#f0a35e;line-height:1.55}',
      '#jmUpdateModal .jm-upd-manual-row{margin-top:8px;display:flex;gap:8px;align-items:center;flex-wrap:wrap}',
      '#jmAutoUpdCard{position:fixed;right:18px;bottom:18px;z-index:9500;display:none;align-items:center;gap:12px;min-width:252px;max-width:min(390px,calc(100vw - 24px));padding:10px 14px 10px 10px;border-radius:14px;background:rgba(18,22,27,.97);border:1px solid #26313b;box-shadow:0 10px 34px rgba(0,0,0,.5);cursor:pointer;user-select:none;box-sizing:border-box;color:#e8eaed;font-family:"Microsoft YaHei UI","Microsoft YaHei","Segoe UI",sans-serif}',
      '#jmAutoUpdCard:hover{border-color:rgba(34,197,94,.55)}',
      '#jmAutoUpdCard.jm-ready{border-color:rgba(34,197,94,.55);background:linear-gradient(135deg,rgba(17,38,26,.98),rgba(16,22,28,.98))}',
      '#jmAutoUpdCard.jm-err{border-color:rgba(239,68,68,.6)}',
      '#jmAutoUpdCard.jm-success{border-color:rgba(56,189,248,.5);background:linear-gradient(135deg,rgba(14,31,39,.98),rgba(16,22,28,.98))}',
      '#jmAutoUpdRingWrap{position:relative;width:52px;height:52px;flex:0 0 auto;display:flex;align-items:center;justify-content:center}',
      '#jmAutoUpdRingWrap svg{position:absolute;inset:0;width:52px;height:52px;display:block;overflow:visible}',
      '#jmAutoUpdCard .jm-au-track{fill:none;stroke:#1f262e;stroke-width:4.6}',
      '#jmAutoUpdCard .jm-au-bar{fill:none;stroke:url(#jmMainRingGrad);stroke-width:4.6;stroke-linecap:round;filter:drop-shadow(0 0 4px rgba(34,197,94,.35))}',
      '#jmAutoUpdCard.jm-err .jm-au-bar{stroke:#ef4444;filter:none}',
      '#jmAutoUpdCard .jm-au-core{position:absolute;inset:7px;border-radius:50%;background:radial-gradient(circle at 50% 30%,#18212a,#0c1014 72%);border:1px solid #1d2630}',
      '#jmAutoUpdCard .jm-au-pct{position:relative;z-index:2;display:flex;align-items:baseline;justify-content:center;font-family:Consolas,"SFMono-Regular",monospace;font-size:13px;font-weight:700;line-height:1;color:#f1f5f9;font-variant-numeric:tabular-nums;letter-spacing:-.4px}',
      '#jmAutoUpdCard .jm-au-pct small{font-size:8.5px;font-weight:600;color:#7ee2a8;margin-left:1px;letter-spacing:0}',
      '#jmAutoUpdCard.jm-ready .jm-au-pct small,#jmAutoUpdCard.jm-success .jm-au-pct small{display:none}',
      '#jmAutoUpdText{min-width:0;display:flex;flex-direction:column;gap:2px}',
      '#jmAutoUpdTitle{font-size:12.5px;font-weight:700;color:#e8eaed;line-height:1.35;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:260px}',
      '#jmAutoUpdSub{font-size:11px;color:#8b98a5;line-height:1.45;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:260px}',
      '#jmAutoUpdSub b{color:#7ee2a8;font-weight:600;font-family:Consolas,"SFMono-Regular",monospace}',
      '#jmAutoUpdFoot{font-size:10.5px;color:#5f6b78;line-height:1.4;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:260px}',
      '@media (max-width:520px){#jmAutoUpdCard{right:10px;bottom:10px;min-width:0;max-width:calc(100vw - 20px)}#jmAutoUpdTitle,#jmAutoUpdSub,#jmAutoUpdFoot{max-width:190px}}'
    ].join('');
    document.head.appendChild(st);
  }

  /* ---------- 弹窗 ---------- */
  function ensureModal() {
    ensureStyle();
    var m = $('jmUpdateModal');
    if (m) return m;
    m = document.createElement('div');
    m.id = 'jmUpdateModal';
    m.style.cssText = 'position:fixed;inset:0;background:rgba(0,0,0,.62);z-index:99999;display:none;' +
      'align-items:center;justify-content:center;padding:20px;box-sizing:border-box';
    m.innerHTML = ''
      + '<div class="jm-upd-card">'
      + '  <div class="jm-upd-head">'
      + '    <i class="fas fa-arrows-rotate" style="color:#22c55e"></i>'
      + '    <span style="font-size:15px;font-weight:700;color:#e8eaed">更新工具箱</span>'
      + '    <span id="jmUpdClose" class="jm-upd-close">&times;</span>'
      + '  </div>'
      + '  <div id="jmUpdBody" class="jm-upd-body"></div>'
      + '</div>';
    document.body.appendChild(m);
    m.addEventListener('click', function (e) { if (e.target === m) closeModal(); });
    $('jmUpdClose').addEventListener('click', closeModal);
    return m;
  }

  function openModal() {
    var m = ensureModal();
    m.style.display = 'flex';
    renderMain();
  }

  function closeModal() {
    if (progressBusy) return;
    stopProgressAnimation();
    stopProgressCreep();
    var m = $('jmUpdateModal');
    if (m) m.style.display = 'none';
    busy = false;
    setCloseLocked(false);
  }

  function msg(text, color) {
    var el = $('jmUpdMsg');
    if (!el) return;
    el.textContent = text;
    el.style.color = color || '#9ba3ad';
  }

  /* ---------- 主面板 ---------- */
  function renderMain() {
    stopProgressAnimation();
    stopProgressCreep();
    progressBusy = false;
    busy = false;
    pendingVersionCold = false;
    setCloseLocked(false);
    loadPrefs();
    var body = $('jmUpdBody');
    if (!body) return;
    var saved = '';
    try { saved = localStorage.getItem(LS_KEY) || ''; } catch (e) {}
    var freqOpts = '';
    for (var fi = 0; fi < FREQ_OPTIONS.length; fi++) {
      freqOpts += '<option value="' + FREQ_OPTIONS[fi].m + '">' + esc(FREQ_OPTIONS[fi].label) + '</option>';
    }
    body.innerHTML = ''
      + '<div class="jm-upd-ver" id="jmUpdVer">当前版本：<b id="jmUpdCur" style="color:#e8eaed">读取中…</b>' +
      ' · 最新版本：<span id="jmUpdLatest" style="color:#8b98a5">检查中…</span></div>'
      + '<div class="jm-upd-auto-box">'
      + '  <div class="jm-upd-auto-row">'
      + '    <label class="jm-upd-auto-switch"><input type="checkbox" id="jmUpdAutoToggle"><span>自动更新</span></label>'
      + '    <span class="jm-upd-auto-tip">按频率后台检查并下载，更新进度直接显示在主界面；安装方式由你选择</span>'
      + '  </div>'
      + '  <div class="jm-upd-auto-row">'
      + '    <span class="jm-upd-freq-label">检测频率</span>'
      + '    <select id="jmUpdFreqSel" class="jm-upd-freq">' + freqOpts + '</select>'
      + '    <span class="jm-upd-auto-state" id="jmUpdAutoState"></span>'
      + '  </div>'
      + '</div>'
      + '<div id="jmUpdActions"></div>'
      + '<div id="jmUpdRelease"></div>'
      + '<div id="jmUpdMsg" style="margin-top:10px;min-height:18px;font-size:12px"></div>'
      + '<div class="jm-upd-manual-row">'
      + '  <button id="jmUpdCheck" class="jm-upd-btn">检查更新</button>'
      + '  <button id="jmUpdUploadBtn" class="jm-upd-btn">导入更新包（zip）</button>'
      + '  <input id="jmUpdZip" type="file" accept=".zip,application/zip" style="display:none">'
      + '</div>'
      + '<div id="jmUpdCfgBox" style="display:none;background:#0d1117;border:1px solid #1f262e;border-radius:8px;padding:10px 12px;margin-top:10px">'
      + '  <div style="color:#d7dbe0;font-size:12.5px">更新仓库（GitHub 的 owner/repo）</div>'
      + '  <input id="jmUpdRepo" type="text" placeholder="例如 anomalyco/opencode" autocomplete="off">'
      + '  <input id="jmUpdToken" type="password" placeholder="github_token（可选，私有仓库才需要）" autocomplete="off">'
      + '  <div class="jm-upd-row">'
      + '    <button id="jmUpdCfgSave" class="jm-upd-btn primary">保存</button>'
      + '    <button id="jmUpdCfgCancel" class="jm-upd-btn">取消</button>'
      + '    <span id="jmUpdCfgMsg" style="font-size:12px"></span>'
      + '  </div>'
      + '  <div class="jm-upd-note">仓库填公开仓库就行。私有仓库才需要 token，token 会明文保存在本机 update_source.json。</div>'
      + '</div>'
      + '<details id="jmUpdSrcDetails">'
      + '  <summary>源目录路径（备用方式）</summary>'
      + '  <div style="margin-top:8px">把新版本的 static、plates 目录选中，检查并暂存。</div>'
      + '  <input id="jmUpdSrc" type="text" placeholder="例如 D:\\MyProjects\\JMNetDeck_新版本" value="' + esc(saved) + '">'
      + '  <div class="jm-upd-row">'
      + '    <button id="jmUpdStage" class="jm-upd-btn">检查并暂存</button>'
      + '  </div>'
      + '</details>'
      + '<div class="jm-upd-note">只替换 <code>static/</code> 网页资源、<code>plates/</code> 下的 Python 和根目录白名单文件。' +
      ' <code>data/</code>、数据库、日志、配置一律不碰。网页资源立即生效；后端代码要重启才生效。</div>';

    var autoCb = $('jmUpdAutoToggle');
    if (autoCb) {
      autoCb.checked = !!autoEnabled;
      autoCb.addEventListener('change', function () {
        autoEnabled = !!autoCb.checked;
        savePrefs();
        renderAutoState();
        rescheduleAuto();
        if (autoEnabled) refreshBadgeUpdate();
      });
    }
    var freqSel = $('jmUpdFreqSel');
    if (freqSel) {
      freqSel.value = String(autoFreqMin);
      freqSel.addEventListener('change', function () {
        var v = parseInt(freqSel.value, 10);
        if (v > 0) autoFreqMin = v;
        savePrefs();
        renderAutoState();
        rescheduleAuto();
      });
    }
    $('jmUpdUploadBtn').addEventListener('click', function () { if (!autoBusy) $('jmUpdZip').click(); });
    $('jmUpdZip').addEventListener('change', function (e) {
      var f = e.target.files && e.target.files[0];
      if (f) doUpload(f);
      e.target.value = '';
    });
    $('jmUpdCheck').addEventListener('click', function () { checkUpdate(true); });
    $('jmUpdStage').addEventListener('click', doStage);
    $('jmUpdCfgSave').addEventListener('click', saveConfig);
    $('jmUpdCfgCancel').addEventListener('click', function () { $('jmUpdCfgBox').style.display = 'none'; });
    renderAutoState();
    renderUpdateActions();

    api('/app/version').then(function (r) {
      var info = r.data || {};
      var el = $('jmUpdCur');
      if (el) el.textContent = 'v' + (info.build || '未知');
      if (info.build && !badgeBuild) { badgeBuild = info.build; renderBadge(); }
    }).catch(function () {});

    api('/app/update/config').then(function (r) {
      savedRepo = (r.data && r.data.github_repo) || '';
      checkUpdate(false);
    }).catch(function () { checkUpdate(false); });
  }

  function showConfig(prefill) {
    var box = $('jmUpdCfgBox');
    if (!box) return;
    box.style.display = 'block';
    var inp = $('jmUpdRepo');
    if (inp) {
      inp.value = prefill || savedRepo || '';
      inp.focus();
    }
    var t = $('jmUpdToken');
    if (t) t.value = '';
  }

  async function saveConfig() {
    var repo = (($('jmUpdRepo') || {}).value || '').trim();
    var token = (($('jmUpdToken') || {}).value || '').trim();
    var m = $('jmUpdCfgMsg');
    if (m) { m.textContent = '正在保存…'; m.style.color = '#9ba3ad'; }
    var payload = { github_repo: repo };
    if (token) payload.github_token = token;
    try {
      var r = await api('/app/update/config', payload);
      if (!r.ok || !r.data.ok) {
        if (m) { m.textContent = (r.data && r.data.msg) || ('HTTP ' + r.status); m.style.color = '#ef4444'; }
        return;
      }
      savedRepo = r.data.github_repo || '';
      if (m) { m.textContent = '已保存'; m.style.color = '#22c55e'; }
      $('jmUpdCfgBox').style.display = 'none';
      checkUpdate(true);
    } catch (e) {
      if (m) { m.textContent = '保存失败：' + e; m.style.color = '#ef4444'; }
    }
  }

  async function checkUpdate(manual) {
    var latestEl = $('jmUpdLatest');
    var box = $('jmUpdRelease');
    if (latestEl) latestEl.textContent = '检查中…';
    if (box && manual) box.innerHTML = '';
    try {
      var r = await api('/app/update/check');
      var d = r.data || {};
      lastCheck = d;
      applyBadgeCheck(r, d);
      if (!r.ok) {
        if (latestEl) latestEl.textContent = '检查失败';
        if (box) box.innerHTML = '<div style="color:#ef4444">' + esc(d.msg || ('HTTP ' + r.status)) + '</div>';
        return;
      }
      if (!d.configured) {
        if (latestEl) {
          latestEl.innerHTML = '<span style="color:#8b98a5">未配置</span> ' +
            '<span class="jm-upd-link" id="jmUpdCfgLink">点这里配置</span>';
          var link = $('jmUpdCfgLink');
          if (link) link.addEventListener('click', function () { showConfig(d.repo || ''); });
        }
        if (box) box.innerHTML = '<div class="jm-upd-note">配一个 GitHub 仓库后就能检查 Release。导入 zip 不依赖这个配置。</div>';
        return;
      }
      if (!d.ok) {
        if (latestEl) latestEl.textContent = '检查失败';
        if (box) {
          box.innerHTML = '<div style="color:#ef4444">' + esc(d.msg || '检查失败') + '</div>' +
            '<div class="jm-upd-note">仓库：' + esc(d.repo || '') + '。' +
            '<span class="jm-upd-link" id="jmUpdCfgLink2">改仓库配置</span></div>';
          var l2 = $('jmUpdCfgLink2');
          if (l2) l2.addEventListener('click', function () { showConfig(d.repo || ''); });
        }
        return;
      }

      var tag = (d.latest && d.latest.tag) || '';
      var badgeCls = d.has_update ? 'new' : 'same';
      if (latestEl) {
        latestEl.innerHTML = '<b style="color:#e8eaed">' + esc(tag || '无 Release') + '</b> ' +
          '<span class="jm-upd-badge ' + badgeCls + '">' + (d.has_update ? '有新版本' : '已是最新') + '</span>';
      }
      if (!box) return;
      var L = d.latest || {};
      var html = '';
      if (d.has_update) {
        html += '<div class="jm-upd-release">';
        html += '<div><b>' + esc(L.name || tag) + '</b></div>';
        html += '<div style="margin-top:4px">发布：' + esc(fmtTime(L.published_at)) + ' · 仓库：' + esc(d.repo) + '</div>';
        if (L.zip_name) {
          html += '<div style="margin-top:4px">更新包：<b>' + esc(L.zip_name) + '</b>' +
            (L.zip_size ? '（' + fmtSize(L.zip_size) + '）' : '') + '</div>';
        } else {
          html += '<div style="margin-top:4px;color:#f0a35e">这个 Release 没有 .zip 资产，可以去发布页手动下载后导入。</div>';
        }
        if (L.html_url) {
          html += '<div style="margin-top:4px"><a href="' + esc(L.html_url) + '" target="_blank" rel="noopener">打开发布页</a></div>';
        }
        if (L.body) html += '<div class="jm-upd-body-text">' + esc(L.body) + '</div>';
        html += '</div>';
        html += '<div class="jm-upd-note">检测只读 Release 信息；点击上方“现在安装”或开启自动更新后会下载并校验更新包，也可以用下面的“导入更新包（zip）”手动更新。</div>';
      } else {
        html += '<div class="jm-upd-note">当前 build 和最新 tag 一致，没有新版本。</div>';
      }
      box.innerHTML = html;
    } catch (e) {
      if (latestEl) latestEl.textContent = '检查失败';
      if (box) box.innerHTML = '<div style="color:#ef4444">检查失败：' + esc(e) + '</div>';
    }
  }

  /* ---------- 上传 zip ---------- */
  function uploadZipWithProgress(file, onProgress, onUploaded) {
    return new Promise(function (resolve, reject) {
      var xhr = new XMLHttpRequest();
      xhr.open('POST', '/app/update/upload', true);
      xhr.withCredentials = true;
      xhr.timeout = 120000;
      xhr.upload.onprogress = function (e) {
        if (e && e.lengthComputable && e.total > 0) {
          try { onProgress(e.loaded / e.total); } catch (err) {}
        }
      };
      xhr.upload.onload = function () {
        try { if (typeof onUploaded === 'function') onUploaded(); } catch (err) {}
      };
      xhr.onload = function () {
        var d = {};
        try { d = JSON.parse(xhr.responseText || '{}'); } catch (e) {}
        resolve({ ok: xhr.status >= 200 && xhr.status < 300, status: xhr.status, data: d });
      };
      xhr.onerror = function () { reject(new Error('网络错误，上传中断')); };
      xhr.ontimeout = function () { reject(new Error('上传超时')); };
      xhr.onabort = function () { reject(new Error('上传已取消')); };
      var fd = new FormData();
      fd.append('file', file, file.name);
      xhr.send(fd);
    });
  }

  async function doUpload(file) {
    if (busy || progressBusy) return;
    if (autoBusy) { msg('后台正在处理更新，请稍候…', '#f0a35e'); return; }
    if (file.size > 80 * 1024 * 1024) {
      msg('更新包 ' + fmtSize(file.size) + ' 超过 80MB，换一个小一点的包', '#ef4444');
      return;
    }
    renderProgress('正在上传更新包', file.name + ' · ' + fmtSize(file.size), '请保持页面打开，上传完成后会先校验压缩包');
    setProgressTarget(3);
    var lastPct = 3;
    var validating = false;
    function markValidating() {
      if (validating) return;
      validating = true;
      setProgressText('正在校验更新包', file.name + ' · ' + fmtSize(file.size), '服务端正在解压并校验文件，请稍候…');
      setProgressTarget(99);
      startProgressCreep(99);
    }
    try {
      var r = await uploadZipWithProgress(file, function (ratio) {
        if (ratio >= 0.999) { markValidating(); return; }
        var pct = Math.max(3, Math.min(98, ratio * 98));
        if (pct > lastPct) {
          lastPct = pct;
          setProgressTarget(pct);
          setProgressText('正在上传更新包', file.name + ' · ' + fmtSize(file.size));
        }
      }, markValidating);
      stopProgressCreep();
      if (!r.ok || !r.data.ok) {
        showProgressError('上传失败', (r.data && r.data.msg) || ('HTTP ' + r.status), '返回更新面板', function () { renderMain(); });
        return;
      }
      var d = r.data;
      setProgressText('上传完成', '共 ' + d.file_count + ' 个文件，网页 ' + d.hot_count + ' 个，后端 ' + d.cold_count + ' 个', '正在准备预览…');
      setProgressTarget(100);
      await waitProgressAtLeast(100, 3500);
      await sleep(220);
      if (prepared || closePlan) clearPreparedState();
      if (mainWidgetState !== 'hidden') hideMainWidget();
      finishProgressBusy();
      renderReady(d);
    } catch (e) {
      showProgressError('上传失败', String((e && e.message) || e), '返回更新面板', function () { renderMain(); });
    }
  }

  /* ---------- 源目录暂存 ---------- */
  async function doStage() {
    if (busy || progressBusy) return;
    if (autoBusy) { msg('后台正在处理更新，请稍候…', '#f0a35e'); return; }
    var srcEl = $('jmUpdSrc');
    var src = (srcEl && srcEl.value || '').trim();
    if (!src) { msg('先填一个更新包目录', '#f0a35e'); return; }
    try { localStorage.setItem(LS_KEY, src); } catch (e) {}
    renderProgress('正在检查更新源', src, '正在读取文件并校验清单…');
    setProgressTarget(6);
    startProgressCreep(88);
    try {
      var r = await api('/app/update/stage', { source: src }, 120000);
      if (!r.ok || !r.data.ok) {
        showProgressError('暂存失败', (r.data && r.data.msg) || ('HTTP ' + r.status), '返回更新面板', function () { renderMain(); });
        return;
      }
      stopProgressCreep();
      var d = r.data;
      setProgressText('检查完成', '共 ' + d.file_count + ' 个文件，网页 ' + d.hot_count + ' 个，后端 ' + d.cold_count + ' 个', '正在准备预览…');
      setProgressTarget(100);
      await waitProgressAtLeast(100, 3500);
      await sleep(200);
      if (prepared || closePlan) clearPreparedState();
      if (mainWidgetState !== 'hidden') hideMainWidget();
      finishProgressBusy();
      renderReady(d);
    } catch (e) {
      showProgressError('暂存失败', String((e && e.message) || e), '返回更新面板', function () { renderMain(); });
    }
  }

  function renderReady(stage) {
    var body = $('jmUpdBody');
    if (!body) return;
    stopProgressAnimation();
    stopProgressCreep();
    progressBusy = false;
    busy = false;
    setCloseLocked(false);
    body.innerHTML = ''
      + '<div style="margin-bottom:8px;color:#22c55e">已暂存：<b style="color:#e8eaed">' + esc(stage.build) + '</b></div>'
      + '<div style="margin-bottom:8px">共 ' + stage.file_count + ' 个文件（' + fmtSize(stage.total_bytes) + '）'
      + '：网页 ' + stage.hot_count + ' 个，后端 ' + stage.cold_count + ' 个</div>'
      + (stage.cold_count > 0
          ? '<div style="color:#f0a35e;margin-bottom:8px">后端代码要重启才生效，应用完我会提示你。</div>'
          : '')
      + '<div id="jmUpdMsg" style="margin-top:10px;min-height:18px;font-size:12px"></div>'
      + '<div class="jm-upd-row">'
      + '  <button id="jmUpdApply" class="jm-upd-btn primary" style="flex:1">应用更新</button>'
      + '  <button id="jmUpdBack" class="jm-upd-btn">返回</button>'
      + '</div>';
    $('jmUpdApply').addEventListener('click', doApply);
    $('jmUpdBack').addEventListener('click', function () { busy = false; renderMain(); });
  }

  async function doApply() {
    if (busy || progressBusy) return;
    if (autoBusy) return;
    renderProgress('正在应用更新', '替换网页资源并整理后端更新…', '请保持页面打开');
    setProgressTarget(10);
    startProgressCreep(86);
    try {
      var r = await api('/app/update/apply', {}, 120000);
      if (!r.ok || !r.data.ok) {
        showProgressError('应用失败', (r.data && r.data.msg) || ('HTTP ' + r.status), '返回更新面板', function () { renderMain(); });
        return;
      }
      stopProgressCreep();
      var needRestart = !!r.data.need_restart;
      pendingVersionCold = (r.data.cold_files || []).indexOf('version.json') >= 0;
      setProgressText('应用完成', needRestart ? '网页文件已更新，后端文件等待重启生效' : '网页文件已更新，马上刷新页面', '');
      setProgressTarget(100);
      await waitProgressAtLeast(100, 3500);
      await sleep(260);
      finishProgressBusy();
      if (!needRestart) {
        pendingVersionCold = false;
        setProgressText('网页文件已更新', '正在刷新页面…', '');
        await sleep(320);
        location.reload();
        return;
      }
      renderRestartStep(r.data);
    } catch (e) {
      showProgressError('应用失败', String((e && e.message) || e), '返回更新面板', function () { renderMain(); });
    }
  }

  function renderRestartStep(data) {
    var body = $('jmUpdBody');
    if (!body) return;
    stopProgressAnimation();
    stopProgressCreep();
    progressBusy = false;
    busy = false;
    setCloseLocked(false);
    body.innerHTML = ''
      + '<div style="color:#22c55e;margin-bottom:8px">网页文件已更新。</div>'
      + '<div style="margin-bottom:8px">这次还有 ' + (data.cold_files || []).length + ' 个后端文件，要重启服务才生效：</div>'
      + '<div style="font-size:11px;color:#7f8b98;max-height:120px;overflow:auto;background:#0b0e11;' +
        'border:1px solid #1f262e;border-radius:6px;padding:8px;margin-bottom:10px">'
      + (data.cold_files || []).map(function (f) { return '· ' + esc(f); }).join('<br>')
      + '</div>'
      + '<div id="jmUpdMsg" style="min-height:18px;font-size:12px"></div>'
      + '<div class="jm-upd-row">'
      + '  <button id="jmUpdRestart" class="jm-upd-btn primary" style="flex:1">立即重启生效</button>'
      + '  <button id="jmUpdLater" class="jm-upd-btn">下次再说</button>'
      + '</div>'
      + '<div class="jm-upd-note">重启大约 5 到 10 秒，页面会自己回来。</div>';
    $('jmUpdRestart').addEventListener('click', doRestart);
    $('jmUpdLater').addEventListener('click', function () {
      busy = false;
      msg('后端改动已暂存，下次重启工具箱时生效', '#f0a35e');
    });
  }

  async function doRestart() {
    if (busy === 'restarting' || progressBusy) return;
    if (autoBusy) return;
    busy = 'restarting';
    // 交给进度环等待重启完成并刷新，先让 app.js 的全局断线监控停下
    window.__jmUpdatingServer = true;
    window._serverRestarting = true;
    renderProgress('正在重启服务', '正在请求后端重启…', '大约需要几秒，期间不用操作，页面会自己回来');
    setProgressTarget(6);
    try {
      var before = await api('/app/version', undefined, 8000);
      if (!before || !before.ok || !before.data || !before.data.boot_id) {
        showProgressError('重启失败', '读取当前版本失败，请稍后重试。', '返回更新面板', function () { renderMain(); });
        return;
      }
      var oldBoot = String(before.data.boot_id || '');
      var oldBuild = String(before.data.build || '');
      var needBuildChange = pendingVersionCold && !!oldBuild;
      setProgressText('正在重启服务', '正在关闭旧的后端进程…', '');
      setProgressTarget(18);
      var r = await api('/app/update/restart', {}, 30000);
      if (!r.ok || !r.data.ok) {
        showProgressError('重启请求失败', (r.data && r.data.msg) || ('HTTP ' + r.status), '返回更新面板', function () { renderMain(); });
        return;
      }
      setProgressText('正在重启服务', '服务重启中，正在等待新进程就绪…', '');
      setProgressTarget(28);
      startProgressCreep(93);
      pollReboot(oldBoot, oldBuild, needBuildChange);
    } catch (e) {
      showProgressError('重启请求失败', String((e && e.message) || e), '返回更新面板', function () { renderMain(); });
    }
  }

  function pollReboot(oldBoot, oldBuild, needBuildChange) {
    var started = Date.now();
    var hits = 0;
    var graceTicks = 0;
    var tick = async function () {
      var timeUp = Date.now() - started > 120000;
      try {
        var r = await api('/app/version', undefined, 1500);
        var d = r.data || {};
        if (r.ok && d.boot_id && d.boot_id !== oldBoot) {
          hits++;
          if (hits >= 2) {
            if (needBuildChange && oldBuild && d.build === oldBuild) {
              showProgressError('更新没有生效', '服务已重启，但版本号仍是 v' + oldBuild + '。后端文件可能被占用或校验失败，请查看 update_restart.log 后重试。', '返回更新面板', function () { renderMain(); });
              return;
            }
            stopProgressCreep();
            setProgressText('更新完成', '服务已重新启动，正在刷新页面…', '');
            setProgressTarget(100);
            await waitProgressAtLeast(100, 3500);
            await sleep(350);
            try {
              localStorage.setItem(LS_LAST, JSON.stringify({ oldBuild: String(oldBuild || ''), newBuild: String(d.build || ''), tag: normVer('v' + String(d.build || '')), at: Date.now() }));
            } catch (e) {}
            clearPreparedState();
            // 重启后后端会按现有策略清空访问密码；清掉旧的验证缓存，避免新页面再触发一次自动刷新
            try {
              localStorage.removeItem('jm_chat_unread_boot');
              sessionStorage.removeItem('jm_pwd');
              sessionStorage.removeItem('jm_verified');
            } catch (e) {}
            location.reload();
            return;
          }
          setProgressTarget(Math.max(prog.target, 86));
          setProgressText('服务已就绪', '正在确认新版本，马上刷新页面…', '');
        }
      } catch (e) {}
      if (timeUp) {
        // 休眠/页面冻结恢复后先补探测一次；看到新进程时再给一个确认 tick，不直接误报超时
        if (hits > 0 && graceTicks < 1) {
          graceTicks++;
          setTimeout(tick, 500);
          return;
        }
        showProgressError('重启超时', '等了两分钟服务还没回来。请检查服务日志，或手动重新打开工具箱。', '返回更新面板', function () { renderMain(); });
        return;
      }
      setTimeout(tick, 500);
    };
    setTimeout(tick, 500);
  }

  /* ---------- 版本徽章：绑定 GitHub Release 更新提示 ---------- */
  function renderBadge() {
    var el = badge();
    if (!el || !badgeBuild) return;
    var base = 'v' + badgeBuild;
    if (badgeUpdateTag) {
      el.textContent = base + '可更新至 ' + badgeUpdateTag;
      el.classList.add('jm-upd-avail');
      el.style.color = '#4ade80';
      el.style.borderColor = 'rgba(34,197,94,.55)';
      el.style.background = 'rgba(34,197,94,.10)';
      el.title = '当前版本 ' + badgeBuild + '，发现新版本 ' + badgeUpdateTag + '，点击查看更新信息';
    } else {
      el.textContent = base;
      el.classList.remove('jm-upd-avail');
      el.style.color = '#9ba3ad';
      el.style.borderColor = '#1f262e';
      el.style.background = '#12161b';
      el.title = (badgeCheckMsg ? ('当前版本 ' + badgeBuild + ' · ' + badgeCheckMsg) : ('当前版本 ' + badgeBuild)) + '，点击检查更新';
    }
  }

  function applyBadgeCheck(r, d) {
    d = d || {};
    var ok = !!(r && r.ok && d.configured && d.ok);
    var tag = '';
    if (ok && d.has_update && d.latest) tag = latestTagOf(d);
    badgeUpdateTag = tag;
    badgeCheckMsg = String(d.msg || ((r && !r.ok) ? ('检查失败 HTTP ' + r.status) : '')).trim();
    badgeCheckAt = Date.now();
    if (r && r.ok && d.configured) {
      if (d.ok) {
        lastCheckData = d;
        if (tag) {
          if (prepared && prepared.tag !== tag) {
            clearPreparedState();
            if (mainWidgetState === 'ready' || mainWidgetState === 'error') hideMainWidget();
          }
          if (prepared && prepared.tag === tag) {
            if (!autoBusy && !isGuest()) showMainReady(prepared, !!(closePlan && closePlan.tag === tag));
          } else if (autoEnabled && !autoBusy && !autoBackendMissing && !progressBusy && !busy && !isGuest() && d.latest && d.latest.zip_url && tag !== autoBlockedTag) {
            runPrepare(d, null);
          }
        } else if (!autoBusy) {
          if (prepared && badgeBuild && badgeBuild === stripV(prepared.tag)) clearPreparedState();
          if (mainWidgetState === 'ready' || mainWidgetState === 'progress' || mainWidgetState === 'error') hideMainWidget();
        }
      } else {
        lastCheckData = null;
      }
    } else {
      lastCheckData = null;
    }
    renderBadge();
    syncModalActions();
  }

  async function refreshBadgeUpdate() {
    if (badgeCheckBusy || !badgeBuild || !badge()) return;
    if (isGuest()) return;
    badgeCheckBusy = true;
    try {
      var r = await api('/app/update/check');
      applyBadgeCheck(r, r.data || {});
    } catch (e) {}
    badgeCheckBusy = false;
  }

  /* ---------- 绑定版本徽章 ---------- */
  function bindBadge() {
    var el = badge();
    if (!el || el.dataset.jmUpdBound === '1') return;
    if (el.dataset.jmUpdClick !== '1') {
      el.dataset.jmUpdClick = '1';
      el.style.cursor = 'pointer';
      el.title = '点击检查更新';
      el.onclick = null;
      el.addEventListener('click', function () { openModal(); });
    }
    loadPrefs();
    function retry() {
      if (window.__jmUpdBindRetry) return;
      window.__jmUpdBindRetry = setTimeout(function () { window.__jmUpdBindRetry = 0; bindBadge(); }, 3000);
    }
    api('/app/version').then(function (r) {
      if (!r || !r.ok) { retry(); return; }
      var info = r.data || {};
      if (!info.build) { retry(); return; }
      el.dataset.jmUpdBound = '1';
      el.dataset.jmBuild = info.build;
      el.dataset.jmBoot = info.boot_id || '';
      badgeBuild = info.build;
      renderBadge();
      restorePreparedState(info);
      var showedSuccess = showLastSuccessIfAny();
      if (!showedSuccess) renderBadge();
      refreshBadgeUpdate();
      if (!window.__jmUpdBadgeWatch) {
        window.__jmUpdBadgeWatch = true;
        document.addEventListener('visibilitychange', function () {
          if (document.hidden) return;
          if (autoEnabled && Date.now() - badgeCheckAt >= autoFreqMin * 60000) refreshBadgeUpdate();
        });
        rescheduleAuto();
      }
      if (!window.__jmGuestWatch && document.body) {
        window.__jmGuestWatch = true;
        try {
          var mo = new MutationObserver(function () {
            if (isGuest()) {
              hideMainWidget();
              if (autoTimer) { clearTimeout(autoTimer); autoTimer = 0; }
            }
          });
          mo.observe(document.body, { attributes: true, attributeFilter: ['class'] });
        } catch (e) {}
      }
    }).catch(function () { retry(); });
  }

  /* ---------- 版本徽章旁边的实时监控 ----------
     读 .taskbar.json 的 items 顺序 / 字号 / 颜色 / 行号，和任务栏条同一份配置；
     数据走 /app/sysmon，刷新间隔读 interval_ms。纯前端渲染，不新起进程。 */
  var monCfg = null;
  var monLast = null;
  var monCfgAt = 0;
  var lastMonSig = '';

  function monDecimals() {
    var d = Number(monCfg && monCfg.decimals);
    if (!isFinite(d)) return 0;
    return Math.max(0, Math.min(3, Math.round(d)));
  }

  function monNum(v, d) {
    if (v === null || v === undefined || v === '') return '--';
    var n = Number(v);
    if (!isFinite(n)) return '--';
    return d <= 0 ? String(Math.round(n)) : n.toFixed(d);
  }

  function monMem(mb, d) {
    if (mb === null || mb === undefined || mb === '') return '--';
    var n = Number(mb);
    if (!isFinite(n) || n < 0) return '--';
    return n >= 1024 ? monNum(n / 1024, d) + 'G' : monNum(n, d) + 'M';
  }

  function fmtSpeed(v, d) {
    if (v === null || v === undefined) return '--';
    var n = Number(v);
    if (!isFinite(n)) return '--';
    var units = ['B/s', 'KB/s', 'MB/s', 'GB/s'];
    var i = 0;
    while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
    return monNum(n, d) + ' ' + units[i];
  }

  function monText(key, d) {
    d = d || {};
    var dec = monDecimals();
    var v;
    if (key === 'cpu') return (d.cpu === null || d.cpu === undefined) ? 'CPU --' : 'CPU ' + monNum(d.cpu, dec) + '%';
    if (key === 'cpu_freq') {
      v = Number(d.cpu_freq);
      return isFinite(v) && v ? monNum(v / 1000, dec) + 'GHz' : '--GHz';
    }
    if (key === 'cpu_temp') return monNum(d.cpu_temp, dec) + '°C';
    if (key === 'cpu_power') return monNum(d.cpu_power, dec) + 'W';
    if (key === 'mem') return (d.mem === null || d.mem === undefined) ? '内存 --' : '内存 ' + monNum(d.mem, dec) + '%';
    if (key === 'mem_used') return '已用 ' + monMem(d.mem_used, dec);
    if (key === 'mem_total') return '共 ' + monMem(d.mem_total, dec);
    if (key === 'mem_speed') return monNum(d.mem_speed, dec) + ' MT/s';
    if (key === 'gpu') return (d.gpu === null || d.gpu === undefined) ? 'GPU --' : 'GPU ' + monNum(d.gpu, dec) + '%';
    if (key === 'gpu_temp') return monNum(d.gpu_temp, dec) + '°C';
    if (key === 'gpu_clock') return monNum(d.gpu_clock, dec) + 'MHz';
    if (key === 'gpu_mem') return '显存 ' + monMem(d.gpu_mem, dec);
    if (key === 'gpu_mem_total') return '总显存 ' + monMem(d.gpu_mem_total, dec);
    if (key === 'gpu_power') return monNum(d.gpu_power, dec) + 'W';
    if (key === 'gpu_fan') return monNum(d.gpu_fan, dec) + '%';
    if (key === 'gpu_fan_rpm') return monNum(d.gpu_fan_rpm, dec) + ' RPM';
    if (key === 'gpu_mem_clock') return monNum(d.gpu_mem_clock, dec) + 'MHz';
    if (key === 'net') return '↓' + fmtSpeed(d.net_down, dec) + ' ↑' + fmtSpeed(d.net_up, dec);
    if (key === 'net_ping') return monNum(d.net_ping, dec) + 'ms';
    if (key === 'net_loss') return monNum(d.net_loss, dec) + '%';
    if (key === 'fps') return monNum(d.fps, dec) + ' FPS';
    if (key === 'fps_1low') return monNum(d.fps_1low, dec) + ' FPS';
    if (key === 'fps_01low') return monNum(d.fps_01low, dec) + ' FPS';
    return '';
  }

  function monColor(it, cfg) {
    if (it && it.color) return it.color;
    if (it && it.key === 'cpu') return '#ef4444';
    if (it && it.key === 'gpu') return '#22c55e';
    if (it && it.key === 'mem') return '#eab308';
    return (cfg && cfg.fg) || '#e8eaed';
  }

  function ensureMonStrip() {
    var el = $('jmMonStrip');
    if (el) return el;
    var badge = $('jmTopVer');
    if (!badge || !badge.parentNode) return null;
    el = document.createElement('span');
    el.id = 'jmMonStrip';
    el.style.cssText = 'display:inline-flex;flex-direction:column;justify-content:center;gap:1px;' +
      'font-family:"Microsoft YaHei UI","Microsoft YaHei","Segoe UI",sans-serif;' +
      'line-height:1.15;white-space:nowrap;vertical-align:middle';
    el.title = '本机实时状态（顺序、字号、颜色跟随 .taskbar.json）';
    badge.parentNode.insertBefore(el, badge);
    return el;
  }

  function renderMon(d) {
    var el = ensureMonStrip();
    if (!el) return;
    var cfg = monCfg || {};
    var list = (cfg.items && cfg.items.length) ? cfg.items : [];
    var rows = Math.max(1, Math.min(2, Number(cfg.rows) || 1));
    // 【20261219 降耗】数值和配置签名没变化时不重建整条 DOM；变化了才重建
    var sig = rows + '|' + (cfg.font_size || '') + '|' + (cfg.font_scale || '') + '|' + list.map(function (it) {
      if (!it) return '';
      return [it.key || '', it.row || 0, it.size || 0, it.color || '', it.color_custom ? 1 : 0].join(':') + '=' + monText(it.key, d);
    }).join(',');
    if (sig === lastMonSig && el.firstChild) return;
    lastMonSig = sig;
    var lines = [];
    var r;
    for (r = 0; r < rows; r++) lines.push([]);
    list.forEach(function (it) {
      if (!it || !it.key) return;
      var row = rows > 1 ? Math.max(0, Math.min(1, Number(it.row) || 0)) : 0;
      lines[row].push(it);
    });
    var frag = document.createDocumentFragment();
    lines.forEach(function (items) {
      if (!items.length) return;
      var line = document.createElement('span');
      line.className = 'jm-mon-row';
      line.style.cssText = 'display:inline-flex;align-items:baseline;gap:10px;white-space:nowrap';
      items.forEach(function (it) {
        var txt = monText(it.key, d);
        if (!txt) return;
        var sp = document.createElement('span');
        sp.className = 'jm-mon-item';
        sp.setAttribute('data-key', it.key);
        var size = Math.max(8, Math.min(40, Number(it.size) || Number(cfg.font_size) || 12));
        sp.style.fontSize = size + 'px';
        sp.style.color = monColor(it, cfg);
        sp.style.fontWeight = '500';
        sp.textContent = txt;
        line.appendChild(sp);
      });
      if (line.childNodes.length) frag.appendChild(line);
    });
    el.innerHTML = '';
    el.appendChild(frag);
  }

  function loadMonCfg() {
    monCfgAt = Date.now();
    return api('/app/taskbar').then(function (r) {
      if (r.ok && r.data && r.data.ok && r.data.config) {
        monCfg = r.data.config;
        lastMonSig = '';
        renderMon(monLast || {});
      }
    }).catch(function () {});
  }

  function startMonitor() {
    var el = ensureMonStrip();
    if (!el) return;
    var tick = async function () {
      // 访客身份在解锁后才写入 body，轮询里每轮都查一次，发现就停
      if (document.body.classList.contains('jm-guest')) return;
      var interval = Math.max(500, Math.min(5000, Number((monCfg || {}).interval_ms) || 1000));
      // 20261215：页面在后台时不采样，5 秒后再看一次；省掉看不见的刷新。
      // 20261219：被其它窗口完全遮挡（新壳的 __jmFrozen）时同理暂停。
      if (document.hidden || window.__jmFrozen) { setTimeout(tick, Math.max(interval, 5000)); return; }
      try {
        var r = await api('/app/sysmon');
        var d = r.data || {};
        if (r.ok && d.ok !== false) {
          monLast = d;
          renderMon(d);
          // 20261215：把这份数据共享给首页硬件卡片，两个轮询合并成一次请求。
          window.jmMonLast = d;
          window.jmMonAt = Date.now();
          try { window.dispatchEvent(new CustomEvent('jm-sysmon', { detail: d })); } catch (e) {}
        }
      } catch (e) {}
      // 20261215：配置只同步给别人改任务的场景，1.5 秒太勤，改成 10 秒。
      if (Date.now() - monCfgAt > 30000) loadMonCfg();
      setTimeout(tick, interval);
    };
    loadMonCfg().then(function () { setTimeout(tick, 250); });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', bindBadge);
  } else {
    bindBadge();
  }
  setTimeout(bindBadge, 1500);
  // 访客视图没有顶部版本条/监控条，别去轮询 /app/sysmon 和 /app/taskbar
  if (!document.body.classList.contains('jm-guest')) setTimeout(startMonitor, 250);
})();
