/* 硬件监控附属块（2026-12-18 精简 + 2026-12-18 晚增强）
   硬件信息卡里保留：硬件监控开关 + 设置按钮（仅开启时显示）+ 一键卡顿检测按钮（开关都显示）。
   完整设置全部收敛到任务栏/全屏监控条的右键设置窗口（JmStrip SettingsWindow）。
   “设置”按钮调用本机接口 /app/strip/open-settings，由 JmStrip 按当前模式打开设置。
   卡顿检测复用 JmSensorHub 已有 SpikeEngine 尖峰检测（/app/sensors/spikes），
   同时在 4.2 秒窗口内采样 /app/sysmon（CPU/GPU/内存/帧率/1% Low/P99 帧时间）、
   /app/sensors/top/all（占用最大程序）和浏览器 rAF 帧间隔，结果在浮层里展示。 */
(function () {
  'use strict';

  var CARD_ID = 'jmTaskbarCard';
  var BLOCK_ID = 'jmHwMonitorBlock';
  var STUTTER_MS = 4200;
  var STUTTER_STEP = 320;
  var STUTTER_WINDOW_MS = 600000;
  var cfg = { enabled: null, edit_mode: false };
  var cfgLoaded = false;
  var available = true;
  var toggleBusy = false;
  var settingsBusy = false;
  var msgTimer = null;
  var stopped = false;
  var stutterBusy = false;
  var stutterRunId = 0;
  var stutterTimer = null;
  var stutterRaf = 0;
  var stutterOverlay = null;

  function $(id) { return document.getElementById(id); }

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function api(path, body) {
    var opt = { credentials: 'same-origin', headers: {} };
    if (body !== undefined) {
      opt.method = 'POST';
      opt.headers['Content-Type'] = 'application/json';
      opt.body = JSON.stringify(body);
    }
    return fetch(path, opt).then(function (r) {
      return r.text().then(function (txt) {
        var data = {};
        try { data = txt ? JSON.parse(txt) : {}; } catch (e) { data = {}; }
        return { ok: r.ok, status: r.status, data: data };
      });
    });
  }

  function injectStyle() {
    if ($('jmHwMonMinStyle')) return;
    var st = document.createElement('style');
    st.id = 'jmHwMonMinStyle';
    st.textContent = [
      '#jmHwMonitorBlock .jm-hw-mon-msg[data-kind="ok"]{color:#4ade80}',
      '#jmHwMonitorBlock .jm-hw-mon-msg[data-kind="err"]{color:#f87171}',
      '#jmHwMonitorBlock.jm-hw-off #jmHwMonSettings{display:none!important}',
      '#jmHwMonitorBlock .jm-hw-mon-settings[hidden]{display:none!important}',
      /* 标题是弹性项：文字必须自己截断，不能溢出画到开关上 */
      '#jmHwMonitorBlock .jm-hw-mon-title{min-width:0;flex:0 1 auto;overflow:hidden}',
      '#jmHwMonitorBlock .jm-hw-mon-title i{flex:0 0 auto}',
      '#jmHwMonitorBlock .jm-hw-mon-title-text{display:block;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
      '#jmHwMonitorBlock .jm-hw-mon-row.jm-hw-tight .jm-hw-mon-title-text{display:none}',
      '#jmHwMonitorBlock .jm-hw-mon-row.jm-hw-tight .jm-hw-mon-title{flex:0 0 auto;overflow:visible;gap:0!important}',
      '#jmHwMonitorBlock .jm-hw-mon-row.jm-hw-tight .jm-hw-mon-settings{height:20px!important;min-height:20px!important;line-height:18px!important;padding:0 4px!important;font-size:10px!important;gap:2px!important}',
      '#jmHwMonitorBlock .jm-hw-mon-row.jm-hw-tight .jm-hw-mon-stutter{height:20px!important;min-height:20px!important;line-height:18px!important;padding:0 4px!important;font-size:10px!important;gap:2px!important}',
      '#jmHwMonitorBlock .jm-hw-mon-row.jm-hw-tight .jm-hw-mon-settings i,#jmHwMonitorBlock .jm-hw-mon-row.jm-hw-tight .jm-hw-mon-stutter i{font-size:9px!important}',
      '.main-grid .jm-home-card:not(.jm-zoomed):not(.cinema-expanded):not(.chat-expanded) #jmHwMonitorBlock .jm-hw-mon-row.jm-hw-tight{gap:3px!important}',
      '.main-grid .jm-home-card:not(.jm-zoomed):not(.cinema-expanded):not(.chat-expanded) #jmHwMonitorBlock .jm-hw-mon-row.jm-hw-tight .jm-hw-mon-settings{height:20px!important;min-height:20px!important;line-height:18px!important;padding:0 4px!important;font-size:10px!important;gap:2px!important}',
      '.main-grid .jm-home-card:not(.jm-zoomed):not(.cinema-expanded):not(.chat-expanded) #jmHwMonitorBlock .jm-hw-mon-row.jm-hw-tight .jm-hw-mon-stutter{height:20px!important;min-height:20px!important;line-height:18px!important;padding:0 4px!important;font-size:10px!important;gap:2px!important}',
      '.main-grid .jm-home-card:not(.jm-zoomed):not(.cinema-expanded):not(.chat-expanded) #jmHwMonitorBlock .jm-hw-mon-row.jm-hw-tight .jm-hw-mon-title i{font-size:11px!important}',
      '#jmHwMonitorBlock .jm-hw-mon-stutter{pointer-events:auto!important;cursor:pointer;flex:0 0 auto;margin:0;',
      '  display:inline-flex;align-items:center;justify-content:center;gap:4px;width:auto;',
      '  height:22px!important;min-height:22px!important;line-height:20px!important;padding:0 8px!important;',
      '  border-radius:6px;border:1px solid rgba(245,158,11,.55)!important;',
      '  background:linear-gradient(180deg,#2a2110,#1b1509)!important;color:#fbbf24!important;',
      '  font-size:11px!important;font-weight:600;white-space:nowrap;transition:border-color .18s ease,color .18s ease,background .18s ease,transform .12s ease,box-shadow .18s ease}',
      '#jmHwMonitorBlock .jm-hw-mon-stutter:hover{border-color:#fbbf24!important;color:#fde68a!important;',
      '  box-shadow:0 0 12px rgba(245,158,11,.22)}',
      '#jmHwMonitorBlock .jm-hw-mon-stutter:active{transform:scale(.96)}',
      '#jmHwMonitorBlock .jm-hw-mon-stutter:disabled{opacity:.65;cursor:default;box-shadow:none}',
      '#jmHwMonitorBlock .jm-hw-mon-stutter i{font-size:10px!important}',
      '#jmHwMonitorBlock .jm-hw-mon-stutter.running{border-color:#f59e0b!important;color:#fde68a!important;background:linear-gradient(180deg,#3a2a0d,#261a06)!important}',
      '.main-grid .jm-home-card:not(.jm-zoomed):not(.cinema-expanded):not(.chat-expanded) #jmHwMonitorBlock .jm-hw-mon-row{gap:4px!important}',
      '.main-grid .jm-home-card:not(.jm-zoomed):not(.cinema-expanded):not(.chat-expanded) #jmHwMonitorBlock .jm-hw-mon-switch span{display:none}',
      '.main-grid .jm-home-card:not(.jm-zoomed):not(.cinema-expanded):not(.chat-expanded) #jmHwMonitorBlock .jm-hw-mon-settings{height:20px!important;min-height:20px!important;line-height:18px!important;padding:0 5px!important;font-size:10px!important;gap:3px}',
      '.main-grid .jm-home-card:not(.jm-zoomed):not(.cinema-expanded):not(.chat-expanded) #jmHwMonitorBlock .jm-hw-mon-stutter{height:20px!important;min-height:20px!important;line-height:18px!important;padding:0 6px!important;font-size:10px!important;gap:3px}',
      /* 窄屏放大态：隐藏状态字和“启用”文字，保留开关与两个按钮，避免一行溢出 */
      '#jmZoomOverlay #hwCard #jmHwMonitorBlock .jm-hw-mon-stutter{height:34px!important;min-height:34px!important;line-height:32px!important;padding:0 14px!important;border-radius:8px!important;font-size:13px!important;gap:5px}',
      '#jmZoomOverlay #hwCard #jmHwMonitorBlock .jm-hw-mon-stutter i{font-size:12px!important}',
      '@media(max-width:520px){#jmZoomOverlay #hwCard #jmHwMonitorBlock .jm-hw-mon-state{display:none!important}',
      '#jmZoomOverlay #hwCard #jmHwMonitorBlock .jm-hw-mon-switch span{display:none}',
      '#jmZoomOverlay #hwCard #jmHwMonitorBlock .jm-hw-mon-row{gap:6px!important}',
      '#jmZoomOverlay #hwCard #jmHwMonitorBlock .jm-hw-mon-settings{height:30px!important;min-height:30px!important;line-height:28px!important;padding:0 9px!important;font-size:12px!important}',
      '#jmZoomOverlay #hwCard #jmHwMonitorBlock .jm-hw-mon-stutter{height:30px!important;min-height:30px!important;line-height:28px!important;padding:0 9px!important;font-size:12px!important;gap:4px}}',
      /* 卡顿检测浮层 */
      '.jm-hw-st-overlay{position:fixed;inset:0;z-index:95000;display:none;align-items:center;justify-content:center;padding:16px;box-sizing:border-box;background:rgba(3,6,10,.72)}',
      '.jm-hw-st-overlay.show{display:flex;animation:jmHwStFade .18s ease-out}',
      '@keyframes jmHwStFade{from{opacity:0}to{opacity:1}}',
      '@keyframes jmHwStIn{from{opacity:0;transform:translateY(10px) scale(.97)}to{opacity:1;transform:none}}',
      '.jm-hw-st-card{width:min(480px,94vw);max-height:86vh;overflow:auto;box-sizing:border-box;background:linear-gradient(180deg,#141b23,#0c1117);',
      '  border:1px solid #263241;border-radius:14px;box-shadow:0 24px 80px rgba(0,0,0,.65),0 0 0 1px rgba(255,255,255,.02) inset;',
      '  color:#e2e8f0;padding:15px 16px 13px;animation:jmHwStIn .2s cubic-bezier(.2,.8,.2,1)}',
      '.jm-hw-st-head{display:flex;align-items:center;gap:8px;margin-bottom:10px}',
      '.jm-hw-st-head .jm-hw-st-ico{width:28px;height:28px;border-radius:8px;display:inline-flex;align-items:center;justify-content:center;flex:0 0 auto;',
      '  background:rgba(245,158,11,.14);border:1px solid rgba(245,158,11,.35);color:#fbbf24;font-size:13px}',
      '.jm-hw-st-head h3{margin:0;font-size:14px;font-weight:700;color:#f1f5f9;letter-spacing:.2px}',
      '.jm-hw-st-head .jm-hw-st-sub{font-size:10.5px;color:#7c8a9b;margin-top:1px}',
      '.jm-hw-st-close{margin-left:auto;width:26px;height:26px;border:0;border-radius:7px;background:transparent;color:#8a98a8;font-size:19px;line-height:1;cursor:pointer}',
      '.jm-hw-st-close:hover{background:#1c2632;color:#e2e8f0}',
      '.jm-hw-st-progress{height:5px;border-radius:999px;background:#0a0f15;overflow:hidden;border:1px solid #1d2835;margin-bottom:11px}',
      '.jm-hw-st-bar{height:100%;width:0;border-radius:999px;background:linear-gradient(90deg,#b45309,#f59e0b 60%,#fde68a);transition:width .16s linear}',
      '.jm-hw-st-verdict{display:flex;align-items:center;gap:8px;padding:9px 11px;border-radius:9px;font-size:12px;line-height:1.55;border:1px solid #243140;background:#0d141c;margin-bottom:10px}',
      '.jm-hw-st-verdict.ok{border-color:rgba(34,197,94,.38);background:rgba(34,197,94,.07);color:#86efac}',
      '.jm-hw-st-verdict.warn{border-color:rgba(245,158,11,.42);background:rgba(245,158,11,.07);color:#fde68a}',
      '.jm-hw-st-verdict.crit{border-color:rgba(248,113,113,.45);background:rgba(248,113,113,.08);color:#fca5a5}',
      '.jm-hw-st-verdict b{font-weight:700}',
      '.jm-hw-st-metrics{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:7px;margin-bottom:10px}',
      '@media(max-width:430px){.jm-hw-st-metrics{grid-template-columns:repeat(2,minmax(0,1fr))}}',
      '.jm-hw-st-metric{background:#0b1118;border:1px solid #1d2937;border-radius:8px;padding:7px 8px;min-width:0}',
      '.jm-hw-st-metric .k{font-size:9.5px;color:#748396;white-space:nowrap}',
      '.jm-hw-st-metric .v{font-size:13px;font-weight:700;color:#e8eef5;margin-top:1px;white-space:nowrap}',
      '.jm-hw-st-metric .s{font-size:9px;color:#657487;margin-top:1px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}',
      '.jm-hw-st-metric.warn .v{color:#fbbf24}.jm-hw-st-metric.crit .v{color:#f87171}',
      '.jm-hw-st-detail{font-size:11.5px;line-height:1.6;color:#b6c2d0}',
      '.jm-hw-st-issue{display:flex;gap:7px;align-items:flex-start;padding:6px 8px;margin-top:5px;border-radius:7px;background:#0b1219;border:1px solid #1b2734}',
      '.jm-hw-st-issue .dot{width:7px;height:7px;border-radius:50%;margin-top:5px;flex:0 0 auto;background:#f59e0b}',
      '.jm-hw-st-issue.crit .dot{background:#f87171}',
      '.jm-hw-st-issue b{color:#e5edf6;font-weight:600}',
      '.jm-hw-st-issue span{color:#8fa0b3}',
      '.jm-hw-st-top{margin-top:9px;padding-top:8px;border-top:1px solid #1b2632;display:flex;flex-direction:column;gap:4px;font-size:11px;color:#94a3b6}',
      '.jm-hw-st-top b{color:#cbd5e1;font-weight:600}',
      '.jm-hw-st-topline{display:flex;gap:5px;flex-wrap:wrap}',
      '.jm-hw-st-pill{display:inline-flex;align-items:center;gap:4px;padding:1px 6px;border-radius:5px;background:#101923;border:1px solid #1f2d3c;color:#c6d2e0;font-size:10px;white-space:nowrap}',
      '.jm-hw-st-spikes{margin-top:9px;padding-top:8px;border-top:1px solid #1b2632;font-size:11px;color:#94a3b6}',
      '.jm-hw-st-spikes b{color:#cbd5e1;font-weight:600}',
      '.jm-hw-st-spike{display:flex;gap:6px;align-items:baseline;padding:4px 6px;margin-top:4px;border-radius:6px;background:#0b1219;border:1px solid #1b2734;font-size:10.5px;line-height:1.45}',
      '.jm-hw-st-spike.new{border-color:rgba(245,158,11,.45);background:rgba(245,158,11,.06)}',
      '.jm-hw-st-spike .mt{flex:0 0 auto;font-weight:600}',
      '.jm-hw-st-spike .mt.cpu{color:#f87171}.jm-hw-st-spike .mt.gpu{color:#4ade80}.jm-hw-st-spike .mt.mem{color:#facc15}',
      '.jm-hw-st-spike .mt.temp{color:#fb923c}.jm-hw-st-spike .mt.frame{color:#93c5fd}.jm-hw-st-spike .mt.other{color:#e2e8f0}',
      '.jm-hw-st-spike .bd{color:#a8b6c8;min-width:0;word-break:break-word}',
      '.jm-hw-st-foot{display:flex;align-items:center;gap:8px;margin-top:11px;padding-top:9px;border-top:1px solid #1b2632;font-size:10px;color:#617184}',
      '.jm-hw-st-foot button{margin-left:auto;flex:0 0 auto;height:26px;padding:0 11px;border-radius:7px;border:1px solid #334356;background:#172331;color:#dbe6f2;font-size:11px;cursor:pointer}',
      '.jm-hw-st-foot button:hover{border-color:#f59e0b;color:#fde68a}',
      '.jm-hw-st-foot button:disabled{opacity:.5;cursor:default}'
    ].join('');
    (document.body || document.head).appendChild(st);
  }

  function showMsg(text, kind) {
    var m = $('jmHwMonMsg');
    if (!m) return;
    if (msgTimer) { clearTimeout(msgTimer); msgTimer = null; }
    if (!text) {
      m.textContent = '';
      m.style.display = 'none';
      return;
    }
    m.textContent = text;
    m.setAttribute('data-kind', kind || '');
    m.className = 'jm-hw-mon-msg' + (kind ? ' ' + kind : '');
    m.style.display = 'block';
    if (kind === 'err' && typeof window.showToast === 'function') {
      try { window.showToast(text); } catch (e) {}
    }
    msgTimer = setTimeout(function () {
      msgTimer = null;
      var el = $('jmHwMonMsg');
      if (el) { el.textContent = ''; el.style.display = 'none'; }
    }, 5000);
  }

  function setStateText(text, cls) {
    var s = $('jmHwMonState');
    if (!s) return;
    s.textContent = text;
    s.className = 'jm-hw-mon-state' + (cls ? ' ' + cls : '');
  }

  function applyRowDensity() {
    var row = document.querySelector('#jmHwMonitorBlock .jm-hw-mon-row');
    if (!row) return;
    var w = row.clientWidth || 0;
    // 卡片大小滑杆拉小（180–220px 档）时收起标题文字，只留芯片图标，并收紧按钮内边距，
    // 保证标题、开关、设置、卡顿检测四项在 158px 内也能一行完整排开，不出现文字压在开关上。
    row.classList.toggle('jm-hw-tight', w > 0 && w < 212);
  }

  function render() {
    var known = cfgLoaded && typeof cfg.enabled === 'boolean';
    var on = known ? cfg.enabled : false;
    var cb = $('jmHwMonEnabled');
    if (cb) {
      cb.checked = on;
      cb.disabled = !available || toggleBusy || !known;
    }
    if (!available) {
      setStateText('仅本机可用', '');
    } else if (!known) {
      setStateText('读取中', '');
    } else if (toggleBusy) {
      setStateText(on ? '正在开启…' : '正在关闭…', '');
    } else if (cfg.edit_mode) {
      setStateText('编辑中', 'editing');
    } else {
      setStateText(on ? '已开启' : '已关闭', on ? 'on' : '');
    }
    var btn = $('jmHwMonSettings');
    var canSettings = known && on && !toggleBusy;
    if (btn) {
      // 关闭硬件监控、读取中或开关请求在途时都不显示“设置”，
      // 同时写 inline display、hidden 和 aria-hidden，避免任何样式覆盖让它露出来。
      btn.disabled = settingsBusy || !available || !canSettings;
      btn.hidden = !canSettings;
      btn.style.display = canSettings ? '' : 'none';
      btn.setAttribute('aria-hidden', canSettings ? 'false' : 'true');
    }
    var block = $(BLOCK_ID);
    if (block) block.classList.toggle('jm-hw-off', !canSettings);
    applyRowDensity();
  }

  function applyCfg(c) {
    cfg = c && typeof c === 'object' ? c : {};
    cfgLoaded = true;
    render();
  }

  function load(silent) {
    if (document.body && document.body.classList.contains('jm-guest')) return Promise.resolve();
    return api('/app/taskbar').then(function (r) {
      if (!r.ok || !r.data || !r.data.ok) {
        if (r.status === 401 || r.status === 403) {
          available = false;
          render();
          if (!silent) showMsg((r.data && r.data.msg) || '硬件监控设置只在本机可用', 'err');
        } else if (!silent) {
          showMsg('读取硬件监控状态失败（' + r.status + '）', 'err');
        }
        return;
      }
      available = true;
      if (toggleBusy || settingsBusy) return;
      applyCfg(r.data.config || {});
    }).catch(function () {
      if (!silent) showMsg('读取硬件监控状态失败', 'err');
    });
  }

  function setEnabled(on) {
    if (toggleBusy || !available || !cfgLoaded || cfg.enabled == null) return;
    var prev = cfg.enabled;
    var want = !!on;
    // 先按目标状态渲染：关掉时“设置”按钮在同一帧立即消失，不等网络和原生条
    cfg.enabled = want;
    toggleBusy = true;
    render();
    api('/app/taskbar', { enabled: want }).then(function (r) {
      if (r.ok && r.data && r.data.ok) {
        applyCfg(r.data.config || cfg);
        showMsg(want ? '硬件监控已开启' : '硬件监控已关闭', 'ok');
      } else {
        cfg.enabled = prev;
        showMsg('保存失败：' + ((r.data && r.data.msg) || ('HTTP ' + r.status)), 'err');
      }
    }).catch(function (e) {
      cfg.enabled = prev;
      showMsg('保存失败：' + e, 'err');
    }).then(function () {
      toggleBusy = false;
      render();
    });
  }

  function openSettings() {
    if (settingsBusy || toggleBusy || !available || cfg.enabled !== true) return;
    settingsBusy = true;
    render();
    showMsg('正在打开当前模式的右键设置…', '');
    fetch('/app/strip/open-settings', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: '{}'
    }).then(function (r) {
      return r.text().then(function (txt) {
        var d = {};
        try { d = txt ? JSON.parse(txt) : {}; } catch (e) { d = {}; }
        return { ok: r.ok, status: r.status, data: d };
      });
    }).then(function (res) {
      if (res.ok && res.data && res.data.ok) {
        showMsg(res.data.msg || '已打开当前模式的右键设置', 'ok');
      } else {
        showMsg((res.data && res.data.msg) || ('打开硬件监控设置失败（HTTP ' + res.status + '）'), 'err');
      }
    }).catch(function (e) {
      showMsg('打开硬件监控设置失败：' + e, 'err');
    }).then(function () {
      settingsBusy = false;
      render();
    });
  }

  /* ===================== 一键卡顿检测 ===================== */
  function num(v) {
    var n = Number(v);
    return (v !== null && v !== undefined && v !== '' && isFinite(n)) ? n : null;
  }
  function pct(v) {
    return v == null ? '—' : (Math.round(v * 10) / 10) + '%';
  }
  function msOf(v) {
    if (v == null) return null;
    return v > 1000 ? v / 1000 : v; // ft_p99 在传感器里以微秒计
  }
  function fmtMs(v) {
    if (v == null) return '—';
    return (v >= 100 ? Math.round(v) : Math.round(v * 10) / 10) + 'ms';
  }
  function rampNum(v) {
    var m = String(v == null ? '' : v).match(/\/Date\((-?\d+)\)\//);
    if (m) return Number(m[1]);
    return num(v);
  }
  function fmtTime(ms) {
    var d = new Date(ms);
    if (!isFinite(d.getTime())) return '--:--:--';
    function p(n) { return (n < 10 ? '0' : '') + n; }
    return p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
  }
  function metricName(m) {
    switch (String(m || '')) {
      case 'cpu': return 'CPU';
      case 'gpu': return 'GPU';
      case 'mem': return '内存';
      case 'cpu_temp': return 'CPU 温度';
      case 'gpu_temp': return 'GPU 温度';
      case 'frame': return '帧时间';
      default: return String(m || '未知');
    }
  }
  function metricClass(m) {
    switch (String(m || '')) {
      case 'cpu': return 'cpu';
      case 'gpu': return 'gpu';
      case 'mem': return 'mem';
      case 'cpu_temp':
      case 'gpu_temp': return 'temp';
      case 'frame': return 'frame';
      default: return 'other';
    }
  }
  function fmtPeak(metric, v) {
    if (v == null || !isFinite(v)) return '—';
    if (metric === 'cpu_temp' || metric === 'gpu_temp') return (Math.round(v * 10) / 10) + '°C';
    if (metric === 'frame') return fmtMs(v);
    if (metric === 'mem') return (Math.round(v * 10) / 10) + 'MB';
    return (Math.round(v * 10) / 10) + '%';
  }
  function fmtDur(ms) {
    if (!(ms > 0)) return '';
    if (ms < 1000) return Math.round(ms) + 'ms';
    return (Math.round(ms / 100) / 10) + 's';
  }
  function fetchTimed(url, timeoutMs) {
    var ctrl = null;
    var timer = null;
    if (typeof AbortController === 'function') {
      ctrl = new AbortController();
      timer = setTimeout(function () { try { ctrl.abort(); } catch (e) {} }, timeoutMs || 3000);
    }
    var t0 = performance.now();
    return fetch(url, { cache: 'no-store', credentials: 'same-origin', signal: ctrl ? ctrl.signal : undefined })
      .then(function (r) {
        return r.text().then(function (txt) {
          var data = {};
          try { data = txt ? JSON.parse(txt) : {}; } catch (e) { data = {}; }
          return { ok: r.ok, status: r.status, data: data, ms: performance.now() - t0 };
        });
      }).then(function (res) {
        if (timer) clearTimeout(timer);
        return res;
      }, function (err) {
        if (timer) clearTimeout(timer);
        throw err;
      });
  }
  function fetchSpikes(limit) {
    return fetchTimed('/app/sensors/spikes?limit=' + (limit || 12) + '&window_ms=' + STUTTER_WINDOW_MS, 3000)
      .then(function (r) {
        if (r && r.ok && r.data && Array.isArray(r.data.events)) {
          return { ok: true, events: r.data.events, ms: r.ms };
        }
        return {
          ok: false,
          unavailable: !!(r && r.status === 404),
          events: [],
          status: r ? r.status : 0,
          msg: (r && r.data && r.data.msg) || '传感器尖峰接口不可用',
          ms: r ? r.ms : null
        };
      }).catch(function (e) {
        return { ok: false, events: [], status: 0, msg: '尖峰接口请求失败：' + e };
      });
  }

  function setStutterButton(running, label) {
    var btn = $('jmHwStutterBtn');
    var txt = $('jmHwStutterBtnText');
    var ic = $('jmHwStutterIcon');
    if (btn) {
      btn.disabled = !!running;
      btn.classList.toggle('running', !!running);
    }
    if (txt) txt.textContent = label || (running ? '检测中…' : '卡顿检测');
    if (ic) ic.className = running ? 'fas fa-spinner fa-spin' : 'fas fa-bolt';
  }

  function ensureStutterOverlay() {
    injectStyle();
    if (stutterOverlay && document.body.contains(stutterOverlay)) return stutterOverlay;
    var ov = document.createElement('div');
    ov.id = 'jmHwStutterOverlay';
    ov.className = 'jm-hw-st-overlay';
    ov.setAttribute('aria-hidden', 'true');
    ov.innerHTML =
      '<div class="jm-hw-st-card" role="dialog" aria-modal="true" aria-label="一键卡顿检测">' +
      '  <div class="jm-hw-st-head">' +
      '    <span class="jm-hw-st-ico"><i class="fas fa-wave-square"></i></span>' +
      '    <div><h3>一键卡顿检测</h3><div class="jm-hw-st-sub" id="jmHwStSub">复用 SensorHub 尖峰检测 · 现场采样 4.2 秒</div></div>' +
      '    <button type="button" class="jm-hw-st-close" id="jmHwStClose" aria-label="关闭卡顿检测">×</button>' +
      '  </div>' +
      '  <div class="jm-hw-st-progress"><div class="jm-hw-st-bar" id="jmHwStBar"></div></div>' +
      '  <div class="jm-hw-st-verdict" id="jmHwStVerdict"><b>准备检测…</b></div>' +
      '  <div class="jm-hw-st-metrics" id="jmHwStMetrics"></div>' +
      '  <div class="jm-hw-st-detail" id="jmHwStDetail"></div>' +
      '  <div class="jm-hw-st-foot"><span id="jmHwStNote"></span><button type="button" id="jmHwStAgain">再测一次</button></div>' +
      '</div>';
    document.body.appendChild(ov);
    ov.addEventListener('click', function (e) { if (e.target === ov) closeStutterOverlay(); });
    var close = ov.querySelector('#jmHwStClose');
    if (close) close.addEventListener('click', function (e) {
      if (e) { e.preventDefault(); e.stopPropagation(); }
      closeStutterOverlay();
    });
    var again = ov.querySelector('#jmHwStAgain');
    if (again) again.addEventListener('click', function (e) {
      if (e) { e.preventDefault(); e.stopPropagation(); }
      startStutterScan();
    });
    if (!window.__jmHwStEscBound) {
      window.__jmHwStEscBound = true;
      window.addEventListener('keydown', function (e) {
        if (e && e.key === 'Escape' && stutterOverlay && stutterOverlay.classList.contains('show')) {
          try { e.stopPropagation(); } catch (x) {}
          closeStutterOverlay();
        }
      }, true);
    }
    stutterOverlay = ov;
    return ov;
  }

  function stopStutterTimers() {
    if (stutterTimer) { clearTimeout(stutterTimer); stutterTimer = null; }
    if (stutterRaf) { cancelAnimationFrame(stutterRaf); stutterRaf = 0; }
  }

  function closeStutterOverlay() {
    stutterRunId++;
    stopStutterTimers();
    stutterBusy = false;
    setStutterButton(false, '卡顿检测');
    if (stutterOverlay) {
      stutterOverlay.classList.remove('show');
      stutterOverlay.setAttribute('aria-hidden', 'true');
    }
  }

  function stutterEls() {
    return {
      ov: $('jmHwStutterOverlay'),
      bar: $('jmHwStBar'),
      verdict: $('jmHwStVerdict'),
      metrics: $('jmHwStMetrics'),
      detail: $('jmHwStDetail'),
      note: $('jmHwStNote'),
      again: $('jmHwStAgain'),
      sub: $('jmHwStSub')
    };
  }

  function renderStutterProgress(elapsed) {
    var e = stutterEls();
    if (!e.ov) return;
    var p = Math.max(0, Math.min(100, elapsed / STUTTER_MS * 100));
    if (e.bar) e.bar.style.width = p.toFixed(1) + '%';
    if (e.verdict) {
      e.verdict.className = 'jm-hw-st-verdict';
      e.verdict.innerHTML = '<b>正在采样…</b> <span style="color:#8fa0b3">尖峰检测 + CPU / GPU / 帧时间 / 界面帧间隔（' + (Math.max(0, STUTTER_MS - elapsed) / 1000).toFixed(1) + 's）</span>';
    }
  }

  function spikeLine(ev, isNew) {
    var metric = String(ev && ev.metric || '');
    var peak = num(ev && ev.peak);
    var ts = rampNum(ev && ev.ts);
    var dur = num(ev && ev.dur_ms);
    var top = (ev && Array.isArray(ev.top)) ? ev.top[0] : null;
    var txt = fmtTime(ts) + ' ' + metricName(metric) + ' 峰值 ' + fmtPeak(metric, peak) +
      (dur != null && dur > 0 ? ' · 持续 ' + fmtDur(dur) : '') +
      ((ev && ev.capped) ? '（到上限）' : '') +
      (top && top.name ? ' · ' + String(top.name) + ' ' + (metric === 'mem' ? (Math.round(num(top.value) || 0) + 'MB') : (Math.round((num(top.value) || 0) * 10) / 10 + '%')) : '') +
      (ev && ev.budget && ev.attribution === 'none' ? '（归因预算已用完）' : '');
    return '<div class="jm-hw-st-spike' + (isNew ? ' new' : '') + '">' +
      '<span class="mt ' + metricClass(metric) + '">' + (isNew ? '新 ' : '') + esc(metricName(metric)) + '</span>' +
      '<span class="bd">' + esc(txt) + '</span></div>';
  }

  function buildStutterReport(ctx) {
    var samples = ctx.samples || [];
    var uiGaps = ctx.uiGaps || [];
    var uiMaxGap = ctx.uiMaxGap || 0;
    var uiFrames = ctx.uiFrames || 0;
    var topData = ctx.topData;
    var scanMs = ctx.scanMs || 1;
    var spikes = ctx.spikes || { ok: false, events: [] };
    var scanStartWall = ctx.scanStartWall || 0;
    var initialMaxId = ctx.initialMaxId;
    function pickMax(key) {
      var m = null;
      for (var i = 0; i < samples.length; i++) {
        var v = num(samples[i].d && samples[i].d[key]);
        if (v != null && (m == null || v > m)) m = v;
      }
      return m;
    }
    function pickMin(key) {
      var m = null;
      for (var i = 0; i < samples.length; i++) {
        var v = num(samples[i].d && samples[i].d[key]);
        if (v != null && (m == null || v < m)) m = v;
      }
      return m;
    }
    function pickAvg(key) {
      var s = 0, n = 0;
      for (var i = 0; i < samples.length; i++) {
        var v = num(samples[i].d && samples[i].d[key]);
        if (v != null) { s += v; n++; }
      }
      return n ? s / n : null;
    }
    function pickLast(key) {
      for (var i = samples.length - 1; i >= 0; i--) {
        var v = num(samples[i].d && samples[i].d[key]);
        if (v != null) return v;
      }
      return null;
    }
    function pickLastText(key) {
      for (var i = samples.length - 1; i >= 0; i--) {
        var v = samples[i].d && samples[i].d[key];
        if (v != null && v !== '') return String(v);
      }
      return '';
    }
    var maxCpu = pickMax('cpu'), avgCpu = pickAvg('cpu'), minCpu = pickMin('cpu');
    var maxGpu = pickMax('gpu'), maxMem = pickMax('mem');
    var fpsLast = pickLast('fps'), fps1 = pickLast('fps_1low'), fps01 = pickLast('fps_01low');
    var ftP99 = null;
    for (var ii = 0; ii < samples.length; ii++) {
      var ft = msOf(num(samples[ii].d && samples[ii].d.ft_p99));
      if (ft != null && (ftP99 == null || ft > ftP99)) ftP99 = ft;
    }
    var fpsProc = pickLastText('fps_proc');
    var source = pickLastText('source');
    var apiMax = 0, apiSum = 0;
    for (var j = 0; j < samples.length; j++) {
      apiMax = Math.max(apiMax, samples[j].ms || 0);
      apiSum += samples[j].ms || 0;
    }
    var apiAvg = samples.length ? apiSum / samples.length : null;
    var cpuTop = topData && topData.cpu && topData.cpu.items && topData.cpu.items[0];
    var gpuTop = topData && topData.gpu && topData.gpu.items && topData.gpu.items[0];
    var memTop = topData && topData.mem && topData.mem.items && topData.mem.items[0];

    var allEvents = Array.isArray(spikes.events) ? spikes.events.slice() : [];
    allEvents.sort(function (a, b) { return (rampNum(b && b.ts) || 0) - (rampNum(a && a.ts) || 0); });
    var newEvents = [];
    var recentEvents = [];
    for (var s = 0; s < allEvents.length; s++) {
      var ev = allEvents[s];
      if (!ev || typeof ev !== 'object') continue;
      var evId = num(ev.id);
      var evTs = rampNum(ev.ts);
      var isNew = (initialMaxId != null && evId != null && evId > initialMaxId) ||
        (evTs != null && scanStartWall > 0 && evTs >= scanStartWall - 1500);
      if (isNew) newEvents.push(ev);
      else recentEvents.push(ev);
    }
    var events = newEvents.concat(recentEvents);

    var issues = [];
    var crit = 0;
    if (!samples.length) {
      issues.push({ level: 'crit', title: '没有取到系统采样', text: '本机系统监控接口没有返回数据，请确认后端与传感器服务在运行。' });
      crit++;
    } else {
      var cpuJump = (maxCpu != null && minCpu != null) ? (maxCpu - minCpu) : 0;
      if (maxCpu != null && (maxCpu >= 85 || (cpuJump >= 35 && maxCpu >= 65))) {
        var csev = maxCpu >= 95 ? 'crit' : 'warn';
        if (csev === 'crit') crit++;
        issues.push({ level: csev, title: 'CPU 占用尖峰',
          text: '峰值 ' + pct(maxCpu) + '（均值 ' + pct(avgCpu) + '）' + (cpuTop ? '，占用最高：' + esc(cpuTop.name) + ' ' + pct(cpuTop.value) : '') });
      } else if (maxCpu != null && maxCpu >= 75) {
        issues.push({ level: 'warn', title: 'CPU 偏高', text: '峰值 ' + pct(maxCpu) + '，均值 ' + pct(avgCpu) + (cpuTop ? '；占用最高：' + esc(cpuTop.name) + ' ' + pct(cpuTop.value) : '') });
      }
      if (maxGpu != null && maxGpu >= 90) {
        if (maxGpu >= 98) crit++;
        issues.push({ level: maxGpu >= 98 ? 'crit' : 'warn', title: 'GPU 接近满载', text: '峰值 ' + pct(maxGpu) + (gpuTop ? '；占用最高：' + esc(gpuTop.name) + ' ' + pct(gpuTop.value) : '') });
      }
      if (maxMem != null && maxMem >= 85) {
        if (maxMem >= 94) crit++;
        issues.push({ level: maxMem >= 94 ? 'crit' : 'warn', title: '内存占用偏高', text: '峰值 ' + pct(maxMem) + (memTop ? '；占用最高：' + esc(memTop.name) + ' ' + (Math.round(memTop.value * 10) / 10) + ' MB' : '') });
      }
      var frameBits = [];
      if (fpsLast != null) frameBits.push('FPS ' + (Math.round(fpsLast * 10) / 10));
      if (fps1 != null) frameBits.push('1% Low ' + (Math.round(fps1 * 10) / 10));
      if (fps01 != null) frameBits.push('0.1% Low ' + (Math.round(fps01 * 10) / 10));
      if (ftP99 != null) frameBits.push('P99 帧 ' + fmtMs(ftP99));
      // 只把真正像卡顿的帧数据当问题：P99 >50ms、FPS <25，或 1% Low <20 且 P99 >50ms。
      // 30fps 限帧时 FPS≈30、1% Low≈28、P99≈34ms 属正常，不误报。
      var frameBad = (ftP99 != null && ftP99 > 50) || (fpsLast != null && fpsLast < 25) || (fps1 != null && fps1 < 20 && ftP99 != null && ftP99 > 50);
      if (frameBad) {
        if (ftP99 != null && ftP99 > 100) crit++;
        issues.push({ level: (ftP99 != null && ftP99 > 100) ? 'crit' : 'warn', title: '画面帧率 / 帧时间有卡顿迹象',
          text: frameBits.join(' · ') + (fpsProc ? '（跟踪进程 ' + esc(fpsProc) + '）' : '') });
      }
      if (uiGaps.length > 0) {
        if (uiMaxGap >= 120 || uiGaps.length >= 4) crit++;
        issues.push({ level: (uiMaxGap >= 120 || uiGaps.length >= 4) ? 'crit' : 'warn', title: '界面出现掉帧',
          text: '4 秒内检测到 ' + uiGaps.length + ' 次 >50ms 的界面帧间隔，最长 ' + fmtMs(uiMaxGap) });
      }
      if (apiMax >= 350) {
        issues.push({ level: apiMax >= 800 ? 'crit' : 'warn', title: '本机接口响应偏慢',
          text: '采样期间 /app/sysmon 最长 ' + Math.round(apiMax) + 'ms（平均 ' + Math.round(apiAvg || 0) + 'ms）' });
      }
    }
    if (newEvents.length > 0) {
      var newCrit = false;
      for (var ne = 0; ne < newEvents.length; ne++) {
        if (String(newEvents[ne].level || '') === 'crit') newCrit = true;
      }
      if (newCrit || newEvents.length >= 2) crit++;
      issues.push({ level: newCrit ? 'crit' : 'warn', title: '检测到新的硬件尖峰',
        text: '本次检测期间 SpikeEngine 记录了 ' + newEvents.length + ' 次尖峰（见下方最近尖峰）' });
    } else if (recentEvents.length > 0) {
      issues.push({ level: 'warn', title: '最近 10 分钟已有硬件尖峰记录',
        text: '共 ' + recentEvents.length + ' 次（下方列出最近的尖峰与占用最高进程，供对照）' });
    }
    // 404 = 后端还是旧进程、尚未加载 /app/sensors/spikes；此时安静降级为现场采样，
    // 不把“接口未启用”误报成卡顿线索，也不吓用户；重启后端后同一份前端自动列出历史尖峰。
    var spikeUnavailable = !!(spikes.unavailable && !spikes.ok);
    var spikeDown = !spikes.ok && !spikeUnavailable;
    if (spikeDown && samples.length) {
      issues.push({ level: 'warn', title: '尖峰检测接口不可用', text: esc(spikes.msg || '传感器服务未运行') + '；以上只依据现场采样。' });
    }
    var level = issues.length ? (crit > 0 || issues.length >= 3 ? 'crit' : 'warn') : 'ok';
    // 只有“最近历史尖峰”一条时，不把它渲染成 crit，仍按 warn 展示
    if (level === 'crit' && issues.length === 1 && newEvents.length === 0 && recentEvents.length > 0 && crit === 0) level = 'warn';
    var verdictTitle = level === 'ok' ? '未检测到明显卡顿' : (level === 'crit' ? '检测到明显卡顿风险' : '发现可能的卡顿因素');
    var verdictSub;
    if (level === 'ok') {
      verdictSub = spikeUnavailable
        ? '这 4.2 秒内 CPU/GPU/内存、帧数据与界面帧间隔都平稳。尖峰历史接口待重启后端启用；遇到卡顿时立刻再点一次更有参考价值。'
        : '这 4.2 秒内 CPU/GPU/内存、帧数据与界面帧间隔都平稳，最近 10 分钟也没有硬件尖峰记录。遇到卡顿时立刻再点一次更有参考价值。';
    } else if (newEvents.length > 0) {
      verdictSub = '复用 SpikeEngine 在本次检测期间抓到 ' + newEvents.length + ' 次新尖峰；可在下方查看峰值与占用最高进程。';
    } else if (issues.length === 1 && recentEvents.length > 0 && newEvents.length === 0) {
      verdictSub = '本次 4.2 秒现场采样没有发现明显异常，但最近 10 分钟有历史尖峰记录，可在下方对照查看。';
    } else if (level === 'crit') {
      verdictSub = '建议按下面线索排查占用程序；卡顿当下立刻复测一次。';
    } else {
      verdictSub = '可能只是瞬时负载；可在卡顿正在发生时再点一次确认。';
    }

    var metrics = [];
    metrics.push({ k: 'CPU 峰值', v: pct(maxCpu), s: '均值 ' + pct(avgCpu), tone: maxCpu != null && maxCpu >= 85 ? 'warn' : '' });
    metrics.push({ k: 'GPU 峰值', v: pct(maxGpu), s: (gpuTop ? gpuTop.name : '显卡占用'), tone: maxGpu != null && maxGpu >= 90 ? 'warn' : '' });
    metrics.push({ k: '内存峰值', v: pct(maxMem), s: maxMem != null && maxMem >= 85 ? '占用偏高' : '正常', tone: maxMem != null && maxMem >= 85 ? 'warn' : '' });
    if (fps1 != null || fpsLast != null || ftP99 != null) {
      var fpsVal = fpsLast != null ? (Math.round(fpsLast * 10) / 10) + ' FPS' : (fps1 != null ? '1% ' + (Math.round(fps1 * 10) / 10) : '—');
      metrics.push({ k: '帧率', v: fpsVal, s: (fps1 != null ? '1% Low ' + (Math.round(fps1 * 10) / 10) : '') + (ftP99 != null ? ' · P99 ' + fmtMs(ftP99) : '') + (fpsProc ? ' · ' + fpsProc : ''), tone: ((fpsLast != null && fpsLast < 25) || (ftP99 != null && ftP99 > 50)) ? 'warn' : '' });
    } else {
      metrics.push({ k: '帧率', v: '—', s: '传感器暂无帧数据', tone: '' });
    }
    metrics.push({ k: '界面最大间隔', v: uiFrames ? fmtMs(uiMaxGap) : '—', s: uiFrames ? '掉帧 ' + uiGaps.length + ' 次' : '页面在后台', tone: uiGaps.length ? 'warn' : '' });
    metrics.push({ k: '最近尖峰', v: spikeUnavailable ? '—' : String(recentEvents.length + newEvents.length), s: spikeUnavailable ? '接口待启用' : (spikeDown ? '尖峰接口不可用' : '近 10 分钟'), tone: (newEvents.length || recentEvents.length) ? 'warn' : '' });

    var detailHtml = '';
    for (var k = 0; k < issues.length; k++) {
      detailHtml += '<div class="jm-hw-st-issue ' + (issues[k].level === 'crit' ? 'crit' : 'warn') + '"><span class="dot"></span><div><b>' + esc(issues[k].title) + '</b> <span>' + issues[k].text + '</span></div></div>';
    }
    if (topData && (cpuTop || gpuTop || memTop)) {
      detailHtml += '<div class="jm-hw-st-top"><div><b>扫描结束时占用最高</b></div><div class="jm-hw-st-topline">';
      if (cpuTop) detailHtml += '<span class="jm-hw-st-pill">CPU ' + esc(cpuTop.name) + ' ' + pct(cpuTop.value) + '</span>';
      if (gpuTop) detailHtml += '<span class="jm-hw-st-pill">GPU ' + esc(gpuTop.name) + ' ' + pct(gpuTop.value) + '</span>';
      if (memTop) detailHtml += '<span class="jm-hw-st-pill">内存 ' + esc(memTop.name) + ' ' + (Math.round(memTop.value * 10) / 10) + 'MB</span>';
      detailHtml += '</div></div>';
    } else if (samples.length) {
      detailHtml += '<div class="jm-hw-st-top"><div>占用归因：<b>传感器服务未返回 Top 进程</b>（可稍后重试）</div></div>';
    }
    detailHtml += '<div class="jm-hw-st-spikes" id="jmHwStSpikes"><div><b>最近尖峰（JmSensorHub SpikeEngine）</b></div>';
    if (spikeUnavailable) {
      detailHtml += '<div style="margin-top:4px;color:#8fa0b3">尖峰历史接口待启用：重启后端后会列出最近 10 分钟的 SpikeEngine 事件；本次结论只依据现场 4.2 秒采样。</div>';
    } else if (spikeDown) {
      detailHtml += '<div style="margin-top:4px;color:#8fa0b3">尖峰接口不可用：' + esc(spikes.msg || '传感器服务未运行') + '</div>';
    } else if (!events.length) {
      detailHtml += '<div style="margin-top:4px;color:#8fa0b3">最近 10 分钟没有尖峰记录；只记录 ≥1 秒的尖峰。</div>';
    } else {
      for (var ei = 0; ei < events.length && ei < 8; ei++) {
        detailHtml += spikeLine(events[ei], newEvents.indexOf(events[ei]) >= 0);
      }
      detailHtml += '<div style="margin-top:5px;font-size:10px;color:#617184">只记录 ≥1 秒的尖峰；更短瞬现进程需要 ETW（未启用）；点击“再测一次”可复查。</div>';
    }
    detailHtml += '</div>';
    var scanSec = (Math.round(scanMs / 100) / 10) + 's';
    var note = '采样 ' + scanSec + ' · ' + samples.length + ' 次样本' +
      (source ? ' · 源 ' + esc(source) : '') +
      (newEvents.length ? ' · 新增尖峰 ' + newEvents.length : '') +
      (spikeUnavailable ? ' · 尖峰历史待后端重启' : '') +
      ' · 关闭硬件监控时也可用';
    return {
      level: level, title: verdictTitle, sub: verdictSub, metrics: metrics, detailHtml: detailHtml,
      note: note, sampleCount: samples.length, issueCount: issues.length,
      spikeCount: events.length, newSpikeCount: newEvents.length, spikeDown: spikeDown,
      spikeUnavailable: spikeUnavailable,
      subText: spikeUnavailable
        ? ('现场采样 ' + scanSec + ' · 尖峰历史待后端重启')
        : ('复用 SensorHub 尖峰检测 · 现场采样 ' + scanSec)
    };
  }

  function renderStutterReport(rep) {
    var e = stutterEls();
    if (!e.ov) return;
    if (e.bar) e.bar.style.width = '100%';
    if (e.verdict) {
      e.verdict.className = 'jm-hw-st-verdict ' + rep.level;
      var icon = rep.level === 'ok' ? 'fa-circle-check' : (rep.level === 'crit' ? 'fa-triangle-exclamation' : 'fa-circle-exclamation');
      e.verdict.innerHTML = '<i class="fas ' + icon + '"></i><div><b>' + esc(rep.title) + '</b> <span style="color:#8fa0b3">' + rep.issueCount + ' 项线索</span><div style="font-size:10.5px;color:#7e8ea1;margin-top:2px">' + esc(rep.sub) + '</div></div>';
    }
    if (e.metrics) {
      var mh = '';
      for (var i = 0; i < rep.metrics.length; i++) {
        var m = rep.metrics[i];
        mh += '<div class="jm-hw-st-metric ' + (m.tone || '') + '"><div class="k">' + esc(m.k) + '</div><div class="v">' + esc(m.v) + '</div><div class="s">' + esc(m.s) + '</div></div>';
      }
      e.metrics.innerHTML = mh;
    }
    if (e.detail) e.detail.innerHTML = rep.detailHtml;
    if (e.note) e.note.textContent = rep.note;
    if (e.sub) e.sub.textContent = rep.subText || '';
    if (e.again) e.again.disabled = false;
  }

  function startStutterScan() {
    if (stutterBusy) return;
    var ov = ensureStutterOverlay();
    stutterBusy = true;
    setStutterButton(true, '检测中…');
    stutterOverlay.classList.add('show');
    stutterOverlay.setAttribute('aria-hidden', 'false');
    var e = stutterEls();
    if (e.bar) e.bar.style.width = '0%';
    if (e.metrics) e.metrics.innerHTML = '';
    if (e.detail) e.detail.innerHTML = '<div style="color:#667588;font-size:11px">正在读取 JmSensorHub 尖峰检测结果，并采样硬件占用、帧数据与界面帧间隔…</div>';
    if (e.note) e.note.textContent = '';
    if (e.again) e.again.disabled = true;
    renderStutterProgress(0);
    var runId = ++stutterRunId;
    var scanStartWall = Date.now();
    var samples = [];
    var uiGaps = [];
    var uiMaxGap = 0;
    var uiFrames = 0;
    var t0 = performance.now();
    var lastTs = 0;
    var initialMaxId = null;
    // 先读一次 SpikeEngine 已有事件，记下当前最大 id；扫描结束后再读一次，比它大的就是本次期间新增尖峰。
    var firstSpikes = fetchSpikes(12).then(function (r) {
      if (runId !== stutterRunId) return r;
      if (r && r.ok) {
        var mx = null;
        for (var i = 0; i < r.events.length; i++) {
          var id = num(r.events[i] && r.events[i].id);
          if (id != null && (mx == null || id > mx)) mx = id;
        }
        initialMaxId = mx;
      }
      return r;
    });
    var topPromise = fetchTimed('/app/sensors/top/all?n=5', 3000).then(function (r) {
      return (r && r.ok && r.data) ? r.data : null;
    }).catch(function () { return null; });
    function raf(ts) {
      if (runId !== stutterRunId) return;
      if (document.hidden) {
        lastTs = 0;
        stutterRaf = requestAnimationFrame(raf);
        return;
      }
      // 前 260ms 是浮层打开动画，不计入界面卡顿，避免把检测面板自己的开场算成掉帧。
      if (ts - t0 >= 260) {
        if (lastTs && !document.hidden) {
          var d = ts - lastTs;
          if (d > 0) {
            uiFrames++;
            if (d > uiMaxGap) uiMaxGap = d;
            if (d > 50) uiGaps.push(Math.round(d * 10) / 10);
          }
        }
        lastTs = ts;
      } else {
        lastTs = 0;
      }
      stutterRaf = requestAnimationFrame(raf);
    }
    stutterRaf = requestAnimationFrame(raf);
    var step = 0;
    function finish() {
      if (runId !== stutterRunId) return;
      if (stutterRaf) { cancelAnimationFrame(stutterRaf); stutterRaf = 0; }
      if (stutterTimer) { clearTimeout(stutterTimer); stutterTimer = null; }
      var scanMs = Math.max(1, performance.now() - t0);
      if (e.bar) e.bar.style.width = '100%';
      if (e.sub) e.sub.textContent = '复用 SensorHub 尖峰检测 · 现场采样 ' + (Math.round(scanMs / 100) / 10) + 's';
      if (e.verdict) {
        e.verdict.className = 'jm-hw-st-verdict';
        e.verdict.innerHTML = '<b>正在整理结果…</b> <span style="color:#8fa0b3">对照 SpikeEngine 尖峰与占用最高进程</span>';
      }
      Promise.all([
        firstSpikes,
        topPromise,
        fetchTimed('/app/sensors/top/all?n=5', 2500).then(function (r) { return (r && r.ok && r.data) ? r.data : null; }).catch(function () { return null; }),
        new Promise(function (resolve) { setTimeout(resolve, 220); }).then(function () { return fetchSpikes(12); })
      ]).then(function (arr) {
        if (runId !== stutterRunId) return;
        var initial = arr[0] || { ok: false, events: [], msg: '传感器尖峰接口不可用' };
        var finalSpikes = arr[3] || initial;
        // 合并首尾两次结果，避免事件在扫描结束后被新记录顶掉；以最终接口状态为准
        var merged = { ok: finalSpikes.ok || initial.ok, unavailable: false, events: [], msg: finalSpikes.ok ? '' : (finalSpikes.msg || initial.msg || '') };
        var seen = {};
        function addAll(list) {
          for (var i = 0; i < list.length; i++) {
            var ev = list[i];
            if (!ev) continue;
            var key = (ev.id != null ? ('i' + ev.id) : ('t' + ev.ts + ev.metric));
            if (!seen[key]) { seen[key] = 1; merged.events.push(ev); }
          }
        }
        addAll(finalSpikes.events || []);
        addAll(initial.events || []);
        if (!merged.ok) merged.unavailable = !!(finalSpikes.unavailable || initial.unavailable);
        var rep = buildStutterReport({
          samples: samples, uiGaps: uiGaps, uiMaxGap: uiMaxGap, uiFrames: uiFrames,
          topData: arr[2] || arr[1], scanMs: scanMs, spikes: merged,
          scanStartWall: scanStartWall, initialMaxId: initialMaxId
        });
        renderStutterReport(rep);
        stutterBusy = false;
        setStutterButton(false, '卡顿检测');
      }).catch(function (err) {
        if (runId !== stutterRunId) return;
        var rep = buildStutterReport({
          samples: samples, uiGaps: uiGaps, uiMaxGap: uiMaxGap, uiFrames: uiFrames,
          topData: null, scanMs: scanMs, spikes: { ok: false, events: [], msg: '尖峰接口请求失败：' + err },
          scanStartWall: scanStartWall, initialMaxId: initialMaxId
        });
        renderStutterReport(rep);
        stutterBusy = false;
        setStutterButton(false, '卡顿检测');
      });
    }
    function tick() {
      if (runId !== stutterRunId) return;
      var elapsed = performance.now() - t0;
      renderStutterProgress(elapsed);
      var sub = $('jmHwStSub');
      if (sub) sub.textContent = '复用 SensorHub 尖峰检测 · 现场采样 ' + Math.ceil(Math.max(0, STUTTER_MS - elapsed) / 1000) + 's';
      fetchTimed('/app/sysmon', 2500).then(function (r) {
        if (runId !== stutterRunId) return;
        if (r && r.ok && r.data) samples.push({ d: r.data, ms: r.ms });
      }).catch(function () {}).then(function () {
        if (runId !== stutterRunId) return;
        step++;
        elapsed = performance.now() - t0;
        renderStutterProgress(elapsed);
        if (elapsed >= STUTTER_MS - 60 || step >= 18) {
          finish();
        } else {
          stutterTimer = setTimeout(tick, STUTTER_STEP);
        }
      });
    }
    tick();
  }

  function bind() {
    var cb = $('jmHwMonEnabled');
    if (cb) cb.addEventListener('change', function (e) {
      if (e && e.stopPropagation) e.stopPropagation();
      setEnabled(!!cb.checked);
    });
    var btn = $('jmHwMonSettings');
    if (btn) btn.addEventListener('click', function (e) {
      if (e) { e.preventDefault(); e.stopPropagation(); }
      openSettings();
    });
    var st = $('jmHwStutterBtn');
    if (st) st.addEventListener('click', function (e) {
      if (e) { e.preventDefault(); e.stopPropagation(); }
      startStutterScan();
    });
    var row = document.querySelector('#jmHwMonitorBlock .jm-hw-mon-row');
    if (row) row.addEventListener('click', function (e) {
      // 点行内的文字/按钮不触发外层卡片的放大；只有开关/按钮本身有动作
      if (e && e.stopPropagation) e.stopPropagation();
    });
  }

  function buildCard() {
    injectStyle();
    if (stopped) return;
    if (document.body && document.body.classList.contains('jm-guest')) return;
    var hw = document.getElementById('hwCard');
    if (!hw) return;
    var block = document.getElementById(BLOCK_ID);
    if (!block) {
      block = document.createElement('div');
      block.id = BLOCK_ID;
      block.className = 'jm-hw-monitor-block jm-hw-off';
      hw.appendChild(block);
    }
    var card = document.getElementById(CARD_ID);
    if (!card || !block.contains(card)) {
      if (card && card.parentNode) card.parentNode.removeChild(card);
      card = document.createElement('div');
      card.id = CARD_ID;
      card.className = 'card app-mini jm-embedded-block';
      card.innerHTML =
        '<div class="jm-hw-mon-row">' +
        '  <span class="jm-hw-mon-title" title="硬件监控"><i class="fas fa-microchip"></i><span class="jm-hw-mon-title-text">硬件监控</span></span>' +
        '  <span id="jmHwMonState" class="jm-hw-mon-state">读取中</span>' +
        '  <label class="jm-hw-mon-switch" title="打开或关闭任务栏/全屏硬件监控">' +
        '    <input type="checkbox" id="jmHwMonEnabled" aria-label="硬件监控开关"><span>启用</span>' +
        '  </label>' +
        '  <button type="button" id="jmHwMonSettings" class="jm-hw-mon-settings" hidden aria-hidden="true" style="display:none" title="打开当前硬件监控模式（任务栏/全屏）的右键设置">' +
        '    <i class="fas fa-gear"></i><span>设置</span>' +
        '  </button>' +
        '  <button type="button" id="jmHwStutterBtn" class="jm-hw-mon-stutter" title="一键检测卡顿：复用 JmSensorHub 尖峰检测，并现场采样 4.2 秒 CPU/GPU/内存/帧数据与界面帧间隔；硬件监控关闭时也可用">' +
        '    <i class="fas fa-bolt" id="jmHwStutterIcon"></i><span id="jmHwStutterBtnText">卡顿检测</span>' +
        '  </button>' +
        '</div>' +
        '<div id="jmHwMonMsg" class="jm-hw-mon-msg" style="display:none"></div>';
      block.appendChild(card);
      bind();
    }
    // 预览层会把卡片子元素搬进 .jm-real，这里确保附属块仍在卡片本体（收起/放大都可见）
    if (block.parentElement !== hw) hw.appendChild(block);
    if (window.ResizeObserver && !block.__jmHwRowRO) {
      var ro = new ResizeObserver(function () { applyRowDensity(); });
      ro.observe(block);
      block.__jmHwRowRO = ro;
    }
    render();
    applyRowDensity();
    load(true);
  }

  function poll() {
    if (stopped) return;
    if (document.hidden) {
      setTimeout(poll, 5000);
      return;
    }
    load(true).then(function () {
      setTimeout(poll, 2500);
    }, function () {
      setTimeout(poll, 2500);
    });
  }

  function boot() {
    if (document.body && document.body.classList.contains('jm-guest')) return;
    buildCard();
    poll();
    setInterval(function () {
      if (stopped) return;
      if (document.body && document.body.classList.contains('jm-guest')) return;
      var hw = document.getElementById('hwCard');
      if (!hw) return;
      var block = document.getElementById(BLOCK_ID);
      if (!block || block.parentElement !== hw || !document.getElementById(CARD_ID)) buildCard();
    }, 5000);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();
