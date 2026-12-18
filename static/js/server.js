/* 服务器板块 · 前端（2026-10-21，移植自 JM服务器面板 static/app.js） */
(function () {
    'use strict';

    var API = '/apps/server/api';
    var $ = function (s) { return document.querySelector(s); };
    var $$ = function (s) { return Array.prototype.slice.call(document.querySelectorAll(s)); };
    var LS = { sid: 'jm_server_sid', poll: 'jm_server_poll', cmd: 'jm_server_cmds' };
    var PREVIEW_MODE = false;
    try { PREVIEW_MODE = new URLSearchParams(location.search).get('preview') === '1'; } catch (e) {}
    var PREVIEW_POLL_MS = 5000;
    try {
        var _qp = parseInt(new URLSearchParams(location.search).get('poll'), 10);
        if (isFinite(_qp)) PREVIEW_POLL_MS = Math.max(2000, Math.min(60000, _qp));
    } catch (e) {}
    window.__jmPreviewOccluded = !!window.__jmPreviewOccluded;

    var S = {
        servers: [],
        sid: null,
        pollMs: 3000,
        timer: null,
        page: 'overview',
        hist: [],
        lastStats: null,
        meta: null,
        edit: null,
  keyManaged: false,
        dir: '/root',
        lastNet: null,
        banTs: 0,
        pc: 0,
        logBusy: false,
        miniBusy: false,
        unlocked: false,
        srvDown: false,
        usersMonth: null,
        usersCurrentMonth: null,
        usersPrevMonth: null,
        usersData: null,
        usersBusy: false,
        usersSeq: 0
    };

    function esc(s) {
        return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
            return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
        });
    }

    function fmtB(n) {
        n = Number(n) || 0;
        var u = ['B', 'KB', 'MB', 'GB', 'TB'], i = 0;
        while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
        return n.toFixed(i ? 2 : 0) + ' ' + u[i];
    }

    function fmtDur(s) {
        s = Number(s) || 0;
        var d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60);
        return (d ? d + ' 天 ' : '') + (h ? h + ' 小时 ' : '') + m + ' 分钟';
    }

    function fmtDate(t) {
        if (!t) return '—';
        try {
            var n = Number(t);
            var d = (String(t).trim() !== '' && !isNaN(n)) ? new Date(n * 1000) : new Date(t);
            if (isNaN(d.getTime())) return '—';
            return d.toLocaleString('zh-CN', { hour12: false });
        } catch (e) { return '—'; }
    }

    var toastTimer = null;
    function toast(msg, bad) {
        var t = $('#srvToast');
        t.textContent = msg;
        t.className = 'srv-toast show' + (bad ? ' err' : '');
        clearTimeout(toastTimer);
        toastTimer = setTimeout(function () { t.className = 'srv-toast'; }, 2800);
    }

    function setConn(ok, host) {
        var b = $('#connBadge');
        b.textContent = ok ? '已连接' : '连接失败';
        b.className = 'srv-badge ' + (ok ? 'ok' : 'off');
        if (host) $('#hostPill').textContent = host;
    }

    /* ---------- 心跳（VPS 掉线检测，数据来自 server_health.js） ---------- */
    var healthRows = [];
    function ensureHealthBadge() {
        if ($('#healthBadge')) return;
        var tools = document.querySelector('.srv-head-tools');
        if (!tools) return;
        var b = document.createElement('span');
        b.className = 'srv-badge';
        b.id = 'healthBadge';
        b.textContent = '心跳 —';
        b.title = '每 30 秒判断一次；点这里立刻检测当前服务器';
        b.style.cursor = 'pointer';
        b.addEventListener('click', function () {
            if (!S.sid) { toast('先选一台服务器', true); return; }
            b.textContent = '检测中…';
            b.className = 'srv-badge';
            apiPost('/health/check', { id: S.sid }).then(function (r) {
                if (!r || r.ok === false) throw new Error((r && r.error) || '提交失败');
                toast(r.busy ? '这台服务器正在检测，稍等结果' : '已提交检测，最多 15 秒出结果');
                setTimeout(function () { if (window.JMSrvHealth) window.JMSrvHealth.refresh(); }, 2000);
                setTimeout(function () { if (window.JMSrvHealth) window.JMSrvHealth.refresh(); }, 9000);
            }).catch(function (e) {
                toast('检测失败：' + e.message, true);
            });
        });
        tools.appendChild(b);
    }

    function renderHealthBadge(rows) {
        healthRows = rows || healthRows;
        var b = $('#healthBadge');
        if (!b) return;
        var sv = null;
        for (var i = 0; i < healthRows.length; i++) {
            if (healthRows[i].id === S.sid) { sv = healthRows[i]; break; }
        }
        if (!sv) {
            b.textContent = '心跳 —';
            b.className = 'srv-badge';
            b.title = '这台服务器还没有心跳记录';
            if (S.srvDown) { S.srvDown = false; restartTimer(); }
            return;
        }
        if (sv.down) {
            b.textContent = '心跳 异常';
            b.className = 'srv-badge off';
        } else if (Number(sv.fail_count) > 0) {
            b.textContent = '心跳 失败 ' + sv.fail_count + ' 次';
            b.className = 'srv-badge off';
        } else {
            b.textContent = '心跳 正常';
            b.className = 'srv-badge ok';
        }
        b.title = '最近检测：' + (sv.last_check ? new Date(sv.last_check * 1000).toLocaleString('zh-CN', { hour12: false }) : '—') +
            ' · 原因：' + (sv.note || '—') + (sv.deep ? ' · ' + sv.deep : '');
        // 【20261124】掉线时停掉会走 SSH 的轮询，恢复后自动接回来
        var wasDown = S.srvDown;
        S.srvDown = !!sv.down;
        if (wasDown !== S.srvDown) {
            if (S.srvDown) {
                setConn(false);
                if ($('#lastTs')) $('#lastTs').textContent = '服务器不可达，已暂停 SSH 轮询';
                if (S.timer) { clearInterval(S.timer); S.timer = null; }
            } else {
                restartTimer();
                setTimeout(poll, 300);
            }
        }
    }

    function showLock(msg) {
        S.unlocked = false;
        $('#srvLock').classList.add('show');
        if (msg) $('#srvLockMsg').textContent = msg;
        setConn(false);
    }

    function hideLock() {
        S.unlocked = true;
        $('#srvLock').classList.remove('show');
    }

    function needAuth() {
        showLock('登录已经过期，请再输一次工具箱密码。');
    }

    async function fetchJSON(url, opt) {
        var r = await fetch(url, opt || {});
        if (r.status === 401) {
            needAuth();
            throw new Error('需要密码验证');
        }
        var j;
        try { j = await r.json(); } catch (e) { throw new Error('返回的不是 JSON（HTTP ' + r.status + '）'); }
        if (!r.ok && j && j.msg && j.code === 'auth_required') {
            needAuth();
            throw new Error(j.msg);
        }
        return j;
    }

    function apiGet(path) { return fetchJSON(API + path); }

    function apiPost(path, body) {
        return fetchJSON(API + path, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-JM-Panel': '1' },
            body: JSON.stringify(body || {})
        });
    }

    /* ---------- 鉴权 ---------- */
    async function checkAuth() {
        try {
            var r = await fetch('/transfer/password_status', { cache: 'no-store' });
            var j = await r.json();
            if (j.verified) {
                hideLock();
                start();
            } else {
                showLock(j.password_set ? '这个页面和主工具箱共用同一个会话密码。'
                    : '服务端还没有设置会话密码。请在本机打开工具箱首页，先完成密码初始化。');
            }
        } catch (e) {
            showLock('连不上工具箱服务：' + e.message);
        }
    }

    async function verifyPassword() {
        var pwd = $('#srvLockInput').value;
        if (!pwd) { $('#srvLockInput').focus(); return; }
        var fd = new FormData();
        fd.append('password', pwd);
        try {
            var r = await fetch('/transfer/verify', { method: 'POST', body: fd });
            var j = await r.json();
            if (r.ok && j.ok) {
                $('#srvLockInput').value = '';
                hideLock();
                start();
            } else {
                $('#srvLockMsg').textContent = j.msg || '密码不正确';
            }
        } catch (e) {
            $('#srvLockMsg').textContent = '验证失败：' + e.message;
        }
    }

    /* ---------- 导航 ---------- */
    function goPage(page) {
        S.page = page;
        if (page === "proxy") {
            var pf = document.getElementById("proxyFrame");
            if (pf && pf.getAttribute("src") !== "/apps/proxy/?embed=1") pf.setAttribute("src", "/apps/proxy/?embed=1");
        }
        $$('.srv-tab').forEach(function (b) { b.classList.toggle('active', b.dataset.page === page); });
        $$('.srv-page').forEach(function (p) { p.classList.remove('active'); });
        var el = $('#page-' + page);
        if (el) el.classList.add('active');
        if (page === 'logs') loadLogs(false);
        if (page === 'bans') loadBans(false);
        if (page === 'sub') loadSub();
        if (page === 'services') renderServices();
        if (page === 'servers') renderServers();
        if (page === 'users') loadUsers(false);
        if (page === 'overview') { renderOverview(S.lastStats); loadMiniLog(); }
    }

    $$('.srv-tab').forEach(function (b) {
        b.addEventListener('click', function () { goPage(b.dataset.page); });
    });

    /* ---------- 元信息 ---------- */
    async function loadMeta() {
        if (S.meta) return;
        var m = await apiGet('/meta');
        if (!m.ok) throw new Error(m.error || '读取面板信息失败');
        S.meta = m;
        $('#srvVer').textContent = m.version + (m.paramiko ? ' · paramiko ' + m.paramiko_version : ' · 缺 paramiko');
        $('#knownPaths').innerHTML = (m.known_paths || []).map(function (p) {
            return '<a data-path="' + esc(p[1]) + '"><span>' + esc(p[0]) + '</span><span class="dim">' + esc(p[1]) + '</span></a>';
        }).join('');
        $$('#knownPaths a').forEach(function (a) {
            a.addEventListener('click', function () {
                $('#filePath').value = a.dataset.path;
                loadFile();
            });
        });
        $('#dirSel').innerHTML = (m.known_dirs || []).map(function (d) {
            return '<option>' + esc(d) + '</option>';
        }).join('');
        $('#logSrc').innerHTML = (m.log_sources || []).map(function (d) {
            return '<option>' + esc(d) + '</option>';
        }).join('');
        if (!m.paramiko) toast('工具箱的 Python 缺少 paramiko，SSH 功能不可用', true);
    }

    /* ---------- 服务器选择 ---------- */
    async function loadServers() {
        var d = await apiGet('/servers');
        if (!d.ok) throw new Error(d.error || '读取服务器清单失败');
        S.servers = d.servers || [];
        var want = localStorage.getItem(LS.sid);
        S.sid = (want && S.servers.some(function (s) { return s.id === want; }))
            ? want : (S.servers[0] ? S.servers[0].id : null);
        var sel = $('#serverSel');
        sel.innerHTML = S.servers.map(function (s) {
            return '<option value="' + esc(s.id) + '">' + esc(s.name || s.host) + '</option>';
        }).join('') || '<option value="">无服务器</option>';
        if (S.sid) sel.value = S.sid;
    }

    $('#serverSel').addEventListener('change', function (e) {
        S.sid = e.target.value;
        localStorage.setItem(LS.sid, S.sid);
        S.hist = [];
        S.lastStats = null;
        S.lastNet = null;
        S.usersMonth = null;
        S.usersCurrentMonth = null;
        S.usersPrevMonth = null;
        S.usersData = null;
        renderHealthBadge();
        if (window.JMVpsDiag) window.JMVpsDiag.setServer(S.sid);
        if (S.page === 'users') loadUsers(false);
        poll();
    });

    $('#pollSel').addEventListener('change', function (e) {
        if (PREVIEW_MODE) return;
        S.pollMs = parseInt(e.target.value, 10) || 0;
        localStorage.setItem(LS.poll, String(S.pollMs));
        restartTimer();
    });

    $('#btnRefresh').addEventListener('click', function () {
        // 手动刷新：down 时也让后端用 60 秒退化窗口判断这次要不要真连
        poll({ manual: true });
    });

    function restartTimer() {
        if (S.timer) { clearInterval(S.timer); S.timer = null; }
        // 【20261124】down 时完全停掉 stats 轮询；恢复后 subscribe 会再调 restartTimer
        if (S.srvDown) return;
        if (S.pollMs > 0) S.timer = setInterval(poll, S.pollMs);
    }

    /* ---------- 轮询 ---------- */
    function panelVisible() {
        if (window.__jmPanelVisible === false) return false;
        /* 首页预览 iframe 的父页面 overlay 是 hidden，不能套用正常面板的可见性判断。
           预览实例只认自己的 document.hidden，并按 30 秒低频轮询。 */
        if (PREVIEW_MODE) return !document.hidden && !window.__jmPreviewOccluded;
        try {
            var p = window.parent;
            if (p && p !== window && p.document) {
                var ov = p.document.getElementById('jmAppOverlay');
                if (ov) return !ov.classList.contains('hidden');
            }
        } catch (e) {}
        return !document.hidden;
    }
    function setPanelVisible(visible) {
        window.__jmPanelVisible = !!visible;
        if (visible) {
            if (!S.timer) restartTimer();
            poll();
        } else if (S.timer) {
            clearInterval(S.timer);
            S.timer = null;
        }
    }
    window.addEventListener('message', function (e) {
        if (e.origin !== location.origin || !e.data) return;
        var d = e.data;
        if (typeof d === 'string') {
            try { d = JSON.parse(d); } catch (err) { return; }
        }
        if (PREVIEW_MODE && d.type === 'jm-preview-poll') {
            var ms = parseInt(d.ms, 10);
            if (isFinite(ms)) {
                ms = Math.max(2000, Math.min(60000, ms));
                PREVIEW_POLL_MS = ms;
                S.pollMs = ms;
                var ps = $('#pollSel');
                if (ps) ps.value = String(ms);
                if (S.timer) { clearInterval(S.timer); S.timer = null; }
                if (!window.__jmPreviewOccluded && !document.hidden) {
                    poll();
                    restartTimer();
                }
            }
            return;
        }
        if (PREVIEW_MODE && d.type === 'jm-occluded') {
            window.__jmPreviewOccluded = !!d.value;
            if (window.__jmPreviewOccluded) {
                if (S.timer) { clearInterval(S.timer); S.timer = null; }
            } else if (!document.hidden) {
                setPanelVisible(true);
            }
            return;
        }
        if (PREVIEW_MODE) return;
        if (d.type !== 'jm-panel-visible') return;
        setPanelVisible(!!d.visible);
    });
    document.addEventListener('visibilitychange', function () {
        if (document.hidden) {
            if (S.timer) { clearInterval(S.timer); S.timer = null; }
        } else if (panelVisible()) {
            setPanelVisible(true);
        }
    });

    async function poll(opts) {
        if (!S.unlocked || !panelVisible()) return;
        var manual = !!(opts && opts.manual);
        // 【20261124】自动轮询在掉线时停掉；用户点刷新仍走一次普通请求，
        // 由后端 60 秒退化窗口决定这次是真连还是直接回缓存。
        if (S.srvDown && !manual) {
            setConn(false);
            if ($('#lastTs')) $('#lastTs').textContent = '服务器不可达，已暂停 SSH 轮询';
            return;
        }
        window.__jmServerPollCount = (window.__jmServerPollCount || 0) + 1;
        if (!S.sid) { setConn(false); return; }
        try {
            if (manual && $('#lastTs')) $('#lastTs').textContent = '检测中…';
            var st = await apiGet('/stats?id=' + encodeURIComponent(S.sid));
            if (st && st.busy) {
                if (manual) toast(st.error || '正在检测中，请稍候');
                return;
            }
            if (st.ok === false) {
                if (st.cached) {
                    setConn(false);
                    if ($('#lastTs')) $('#lastTs').textContent = st.error || '服务器不可达';
                    if (manual) toast(st.error || '服务器不可达', true);
                    return;
                }
                throw new Error(st.error || 'stats error');
            }
            S.lastStats = st;
            setConn(true, st.host);
            var wasDown = S.srvDown;
            S.srvDown = false;
            if (wasDown) restartTimer();
            $('#lastTs').textContent = new Date().toLocaleTimeString('zh-CN', { hour12: false });
            if (window.JMSrvHealth) window.JMSrvHealth.refresh();
            pushHist(st);
            renderOverview(st);
            if (S.page === 'services') renderServices();
            if (S.page === 'logs' && $('#logAuto').checked) loadLogs(true);
            if (S.page === 'bans' && (Date.now() - S.banTs) > 15000) loadBans(true);
            if (S.page === 'overview') {
                S.pc = (S.pc || 0) + 1;
                if (S.pc % 3 === 1) loadMiniLog();
            }
        } catch (e) {
            setConn(false);
            if (manual) toast('刷新失败：' + e.message, true);
        }
    }

    async function loadMiniLog() {
        if (S.miniBusy || !S.sid) return;
        S.miniBusy = true;
        try {
            var r = await apiGet('/logs?id=' + encodeURIComponent(S.sid) + '&src=sing-box&lines=8');
            $('#miniLog').textContent = r.ok ? (r.text || '(空)') : ('读取失败：' + (r.error || ''));
        } catch (e) {
            $('#miniLog').textContent = '读取失败：' + e.message;
        } finally {
            S.miniBusy = false;
        }
    }

    function pushHist(st) {
        var l = parseFloat(String(st.load || '0').split(' ')[0]) || 0;
        var mp = st.mem && st.mem.total_mb ? st.mem.used_mb / st.mem.total_mb * 100 : 0;
        S.hist.push({ l: l, m: mp });
        if (S.hist.length > 60) S.hist.shift();
    }

    /* ---------- 概览 ---------- */
    function card(k, v, s, extra) {
        return '<div class="srv-card"><div class="k">' + k + '</div><div class="v">' + v + '</div>'
            + (s ? '<div class="s">' + s + '</div>' : '') + (extra || '') + '</div>';
    }

    function bar(pct) {
        var c = pct > 85 ? 'bad' : (pct > 70 ? 'warn' : '');
        return '<div class="srv-bar ' + c + '"><i style="width:' + Math.min(100, pct).toFixed(1) + '%"></i></div>';
    }

    function renderOverview(st) {
        if (!st) return;
        var mem = st.mem || {}, disk = st.disk || {}, net = st.net || {}, sub = st.sub || {}, f2b = st.f2b || {};
        var memPct = mem.total_mb ? mem.used_mb / mem.total_mb * 100 : 0;
        var rate = '网卡 ' + (net.iface || '—');
        if (S.lastNet) {
            var dt = (st.ts - S.lastNet.ts) || 1;
            var drx = (net.rx_bytes || 0) - S.lastNet.rx_bytes;
            var dtx = (net.tx_bytes || 0) - S.lastNet.tx_bytes;
            rate = '↓ ' + fmtB(drx / dt) + '/s · ↑ ' + fmtB(dtx / dt) + '/s';
        }
        S.lastNet = { rx_bytes: net.rx_bytes || 0, tx_bytes: net.tx_bytes || 0, ts: st.ts };

        var used = Number(sub.used != null ? sub.used : (Number(sub.up_bytes || 0) + Number(sub.down_bytes || 0)));
        var total = Number(sub.total != null ? sub.total : sub.total_bytes) || 1;
        var usedPct = used / total * 100;

        $('#cards').innerHTML = [
            card('负载 1/5/15', esc(st.load), 'CPU ' + esc(st.cpu_count) + ' 核 · 已运行 ' + fmtDur(st.uptime_s)),
            card('内存', fmtB((mem.used_mb || 0) * 1048576), '可用 ' + esc(mem.avail_mb) + ' MB / 共 ' + esc(mem.total_mb) + ' MB', bar(memPct)),
            card('磁盘', esc(disk.pct) + '%', '已用 ' + esc(disk.used_mb) + ' MB / 共 ' + (Number(disk.total_mb || 0) / 1024).toFixed(1) + ' GB', bar(Number(disk.pct) || 0)),
            card('网络累计', '↓ ' + fmtB(net.rx_bytes) + '　↑ ' + fmtB(net.tx_bytes), rate),
            card('订阅流量', fmtB(used) + ' / ' + fmtB(total), usedPct.toFixed(2) + '% 已用 · 到期 ' + fmtDate(sub.expire), bar(usedPct)),
            card('当前连接', (sub.conns != null ? esc(sub.conns) : '—'), 'SSH 会话 ' + esc(st.ssh_sessions) + ' · 客户端 IP ' + (sub.ip_count != null ? esc(sub.ip_count) : '—') + ' 个'),
            card('当前封禁', esc(f2b.unique_banned), 'sshd ' + esc(f2b.sshd) + ' · 唯一 ' + esc(f2b.unique_banned) + ' · 密钥登录，fail2ban 不适用'),
            card('监听端口', esc(st.listeners || '—'), '22 / 443 / 2096 常态')
        ].join('');

        var svc = st.services || {};
        $('#svcChips').innerHTML = Object.keys(svc).map(function (k) {
            return '<span class="srv-chip ' + (svc[k] === 'active' ? 'ok' : 'no') + '">' + esc(k) + ' · ' + esc(svc[k]) + '</span>';
        }).join('');
        $('#ports').innerHTML = String(st.listeners || '').split(',').filter(Boolean).map(function (p) {
            return '<span class="srv-chip">:' + esc(p) + '</span>';
        }).join('');
        drawSpark();
    }

    function drawSpark() {
        var c = $('#spark');
        if (!c) return;
        var ctx = c.getContext('2d'), w = c.width, h = c.height;
        ctx.clearRect(0, 0, w, h);
        ctx.strokeStyle = '#1e2937';
        ctx.lineWidth = 1;
        for (var i = 0; i <= 4; i++) {
            var y = h * i / 4;
            ctx.beginPath();
            ctx.moveTo(0, y);
            ctx.lineTo(w, y);
            ctx.stroke();
        }
        if (S.hist.length < 2) return;
        function line(key, color, scale) {
            ctx.strokeStyle = color;
            ctx.lineWidth = 2;
            ctx.beginPath();
            S.hist.forEach(function (p, i) {
                var x = w * i / (S.hist.length - 1);
                var y = h - Math.min(1, (p[key] || 0) / scale) * h * 0.92 - 4;
                if (i) ctx.lineTo(x, y); else ctx.moveTo(x, y);
            });
            ctx.stroke();
        }
        line('m', '#22c55e', 100);
        line('l', '#9ba3ad', 1);
    }

    /* ---------- 服务 ---------- */
    function renderServices() {
        var st = S.lastStats;
        if (!st) return;
        var svc = st.services || {};
        $('#svcTable').innerHTML = Object.keys(svc).map(function (n) {
            return '<div class="srv-svc-row"><b>' + esc(n) + '</b>'
                + '<span class="srv-chip ' + (svc[n] === 'active' ? 'ok' : 'no') + '">' + esc(svc[n]) + '</span>'
                + '<span class="btns">'
                + '<button class="btn-action" data-svc="' + esc(n) + '" data-a="restart">重启</button>'
                + '<button class="btn-action" data-svc="' + esc(n) + '" data-a="reload">重载</button>'
                + '<button class="btn-action danger" data-svc="' + esc(n) + '" data-a="stop">停止</button>'
                + '</span></div>';
        }).join('');

        $$('#svcTable button').forEach(function (b) {
            b.addEventListener('click', async function () {
                var n = b.dataset.svc, a = b.dataset.a;
                if (a === 'stop' && !confirm('确定停止 ' + n + ' 吗？')) return;
                b.disabled = true;
                toast('正在执行 ' + a + ' ' + n + ' …');
                try {
                    var r = await apiPost('/service', { id: S.sid, name: n, action: a });
                    toast(r.ok ? (n + ' ' + a + ' 完成') : ('返回：' + (r.out || r.error || '')), !r.ok);
                } catch (e) {
                    toast('执行失败：' + e.message, true);
                } finally {
                    b.disabled = false;
                }
                setTimeout(poll, 1200);
            });
        });
    }

    /* ---------- 日志 ---------- */
    async function loadLogs(auto) {
        if (S.logBusy) return;
        if (auto && S.page !== 'logs') return;
        if (!S.sid) return;
        S.logBusy = true;
        try {
            var src = $('#logSrc').value, n = $('#logLines').value;
            var r = await apiGet('/logs?id=' + encodeURIComponent(S.sid)
                + '&src=' + encodeURIComponent(src) + '&lines=' + encodeURIComponent(n));
            $('#logBox').textContent = r.ok ? (r.text || '(空)') : ('读取失败：' + (r.error || ''));
        } catch (e) {
            $('#logBox').textContent = '读取失败：' + e.message;
        } finally {
            S.logBusy = false;
        }
    }

    $('#logLoad').addEventListener('click', function () { loadLogs(false); });
    $('#logSrc').addEventListener('change', function () { loadLogs(false); });

    /* ---------- 文件 ---------- */
    async function loadFile() {
        var p = $('#filePath').value.trim();
        if (!p) return;
        toast('读取中…');
        try {
            var r = await apiGet('/file?id=' + encodeURIComponent(S.sid) + '&path=' + encodeURIComponent(p));
            if (r.ok) {
                $('#fileText').value = r.content;
                $('#fileHint').textContent = r.size + ' 字节 · 修改于 ' + r.mtime + ' · 保存自动备份';
                toast('已读取');
            } else {
                $('#fileHint').textContent = '读取失败：' + (r.error || '');
                toast('读取失败', true);
            }
        } catch (e) {
            toast('读取失败：' + e.message, true);
        }
    }

    $('#fileLoad').addEventListener('click', loadFile);
    $('#filePath').addEventListener('keydown', function (e) {
        if (e.key === 'Enter') loadFile();
    });

    $('#fileSave').addEventListener('click', async function () {
        var p = $('#filePath').value.trim();
        if (!p) { toast('先填路径', true); return; }
        if (!confirm('保存到服务器：\n' + p + '\n\n会在服务器上生成 .bak-时间戳 备份')) return;
        toast('保存中…');
        try {
            var r = await apiPost('/file/save', { id: S.sid, path: p, content: $('#fileText').value });
            toast(r.ok ? ('已保存，备份 ' + (r.backup || '')) : ('保存失败：' + (r.error || '')), !r.ok);
            if (r.ok) loadFile();
        } catch (e) {
            toast('保存失败：' + e.message, true);
        }
    });

    async function loadDir(d) {
        toast('读取目录…');
        try {
            var r = await apiGet('/filelist?id=' + encodeURIComponent(S.sid) + '&dir=' + encodeURIComponent(d));
            if (!r.ok) {
                $('#dirList').innerHTML = '<a>读取失败：' + esc(r.error) + '</a>';
                return;
            }
            S.dir = d;
            $('#dirList').innerHTML = r.items.map(function (it) {
                return '<a data-d="' + esc(it.name) + '" data-t="' + it.type + '">'
                    + '<span>' + (it.type === 'dir' ? '<i class="fas fa-folder" style="color:#d4a72c"></i> ' : '· ') + esc(it.name) + '</span>'
                    + '<span class="dim">' + (it.type === 'dir' ? '' : esc(it.size) + ' B ') + esc(it.time) + '</span></a>';
            }).join('') || '<a>（空目录）</a>';
            $$('#dirList a').forEach(function (a) {
                if (!a.dataset.d) return;
                a.addEventListener('click', function () {
                    var base = String(S.dir || '/').replace(/\/$/, '');
                    var full = base + '/' + a.dataset.d;
                    if (a.dataset.t === 'dir') loadDir(full);
                    else { $('#filePath').value = full; loadFile(); }
                });
            });
        } catch (e) {
            toast('读取目录失败：' + e.message, true);
        }
    }

    $('#dirGo').addEventListener('click', function () { loadDir($('#dirSel').value); });

    /* ---------- 命令 ---------- */
    var cmdHist = [];
    try { cmdHist = JSON.parse(localStorage.getItem(LS.cmd) || '[]') || []; } catch (e) { cmdHist = []; }

    function renderCmdHist() {
        $('#cmdHistory').innerHTML = cmdHist.slice(-12).map(function (c) {
            return '<span class="srv-chip">' + esc(c) + '</span>';
        }).join('');
    }

    async function runCmd() {
        var c = $('#cmdInput').value.trim();
        if (!c) return;
        if (!confirm('以 root 在服务器上执行这条命令吗？\n\n' + c)) return;
        cmdHist.push(c);
        cmdHist = cmdHist.slice(-40);
        localStorage.setItem(LS.cmd, JSON.stringify(cmdHist));
        renderCmdHist();
        $('#cmdOut').textContent = '执行中…';
        try {
            var r = await apiPost('/exec', { id: S.sid, cmd: c, timeout: 120 });
            if (!r.ok) { $('#cmdOut').textContent = '执行失败：' + (r.error || ''); return; }
            $('#cmdOut').textContent = (r.out || '')
                + (r.err ? ('\n[stderr]\n' + r.err) : '')
                + '\n[退出码 ' + r.rc + ']';
        } catch (e) {
            $('#cmdOut').textContent = '执行失败：' + e.message;
        }
    }

    $('#cmdRun').addEventListener('click', runCmd);
    $('#cmdInput').addEventListener('keydown', function (e) {
        if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); runCmd(); }
    });

    /* ---------- 封禁 ---------- */
    async function loadBans(silent) {
        if (!S.sid) return;
        S.banTs = Date.now();
        try {
            var r = await apiGet('/f2b?id=' + encodeURIComponent(S.sid));
            if (!r.ok) { if (!silent) toast('读取失败：' + (r.error || ''), true); return; }
            var jails = r.jails || {};
            $('#banJail').innerHTML = Object.keys(jails).map(function (j) {
                return '<option>' + esc(j) + '</option>';
            }).join('');
            $('#jails').innerHTML = Object.keys(jails).map(function (j) {
                var d = jails[j];
                return '<div class="srv-jail"><div class="srv-jail-h">' + esc(j)
                    + '<span class="n">当前 ' + esc(d.banned) + ' · 累计 ' + esc(d.total_banned)
                    + ' · 过滤中 ' + esc(d.failed) + '</span></div>'
                    + '<div class="srv-jail-b">'
                    + ((d.ips || []).map(function (ip) {
                        return '<span class="srv-chip no">' + esc(ip)
                            + ' <button data-jail="' + esc(j) + '" data-ip="' + esc(ip) + '">解除</button></span>';
                    }).join('') || '<span class="srv-chip">无封禁</span>')
                    + '</div></div>';
            }).join('');

            $$('#jails button').forEach(function (b) {
                b.addEventListener('click', async function () {
                    try {
                        var r2 = await apiPost('/f2b/unban', { id: S.sid, jail: b.dataset.jail, ip: b.dataset.ip });
                        toast(r2.ok ? ('已解除 ' + b.dataset.ip) : ('解除失败：' + (r2.out || r2.error || '')), !r2.ok);
                    } catch (e) {
                        toast('解除失败：' + e.message, true);
                    }
                    loadBans(true);
                });
            });
        } catch (e) {
            if (!silent) toast('读取封禁失败：' + e.message, true);
        }
    }

    $('#banAdd').addEventListener('click', async function () {
        var ip = $('#banIp').value.trim();
        if (!ip) return;
        try {
            var r = await apiPost('/f2b/ban', { id: S.sid, jail: $('#banJail').value, ip: ip });
            toast(r.ok ? ('已封禁 ' + ip) : ('封禁失败：' + (r.out || r.error || '')), !r.ok);
            $('#banIp').value = '';
        } catch (e) {
            toast('封禁失败：' + e.message, true);
        }
        loadBans(true);
    });

    $('#banReload').addEventListener('click', function () { loadBans(false); });

    /* ---------- 订阅 ---------- */
    async function loadSub() {
        if (!S.sid) return;
        toast('读取订阅信息…');
        try {
            var r = await apiGet('/subinfo?id=' + encodeURIComponent(S.sid));
            if (!r.ok) { toast('读取失败：' + (r.error || ''), true); return; }
            var d = r.status_data || {};
            var used = Number(d.used != null ? d.used : (Number(d.up_bytes || 0) + Number(d.down_bytes || 0)));
            var total = Number(d.total != null ? d.total : d.total_bytes) || 1;
            $('#subBox').innerHTML =
                '<div class="srv-subrow"><b>订阅方式</b><span class="val">订阅链接已关闭，配置文件手动导入</span><span></span></div>'
                + '<div class="srv-subrow"><b>已用流量</b><span class="val">' + fmtB(used) + ' / ' + fmtB(total)
                + '（' + (used / total * 100).toFixed(2) + '%）</span><span></span></div>'
                + '<div class="srv-subrow"><b>到期时间</b><span class="val">' + fmtDate(d.expire) + '</span><span></span></div>'
                + '<div class="srv-subrow"><b>当前连接</b><span class="val">' + (d.conns != null ? esc(d.conns) : '—')
                + ' 条 · 客户端 IP ' + (d.ip_count != null ? esc(d.ip_count) : '—') + ' 个'
                + (d.ips ? '（' + esc((d.ips || []).join(', ')) + '）' : '') + '</span><span></span></div>'
                + '<div class="srv-subrow"><b>数据更新</b><span class="val">' + esc(d.updated || '—') + '</span><span></span></div>'
                + (r.status_error ? '<div class="srv-subrow"><b>状态读取</b><span class="val">' + esc(r.status_error) + '</span><span></span></div>' : '');

            $$('#subBox button[data-copy]').forEach(function (b) {
                b.addEventListener('click', function () {
                    navigator.clipboard.writeText(b.dataset.copy);
                    toast('已复制');
                });
            });
        } catch (e) {
            toast('读取订阅失败：' + e.message, true);
        }
    }

    function subrow(k, v, copy) {
        return '<div class="srv-subrow"><b>' + k + '</b><span class="val">' + esc(v || '—') + '</span>'
            + (copy ? '<button class="btn-action" data-copy="' + esc(v) + '">复制</button>' : '<span></span>')
            + '</div>';
    }

    $('#subLoad').addEventListener('click', loadSub);

    /* ---------- 用户流量 ---------- */
    function fmtPlanGB(n) {
        n = Number(n) || 0;
        // 和 total 用同一个口径（1024^3），保证 已用 + 剩余 = 总量
        return (n / 1073741824).toFixed(1) + ' GB';
    }

    function fmtNum(n) {
        n = Number(n) || 0;
        try { return n.toLocaleString('en-US'); } catch (e) { return String(n); }
    }

    function usersPrevMonth(m) {
        m = String(m || '');
        if (!/^\d{4}-\d{2}$/.test(m)) return '';
        var y = parseInt(m.slice(0, 4), 10), mo = parseInt(m.slice(5, 7), 10);
        mo -= 1;
        if (mo < 1) { mo = 12; y -= 1; }
        return y + '-' + (mo < 10 ? '0' + mo : String(mo));
    }

    function setUsersMonthActive(month) {
        var cur = S.usersCurrentMonth, prev = S.usersPrevMonth;
        $('#usersThisMonth').classList.toggle('active', !!month && month === cur);
        $('#usersLastMonth').classList.toggle('active', !!month && month === prev);
    }

    function renderUsers(d, cached) {
        d = d || {};
        var users = (d.users || []).slice();
        users.sort(function (a, b) {
            return (Number(b.total) || 0) - (Number(a.total) || 0) ||
                String(a.name || '').localeCompare(String(b.name || ''), 'zh-CN');
        });
        var max = 0, sum = 0;
        users.forEach(function (u) {
            var t = Number(u.total) || 0;
            max = Math.max(max, t);
            sum += t;
        });
        var histMonth = !!(d.server_month && d.month && d.month !== d.server_month);
        var rows = users.map(function (u) {
            var name = esc(u.name || '');
            if (u.no_data) {
                var emptyTxt = histMonth ? '该月没有采集数据' : '本月暂无记录';
                return '<tr><td class="users-name">' + name + '</td>' +
                    '<td colspan="3" class="users-nodata">' + emptyTxt + '</td>' +
                    '<td><div class="users-bar"><i style="width:0%"></i></div></td></tr>';
            }
            var down = Number(u.downlink) || 0, up = Number(u.uplink) || 0, total = Number(u.total) || 0;
            // 占比按「本月所有用户合计」算，不再按最大用户归一，避免 100% 被误读成配额用满
            var pct = sum ? (total / sum * 100) : 0;
            function cell(n) {
                return '<span class="users-num" title="' + fmtNum(n) + ' 字节">' + fmtB(n) +
                    '<span class="users-bytes">' + fmtNum(n) + ' B</span></span>';
            }
            return '<tr><td class="users-name">' + name + '</td>' +
                '<td>' + cell(down) + '</td>' +
                '<td>' + cell(up) + '</td>' +
                '<td>' + cell(total) + '</td>' +
                '<td><div class="users-bar"><i style="width:' + pct.toFixed(1) + '%"></i></div>' +
                '<div class="users-pct" title="占本月所有用户合计">' + (sum ? pct.toFixed(1) + '%' : '—') + '</div></td></tr>';
        }).join('');
        $('#usersBody').innerHTML = rows || '<tr><td colspan="5" class="users-empty">没有用户数据</td></tr>';

        var month = d.month || S.usersMonth || '';
        var hint = month || '—';
        if (d.generated) hint += ' · 生成 ' + d.generated;
        if (d.server_month && month && month !== d.server_month) {
            hint += ' · 历史月份（套餐/在线为当前）';
        }
        if (cached) hint += ' · 缓存';
        $('#usersMonthHint').textContent = hint;
        setUsersMonthActive(month);

        var p = d.plan;
        if (p) {
            var totalGb = Number(p.total) ? (Number(p.total) / 1073741824).toFixed(0) : '—';
            var expire = p.expire ? (' · 到期 ' + esc(p.expire)) : '';
            $('#usersPlan').innerHTML = '已用 <b class="users-num" title="' + fmtNum(p.used) + ' 字节">' +
                fmtPlanGB(p.used) + '</b> / ' + esc(totalGb) + ' GB<br>剩余 <b class="users-num" title="' +
                fmtNum(p.remaining) + ' 字节">' + fmtPlanGB(p.remaining) + '</b>' + expire;
        } else {
            $('#usersPlan').textContent = '暂未读取到 status.json';
        }
        var o = d.online;
        if (o) {
            $('#usersOnline').innerHTML = '<b class="users-num">' + Number(o.conns || 0) + '</b> 个连接 · ' +
                '<b class="users-num">' + Number(o.ip_count || 0) + '</b> 个来源 IP';
        } else {
            $('#usersOnline').textContent = '暂未读取到在线数据';
        }
        var notes = [];
        if (d.errors && typeof d.errors === 'object') {
            if (d.errors.config) notes.push('配置读取失败：' + d.errors.config);
            if (d.errors.db) notes.push('流量库读取失败：' + d.errors.db);
            if (d.errors.status) notes.push('套餐状态读取失败：' + d.errors.status);
        }
        var noteEl = $('#usersNote');
        noteEl.textContent = notes.join('；');
        noteEl.style.display = notes.length ? 'block' : 'none';
    }

    async function loadUsers(force, attempt, seq) {
        if (S.usersBusy || !S.sid) return;
        attempt = attempt || 0;
        if (seq && seq !== S.usersSeq) return;
        if (!seq) {
            S.usersSeq = (S.usersSeq || 0) + 1;
            seq = S.usersSeq;
        }
        S.usersBusy = true;
        $('#usersThisMonth').disabled = true;
        $('#usersLastMonth').disabled = true;
        $('#usersRefresh').disabled = true;
        var month = S.usersMonth || '';
        var url = '/users?id=' + encodeURIComponent(S.sid) +
            (month ? '&month=' + encodeURIComponent(month) : '') +
            (force ? '&force=1' : '');
        $('#usersBody').innerHTML = '<tr><td colspan="5" class="users-empty">正在读取…</td></tr>';
        try {
            var r = await apiGet(url);
            if (seq !== S.usersSeq) return;
            if (r && r.busy) {
                if (attempt < 4) {
                    $('#usersBody').innerHTML = '<tr><td colspan="5" class="users-empty">正在等待当前检测完成…</td></tr>';
                    S.usersBusy = false;
                    $('#usersThisMonth').disabled = false;
                    $('#usersLastMonth').disabled = false;
                    $('#usersRefresh').disabled = false;
                    setTimeout(function () { loadUsers(force, attempt + 1, seq); }, 600);
                    return;
                }
                $('#usersBody').innerHTML = '<tr><td colspan="5" class="users-empty">正在检测中，请稍候</td></tr>';
                toast('正在检测中，请稍候');
                return;
            }
            if (!r || r.ok === false) {
                var err = (r && r.error) || '读取失败';
                $('#usersBody').innerHTML = '<tr><td colspan="5" class="users-empty">' + esc(err) + '</td></tr>';
                toast('用户流量读取失败：' + err, true);
                return;
            }
            var d = r.result || {};
            if (d.server_month) S.usersCurrentMonth = d.server_month;
            if (d.prev_month) S.usersPrevMonth = d.prev_month;
            else if (d.server_month) S.usersPrevMonth = usersPrevMonth(d.server_month);
            if (!S.usersMonth) S.usersMonth = d.month || '';
            S.usersData = d;
            renderUsers(d, !!r.cached);
        } catch (e) {
            if (seq !== S.usersSeq) return;
            $('#usersBody').innerHTML = '<tr><td colspan="5" class="users-empty">读取失败：' + esc(e.message) + '</td></tr>';
            toast('用户流量读取失败：' + e.message, true);
        } finally {
            S.usersBusy = false;
            $('#usersThisMonth').disabled = false;
            $('#usersLastMonth').disabled = false;
            $('#usersRefresh').disabled = false;
        }
    }

    $('#usersThisMonth').addEventListener('click', function () {
        S.usersSeq = (S.usersSeq || 0) + 1;
        S.usersMonth = '';
        loadUsers(false);
    });
    $('#usersLastMonth').addEventListener('click', function () {
        S.usersSeq = (S.usersSeq || 0) + 1;
        S.usersMonth = S.usersPrevMonth || usersPrevMonth(S.usersCurrentMonth || '');
        loadUsers(false);
    });
    $('#usersRefresh').addEventListener('click', function () {
        S.usersSeq = (S.usersSeq || 0) + 1;
        loadUsers(true);
    });

    /* ---------- 自检 ---------- */
    $('#scRun').addEventListener('click', async function () {
        $('#scList').textContent = '自检中…';
        try {
            var r = await apiGet('/selfcheck?id=' + encodeURIComponent(S.sid) + '&force=1');
            if (!r.items) { $('#scList').textContent = '自检失败：' + (r.error || ''); return; }
            $('#scList').innerHTML = r.items.map(function (i) {
                return '<div class="srv-sc-item ' + (i.ok ? 'ok' : 'no') + '"><span class="st">'
                    + (i.ok ? '✔' : '✘') + '</span><span>' + esc(i.item) + '</span>'
                    + '<span class="d">' + esc(i.detail) + '</span></div>';
            }).join('');
        } catch (e) {
            $('#scList').textContent = '自检失败：' + e.message;
        }
    });

    /* ---------- 服务器管理 ---------- */
    function renderServers() {
        $('#srvList').innerHTML = S.servers.map(function (s) {
            return '<a data-id="' + esc(s.id) + '"><span>' + esc(s.name || s.host)
                + '</span><span class="dim">' + esc(s.host) + '</span></a>';
        }).join('') || '<a>还没有服务器，点「新增」。</a>';
        $$('#srvList a').forEach(function (a) {
            if (!a.dataset.id) return;
            a.addEventListener('click', function () { fillServer(a.dataset.id); });
        });
        if (S.sid) fillServer(S.sid);
    }

    function fillServer(id) {
        var s = S.servers.find(function (x) { return x.id === id; });
        if (!s) return;
        S.edit = s;
        $('#fName').value = s.name || '';
        $('#fHost').value = s.host || '';
        $('#fHost6').value = s.host6 || '';
        $('#fPort').value = s.port || 22;
        $('#fUser').value = s.user || 'root';
        $('#fAuth').value = s.auth || 'password';
        // 【20261211】不再显示本机路径，只显示"有没有、能不能导出"
        $('#fKey').value = s.has_key
            ? (s.key_managed
                ? '已导入（可导出）' + (s.key_fingerprint ? ' · ' + s.key_fingerprint.slice(0, 16) : '')
                : '已保存（外部路径，不可导出）')
            : '';
        S.keyManaged = !!s.key_managed;
        var _exp = $('#keyExport');
        if (_exp) {
            _exp.disabled = !S.keyManaged;
            _exp.style.opacity = S.keyManaged ? '' : '.45';
        }
        $('#fPass').value = '';
        $('#fNote').value = s.note || '';
        $('#srvMsg').textContent = '正在编辑：' + (s.name || s.host) + '（' + s.host + '）'
            + (s.has_password ? ' · 已保存密码' : ' · 没有保存密码');
    }

    $('#srvNew').addEventListener('click', function () {
        S.edit = null;
        S.keyManaged = false;
        ['fName', 'fHost', 'fHost6', 'fKey', 'fPass', 'fNote'].forEach(function (id) { $('#' + id).value = ''; });
        $('#fPort').value = '22';
        $('#fUser').value = 'root';
        var _exp = $('#keyExport');
        if (_exp) { _exp.disabled = true; _exp.style.opacity = '.45'; }
        $('#srvMsg').textContent = '新增服务器（填好后点保存）';
    });

    $('#srvSave').addEventListener('click', async function () {
        var body = {
            id: S.edit ? S.edit.id : null,
            name: $('#fName').value,
            host: $('#fHost').value,
            host6: $('#fHost6').value,
            port: $('#fPort').value,
            user: $('#fUser').value,
            auth: $('#fAuth').value,
            // 【20261211】key_path 不再由前端提交；后端保留原值，导入走专用接口
            password: $('#fPass').value,
            note: $('#fNote').value
        };
        if (!body.host) { toast('地址必填', true); return; }
        try {
            var r = await apiPost('/servers/save', body);
            toast(r.ok ? '已保存' : ('保存失败：' + (r.error || '')), !r.ok);
            if (r.ok) {
                $('#fPass').value = '';
                var _sid = r.id || (S.edit ? S.edit.id : '');
                await loadServers();
                renderServers();
                if (_sid) fillServer(_sid);
            }
        } catch (e) {
            toast('保存失败：' + e.message, true);
        }
    });

    // 【20261211】密码遮罩输入框，替代 prompt 明文
    function askKeyPassword(title) {
        return new Promise(function (resolve) {
            var m = $('#keyPwdModal'), inp = $('#keyPwdInput');
            $('#keyPwdTitle').textContent = title || '请输入开服密码';
            inp.value = '';
            m.style.display = 'flex';
            setTimeout(function () { inp.focus(); }, 30);
            function done(val) {
                m.style.display = 'none';
                inp.value = '';
                $('#keyPwdOk').removeEventListener('click', ok);
                $('#keyPwdCancel').removeEventListener('click', cancel);
                inp.removeEventListener('keydown', onkey);
                resolve(val);
            }
            function ok() { done(inp.value); }
            function cancel() { done(''); }
            function onkey(e) {
                if (e.key === 'Enter') { e.preventDefault(); ok(); }
                else if (e.key === 'Escape') { cancel(); }
            }
            $('#keyPwdOk').addEventListener('click', ok);
            $('#keyPwdCancel').addEventListener('click', cancel);
            inp.addEventListener('keydown', onkey);
        });
    }

    // 【20261211】导入密钥：先保存服务器，再选文件；每次都要输开服密码
    $('#keyImport').addEventListener('click', function () {
        if (!S.edit) { toast('先保存服务器，再导入密钥', true); return; }
        $('#fKeyFile').click();
    });

    $('#fKeyFile').addEventListener('change', async function () {
        var f = this.files && this.files[0];
        this.value = '';
        if (!f) return;
        if (!S.edit) { toast('先保存服务器，再导入密钥', true); return; }
        var sid = S.edit.id;
        var pwd = await askKeyPassword('确认导入密钥');
        if (!pwd) return;
        var fd = new FormData();
        fd.append('sid', sid);
        fd.append('password', pwd);
        fd.append('file', f);
        try {
            var r = await fetch(API + '/keys/import', {
                method: 'POST',
                headers: { 'X-JM-Panel': '1' },
                body: fd
            });
            var j = await r.json();
            if (!j.ok) { toast(j.msg || '导入失败', true); return; }
            toast('密钥已导入');
            await loadServers();
            renderServers();
            fillServer(sid);
        } catch (e) {
            toast('导入失败：' + e.message, true);
        }
    });

    // 【20261211】导出密钥：只限导入到工具箱 keys/ 里的文件；每次都要输密码
    $('#keyExport').addEventListener('click', async function () {
        if (!S.edit || !S.keyManaged) { toast('没有可导出的导入密钥', true); return; }
        var pwd = await askKeyPassword('确认导出密钥' +
            (S.edit.key_fingerprint ? '（指纹 ' + S.edit.key_fingerprint.slice(0, 16) + '）' : ''));
        if (!pwd) return;
        try {
            var r = await fetch(API + '/keys/export', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'X-JM-Panel': '1' },
                body: JSON.stringify({ sid: S.edit.id, password: pwd })
            });
            if (!r.ok) {
                var j = {};
                try { j = await r.json(); } catch (e2) {}
                toast(j.msg || ('导出失败 HTTP ' + r.status), true);
                return;
            }
            var blob = await r.blob();
            var a = document.createElement('a');
            a.href = URL.createObjectURL(blob);
            a.download = (S.edit.name || S.edit.id) + '.key';
            document.body.appendChild(a);
            a.click();
            setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
            toast('密钥已导出');
        } catch (e) {
            toast('导出失败：' + e.message, true);
        }
    });

    $('#srvTest').addEventListener('click', async function () {
        $('#srvMsg').textContent = '测试中…';
        try {
            var r = await apiPost('/servers/test', { id: S.edit ? S.edit.id : S.sid, force: 1 });
            $('#srvMsg').textContent = r.ok ? ('连接正常：\n' + r.out) : ('连接失败：' + (r.error || r.err || ''));
        } catch (e) {
            $('#srvMsg').textContent = '连接失败：' + e.message;
        }
    });

    $('#srvDel').addEventListener('click', async function () {
        if (!S.edit) { toast('先在左边选一台', true); return; }
        if (!confirm('删除服务器配置：' + (S.edit.name || S.edit.host) + ' ？')) return;
        try {
            await apiPost('/servers/delete', { id: S.edit.id });
            toast('已删除');
            await loadServers();
            renderServers();
        } catch (e) {
            toast('删除失败：' + e.message, true);
        }
    });

    /* ---------- 概览快捷操作 ---------- */
    $$('.srv-actions button[data-act]').forEach(function (b) {
        b.addEventListener('click', async function () {
            var a = b.dataset.act;
            if (a === 'subinfo') { goPage('sub'); return; }
            var map = {
                'restart-sing-box': ['sing-box', 'restart'],
                'reload-nginx': ['nginx', 'reload'],
                'restart-fail2ban': ['fail2ban', 'restart']
            };
            var pair = map[a];
            if (!pair) return;
            if (!confirm('确定执行 ' + pair[1] + ' ' + pair[0] + ' 吗？')) return;
            toast('执行 ' + pair[1] + ' ' + pair[0] + ' …');
            try {
                var r = await apiPost('/service', { id: S.sid, name: pair[0], action: pair[1] });
                toast(r.ok ? (pair[0] + ' ' + pair[1] + ' 完成') : ('失败：' + (r.out || r.error || '')), !r.ok);
            } catch (e) {
                toast('失败：' + e.message, true);
            }
            setTimeout(poll, 1200);
        });
    });

    /* ---------- 启动 ---------- */
    async function start() {
        try {
            await loadMeta();
            await loadServers();
            if (PREVIEW_MODE) {
                S.pollMs = PREVIEW_POLL_MS;
                $('#pollSel').value = String(PREVIEW_POLL_MS);
            } else {
                var savedPoll = parseInt(localStorage.getItem(LS.poll) || '3000', 10);
                S.pollMs = isNaN(savedPoll) ? 3000 : savedPoll;
                $('#pollSel').value = String(S.pollMs);
            }
            renderCmdHist();
            try {
                ensureHealthBadge();
                if (window.JMSrvHealth) {
                    window.JMSrvHealth.subscribe(renderHealthBadge);
                    window.JMSrvHealth.refresh();
                }
            } catch (e) {}
            try {
                if (window.JMVpsDiag) {
                    window.JMVpsDiag.mount(document.getElementById('vpsDiagHost'), {});
                    if (S.sid) window.JMVpsDiag.setServer(S.sid);
                }
            } catch (e) {}
            await poll();
            restartTimer();
        } catch (e) {
            toast('初始化失败：' + e.message, true);
        }
    }

    $('#srvLockBtn').addEventListener('click', verifyPassword);
    $('#srvLockInput').addEventListener('keydown', function (e) {
        if (e.key === 'Enter') verifyPassword();
    });

    checkAuth();
})();
