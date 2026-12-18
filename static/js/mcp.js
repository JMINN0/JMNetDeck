/* AI 的 MCP 接入 · 前端
   数据全部走 /apps/mcp/api，不引外部库。 */
(function () {
    'use strict';

    var API = '/apps/mcp/api';
    var S = {
        state: null,
        secret: '',
        cfgTab: 'claude',
        editing: '',
        busy: false
    };

    var $ = function (id) { return document.getElementById(id); };
    var $$ = function (sel) { return Array.prototype.slice.call(document.querySelectorAll(sel)); };

    function esc(s) {
        return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
            return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
        });
    }

    function pad2(n) { return (n < 10 ? '0' : '') + n; }

    function fmtTime(ts) {
        if (!ts) return '—';
        var d = new Date(ts * 1000);
        return pad2(d.getMonth() + 1) + '-' + pad2(d.getDate()) + ' ' +
            pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + ':' + pad2(d.getSeconds());
    }

    function fmtDate(ts) {
        if (!ts) return '—';
        var d = new Date(ts * 1000);
        return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate()) + ' ' +
            pad2(d.getHours()) + ':' + pad2(d.getMinutes());
    }

    function fmtMinutes(m) {
        m = Number(m) || 0;
        if (m <= 0) return '不到 1 分钟';
        if (m < 60) return m + ' 分钟';
        if (m < 1440) {
            var h = Math.floor(m / 60), mm = m % 60;
            return h + ' 小时' + (mm ? ' ' + mm + ' 分钟' : '');
        }
        var d = Math.floor(m / 1440), hh = Math.floor((m % 1440) / 60);
        return d + ' 天' + (hh ? ' ' + hh + ' 小时' : '');
    }

    var toastTimer = null;
    function toast(msg, bad) {
        var el = $('toast');
        el.textContent = msg;
        el.className = 'toast show' + (bad ? ' err' : '');
        clearTimeout(toastTimer);
        toastTimer = setTimeout(function () { el.className = 'toast'; }, 3000);
    }

    function showGate(msg) {
        var g = $('gate');
        if (msg) $('gateText').textContent = msg;
        g.hidden = false;
    }

    async function api(path, body) {
        var opt = { method: body === undefined ? 'GET' : 'POST', headers: {} };
        if (body !== undefined) {
            opt.headers['Content-Type'] = 'application/json';
            opt.body = JSON.stringify(body || {});
        }
        var r = await fetch(API + path, opt);
        var data = null;
        try { data = await r.json(); } catch (e) { data = null; }
        if (r.status === 401) {
            showGate('登录已经过期。回到工具箱首页输一次密码，然后再回来。');
            throw new Error((data && (data.msg || data.error)) || '需要先在工具箱登录');
        }
        if (!data) throw new Error('接口返回的不是 JSON（HTTP ' + r.status + '）');
        if (!r.ok && !data.error) data.error = 'HTTP ' + r.status;
        return data;
    }

    function fallbackCopy(text) {
        var ta = document.createElement('textarea');
        ta.value = text;
        ta.setAttribute('readonly', 'readonly');
        ta.style.position = 'fixed';
        ta.style.top = '-1000px';
        ta.style.opacity = '0';
        document.body.appendChild(ta);
        ta.select();
        var ok = false;
        try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
        document.body.removeChild(ta);
        if (ok) toast('已复制');
        else toast('浏览器不让自动复制，请手动选中这一段', true);
    }

    function copyText(text) {
        if (!text) { toast('这里还没有内容可以复制', true); return; }
        if (navigator.clipboard && window.isSecureContext) {
            navigator.clipboard.writeText(text).then(function () {
                toast('已复制');
            }, function () {
                fallbackCopy(text);
            });
        } else {
            fallbackCopy(text);
        }
    }

    /* ---------- 配置片段 ---------- */
    function endpoint() {
        return (S.state && S.state.endpoint) || (location.origin + '/apps/mcp/mcp');
    }

    function keyPlaceholder() {
        return S.secret || 'mcp_YOUR_KEY_HERE';
    }

    function cfgText(tab, secret) {
        var url = endpoint();
        var key = secret || keyPlaceholder();
        if (tab === 'generic') {
            return JSON.stringify({
                url: url,
                headers: {
                    'Authorization': 'Bearer ' + key,
                    'Content-Type': 'application/json'
                },
                initialize: {
                    jsonrpc: '2.0', id: 1, method: 'initialize',
                    params: {
                        protocolVersion: '2024-11-05',
                        capabilities: {},
                        clientInfo: { name: 'jm-test', version: '1.0' }
                    }
                },
                listTools: { jsonrpc: '2.0', id: 2, method: 'tools/list', params: {} }
            }, null, 2);
        }
        return JSON.stringify({
            mcpServers: {
                'jm-toolbox': {
                    type: 'http',
                    url: url,
                    headers: { 'Authorization': 'Bearer ' + key }
                }
            }
        }, null, 2);
    }

    function renderCfg() {
        $('cfgCode').textContent = cfgText(S.cfgTab);
        if (S.secret) {
            $('cfgHint').textContent = '这一段已经填上刚创建的钥匙，可以直接复制。';
        } else {
            $('cfgHint').textContent = '还没有钥匙，配置里先留的是占位符。';
        }
        $$('#cfgTabs .tab').forEach(function (b) {
            b.classList.toggle('active', b.getAttribute('data-tab') === S.cfgTab);
        });
    }

    function renderEndpoint() {
        var s = S.state;
        if (!s) return;
        $('endpoint').textContent = s.endpoint;
        $('ver').textContent = 'v' + s.version;
        $('footVersion').textContent = 'MCP ' + s.mcp_version + ' · 协议 ' + s.protocol_version;
        var note = '本机的 AI 客户端用上面这个地址。';
        if (s.endpoint_lan) {
            note += '同一局域网里的设备要用 ' + s.endpoint_lan +
                '，带上钥匙就能接入；管理页面仍然要登录。';
        }
        $('endpointNote').textContent = note;
    }

    /* ---------- 钥匙 ---------- */
    function permOptions(cur) {
        var map = [
            ['read', '只读：只能读状态'],
            ['write', '可写：读，加上切线路和重启服务'],
            ['full', '完全：读、写、启停服务、执行命令']
        ];
        return map.map(function (x) {
            return '<option value="' + x[0] + '"' + (x[0] === cur ? ' selected' : '') + '>' +
                esc(x[1]) + '</option>';
        }).join('');
    }

    function keyCard(k) {
        var off = !k.enabled;
        var usedTxt = k.max_calls > 0
            ? ('已用 ' + k.used + ' / ' + k.max_calls + ' 次')
            : ('已用 ' + k.used + ' 次，不限量');
        var timeTxt;
        if (k.max_minutes > 0) {
            timeTxt = k.expired ? ('已到期（上限 ' + k.max_minutes + ' 分钟）')
                : ('还剩 ' + fmtMinutes(k.minutes_left) + '（上限 ' + k.max_minutes + ' 分钟）');
        } else {
            timeTxt = '不限时长';
        }
        var lastTxt = k.last_at ? ('最近使用 ' + fmtDate(k.last_at)) : '还没有用过';
        var whereTxt = k.last_ip ? ('最近来源 ' + k.last_ip + (k.last_mac ? ' / ' + k.last_mac : ' / 局域网外无 MAC')) : '还没有连接来源';
        var editOpen = S.editing === k.id;

        return '' +
            '<div class="key' + (off ? ' off' : '') + '" data-id="' + esc(k.id) + '">' +
            '<div class="key-head">' +
            '<span class="key-name">' + esc(k.name) + '</span>' +
            '<span class="pill ' + esc(k.perm) + '">' + esc(k.perm_text) + '</span>' +
            (k.perm === 'full' && !k.enabled
                ? '<span class="pill" style="color:#f59e0b;border-color:#f59e0b">待房主启用</span>'
                : '<span class="pill ' + (off ? 'offp' : 'on') + '">' + (off ? '已停用' : '在用') + '</span>') +
            (k.expired ? '<span class="pill expired">时长用完</span>' : '') +
            (S.state && S.state.local
                ? '<span class="key-tools">' +
                  '<button class="btn small ghost" type="button" data-act="toggle">' +
                  (off ? '启用' : '停用') + '</button>' +
                  '<button class="btn small ghost" type="button" data-act="edit">' +
                  (editOpen ? '收起' : '修改') + '</button>' +
                  '<button class="btn small ghost" type="button" data-act="reset">重置次数</button>' +
                  '<button class="btn small danger" type="button" data-act="delete">删除</button>' +
                  '</span>'
                : '') +
            '</div>' +
            '<div class="key-meta">' +
            '<span><code>' + esc(k.secret) + '</code>（只存哈希，不能再显示）</span>' +
            '<span>' + esc(usedTxt) + '</span>' +
            '<span>' + esc(timeTxt) + '</span>' +
            '<span>' + esc(lastTxt) + '</span>' +
            '<span>' + esc(whereTxt) + '</span>' +
            '<span>创建 ' + esc(fmtDate(k.created_at)) + '</span>' +
            '</div>' +
            '<div class="key-edit" data-edit="' + esc(k.id) + '"' + (editOpen ? '' : ' hidden') + '>' +
            '<label class="field"><span>名称</span>' +
            '<input type="text" maxlength="40" data-f="name" value="' + esc(k.name) + '"></label>' +
            '<label class="field"><span>权限</span>' +
            '<select data-f="perm">' + permOptions(k.perm) + '</select></label>' +
            '<label class="field"><span>次数上限</span>' +
            '<input type="number" min="0" step="1" data-f="max_calls" value="' + k.max_calls + '"></label>' +
            '<label class="field"><span>时长上限（分钟）</span>' +
            '<input type="number" min="0" step="1" data-f="max_minutes" value="' + k.max_minutes + '"></label>' +
            '<div class="row">' +
            '<button class="btn small primary" type="button" data-act="save">保存</button>' +
            '<button class="btn small ghost" type="button" data-act="cancel">取消</button>' +
            '<span class="hint">时长从创建时算起，改小以后可能立刻到期。</span>' +
            '</div>' +
            '</div>' +
            '</div>';
    }

    function renderKeys() {
        var s = S.state;
        if (!s) return;
        var list = $('keyList');
        var keys = s.keys || [];
        $('keySummary').textContent = keys.length
            ? (keys.length + ' 把钥匙，' + s.global.enabled_count + ' 把在用')
            : '还没有钥匙';
        if (!keys.length) {
            list.innerHTML = '<div class="empty">还没有钥匙。在上面填名字、选权限，就能生成第一把。</div>';
            return;
        }
        list.innerHTML = keys.map(keyCard).join('');
    }

    /* ---------- 日志 ---------- */
    function renderLogs() {
        var s = S.state;
        if (!s) return;
        var logs = s.logs || [];
        var box = $('logList');
        $('logSummary').textContent = logs.length
            ? ('最近 ' + logs.length + ' 条，全部 ' + s.global.calls_total + ' 次调用')
            : '还没有调用记录';
        if (!logs.length) {
            box.innerHTML = '<div class="empty">还没有调用记录。AI 连上以后，每次 tools/call 都会记在这里。</div>';
            return;
        }
        box.innerHTML = logs.map(function (l) {
            var kind = l.kind === 'connection' ? '连接' : '操作';
            var kindColor = l.kind === 'connection' ? '#38bdf8' : '#22c55e';
            var cat = l.category || (l.kind === 'connection' ? 'connection' : (l.ok ? 'operation' : 'denied'));
            var catText = { read: '只读', write: '可写', full: '完全', denied: '拒绝', connection: '连接', operation: '操作' }[cat] || cat;
            var catColor = { read: '#38bdf8', write: '#f59e0b', full: '#ef4444', denied: '#9ca3af', connection: '#22d3ee', operation: '#9ca3af' }[cat] || '#9ca3af';
            var started = l.started_at || l.ts || 0;
            var ended = l.ended_at || 0;
            var running = l.status === 'running';
            var range = fmtTime(started) + (running ? ' → 目前' : (ended ? ' → ' + fmtTime(ended) : ''));
            var statusText = running ? '进行中' : (l.status === 'interrupted' ? '已中断' : (l.ok ? '成功' : '失败'));
            var statusColor = running ? '#f59e0b' : (l.ok ? '#22c55e' : '#ef4444');
            return '<div class="logrow">' +
                '<span class="l-time">' + esc(range) + '</span>' +
                '<span class="l-kind" style="color:' + kindColor + ';font-size:10px;border:1px solid ' + kindColor + ';border-radius:3px;padding:0 4px">' + kind + '</span>' +
                '<span class="l-cat" style="color:' + catColor + ';font-size:10px;border:1px solid ' + catColor + ';border-radius:3px;padding:0 4px">' + esc(catText) + '</span>' +
                '<span class="l-key">' + esc(l.key_name || l.key_id) + '</span>' +
                '<span class="l-tool">' + esc(l.tool || '—') + '</span>' +
                '<span class="l-ok" style="color:' + statusColor + '">' + statusText + '</span>' +
                '<span class="l-ms">' + (running ? '—' : l.ms + ' ms') + '</span>' +
                '<span class="l-ip" style="color:#6f7a85;font-size:10px">' + esc(l.ip || '—') + '</span>' +
                '<div class="l-detail">' + esc(l.detail || '') + '</div>' +
                '</div>';
        }).join('');
    }

    function renderLogLimits() {
        var s = S.state;
        if (!s) return;
        var l = s.log_limits || {};
        if ($('limRead')) $('limRead').value = l.read || 1000;
        if ($('limWrite')) $('limWrite').value = l.write || 1000;
        if ($('limFull')) $('limFull').value = l.full || 5000;
    }

    function renderAll() {
        renderEndpoint();
        renderCfg();
        renderKeys();
        renderLogs();
        renderLogLimits();
        applyLocalOnly();
    }

    // 钥匙管理、清空日志、改上限只给本机服主；远程管理员只读
    function applyLocalOnly() {
        var local = !!(S.state && S.state.local);
        ['stopAll', 'clearLogs', 'saveLogLimits', 'limRead', 'limWrite', 'limFull'].forEach(function (id) {
            var el = document.getElementById(id);
            if (el) el.style.display = local ? '' : 'none';
        });
        var hint = document.getElementById('localOnlyHint');
        if (hint) hint.style.display = local ? 'none' : '';
    }

    /* ---------- 加载 ---------- */
    async function load(silent) {
        try {
            var st = await api('/state');
            if (!st.ok) throw new Error(st.error || '读取状态失败');
            S.state = st;
            renderAll();
            $('gate').hidden = true;
        } catch (e) {
            if (!silent) toast(e.message || '读取失败', true);
            if (!S.state) {
                $('keyList').innerHTML = '<div class="empty">' + esc(e.message || '读取失败') + '</div>';
                $('logList').innerHTML = '<div class="empty">读取失败。</div>';
            }
        }
    }

    /* ---------- 交互 ---------- */
    function bindTabs(root, onPick) {
        $$(root + ' .tab').forEach(function (b) {
            b.addEventListener('click', function () { onPick(b.getAttribute('data-tab')); });
        });
    }

    function showNewKey(res) {
        S.secret = res.secret || '';
        $('newSecret').textContent = S.secret;
        $('newCfg').textContent = cfgText(S.cfgTab, S.secret);
        $('newKey').hidden = false;
        try { $('newKey').scrollIntoView({ behavior: 'smooth', block: 'nearest' }); } catch (e) {}
        renderCfg();
    }

    function bindEvents() {
        $('refresh').addEventListener('click', function () { load(); });
        $('copyEndpoint').addEventListener('click', function () { copyText(endpoint()); });
        $('copyCfg').addEventListener('click', function () { copyText(cfgText(S.cfgTab)); });
        $('copyNewSecret').addEventListener('click', function () { copyText(S.secret); });
        $('hideNewKey').addEventListener('click', function () { $('newKey').hidden = true; });

        bindTabs('#cfgTabs', function (tab) {
            S.cfgTab = tab;
            renderCfg();
            if (S.secret) $('newCfg').textContent = cfgText(tab, S.secret);
        });

        $('createForm').addEventListener('submit', async function (e) {
            e.preventDefault();
            if (S.busy) return;
            var btn = $('createForm').querySelector('button[type="submit"]');
            S.busy = true;
            btn.disabled = true;
            try {
                var perm = $('kPerm').value;
                var permLabel = perm === 'full' ? '完全权限（可操作服务器和执行命令）'
                    : (perm === 'write' ? '可写权限（可切线路、重启服务）' : '只读权限');
                window.alert('你正在创建「' + ($('kName').value.trim() || 'AI 钥匙') + '」，权限是：' + permLabel + '。\n\n远程创建后是停用状态，需要房主在本机点“启用”才生效；连接后双方在 AI 聊天里会看到这个身份。');
                var res = await api('/keys/create', {
                    name: $('kName').value.trim(),
                    perm: $('kPerm').value,
                    max_calls: Number($('kCalls').value) || 0,
                    max_minutes: Number($('kMinutes').value) || 0
                });
                if (!res.ok) { toast(res.error || '创建失败', true); return; }
                showNewKey(res);
                $('kName').value = '';
                $('kCalls').value = '0';
                $('kMinutes').value = '0';
                toast('钥匙已经创建');
                await load(true);
            } catch (err) {
                toast(err.message || '创建失败', true);
            } finally {
                S.busy = false;
                btn.disabled = false;
            }
        });

        $('stopAll').addEventListener('click', async function () {
            if (!window.confirm('全部停用会把所有钥匙关掉。正在用的 AI 下一次请求就会被拒绝。要继续吗？')) return;
            try {
                var res = await api('/global/stop', {});
                if (!res.ok) { toast(res.error || '停用失败', true); return; }
                toast('已停用 ' + res.stopped + ' 把钥匙');
                S.secret = '';
                $('newKey').hidden = true;
                await load(true);
            } catch (e) { toast(e.message, true); }
        });

        $('clearLogs').addEventListener('click', async function () {
            if (!window.confirm('清空以后这些调用记录就找不回来了。要继续吗？')) return;
            try {
                var res = await api('/logs/clear', {});
                if (!res.ok) { toast(res.error || '清空失败', true); return; }
                toast('已清空 ' + res.deleted + ' 条日志');
                await load(true);
            } catch (e) { toast(e.message, true); }
        });

        $('saveLogLimits').addEventListener('click', async function () {
            try {
                var res = await api('/logs/limits', {
                    read: parseInt($('limRead').value, 10) || 1000,
                    write: parseInt($('limWrite').value, 10) || 1000,
                    full: parseInt($('limFull').value, 10) || 5000
                });
                if (!res.ok) { toast(res.error || res.msg || '保存失败', true); return; }
                toast('日志上限已保存');
                await load(true);
            } catch (e) { toast(e.message, true); }
        });

        $('keyList').addEventListener('click', async function (e) {
            var btn = e.target.closest('[data-act]');
            if (!btn) return;
            var card = btn.closest('.key');
            if (!card) return;
            var id = card.getAttribute('data-id');
            var act = btn.getAttribute('data-act');
            var key = (S.state.keys || []).filter(function (k) { return k.id === id; })[0];
            if (!key) return;

            try {
                if (act === 'toggle') {
                    var t = await api('/keys/toggle', { id: id, enabled: !key.enabled });
                    if (!t.ok) { toast(t.error || '操作失败', true); return; }
                    toast(t.enabled ? '这一把已经启用' : '这一把已经停用');
                    await load(true);
                } else if (act === 'reset') {
                    var rr = await api('/usage/reset', { id: id });
                    if (!rr.ok) { toast(rr.error || '重置失败', true); return; }
                    toast('已用次数已经清零');
                    await load(true);
                } else if (act === 'delete') {
                    if (!window.confirm('删除「' + key.name + '」以后，用它的 AI 会立刻断开，而且找不回来。要继续吗？')) return;
                    var d = await api('/keys/delete', { id: id });
                    if (!d.ok) { toast(d.error || '删除失败', true); return; }
                    if (S.editing === id) S.editing = '';
                    toast('已删除');
                    await load(true);
                } else if (act === 'edit') {
                    S.editing = (S.editing === id) ? '' : id;
                    renderKeys();
                } else if (act === 'cancel') {
                    S.editing = '';
                    renderKeys();
                } else if (act === 'save') {
                    var panel = card.querySelector('[data-edit]');
                    var payload = {
                        id: id,
                        name: panel.querySelector('[data-f="name"]').value.trim(),
                        perm: panel.querySelector('[data-f="perm"]').value,
                        max_calls: Number(panel.querySelector('[data-f="max_calls"]').value) || 0,
                        max_minutes: Number(panel.querySelector('[data-f="max_minutes"]').value) || 0
                    };
                    var up = await api('/keys/update', payload);
                    if (!up.ok) { toast(up.error || '保存失败', true); return; }
                    S.editing = '';
                    toast('已保存');
                    await load(true);
                }
            } catch (err) {
                toast(err.message || '操作失败', true);
            }
        });
    }

    bindEvents();
    renderCfg();
    load();
    setInterval(function () {
        if (!S.editing && $('newKey').hidden) load(true);
    }, 20000);
})();
