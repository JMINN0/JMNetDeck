/* P2.1/P2.2 光猫只读面板：380px 小浮层，不是全屏遮罩。
 * 公开信息 + 安全自查 + 手动标记 + 只读配置导出 + 迁移向导。
 * 不登录、不读取宽带账号/WiFi 密码，不写光猫配置。
 */
(function () {
  'use strict';

  var MANUAL_KEY = 'jm_ont_manual_devices_v1';
  var MIGRATION_KEY = 'jm_ont_migration_checklist_v1';
  var MIGRATION_ITEMS = [
    ['wan', 'WAN 拨号成功'],
    ['wifi', 'WiFi 能连'],
    ['iptv', 'IPTV 正常'],
    ['phone', '电话正常'],
    ['remote_off', '远程管理已关'],
    ['admin_pwd', '管理密码已改'],
    ['upnp_off', 'UPnP 按需关闭']
  ];
  var state = {
    settings: { enabled: true, probe_gateway: true, show_suspect: false },
    current: null,
    anchor: null,
    reqSeq: 0,
    pop: null,
    body: null,
    title: null,
    foot: null,
    wizardStep: 0,
    lastExport: null,
    pendingListRefresh: false
  };

  window._ontSettings = state.settings;
  window._ontCanUse = true;

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function showToast(msg) {
    try {
      if (typeof window.showToast === 'function') window.showToast(msg);
    } catch (e) {}
  }

  /* 复制：优先 Clipboard API，失败时回退到 textarea + execCommand。
     这里不依赖 app.js 里的 copy()，光猫面板单独打开也能用。 */
  function fallbackCopyText(text) {
    var ta = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', '');
    ta.style.position = 'fixed';
    ta.style.top = '-1000px';
    ta.style.left = '-1000px';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    var ok = false;
    try {
      ta.select();
      ta.setSelectionRange(0, ta.value.length);
      ok = document.execCommand('copy');
    } catch (e) { ok = false; }
    try { ta.remove(); } catch (e) {}
    return ok;
  }

  function copyText(text) {
    return new Promise(function (resolve) {
      var value = String(text == null ? '' : text);
      if (!value) { resolve(false); return; }
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(value).then(function () {
          resolve(true);
        }, function () {
          resolve(fallbackCopyText(value));
        });
        return;
      }
      resolve(fallbackCopyText(value));
    });
  }

  function isPrivateIPv4(ip) {
    var p = String(ip || '').split('.').map(Number);
    if (p.length !== 4 || p.some(function (x) { return !isFinite(x) || x < 0 || x > 255; })) return false;
    return p[0] === 10 || (p[0] === 172 && p[1] >= 16 && p[1] <= 31) || (p[0] === 192 && p[1] === 168);
  }

  function downloadBlob(blob, filename) {
    var a = document.createElement('a');
    var url = URL.createObjectURL(blob);
    a.href = url;
    a.download = filename || 'download';
    a.setAttribute('data-ont-download', '1');
    a.addEventListener('click', function (e) { e.stopPropagation(); });
    document.body.appendChild(a);
    a.click();
    setTimeout(function () {
      try { URL.revokeObjectURL(url); } catch (e) {}
      try { a.remove(); } catch (e) {}
    }, 1000);
  }

  function filenameFromDisposition(header, fallback) {
    try {
      var m = String(header || '').match(/filename\*?=(?:UTF-8''|")?([^";]+)/i);
      if (m && m[1]) return decodeURIComponent(m[1].replace(/"/g, ''));
    } catch (e) {}
    return fallback;
  }

  function currentDevice() {
    return (state.current && state.current.device) || {};
  }

  function currentOnt() {
    var d = currentDevice();
    return d.ont || {};
  }

  function loadChecklist(ip) {
    try {
      var all = JSON.parse(localStorage.getItem(MIGRATION_KEY) || '{}');
      return (all && all[ip]) || {};
    } catch (e) {
      return {};
    }
  }

  function saveChecklist(ip, obj) {
    try {
      var all = JSON.parse(localStorage.getItem(MIGRATION_KEY) || '{}');
      if (!all || typeof all !== 'object') all = {};
      all[ip] = obj || {};
      localStorage.setItem(MIGRATION_KEY, JSON.stringify(all));
    } catch (e) {}
  }

  function confOf(d) {
    return (d && (d.confidence || d.type_confidence)) || 'unknown';
  }

  function isOntStrong(d) {
    return !!(d && d.device_type === 'ont' && (confOf(d) === 'high' || confOf(d) === 'medium'));
  }

  window.ontShowBtn = function (d) {
    if (!d || d.is_local) return false;
    if (state.settings.enabled === false) return false;
    if (d.online === false) return false;
    if (window._ontCanUse === false) return false;
    if (d.manual) return true;
    if (d.type_override === 'ont') return true;
    if (isOntStrong(d)) return true;
    if (state.settings.show_suspect && (d.ont && d.ont.candidate)) return true;
    return false;
  };

  window.ontBtnHtml = function (d) {
    if (!window.ontShowBtn(d)) return '';
    var suspect = !isOntStrong(d) && !d.manual && d.type_override !== 'ont';
    var label = suspect ? '功能?' : '功能';
    var title = suspect ? '疑似光猫，点开确认' : '光猫功能';
    return '<span class="ont-func' + (suspect ? ' suspect' : '') + '"'
      + ' data-ont-ip="' + esc(d.ip) + '"'
      + ' data-ont-mac="' + esc(d.mac || '') + '"'
      + ' data-ont-manual="' + (d.manual ? '1' : '0') + '"'
      + ' role="button" tabindex="0" title="' + esc(title) + '">' + label + '</span>';
  };

  function manualList() {
    try {
      var raw = JSON.parse(localStorage.getItem(MANUAL_KEY) || '[]');
      if (!Array.isArray(raw)) return [];
      return raw.filter(function (x) {
        return x && /^\d{1,3}(\.\d{1,3}){3}$/.test(String(x.ip || ''));
      });
    } catch (e) {
      return [];
    }
  }

  function saveManualList(list) {
    try {
      localStorage.setItem(MANUAL_KEY, JSON.stringify(list || []));
      return true;
    } catch (e) {
      return false;
    }
  }

  function manualDevice(x) {
    return {
      ip: x.ip,
      mac: x.mac || '',
      vendor: '手动光猫',
      name: '手动添加的光猫',
      device_type: 'ont',
      confidence: 'high',
      type_confidence: 'high',
      type_evidence: ['user.manual'],
      manual: true,
      manual_synthetic: true,
      online: true,
      known: true,
      is_gateway: false,
      ont: { candidate: true, mode: 'unknown', supported: true, adapter: 'generic', source: 'user' }
    };
  }

  window.ontMergeManual = function (data) {
    if (!data || !Array.isArray(data.devices)) return data;
    var list = manualList();
    var manualIps = {};
    list.forEach(function (m) { manualIps[m.ip] = 1; });
    // 用户移除手动设备后，把上次合并进来的合成行也去掉，不要留在列表里。
    data.devices = data.devices.filter(function (d) {
      return !(d && d.manual_synthetic && !manualIps[d.ip]);
    });
    // 手动 IP 如果正好在离线列表里，不再重复显示离线幽灵行；手动行自己带“未轮询”标记。
    if (Array.isArray(data.offline_devices)) {
      data.offline_devices = data.offline_devices.filter(function (d) {
        return !(d && manualIps[d.ip]);
      });
    }
    if (!list.length) return data;
    var byIp = {};
    data.devices.forEach(function (d) { if (d && d.ip) byIp[d.ip] = d; });
    list.forEach(function (m) {
      var d = byIp[m.ip];
      if (d) {
        d.manual = true;
        d.device_type = 'ont';
        d.confidence = 'high';
        d.type_confidence = 'high';
        d.type_evidence = (d.type_evidence || []).concat(['user.manual']);
        if (!d.mac && m.mac) d.mac = m.mac;
      } else {
        data.devices.push(manualDevice(m));
      }
    });
    return data;
  };

  window.ontApplyManualToArray = function (devices) {
    var arr = Array.isArray(devices) ? devices : [];
    var list = manualList();
    var manualIps = {};
    list.forEach(function (m) { manualIps[m.ip] = 1; });
    arr = arr.filter(function (d) {
      return !(d && d.manual_synthetic && !manualIps[d.ip]);
    });
    if (!list.length) return arr;
    var byIp = {};
    arr.forEach(function (d) { if (d && d.ip) byIp[d.ip] = d; });
    list.forEach(function (m) {
      var d = byIp[m.ip];
      if (d) {
        d.manual = true;
        d.device_type = 'ont';
        d.confidence = 'high';
        d.type_confidence = 'high';
        d.type_evidence = (d.type_evidence || []).concat(['user.manual']);
        if (!d.mac && m.mac) d.mac = m.mac;
      } else {
        arr.push(manualDevice(m));
      }
    });
    return arr;
  };

  function findDevice(ip, mac) {
    var data = window._lastLanData;
    if (!data) return null;
    var list = (data.devices || []).concat(data.offline_devices || []);
    for (var i = 0; i < list.length; i++) {
      if (list[i] && list[i].ip === ip) return list[i];
    }
    if (mac) {
      for (var j = 0; j < list.length; j++) {
        if (list[j] && String(list[j].mac || '').toLowerCase() === String(mac).toLowerCase()) return list[j];
      }
    }
    return null;
  }

  function ensurePop() {
    if (state.pop) return state.pop;
    var pop = document.createElement('div');
    pop.id = 'ontPopover';
    pop.className = 'ont-popover';
    pop.setAttribute('role', 'dialog');
    pop.setAttribute('aria-modal', 'false');
    pop.setAttribute('aria-label', '光猫功能');
    pop.innerHTML = '<div class="ont-pop-head">'
      + '<div class="ont-pop-title" id="ontPopTitle">光猫功能</div>'
      + '<button type="button" class="ont-pop-close" id="ontPopClose" aria-label="关闭">×</button>'
      + '</div>'
      + '<div class="ont-pop-body" id="ontPopBody"></div>'
      + '<div class="ont-pop-foot" id="ontPopFoot">'
      + '  <div class="ont-pop-foot-note" id="ontPopFootNote">只读模式，不会修改光猫设置。</div>'
      + '  <div class="ont-actions ont-pop-foot-actions" id="ontPopFootActions"></div>'
      + '</div>';
    document.body.appendChild(pop);
    state.pop = pop;
    state.body = pop.querySelector('#ontPopBody');
    state.title = pop.querySelector('#ontPopTitle');
    state.foot = pop.querySelector('#ontPopFoot');
    state.footActions = pop.querySelector('#ontPopFootActions');
    state.footNote = pop.querySelector('#ontPopFootNote');
    pop.querySelector('#ontPopClose').addEventListener('click', window.ontClose);
    state.body.addEventListener('click', function (e) {
      var btn = e.target && e.target.closest ? e.target.closest('.ont-copy') : null;
      if (!btn || !state.body.contains(btn)) return;
      e.preventDefault();
      e.stopPropagation();
      var label = btn.getAttribute('aria-label') || '复制';
      var value = btn.getAttribute('data-copy') || '';
      copyText(value).then(function (ok) {
        if (!ok) { showToast('复制失败'); return; }
        btn.classList.add('copied');
        btn.setAttribute('aria-label', '已复制');
        setTimeout(function () {
          btn.classList.remove('copied');
          btn.setAttribute('aria-label', label);
        }, 1400);
      });
    });
    return pop;
  }

  function placePop(anchor) {
    var pop = ensurePop();
    pop.style.display = 'flex';
    pop.style.visibility = 'hidden';
    var vw = window.innerWidth || 1200;
    var vh = window.innerHeight || 800;
    /* 20261122：移动端从内联诊断区打开时 innerWidth 会比布局视口宽（457 vs 390），
       以 clientWidth 为准，并夹在 [8, clientWidth - width - 8] 内。 */
    var cw = document.documentElement.clientWidth || vw;
    var w = pop.offsetWidth || 380;
    var h = pop.offsetHeight || 400;
    var maxX = Math.max(8, cw - w - 8);
    var x, y;
    if (cw < 520) {
      x = Math.max(8, Math.min((cw - w) / 2, maxX));
      y = Math.max(8, (vh - h) / 2);
    } else if (anchor && anchor.getBoundingClientRect) {
      var r = anchor.getBoundingClientRect();
      x = r.right + 8;
      if (x + w > cw - 8) x = r.left - w - 8;
      y = r.top;
      if (y + h > vh - 8) y = vh - h - 8;
      if (y < 8) y = 8;
    } else {
      x = Math.max(8, Math.min((cw - w) / 2, maxX));
      y = Math.max(8, (vh - h) / 2);
    }
    x = Math.min(Math.max(8, x), maxX);
    pop.style.left = Math.round(x) + 'px';
    pop.style.top = Math.round(y) + 'px';
    pop.style.visibility = 'visible';
  }

  function setTitle(t) {
    ensurePop();
    state.title.textContent = t || '光猫功能';
  }

  function setFoot(t) {
    ensurePop();
    state.footNote.textContent = t || '只读模式，不会修改光猫设置。';
  }

  /* 【批次4 P1-11】两组按钮统一进页脚；与内容区分开，内容区自己滚动 */
  function setFootActions(html) {
    ensurePop();
    state.footActions.innerHTML = html || '';
  }

  function qualityText(c) {
    return ({ high: '高', medium: '中', low: '低', unknown: '未知' })[c] || '未知';
  }

  function modeText(d) {
    var m = (d && d.ont && d.ont.mode) || 'unknown';
    return m === 'router' ? '路由模式' : (m === 'bridge' ? '疑似桥接' : '未确认');
  }

  function sourceText(s) {
    return s === 'tr064' ? 'TR-064' : (s === 'http' ? '页面' : (s === 'user' ? '手动' : ''));
  }

  function maskSsid(ssid) {
    var s = String(ssid || '').trim();
    if (!s) return '';
    if (s.length <= 6) return '***';
    return s.slice(0, 3) + '***' + s.slice(-2);
  }

  /* 后端字段名翻成人话；不认识的前缀原样保留，不丢信息。 */
  var EVIDENCE_RULES = [
    { re: /^http[.:]title:/i, label: '页面标题：' },
    { re: /^http[.:]pon:/i, label: 'PON 特征：' },
    { re: /^tr064[.:]model:/i, label: 'TR-064 型号：' },
    { re: /^oui_vendor:/i, label: '厂商：' },
    { re: /^oui:/i, label: '厂商：' },
    { re: /^port:(\d+)\b/i, label: function (m) { return '开放端口 ' + m[1]; } },
    { re: /^gateway$/i, label: '默认网关' },
    { re: /^user\.manual$/i, label: '手动添加' },
    { re: /^user\.mark$/i, label: '手动标记' }
  ];

  function evidenceItemText(raw) {
    var s = String(raw == null ? '' : raw).trim();
    if (!s) return '';
    for (var i = 0; i < EVIDENCE_RULES.length; i++) {
      var m = s.match(EVIDENCE_RULES[i].re);
      if (!m) continue;
      var label = typeof EVIDENCE_RULES[i].label === 'function'
        ? EVIDENCE_RULES[i].label(m)
        : EVIDENCE_RULES[i].label;
      return label + s.slice(m[0].length).replace(/^[.:]\s*/, '');
    }
    return s;
  }

  function evidenceSourceLabel(raw) {
    var s = String(raw == null ? '' : raw).trim();
    if (/^http[.:]/i.test(s)) return '页面';
    if (/^tr064[.:]/i.test(s)) return 'TR-064';
    if (/^port:/i.test(s)) return '端口';
    return '';
  }

  function copyBtn(k, v) {
    return '<button type="button" class="ont-copy" data-copy="' + esc(v) + '"'
      + ' aria-label="复制' + esc(k) + '" title="复制' + esc(k) + '">'
      + '<svg class="ont-copy-ico" viewBox="0 0 16 16" width="12" height="12"'
      + ' aria-hidden="true" focusable="false">'
      + '<rect x="5.2" y="5.2" width="8.3" height="9" rx="1.6"></rect>'
      + '<path d="M3.2 10.8V3.6c0-.9.7-1.6 1.6-1.6h6.1"></path>'
      + '</svg><span class="ont-copy-txt">已复制</span></button>';
  }

  function fieldRow(k, v, opts) {
    if (!v) return '';
    var canCopy = !!(opts && opts.copy);
    return '<div class="ont-k">' + esc(k) + '</div>'
      + '<div class="ont-v' + (canCopy ? ' ont-v-copy' : '') + '">'
      + '<span class="ont-vtext">' + esc(v) + '</span>'
      + (canCopy ? copyBtn(k, v) : '')
      + '</div>';
  }

  function renderLoading() {
    ensurePop();
    setFootActions('');
    state.body.innerHTML = '<div class="ont-loading">正在读取设备信息…</div>';
    state.body.scrollTop = 0;
    placePop(state.anchor);
  }

  function renderError(msg, code) {
    ensurePop();
    var html = '<div class="ont-err">' + esc(msg || '读取失败。') + '</div>';
    if (code) html += '<div class="ont-note" style="margin-top:4px">错误码：' + esc(code) + '</div>';
    var foot = '<button type="button" class="ont-btn" onclick="window.ontLoadInfo && window.ontLoadInfo(true)">重新检测</button>';
    if (state.current && !state.current.manual) {
      foot += '<button type="button" class="ont-btn primary" onclick="window.ontMark && window.ontMark(\'ont\')">手动标记为光猫</button>';
    }
    setFoot('只读模式，不会修改光猫设置。');
    state.body.innerHTML = html;
    setFootActions(foot);
    placePop(state.anchor);
  }

  function renderInfo(resp) {
    ensurePop();
    var d = resp.device || (state.current && state.current.device) || {};
    var info = resp.info || {};
    var http = resp.http || {};
    var sec = resp.security || {};
    var findings = Array.isArray(sec.findings) ? sec.findings : [];
    var vendor = info.vendor || (d.ont && d.ont.vendor)
      || (d.oui_vendor && d.oui_vendor !== '未知设备' ? d.oui_vendor : '')
      || d.vendor || '';
    var model = info.model || (d.ont && d.ont.model) || '';
    var firmware = info.firmware || (d.ont && d.ont.firmware) || '';
    var wan = info.wan_type || (d.ont && d.ont.wan_type) || '';
    var ssid = info.ssid_display || maskSsid((d.ont && d.ont.ssid) || '');
    var src = sourceText(info.source || (d.ont && d.ont.source));

    var evidenceList = (d.type_evidence || []).slice();
    var evidenceItems = [];
    var evidenceSources = [];
    evidenceList.forEach(function (x) {
      var text = evidenceItemText(x);
      if (text) evidenceItems.push(text);
      var source = evidenceSourceLabel(x);
      if (source && evidenceSources.indexOf(source) < 0) evidenceSources.push(source);
    });
    if ((src === '页面' || src === 'TR-064') && evidenceSources.indexOf(src) < 0) {
      evidenceSources.push(src);
    }
    var html = '';
    html += '<div class="ont-note">' + esc(d.ip || resp.ip || '') + ' · ' + esc(vendor || '厂商未获取')
      + ' · 识别 ' + esc(qualityText(confOf(d))) + ' · ' + esc(modeText(d))
      + (d.manual ? ' · 手动添加' : '') + '</div>';
    if (evidenceSources.length || evidenceItems.length) {
      html += '<div class="ont-evidence">';
      if (evidenceSources.length) {
        html += '<span class="ont-evidence-src">来源：' + esc(evidenceSources.join(' / ')) + '</span>';
      }
      if (evidenceItems.length) {
        html += '<span class="ont-evidence-text">依据：' + esc(evidenceItems.join(' · ')) + '</span>';
      }
      html += '</div>';
    }

    html += '<div class="ont-sec"><div class="ont-sec-title">设备信息</div><div class="ont-kv">';
    html += fieldRow('IP', d.ip || resp.ip || '', { copy: true });
    html += fieldRow('MAC', d.mac || resp.mac || '', { copy: true });
    html += fieldRow('厂商', vendor);
    html += fieldRow('型号', model);
    html += fieldRow('固件', firmware);
    html += fieldRow('模式', modeText(d));
    html += fieldRow('WAN 类型', wan);
    if (ssid) html += fieldRow('WiFi SSID', ssid);
    html += '</div></div>';

    html += '<div class="ont-sec"><div class="ont-sec-title">安全自查（只检查 LAN 侧）</div>';
    if (!findings.length) {
      html += '<div class="ont-note">没有拿到检查结果。</div>';
    } else {
      findings.forEach(function (f) {
        var sev = String(f.severity || 'unknown').toLowerCase();
        html += '<div class="ont-finding">'
          + '<span class="ont-sev ' + esc(sev) + '">' + esc(sev === 'high' ? '高' : sev === 'medium' ? '中' : sev === 'low' ? '低' : sev === 'info' ? '信息' : '未知') + '</span>'
          + '<div class="ont-finding-text"><div class="ont-finding-title">' + esc(f.title || '') + '</div>'
          + (f.evidence ? '<div class="ont-finding-ev">' + esc(f.evidence) + '</div>' : '')
          + '</div></div>';
      });
    }
    if (sec.proxy_suspected && sec.control) {
      var ctrl = sec.control;
      var ctrlText = '';
      if (Array.isArray(ctrl.attempts) && ctrl.attempts.length) {
        ctrlText = ctrl.attempts.map(function (a) {
          return esc(ctrl.ip || '') + ':' + esc(a.port || '') + ' / ' + esc(a.ms || 0) + 'ms';
        }).join(' + ');
      } else {
        ctrlText = esc(ctrl.ip || '') + ':' + esc(ctrl.port || '')
          + ' / ' + esc(ctrl.ms || 0) + 'ms';
      }
      html += '<div class="ont-note" style="color:#d4a72c;margin-top:6px">'
        + '端口对照组：' + ctrlText + '；检测到本机代理/TUN 干扰，端口结果按“未确认”处理。'
        + '</div>';
    }
    html += '</div>';

    /* 【批次6】导出说明放进页脚，排在按钮上面；内容区滚动时也不会被遮住。 */
    var foot = '<button type="button" class="ont-btn primary" onclick="window.ontExport && window.ontExport(\'json\')">导出配置</button>'
      + '<button type="button" class="ont-btn" onclick="window.ontExport && window.ontExport(\'csv\')">CSV</button>'
      + '<button type="button" class="ont-btn" onclick="window.ontMigration && window.ontMigration()">迁移向导</button>'
      + '<span class="ont-act-break" aria-hidden="true"></span>';
    if (d.manual) {
      foot += '<button type="button" class="ont-btn danger" onclick="window.ontManualRemove && window.ontManualRemove(\'' + esc(d.ip) + '\')">移除手动添加</button>';
    } else if (isOntStrong(d) || d.type_override === 'ont') {
      foot += '<button type="button" class="ont-btn" onclick="window.ontMark && window.ontMark(\'router\')">不是光猫，隐藏功能</button>';
    } else {
      foot += '<button type="button" class="ont-btn primary" onclick="window.ontMark && window.ontMark(\'ont\')">手动标记为光猫</button>';
    }
    if (d.type_override) {
      foot += '<button type="button" class="ont-btn" onclick="window.ontMark && window.ontMark(\'auto\')">恢复自动识别</button>';
    }
    foot += '<button type="button" class="ont-btn" onclick="window.ontLoadInfo && window.ontLoadInfo(true)">重新检测</button>';
    html += '<div class="ont-note" style="margin-top:8px">'
      + '这里只读公开页面；不登录、不读取宽带账号或 WiFi 密码。'
      + (resp.cached ? ' 结果来自缓存。' : '')
      + '</div>';

    setFoot('导出只含公开信息和安全自查，不含宽带账号、宽带密码、WiFi 密码。');
    state.body.innerHTML = html;
    setFootActions(foot);
    state.body.scrollTop = 0;
    placePop(state.anchor);
  }

  window.ontExport = function (format) {
    var c = state.current;
    if (!c) return;
    var fmt = format === 'csv' ? 'csv' : 'json';
    var url = '/net_diag/ont/export?ip=' + encodeURIComponent(c.ip || '')
      + '&mac=' + encodeURIComponent(c.mac || '')
      + '&manual=' + (c.manual ? '1' : '0')
      + '&format=' + fmt;
    fetch(url, {
      headers: { 'Accept': 'application/json,text/csv', 'X-JM-ONT': '1' },
      credentials: 'same-origin'
    }).then(function (r) {
      if (!r.ok) {
        return r.json().then(function (d) {
          showToast((d && d.msg) || '导出失败');
        }).catch(function () {
          showToast('导出失败：HTTP ' + r.status);
        });
      }
      var count = r.headers.get('X-JM-ONT-Items') || '';
      var cd = r.headers.get('Content-Disposition') || '';
      return r.blob().then(function (blob) {
        var fallback = 'ont_export_' + String(c.ip || 'device').replace(/[^0-9A-Za-z_.-]/g, '_') + '.' + fmt;
        var name = filenameFromDisposition(cd, fallback);
        downloadBlob(blob, name);
        state.lastExport = { format: fmt, count: count, name: name, ts: Date.now() };
        showToast('已导出' + (count ? ' ' + count + ' 项' : ''));
        if (state.wizardStep === 1) renderWizard();
      });
    }).catch(function () {
      showToast('导出失败：请求没有完成');
    });
  };

  function wizardStepsHtml(step) {
    var labels = ['导出', '填写', '核对'];
    var h = '<div class="ont-wiz-steps">';
    for (var i = 1; i <= 3; i++) {
      h += '<span class="ont-wiz-step' + (i === step ? ' active' : '') + '">'
        + i + '. ' + labels[i - 1] + '</span>';
    }
    h += '</div>';
    return h;
  }

  function renderWizardStep1() {
    var le = state.lastExport;
    var h = '<div class="ont-sec-title">第 1 步：导出旧光猫信息</div>'
      + '<div class="ont-note">导出设备公开信息和安全自查结果；不包含宽带账号、宽带密码、WiFi 密码或任何凭据。</div>'
      + '<div class="ont-actions">'
      + '<button type="button" class="ont-btn primary" onclick="window.ontExport && window.ontExport(\'json\')">导出 JSON</button>'
      + '<button type="button" class="ont-btn" onclick="window.ontExport && window.ontExport(\'csv\')">导出 CSV</button>'
      + '</div>';
    if (le) {
      h += '<div class="ont-note" style="color:#22c55e;margin-top:6px">已导出 '
        + esc(le.count || '') + ' 项（' + esc(String(le.format || '').toUpperCase()) + '）</div>';
    }
    h += '<div class="ont-actions"><button type="button" class="ont-btn" onclick="window.ontWizardStep && window.ontWizardStep(2)">下一步</button></div>';
    return h;
  }

  function renderWizardStep2() {
    var ont = currentOnt();
    var d = currentDevice();
    var ssid = ont.ssid || d.ssid_display || '';
    var wan = ont.wan_type || '';
    var h = '<div class="ont-sec-title">第 2 步：在新设备上填写</div>'
      + '<div class="ont-kv">'
      + '<div class="ont-k">WAN 类型</div><div class="ont-v">' + esc(wan || '未获取；在新设备上按宽带类型选择') + '</div>'
      + '<div class="ont-k">PPPoE 账号</div><div class="ont-v">向运营商索取，或查办理回执；本工具不读取、不保存。</div>'
      + '<div class="ont-k">WiFi 名称</div><div class="ont-v">'
      + (ssid ? ('当前（打码）：' + esc(ssid) + '；完整名称在光猫管理页查看。') : '未获取；自己定一个新的。')
      + '</div>'
      + '<div class="ont-k">WiFi 密码</div><div class="ont-v">自己定；本工具不读取、不保存。</div>'
      + '</div>'
      + '<div class="ont-actions">'
      + '<button type="button" class="ont-btn" onclick="window.ontWizardStep && window.ontWizardStep(1)">上一步</button>'
      + '<button type="button" class="ont-btn" onclick="window.ontWizardStep && window.ontWizardStep(3)">下一步</button>'
      + '</div>';
    return h;
  }

  function renderWizardStep3() {
    var d = currentDevice();
    var ip = (state.current && state.current.ip) || d.ip || '';
    var ck = loadChecklist(ip);
    var h = '<div class="ont-sec-title">第 3 步：迁移后核对</div>'
      + '<div class="ont-note">勾选状态只存在本机浏览器；下面这些项目本工具不会自动代填。</div>';
    MIGRATION_ITEMS.forEach(function (it) {
      h += '<label class="ont-check ont-wiz-check"><input type="checkbox" '
        + (ck[it[0]] ? 'checked' : '')
        + ' onchange="window.ontChecklistToggle && window.ontChecklistToggle(\''
        + esc(it[0]) + '\', this.checked)"> <span>' + esc(it[1]) + '</span></label>';
    });
    h += '<div class="ont-actions">'
      + '<button type="button" class="ont-btn" onclick="window.ontWizardStep && window.ontWizardStep(2)">上一步</button>'
      + '<button type="button" class="ont-btn primary" onclick="window.ontExportChecklist && window.ontExportChecklist()">导出迁移清单.txt</button>'
      + '<button type="button" class="ont-btn" onclick="window.ontClose && window.ontClose()">完成</button>'
      + '</div>';
    return h;
  }

  function renderWizard() {
    ensurePop();
    setFootActions('');
    var d = currentDevice();
    var vendor = d.vendor || d.name || '';
    var step = state.wizardStep || 1;
    setTitle('迁移向导' + (vendor ? ' · ' + vendor : ''));
    setFoot('清单只保存在本机浏览器；不读取宽带账号/WiFi 密码。');
    var html = wizardStepsHtml(step);
    if (step === 1) html += renderWizardStep1();
    else if (step === 2) html += renderWizardStep2();
    else html += renderWizardStep3();
    state.body.innerHTML = html;
    placePop(state.anchor);
  }

  window.ontMigration = function () {
    if (!state.current) return;
    state.wizardStep = 1;
    renderWizard();
  };

  window.ontWizardStep = function (n) {
    var step = parseInt(n, 10) || 1;
    state.wizardStep = Math.max(1, Math.min(3, step));
    renderWizard();
  };

  window.ontChecklistToggle = function (key, checked) {
    var ip = (state.current && state.current.ip) || '';
    if (!ip) return;
    var ck = loadChecklist(ip);
    ck[key] = !!checked;
    saveChecklist(ip, ck);
  };

  window.ontExportChecklist = function () {
    var d = currentDevice();
    var ip = (state.current && state.current.ip) || d.ip || '';
    var ck = loadChecklist(ip);
    var ont = currentOnt();
    var lines = [
      '光猫迁移核对清单',
      '设备: ' + ip,
      '生成时间: ' + new Date().toLocaleString(),
      'WAN 类型: ' + (ont.wan_type || '未获取'),
      'WiFi 名称（打码）: ' + (ont.ssid || d.ssid_display || '未获取'),
      '',
      '核对项:'
    ];
    MIGRATION_ITEMS.forEach(function (it) {
      lines.push((ck[it[0]] ? '[x] ' : '[ ] ') + it[1]);
    });
    lines.push('', '说明：本清单不含宽带账号、宽带密码、WiFi 密码或任何凭据。');
    var blob = new Blob([lines.join('\r\n')], { type: 'text/plain;charset=utf-8' });
    downloadBlob(blob, '迁移清单_' + String(ip || 'device').replace(/[^0-9A-Za-z_.-]/g, '_') + '.txt');
  };

  function currentQuery(force) {
    var c = state.current || {};
    var q = '/net_diag/ont/info?ip=' + encodeURIComponent(c.ip || '')
      + '&mac=' + encodeURIComponent(c.mac || '')
      + '&manual=' + (c.manual ? '1' : '0');
    if (force) q += '&force=1';
    return q;
  }

  window.ontLoadInfo = function (force) {
    if (!state.current) return;
    var seq = ++state.reqSeq;
    renderLoading();
    fetch(currentQuery(force), {
      headers: { 'Accept': 'application/json', 'X-JM-ONT': '1' },
      credentials: 'same-origin'
    }).then(function (r) {
      return r.json().then(function (d) { return { status: r.status, data: d }; });
    }).then(function (res) {
      if (seq !== state.reqSeq) return;
      var d = res.data || {};
      if (res.status >= 400 || d.ok === false) {
        var msg = d.msg || '读取失败。';
        if (res.status === 403 && d.code === 'ont_forbidden') msg = '访客只能看设备列表，不能读取光猫信息。';
        if (res.status === 502) msg = '光猫没有在限定时间内响应。可能管理页关闭、IP 变了，或者被防火墙拦了。';
        if (res.status === 429) msg = '请求太快了，等几秒再试。';
        renderError(msg, d.code || ('HTTP ' + res.status));
        return;
      }
      state.current.device = d.device || state.current.device;
      renderInfo(d);
    }).catch(function () {
      if (seq !== state.reqSeq) return;
      renderError('读取失败：请求没有完成。设备列表和其他功能不受影响。', 'network');
    });
  };

  function openAt(ip, mac, manual, anchor) {
    if (!ip || state.settings.enabled === false) return;
    state.anchor = anchor || null;
    state.wizardStep = 0;
    state.lastExport = null;
    var d = findDevice(ip, mac);
    state.current = { ip: ip, mac: mac || '', manual: !!manual || !!(d && d.manual), device: d };
    ensurePop();
    setTitle(d && (d.vendor || d.name) ? ('光猫功能 · ' + (d.vendor || d.name)) : '光猫功能');
    setFoot('只读模式，不会修改光猫设置。');
    renderLoading();
    try { state.pop.querySelector('#ontPopClose').focus(); } catch (e) {}
    window.ontLoadInfo(false);
  }

  window.ontOpen = function (ip, mac, manual) {
    openAt(ip, mac, manual, state.anchor);
  };

  window.ontClose = function () {
    if (!state.pop) return;
    state.reqSeq++;
    state.pop.style.display = 'none';
    state.current = null;
    var needRefresh = state.pendingListRefresh;
    state.pendingListRefresh = false;
    var a = state.anchor;
    state.anchor = null;
    try {
      if (a && a.isConnected && a.focus) a.focus();
    } catch (e) {}
    if (needRefresh) {
      var data = window._lastLanData || { devices: [], offline_devices: [], ont_enabled: true, can_ont: true };
      if (window.renderLanDevices) {
        try { window.renderLanDevices(data); } catch (e) {}
      }
    }
  };

  function refreshDeviceFromServer(ip, mac, done) {
    fetch('/net_diag/ont/device?ip=' + encodeURIComponent(ip || '')
      + '&mac=' + encodeURIComponent(mac || ''), {
      headers: { 'Accept': 'application/json', 'X-JM-ONT': '1' },
      credentials: 'same-origin'
    }).then(function (r) { return r.json(); }).then(function (res) {
      if (res && res.ok === true && res.device) {
        var dev = findDevice(ip, mac);
        if (dev) {
          Object.keys(res.device).forEach(function (k) { dev[k] = res.device[k]; });
        }
      }
    }).catch(function () {}).then(done);
  }

  window.ontMark = function (type) {
    var c = state.current;
    if (!c) return;
    fetch('/net_diag/ont/mark', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'Accept': 'application/json', 'X-JM-ONT': '1' },
      credentials: 'same-origin',
      body: JSON.stringify({ ip: c.ip, mac: c.mac || '', type: type })
    }).then(function (r) { return r.json(); }).then(function (d) {
      if (!d || d.ok !== true) {
        showToast((d && d.msg) || '保存失败');
        return;
      }
      var finish = function () {
        window.ontClose();
        var data = window._lastLanData || { devices: [], offline_devices: [], ont_enabled: true, can_ont: true };
        if (window.renderLanDevices) {
          try { window.renderLanDevices(data); } catch (e) {}
        }
      };
      if (type === 'auto') {
        var dev0 = c.device || findDevice(c.ip, c.mac);
        if (dev0) dev0.type_override = null;
        state.pendingListRefresh = false;
        showToast('已恢复自动识别');
        refreshDeviceFromServer(c.ip, c.mac, finish);
        return;
      }
      var dev = c.device || findDevice(c.ip, c.mac);
      if (dev) {
        if (type === 'ont') {
          dev.device_type = 'ont'; dev.confidence = 'high'; dev.type_confidence = 'high';
          dev.type_override = 'ont';
          dev.type_evidence = (dev.type_evidence || []).concat(['user.mark']);
        } else if (type === 'router') {
          dev.device_type = 'router'; dev.confidence = 'high'; dev.type_confidence = 'high';
          dev.type_override = 'router';
        }
      }
      if (type === 'router') {
        // 弹窗先不关，给用户一个“恢复自动识别”的入口；列表等关闭后再隐藏“功能”。
        showToast('已标记为不是光猫');
        state.pendingListRefresh = true;
        refreshDeviceFromServer(c.ip, c.mac, function () {
          if (window.ontLoadInfo) window.ontLoadInfo(false);
        });
        return;
      }
      showToast('已标记为光猫');
      finish();
    }).catch(function () {
      showToast('保存失败：请求没有完成');
    });
  };

  window.ontManualRemove = function (ip) {
    var list = manualList().filter(function (x) { return x.ip !== ip; });
    saveManualList(list);
    showToast('已移除手动添加');
    window.ontClose();
    var data = window._lastLanData || { devices: [], offline_devices: [], ont_enabled: true, can_ont: true };
    if (window.renderLanDevices) {
      try { window.renderLanDevices(data); } catch (e) {}
    }
  };

  function renderManualForm() {
    setFootActions('');
    var html = '<div class="ont-manual-form">'
      + '<div class="ont-note">桥接光猫可能不在当前网段，自动扫描看不到。只添加你自己的设备。</div>'
      + '<label for="ontManualIp">管理 IP</label>'
      + '<input id="ontManualIp" type="text" inputmode="decimal" placeholder="例如 192.168.1.1" autocomplete="off">'
      + '<label for="ontManualMac">MAC（可选）</label>'
      + '<input id="ontManualMac" type="text" placeholder="例如 aa:bb:cc:dd:ee:ff" autocomplete="off">'
      + '<label class="ont-check"><input id="ontManualConfirm" type="checkbox">'
      + '<span>我确认这是我本人的设备，只在这台设备上使用只读功能。</span></label>'
      + '<div id="ontManualErr" class="ont-err"></div>'
      + '<div class="ont-actions"><button type="button" class="ont-btn primary" id="ontManualSave">保存</button></div>'
      + '<div class="ont-note" style="margin-top:8px">手动设备不参与 10 秒轮询，只在点开时读取一次。</div>'
      + '</div>';
    state.body.innerHTML = html;
    var ipEl = state.body.querySelector('#ontManualIp');
    var macEl = state.body.querySelector('#ontManualMac');
    var okEl = state.body.querySelector('#ontManualConfirm');
    var errEl = state.body.querySelector('#ontManualErr');
    state.body.querySelector('#ontManualSave').addEventListener('click', function () {
      var ip = (ipEl.value || '').trim();
      var mac = (macEl.value || '').trim().toLowerCase().replace(/-/g, ':');
      if (!/^\d{1,3}(\.\d{1,3}){3}$/.test(ip) || ip.split('.').some(function (x) { return Number(x) > 255; })) {
        errEl.textContent = '请输入正确的 IPv4 地址。';
        return;
      }
      if (!isPrivateIPv4(ip)) {
        errEl.textContent = '只支持 10./172.16-31./192.168. 开头的内网地址。';
        return;
      }
      if (mac && !/^([0-9a-f]{2}:){5}[0-9a-f]{2}$/.test(mac)) {
        errEl.textContent = 'MAC 格式不对，留空也可以。';
        return;
      }
      if (!okEl.checked) {
        errEl.textContent = '请先勾选“我确认这是我本人的设备”。';
        return;
      }
      var list = manualList().filter(function (x) { return x.ip !== ip; });
      list.push({ ip: ip, mac: mac, ts: Date.now() });
      if (!saveManualList(list)) {
        errEl.textContent = '浏览器不允许保存本地数据。';
        return;
      }
      showToast('已添加手动光猫');
      window.ontClose();
      var data = window._lastLanData || { devices: [], offline_devices: [], ont_enabled: true, can_ont: true };
      if (window.renderLanDevices) {
        try { window.renderLanDevices(data); } catch (e) {}
      }
    });
    try { ipEl.focus(); } catch (e) {}
  }

  window.ontManualAdd = function () {
    state.current = null;
    state.anchor = null;
    ensurePop();
    setTitle('手动添加光猫');
    setFoot('只保存 IP/MAC 到本机浏览器，不写入光猫。');
    renderManualForm();
    placePop(null);
    try { state.pop.querySelector('#ontPopClose').focus(); } catch (e) {}
  };

  function renderSettings() {
    var on = !!state.settings.probe_gateway;
    var a = document.getElementById('ont-probe-btn-on');
    var b = document.getElementById('ont-probe-btn-off');
    if (a) a.className = 'proxy-btn' + (on ? ' active-on' : '');
    if (b) b.className = 'proxy-btn' + (on ? '' : ' active-off');
    var s = !!state.settings.show_suspect;
    var c = document.getElementById('ont-suspect-btn-on');
    var d = document.getElementById('ont-suspect-btn-off');
    if (c) c.className = 'proxy-btn' + (s ? ' active-on' : '');
    if (d) d.className = 'proxy-btn' + (s ? '' : ' active-off');
  }

  window.ontSetSetting = function (key, val) {
    var body = {};
    body[key] = !!val;
    fetch('/net_diag/ont/settings', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'Accept': 'application/json', 'X-JM-ONT': '1' },
      credentials: 'same-origin',
      body: JSON.stringify(body)
    }).then(function (r) { return r.json(); }).then(function (d) {
      if (!d || d.ok !== true) {
        showToast((d && d.msg) || '保存设置失败');
        return;
      }
      state.settings.probe_gateway = !!d.probe_gateway;
      state.settings.show_suspect = !!d.show_suspect;
      state.settings.enabled = d.enabled !== false;
      window._ontSettings = state.settings;
      renderSettings();
      showToast('设置已保存');
      if (window._lastLanData && window.renderLanDevices) {
        try { window.renderLanDevices(window._lastLanData); } catch (e) {}
      }
    }).catch(function () {
      showToast('保存设置失败：请求没有完成');
    });
  };

  function loadSettings() {
    fetch('/net_diag/ont/settings', {
      headers: { 'Accept': 'application/json' },
      credentials: 'same-origin'
    }).then(function (r) { return r.json(); }).then(function (d) {
      if (!d || d.ok !== true) return;
      state.settings.probe_gateway = !!d.probe_gateway;
      state.settings.show_suspect = !!d.show_suspect;
      state.settings.enabled = d.enabled !== false;
      window._ontSettings = state.settings;
      renderSettings();
    }).catch(function () {});
  }

  var insidePopoverClick = false;
  // 捕获阶段先判断点击发生时是否在浮层内；按钮的 onclick 可能先重绘，
  // 到冒泡阶段 target 已经脱离 DOM，contains() 会误判成“点了外面”。
  document.addEventListener('click', function (e) {
    try {
      insidePopoverClick = !!(state.pop && state.pop.style.display !== 'none'
        && state.pop.contains(e.target));
    } catch (err) {
      insidePopoverClick = false;
    }
  }, true);

  document.addEventListener('click', function (e) {
    var t = e.target;
    if (!t || !t.closest) return;
    var btn = t.closest('.ont-func');
    if (btn) {
      e.preventDefault();
      e.stopPropagation();
      openAt(btn.getAttribute('data-ont-ip'), btn.getAttribute('data-ont-mac'),
        btn.getAttribute('data-ont-manual') === '1', btn);
      return;
    }
    if (t.closest('#ontManualAddBtn')) return;
    if (t.closest('a[download], [data-ont-download]')) return;
    if (!insidePopoverClick && state.pop && state.pop.style.display !== 'none'
        && !state.pop.contains(t)) {
      window.ontClose();
    }
    insidePopoverClick = false;
  });

  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && state.pop && state.pop.style.display !== 'none') {
      e.preventDefault();
      window.ontClose();
      return;
    }
    var t = e.target;
    if (!t || !t.closest) return;
    var btn = t.closest('.ont-func');
    if (btn && (e.key === 'Enter' || e.key === ' ')) {
      e.preventDefault();
      openAt(btn.getAttribute('data-ont-ip'), btn.getAttribute('data-ont-mac'),
        btn.getAttribute('data-ont-manual') === '1', btn);
    }
  });

  window.addEventListener('resize', function () {
    if (state.pop && state.pop.style.display !== 'none') placePop(state.anchor);
  });

  function init() {
    if (document.body.classList.contains('jm-guest')) return;
    if (document.getElementById('ont-probe-btn-on') || document.getElementById('ont-suspect-btn-on')) {
      renderSettings();
      loadSettings();
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
