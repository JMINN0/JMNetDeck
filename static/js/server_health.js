/* VPS 心跳通知栈（2026-11-24）
 * 首页 transfer.html 和服务器页 server.html 共用；嵌入式 iframe 不画，交给外层页面。
 * 只做三件事：拉 /apps/server/api/health、画通知卡片、把 ack 发给后端。
 */
(function () {
    'use strict';
    if (window.__jmHealthUI) return;
    window.__jmHealthUI = true;
    // 预览卡 / 应用 iframe 里不画通知栈（外层首页画），但仍把状态提供给 server.js
    var EMBEDDED = false;
    try { EMBEDDED = window.top !== window.self; } catch (e) { EMBEDDED = true; }

    var API = '/apps/server/api/health';
    var POLL_MS = 15000;
    var LS_HIDE = 'jm_health_hide';
    /* 【20261124】服务器页已经有 VPS 诊断卡和心跳徽标，不再画右下角浮动告警，
       避免同一个状态出现两张卡、手机上还挡住诊断按钮。 */
    var HAS_DIAG_CARD = false;
    try { HAS_DIAG_CARD = !!document.getElementById('vpsDiagHost'); } catch (e) {}
    var NEXT_OPTIONS = [
        ['30', '30 分钟'], ['60', '1 小时'], ['360', '6 小时'],
        ['1440', '1 天'], ['4320', '3 天'], ['10080', '7 天'],
        ['14400', '10 天'], ['custom', '自定义…']
    ];

    var S = { servers: [], settings: null, prevDown: {}, downAt: {}, loaded: false, hidden: {}, subs: [], timer: null, liftTimer: null };

    function esc(s) {
        return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
            return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
        });
    }

    function fmtTime(t) {
        var n = Number(t) || 0;
        if (!n) return '—';
        try {
            return new Date(n * 1000).toLocaleString('zh-CN', { hour12: false });
        } catch (e) { return '—'; }
    }

    function loadHidden() {
        try { S.hidden = JSON.parse(sessionStorage.getItem(LS_HIDE) || '{}') || {}; } catch (e) { S.hidden = {}; }
    }

    function saveHidden() {
        try { sessionStorage.setItem(LS_HIDE, JSON.stringify(S.hidden)); } catch (e) {}
    }

    function reasonText(sv) {
        var note = sv.note || '';
        if (sv.deep === 'host_alive_port_closed') {
            return (note ? note + '；' : '') + '主机在线但端口关闭';
        }
        if (sv.deep === 'host_dead') {
            return (note ? note + '；' : '') + '主机无响应';
        }
        return note || '检测失败';
    }

    function injectStyle() {
        if (document.getElementById('jmHealthStyle')) return;
        var css = '' +
            '#jmHealthStack{position:fixed;right:16px;bottom:calc(16px + env(safe-area-inset-bottom,0px));' +
            'z-index:8500;display:flex;flex-direction:column;gap:10px;' +
            'width:min(430px,calc(100vw - 32px));pointer-events:none}' +
            '#jmHealthStack .jm-hcard{pointer-events:auto;background:#12161b;border:1px solid rgba(239,68,68,.55);' +
            'border-left:4px solid #ef4444;border-radius:10px;color:#e8eaed;font-size:12px;line-height:1.65;' +
            'padding:10px 12px;box-shadow:0 10px 28px rgba(0,0,0,.6);box-sizing:border-box}' +
            '#jmHealthStack .jm-hrow{display:flex;align-items:center;gap:7px;min-width:0}' +
            '#jmHealthStack .jm-hdot{width:8px;height:8px;border-radius:50%;background:#ef4444;flex:0 0 auto;' +
            'box-shadow:0 0 0 3px rgba(239,68,68,.18)}' +
            '#jmHealthStack .jm-htitle{font-weight:700;color:#fca5a5;flex:0 0 auto}' +
            '#jmHealthStack .jm-hx{margin-left:auto;background:none;border:0;color:#8b95a1;font-size:16px;line-height:1;' +
            'cursor:pointer;padding:0 2px;flex:0 0 auto}' +
            '#jmHealthStack .jm-hx:hover{color:#e8eaed}' +
            '#jmHealthStack .jm-hname{font-size:13px;font-weight:600;color:#e8eaed;margin-top:4px;' +
            'overflow:hidden;text-overflow:ellipsis;white-space:nowrap}' +
            '#jmHealthStack .jm-haddr{font-family:Consolas,monospace;color:#9ba3ad;font-size:11.5px}' +
            '#jmHealthStack .jm-hmeta{color:#9ba3ad;margin-top:3px}' +
            '#jmHealthStack .jm-hmeta b{color:#fca5a5}' +
            '#jmHealthStack .jm-hreason{color:#f0a35e;margin-top:2px}' +
            '#jmHealthStack .jm-hact{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-top:8px;' +
            'padding-top:8px;border-top:1px solid #252b33}' +
            '#jmHealthStack .jm-hbtn{background:#1b2027;border:1px solid #343b45;color:#d7dbe0;border-radius:7px;' +
            'padding:5px 9px;font-size:12px;cursor:pointer;font-family:inherit}' +
            '#jmHealthStack .jm-hbtn:hover{border-color:#ef4444;color:#fca5a5}' +
            '#jmHealthStack .jm-hnext{display:inline-flex;align-items:center;gap:5px;color:#9ba3ad;font-size:12px;margin-left:auto}' +
            '#jmHealthStack .jm-hsel{background:#0b0e11;border:1px solid #343b45;color:#d7dbe0;border-radius:7px;' +
            'padding:4px 6px;font-size:12px;font-family:inherit;max-width:130px}' +
            '#jmHealthStack .jm-hok{pointer-events:auto;background:#0f1a13;border:1px solid rgba(34,197,94,.55);' +
            'border-left:4px solid #22c55e;border-radius:10px;color:#c9f5d8;font-size:12px;padding:9px 12px;' +
            'box-shadow:0 10px 28px rgba(0,0,0,.5)}' +
            '#jmHealthStack .jm-hmuted{pointer-events:auto;color:#8b95a1;font-size:11.5px;text-align:right}' +
            '#jmHealthStack .jm-hmuted button{background:none;border:0;color:#22c55e;cursor:pointer;font-size:11.5px;' +
            'padding:0 0 0 4px;font-family:inherit}' +
            '@media(max-width:560px){#jmHealthStack{right:8px;width:calc(100vw - 16px)}}';
        var st = document.createElement('style');
        st.id = 'jmHealthStyle';
        st.textContent = css;
        (document.head || document.documentElement).appendChild(st);
    }

    function stack() {
        var el = document.getElementById('jmHealthStack');
        if (!el) {
            el = document.createElement('div');
            el.id = 'jmHealthStack';
            document.body.appendChild(el);
        }
        return el;
    }

    function liftOverDiagBar() {
        var el = document.getElementById('jmHealthStack');
        if (!el) return;
        var lifted = false;
        var h = 0;
        try {
            var bar = document.getElementById('diagResultBar');
            if (bar) {
                var cs = window.getComputedStyle(bar);
                if (cs.display !== 'none' && cs.visibility !== 'hidden') {
                    lifted = true;
                    h = bar.offsetHeight || 0;
                }
            }
        } catch (e) {}
        el.style.bottom = lifted
            ? 'calc(' + (16 + h + 10) + 'px + env(safe-area-inset-bottom,0px))'
            : 'calc(16px + env(safe-area-inset-bottom,0px))';
    }

    function startLiftTimer() {
        if (S.liftTimer) return;
        S.liftTimer = setInterval(function () {
            var el = document.getElementById('jmHealthStack');
            var host = document.getElementById('jmHealthCards');
            var hasToast = el && el.querySelector('.jm-hok');
            if (!el || ((!host || !host.children.length) && !hasToast)) {
                clearInterval(S.liftTimer);
                S.liftTimer = null;
                return;
            }
            liftOverDiagBar();
        }, 1000);
    }

    function post(path, body) {
        return fetch(API + path, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-JM-Panel': '1' },
            body: JSON.stringify(body || {})
        }).then(function (r) {
            if (r.status === 401) throw new Error('需要密码验证');
            return r.json();
        });
    }

    function toastOk(msg) {
        if (EMBEDDED || HAS_DIAG_CARD) return;
        var el = stack();
        var ok = document.createElement('div');
        ok.className = 'jm-hok';
        ok.textContent = msg;
        el.appendChild(ok);
        startLiftTimer();
        setTimeout(function () {
            if (ok.parentNode) ok.parentNode.removeChild(ok);
        }, 3000);
    }

    function mutedLine(rows) {
        // 静音是持久设置，恢复后也要留一个入口，否则用户没地方点回来
        var muted = rows.filter(function (r) { return r.muted; });
        if (!muted.length) return null;
        var div = document.createElement('div');
        div.className = 'jm-hmuted';
        div.appendChild(document.createTextNode('已静音 ' + muted.length + ' 台（' +
            muted.map(function (r) { return r.name || r.id; }).join('、') + '）'));
        var b = document.createElement('button');
        b.type = 'button';
        b.textContent = '恢复提示';
        b.onclick = function () {
            var jobs = muted.map(function (r) { return post('/ack', { id: r.id, action: 'unmute' }); });
            Promise.all(jobs).then(function () { refresh(true); }).catch(function () {});
        };
        div.appendChild(b);
        return div;
    }

    function card(sv) {
        var el = document.createElement('div');
        el.className = 'jm-hcard';
        el.dataset.id = sv.id;
        var row = document.createElement('div');
        row.className = 'jm-hrow';
        row.innerHTML = '<span class="jm-hdot"></span><span class="jm-htitle">管理面不可达</span>';
        var x = document.createElement('button');
        x.type = 'button';
        x.className = 'jm-hx';
        x.title = '本次隐藏，刷新后回来';
        x.textContent = '×';
        x.onclick = function () {
            S.hidden[sv.id] = 1;
            saveHidden();
            render();
        };
        row.appendChild(x);
        el.appendChild(row);

        var name = document.createElement('div');
        name.className = 'jm-hname';
        name.textContent = sv.name || sv.id;
        el.appendChild(name);

        var addr = document.createElement('div');
        addr.className = 'jm-haddr';
        /* 【20261209】显示实际用的地址和地址族。
           有这个信息，用户才知道现在是 IPv6 直连还是走了 IPv4（可能经代理）。 */
        var _uh = sv.used_host || sv.host || '';
        var _uf = sv.used_family || '';
        var _famLabel = _uf === 'v6' ? 'IPv6' : (_uf === 'v4' ? 'IPv4' : '');
        addr.textContent = _uh + ':' + (sv.port || '') +
            (_famLabel ? '（' + _famLabel + '）' : '');
        el.appendChild(addr);

        var meta = document.createElement('div');
        meta.className = 'jm-hmeta';
        meta.innerHTML = '连续失败 <b>' + esc(sv.fail_count || 0) + '</b> 次 · 最后成功：' + esc(fmtTime(sv.last_ok));
        el.appendChild(meta);

        var reason = document.createElement('div');
        reason.className = 'jm-hreason';
        reason.textContent = '原因：' + reasonText(sv);
        el.appendChild(reason);

        var nextLine = document.createElement('div');
        nextLine.className = 'jm-hmeta';
        nextLine.textContent = '下次检测：' + (Number(sv.next_check) > Number(sv.last_check) ? fmtTime(sv.next_check) : '马上');
        el.appendChild(nextLine);

        var act = document.createElement('div');
        act.className = 'jm-hact';

        var mute = document.createElement('button');
        mute.type = 'button';
        mute.className = 'jm-hbtn';
        mute.textContent = '不再提示这台服务器';
        mute.onclick = function () {
            mute.disabled = true;
            post('/ack', { id: sv.id, action: 'mute' }).then(function (r) {
                if (!r || r.ok === false) throw new Error((r && r.error) || '操作失败');
                return refresh(true);
            }).catch(function (e) {
                mute.disabled = false;
                toastOk('操作失败：' + e.message);
            });
        };
        act.appendChild(mute);

        var wrap = document.createElement('label');
        wrap.className = 'jm-hnext';
        wrap.appendChild(document.createTextNode('下次检测'));
        var sel = document.createElement('select');
        sel.className = 'jm-hsel';
        var ph = document.createElement('option');
        ph.value = '';
        ph.textContent = '选择…';
        sel.appendChild(ph);
        NEXT_OPTIONS.forEach(function (op) {
            var o = document.createElement('option');
            o.value = op[0];
            o.textContent = op[1];
            sel.appendChild(o);
        });
        sel.onchange = function () {
            var v = sel.value;
            sel.value = '';
            if (!v) return;
            var minutes = 0;
            if (v === 'custom') {
                var raw = window.prompt('输入分钟数（30–14400）', '120');
                if (raw == null) return;
                minutes = parseInt(raw, 10);
                if (!isFinite(minutes) || minutes < 30 || minutes > 14400) {
                    toastOk('分钟数必须在 30–14400 之间');
                    return;
                }
            } else {
                minutes = parseInt(v, 10);
            }
            post('/ack', { id: sv.id, action: 'next', minutes: minutes }).then(function (r) {
                if (!r || r.ok === false) throw new Error((r && r.error) || '操作失败');
                return refresh(true);
            }).catch(function (e) {
                toastOk('操作失败：' + e.message);
            });
        };
        wrap.appendChild(sel);
        act.appendChild(wrap);
        el.appendChild(act);
        return el;
    }

    function render() {
        if (EMBEDDED || HAS_DIAG_CARD) { notifySubs(); return; }
        injectStyle();
        var el = stack();
        var host = document.getElementById('jmHealthCards');
        if (!host) {
            host = document.createElement('div');
            host.id = 'jmHealthCards';
            host.style.cssText = 'display:flex;flex-direction:column;gap:10px;pointer-events:none';
            el.insertBefore(host, el.firstChild);
        }
        var rows = S.servers || [];
        var down = rows.filter(function (r) { return r.down && !r.muted && !S.hidden[r.id]; });
        // 新的在上：按判定掉线的时间倒序，后来的卡片压在最上面
        down.sort(function (a, b) { return (S.downAt[b.id] || 0) - (S.downAt[a.id] || 0); });
        host.innerHTML = '';
        down.forEach(function (sv) { host.appendChild(card(sv)); });
        var ml = mutedLine(rows);
        if (ml) host.appendChild(ml);
        if (host.children.length) {
            liftOverDiagBar();
            startLiftTimer();
        }
        notifySubs();
    }

    function notifySubs() {
        S.subs.slice().forEach(function (fn) {
            try { fn(S.servers, S.settings); } catch (e) {}
        });
    }

    function refresh(silent) {
        if (document.hidden) return Promise.resolve();
        return fetch(API, { cache: 'no-store', credentials: 'same-origin' }).then(function (r) {
            if (r.status === 401) return null;
            return r.json();
        }).then(function (d) {
            if (!d || d.ok === false) return;
            var first = !S.loaded;
            var newDown = {};
            var recovered = [];
            (d.servers || []).forEach(function (sv) {
                newDown[sv.id] = !!sv.down;
                if (sv.down) {
                    if (!S.downAt[sv.id]) S.downAt[sv.id] = first ? 0 : Date.now();
                } else {
                    delete S.downAt[sv.id];
                }
            });
            if (!first) {
                (d.servers || []).forEach(function (sv) {
                    if (S.prevDown[sv.id] && !sv.down) {
                        recovered.push(sv);
                    }
                });
            }
            S.prevDown = newDown;
            S.servers = d.servers || [];
            S.settings = d.settings || null;
            S.loaded = true;
            render();
            // 先重画再弹「已恢复」，否则会被 render 的清空动作吃掉
            recovered.forEach(function (sv) {
                toastOk('已恢复：' + (sv.name || sv.id) + '（' + (sv.host || '') + '）');
            });
        }).catch(function () {
            if (!silent) { /* 页面还在登录时保持安静 */ }
        });
    }

    function subscribe(fn) {
        if (typeof fn !== 'function') return function () {};
        S.subs.push(fn);
        if (S.loaded) { try { fn(S.servers, S.settings); } catch (e) {} }
        return function () {
            var i = S.subs.indexOf(fn);
            if (i >= 0) S.subs.splice(i, 1);
        };
    }

    function boot() {
        // 访客视图没有服务器/通知面板，不启动管理轮询
        if (document.body.classList.contains('jm-guest')) return;
        loadHidden();
        if (!EMBEDDED) {
            injectStyle();
            stack();
        }
        refresh(true);
        if (S.timer) clearInterval(S.timer);
        S.timer = setInterval(function () {
            if (document.hidden) return;
            refresh(true);
        }, POLL_MS);
        document.addEventListener('visibilitychange', function () {
            if (!document.hidden) refresh(true);
        });
    }

    window.JMSrvHealth = {
        refresh: refresh,
        subscribe: subscribe,
        state: function () { return { servers: S.servers, settings: S.settings }; }
    };

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', boot);
    } else {
        boot();
    }
})();
