(function () {
    'use strict';

    var $ = function (id) { return document.getElementById(id); };
    var state = { tasks: [], stats: {}, config: {}, is_local: false };
    var cfgLoaded = false;
    var refreshing = false;
    var unlocked = false;
    var timer = null;
    var browsePath = '';
    var toastTimer = null;

    function esc(s) {
        return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
            return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
        });
    }

    function fmtBytes(n) {
        n = Number(n) || 0;
        if (n < 1024) return n + ' B';
        var u = ['KB', 'MB', 'GB', 'TB'], i = -1;
        do { n /= 1024; i++; } while (n >= 1024 && i < u.length - 1);
        return n.toFixed(n >= 100 ? 0 : 1) + ' ' + u[i];
    }

    function fmtSpeed(n) { return fmtBytes(n) + '/s'; }

    function fmtEta(sec) {
        sec = Math.max(0, Math.floor(Number(sec) || 0));
        var h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
        if (h > 0) return h + '时' + (m < 10 ? '0' : '') + m + '分';
        if (m > 0) return m + '分' + (s < 10 ? '0' : '') + s + '秒';
        return s + '秒';
    }

    function toast(msg, isErr) {
        var el = $('dlToast');
        el.textContent = msg;
        el.className = 'dl-toast show' + (isErr ? ' err' : '');
        clearTimeout(toastTimer);
        toastTimer = setTimeout(function () { el.className = 'dl-toast'; }, 4200);
    }

    async function fetchJSON(url, opts) {
        var res = await fetch(url, opts || {});
        if (res.status === 401) {
            showLock();
            throw new Error('需要密码验证');
        }
        var data = {};
        try { data = await res.json(); } catch (e) { data = {}; }
        if (!res.ok || data.ok === false) {
            throw new Error(data.msg || ('请求失败 HTTP ' + res.status));
        }
        return data;
    }

    function showLock() {
        $('dlLock').classList.add('show');
        $('dlBadge').textContent = '未验证';
        $('dlBadge').classList.add('offline');
    }

    function hideLock() {
        $('dlLock').classList.remove('show');
        $('dlBadge').textContent = '运行中';
        $('dlBadge').classList.remove('offline');
    }

    async function checkAuth() {
        try {
            var r = await fetch('/transfer/password_status', { cache: 'no-store' });
            var j = await r.json();
            if (j.verified) {
                unlocked = true;
                hideLock();
                start();
            } else {
                unlocked = false;
                showLock();
                if (!j.password_set) {
                    $('dlLockMsg').textContent = '服务端还没有设置会话密码。请在本机打开工具箱首页，先完成密码初始化。';
                }
            }
        } catch (e) {
            showLock();
            $('dlLockMsg').textContent = '连不上工具箱服务：' + e.message;
        }
    }

    async function verifyPassword() {
        var pwd = $('dlLockInput').value;
        if (!pwd) { $('dlLockInput').focus(); return; }
        var fd = new FormData();
        fd.append('password', pwd);
        try {
            var r = await fetch('/transfer/verify', { method: 'POST', body: fd });
            var j = await r.json();
            if (r.ok && j.ok) {
                unlocked = true;
                $('dlLockInput').value = '';
                hideLock();
                start();
            } else {
                $('dlLockMsg').textContent = j.msg || '密码不正确';
            }
        } catch (e) {
            $('dlLockMsg').textContent = '验证失败：' + e.message;
        }
    }

    function start() {
        if (timer) return;
        refresh();
        timer = setInterval(function () {
            if (!document.hidden) refresh();
        }, 1000);
    }

    async function refresh() {
        if (refreshing || !unlocked) return;
        refreshing = true;
        try {
            var j = await fetchJSON('/apps/download/api/state');
            state = j;
            renderStats();
            renderTasks();
            fillConfig();
        } catch (e) {
            if (e.message !== '需要密码验证') $('dlBadge').textContent = '连接异常';
        } finally {
            refreshing = false;
        }
    }

    function renderStats() {
        var s = state.stats || {};
        $('stDownloading').textContent = s.downloading || 0;
        $('stQueued').textContent = s.queued || 0;
        $('stCompleted').textContent = s.completed || 0;
        $('stSpeed').textContent = fmtSpeed(s.total_speed || 0);
        var d = s.downloading || 0, q = s.queued || 0;
        var hint = d ? ('正在下载 ' + d + ' 个') : '空闲';
        if (q) hint += '，队列里还有 ' + q + ' 个';
        $('dlQueueHint').textContent = hint;
    }

    var STATUS = {
        queued: '排队中', downloading: '下载中', pausing: '暂停中',
        paused: '已暂停', completed: '已完成', error: '失败', canceled: '已取消'
    };

    function actionBtn(tid, act, label, icon, danger) {
        return '<button class="btn-action' + (danger ? ' danger' : '') + '" data-act="' + act +
            '" data-tid="' + esc(tid) + '"><i class="fas fa-' + icon + '"></i> ' + label + '</button>';
    }

    function renderTasks() {
        var list = state.tasks || [];
        var tbody = $('dlTasks');
        if (!list.length) {
            tbody.innerHTML = '<tr><td colspan="7" class="dl-empty">还没有任务，先把地址填到上面。</td></tr>';
            return;
        }
        var html = '';
        list.forEach(function (t) {
            var pct = Number(t.percent) || 0;
            var barClass = (t.total > 0) ? 'dl-bar' : 'dl-bar idle';
            var statusText = STATUS[t.status] || t.status;
            var sub = '';
            try {
                var u = new URL(t.url);
                sub = u.host + (t.segments ? (' · ' + t.segments + ' 段') : '');
            } catch (e) { sub = t.url || ''; }
            if (t.error) sub = t.error;
            var sizeText = t.total > 0 ? fmtBytes(t.total) : '未知';
            var doneText = fmtBytes(t.downloaded || 0);
            var speedText = t.status === 'downloading' ? fmtSpeed(t.speed) : '-';
            var etaText = (t.status === 'downloading' && t.eta) ? fmtEta(t.eta) : '-';
            var actions = '';
            if (t.status === 'downloading') actions += actionBtn(t.id, 'pause', '暂停', 'pause');
            if (t.status === 'pausing') actions += actionBtn(t.id, 'pause', '暂停中', 'spinner', false);
            if (t.status === 'queued') actions += actionBtn(t.id, 'delete', '取消', 'xmark');
            if (t.status === 'paused') {
                actions += actionBtn(t.id, 'resume', '继续', 'play');
                actions += actionBtn(t.id, 'delete', '删除', 'trash', true);
            }
            if (t.status === 'error') {
                actions += actionBtn(t.id, 'resume', '重试', 'rotate-right');
                actions += actionBtn(t.id, 'delete', '删除', 'trash', true);
            }
            if (t.status === 'completed') {
                actions += '<a class="btn-action" href="/apps/download/file/' + encodeURIComponent(t.id) + '"><i class="fas fa-download"></i> 取回</a>';
                if (state.is_local) actions += actionBtn(t.id, 'open', '打开目录', 'folder-open');
                actions += actionBtn(t.id, 'delete', '删除记录', 'trash', true);
            }
            html += '<tr>' +
                '<td><div class="dl-name" title="' + esc(t.path || '') + '">' + esc(t.filename || '(待解析)') + '</div>' +
                '<div class="dl-sub">' + esc(sub) + '</div></td>' +
                '<td>' + sizeText + '</td>' +
                '<td><div class="' + barClass + '"><span style="width:' + Math.min(100, Math.max(0, pct)) + '%"></span></div>' +
                '<div class="dl-pct"><span>' + pct.toFixed(1) + '%</span><span>' + doneText + ' / ' + sizeText + '</span></div></td>' +
                '<td>' + speedText + '</td>' +
                '<td>' + etaText + '</td>' +
                '<td><span class="dl-status ' + esc(t.status) + '">' + esc(statusText) + '</span></td>' +
                '<td><div class="dl-actions">' + actions + '</div></td>' +
                '</tr>';
        });
        tbody.innerHTML = html;
    }

    function fillConfig() {
        if (cfgLoaded || !state.config) return;
        cfgLoaded = true;
        var c = state.config;
        if (!$('dlDir').value) $('dlDir').value = c.default_dir || '';
        $('cfgDir').value = c.default_dir || '';
        $('cfgConnections').value = String(c.connections || 4);
        $('cfgLimit').value = c.speed_limit_kb || 0;
        $('cfgTimeout').value = c.timeout || 20;
        $('cfgRetries').value = (c.retries == null ? 3 : c.retries);
        $('dlConnections').value = String(c.connections || 4);
        $('dlLimit').value = c.speed_limit_kb || 0;
    }

    async function addTask() {
        var url = $('dlUrl').value.trim();
        if (!url) { toast('先填下载地址', true); $('dlUrl').focus(); return; }
        var payload = {
            url: url,
            save_dir: $('dlDir').value.trim(),
            connections: parseInt($('dlConnections').value, 10) || 4,
            speed_limit_kb: parseInt($('dlLimit').value, 10) || 0
        };
        try {
            var j = await fetchJSON('/apps/download/api/tasks', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            });
            $('dlUrl').value = '';
            toast('已加入队列：' + (j.task.filename || ''));
            refresh();
        } catch (e) {
            toast(e.message, true);
        }
    }

    async function taskAction(tid, act) {
        if (act === 'delete' && !confirm('删除这个任务？未完成的 .part 分片会一起清掉，已完成的文件保留。')) return;
        if (act === 'open') {
            try {
                await fetchJSON('/apps/download/api/open/' + encodeURIComponent(tid), { method: 'POST' });
            } catch (e) { toast(e.message, true); }
            return;
        }
        try {
            var j = await fetchJSON('/apps/download/api/tasks/' + encodeURIComponent(tid) + '/' + act, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: '{}'
            });
            toast(j.msg || '完成');
            refresh();
        } catch (e) {
            toast(e.message, true);
        }
    }

    async function saveConfig() {
        var payload = {
            default_dir: $('cfgDir').value.trim(),
            connections: parseInt($('cfgConnections').value, 10) || 4,
            speed_limit_kb: parseInt($('cfgLimit').value, 10) || 0,
            timeout: parseInt($('cfgTimeout').value, 10) || 20,
            retries: parseInt($('cfgRetries').value, 10) || 0
        };
        try {
            var j = await fetchJSON('/apps/download/api/config', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            });
            toast('设置已保存');
            cfgLoaded = false;
            state.config = j.config;
            fillConfig();
        } catch (e) {
            toast(e.message, true);
        }
    }

    async function openBrowse() {
        $('dlBrowseModal').classList.add('show');
        await loadDir($('dlDir').value.trim());
    }

    async function loadDir(path) {
        try {
            var j = await fetchJSON('/apps/download/api/browse?path=' + encodeURIComponent(path || ''));
            browsePath = j.path;
            $('dlBrowsePath').textContent = j.path;
            var html = '';
            (j.drives || []).forEach(function (d) {
                html += '<div class="dl-browse-row drive" data-dir="' + esc(d.path) + '"><i class="fas fa-hard-drive"></i> ' + esc(d.name) + ' 盘</div>';
            });
            (j.dirs || []).forEach(function (d) {
                html += '<div class="dl-browse-row" data-dir="' + esc(d.path) + '"><i class="fas fa-folder"></i> ' + esc(d.name) + '</div>';
            });
            if (!html) html = '<div class="dl-empty">这个目录下没有子文件夹</div>';
            $('dlBrowseList').innerHTML = html;
        } catch (e) {
            toast(e.message, true);
        }
    }

    document.addEventListener('click', function (ev) {
        var act = ev.target.closest('[data-act]');
        if (act) {
            taskAction(act.getAttribute('data-tid'), act.getAttribute('data-act'));
            return;
        }
        var row = ev.target.closest('.dl-browse-row');
        if (row) loadDir(row.getAttribute('data-dir'));
    });

    $('dlAdd').addEventListener('click', addTask);
    $('dlUrl').addEventListener('keydown', function (e) { if (e.key === 'Enter') addTask(); });
    $('dlLockBtn').addEventListener('click', verifyPassword);
    $('dlLockInput').addEventListener('keydown', function (e) { if (e.key === 'Enter') verifyPassword(); });
    $('dlBrowse').addEventListener('click', openBrowse);
    $('dlBrowseClose').addEventListener('click', function () { $('dlBrowseModal').classList.remove('show'); });
    $('dlBrowseCancel').addEventListener('click', function () { $('dlBrowseModal').classList.remove('show'); });
    $('dlBrowseOk').addEventListener('click', function () {
        if (browsePath) $('dlDir').value = browsePath;
        $('dlBrowseModal').classList.remove('show');
    });
    $('dlBrowseUp').addEventListener('click', function () {
        var idx = browsePath.lastIndexOf('\\');
        if (idx > 2) loadDir(browsePath.slice(0, idx));
    });
    $('cfgSave').addEventListener('click', saveConfig);
    $('dlPaste').addEventListener('click', async function () {
        try {
            var txt = await navigator.clipboard.readText();
            if (txt) { $('dlUrl').value = txt.trim(); }
            else { toast('剪贴板里没有文字', true); }
        } catch (e) {
            toast('浏览器没给剪贴板权限，手动粘贴一下', true);
        }
    });

    checkAuth();
})();
