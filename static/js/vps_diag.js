/* VPS 一键诊断前端（2026-11-24）
 * 服务器页和首页共用：卡片 + 四标签详情弹窗 + 复制。
 * 数据只来自 /apps/server/api/diag*，不接第三方。
 */
(function () {
    'use strict';
    if (window.JMVpsDiag) return;
    window.JMVpsDiag = true;

    var API = '/apps/server/api';
    var STATE_POLL_MS = 30000;
    var RUN_POLL_MS = 2000;
    var S = {
        sid: null,
        host: null,
        autoServer: false,
        state: null,
        result: null,
        running: false,
        runT0: 0,
        runTimer: null,
        pollTimer: null,
        modal: null,
        tab: 'overview',
        busy: false,
        lastHint: ''
    };

    var CONF_LABEL = { high: '高', medium: '中', low: '低' };
    var LEVEL_LABEL = { ok: '正常', warn: '部分不可达', err: '掉线', '': '未检测' };
    var SCOPE_LABEL = { ipv4: 'IPv4', ipv6: 'IPv6', port: '端口', ssh: 'SSH', local: '本机', route: '路由' };

    function esc(s) {
        return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
            return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
        });
    }

    function fmtTime(t) {
        var n = Number(t) || 0;
        if (!n) return '—';
        try { return new Date(n * 1000).toLocaleString('zh-CN', { hour12: false }); }
        catch (e) { return '—'; }
    }

    function fmtMs(v) {
        if (v == null || v === '') return '—';
        return Number(v) + ' ms';
    }

    function levelOf(d) {
        var lv = (d && d.level) || '';
        if (lv) return lv;
        var v = (d && d.verdict) || '';
        if (v === 'ok') return 'ok';
        if (v === 'port_filtered' || v === 'local_issue') return 'warn';
        if (v === 'unreachable' || v === 'server_down') return 'err';
        return '';
    }

    function confBadge(c) {
        if (!c) return '';
        return '<span class="vpsd-conf" data-conf="' + esc(c) + '">' + esc(CONF_LABEL[c] || c) + '</span>';
    }

    function toast(msg, bad) {
        var el = document.getElementById('srvToast');
        if (el) {
            el.textContent = msg;
            el.className = 'srv-toast show' + (bad ? ' err' : '');
            clearTimeout(el._vpsdT);
            el._vpsdT = setTimeout(function () { el.className = 'srv-toast'; }, 2800);
            return;
        }
        var t = document.getElementById('vpsdToast');
        if (!t) {
            t = document.createElement('div');
            t.id = 'vpsdToast';
            t.className = 'vpsd-toast';
            document.body.appendChild(t);
        }
        t.textContent = msg;
        t.className = 'vpsd-toast show' + (bad ? ' err' : '');
        clearTimeout(t._vpsdT);
        t._vpsdT = setTimeout(function () { t.className = 'vpsd-toast'; }, 2800);
    }

    function apiGet(path) {
        return fetch(API + path, { cache: 'no-store', credentials: 'same-origin' }).then(function (r) {
            if (r.status === 401) throw new Error('需要密码验证');
            return r.json();
        });
    }

    function apiPost(path) {
        return fetch(API + path, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-JM-Panel': '1' },
            credentials: 'same-origin'
        }).then(function (r) {
            if (r.status === 401) throw new Error('需要密码验证');
            return r.json();
        });
    }

    /* ---------------- 样式 ---------------- */
    function injectStyle() {
        if (document.getElementById('vpsdStyle')) return;
        var css = [
            '.vpsd-host{min-width:0}',
            '.vpsd-home-host{min-width:0;margin-bottom:16px}',
            '.vpsd-card{background:#12161b;border:1px solid #252b33;border-radius:14px;padding:14px 16px;' +
                'display:flex;gap:14px;align-items:center;justify-content:space-between;flex-wrap:wrap;' +
                'min-width:0;box-sizing:border-box}',
            '.vpsd-card[data-level="ok"]{border-left:4px solid #22c55e}',
            '.vpsd-card[data-level="warn"]{border-left:4px solid #f59e0b}',
            '.vpsd-card[data-level="err"]{border-left:4px solid #ef4444}',
            '.vpsd-card[data-level=""]{border-left:4px solid #4b5563}',
            '.vpsd-main{min-width:0;flex:1 1 360px}',
            '.vpsd-line{display:flex;align-items:center;gap:8px;flex-wrap:wrap;min-width:0}',
            '.vpsd-dot{width:9px;height:9px;border-radius:50%;flex:0 0 auto;background:#4b5563}',
            '.vpsd-card[data-level="ok"] .vpsd-dot{background:#22c55e;box-shadow:0 0 0 3px rgba(34,197,94,.16)}',
            '.vpsd-card[data-level="warn"] .vpsd-dot{background:#f59e0b;box-shadow:0 0 0 3px rgba(245,158,11,.16)}',
            '.vpsd-card[data-level="err"] .vpsd-dot{background:#ef4444;box-shadow:0 0 0 3px rgba(239,68,68,.16)}',
            '.vpsd-title{font-size:12px;color:#9ba3ad;font-weight:600;letter-spacing:.3px}',
            '.vpsd-name{font-size:13px;color:#e8eaed;font-weight:600;min-width:0;overflow-wrap:anywhere}',
            '.vpsd-conf{font-size:10.5px;border-radius:999px;padding:2px 8px;border:1px solid #343b45;color:#9ba3ad;white-space:nowrap}',
            '.vpsd-conf[data-conf="high"]{color:#22c55e;border-color:rgba(34,197,94,.45)}',
            '.vpsd-conf[data-conf="medium"]{color:#f59e0b;border-color:rgba(245,158,11,.45)}',
            '.vpsd-conf[data-conf="low"]{color:#fca5a5;border-color:rgba(239,68,68,.4)}',
            '.vpsd-summary{margin-top:7px;font-size:13px;line-height:1.65;color:#d7dbe0;overflow-wrap:anywhere}',
            '.vpsd-summary.running{color:#fbbf24}',
            '.vpsd-meta{margin-top:5px;font-size:11px;color:#7f8996;line-height:1.55;overflow-wrap:anywhere}',
            '.vpsd-actions{display:flex;gap:8px;flex-wrap:wrap;align-items:center;flex:0 0 auto}',
            '.vpsd-btn{background:#1b2027;border:1px solid #343b45;color:#d7dbe0;border-radius:8px;' +
                'padding:7px 12px;font-size:12px;cursor:pointer;font-family:inherit;white-space:nowrap}',
            '.vpsd-btn:hover{border-color:#5b6b7f;color:#fff}',
            '.vpsd-btn.primary{border-color:rgba(59,130,246,.6);color:#cfe2ff;background:rgba(59,130,246,.12)}',
            '.vpsd-btn:disabled{opacity:.45;cursor:not-allowed}',
            '.vpsd-muted{color:#7f8996}',
            '.vpsd-ok{color:#22c55e}',
            '.vpsd-bad{color:#fca5a5}',
            '.vpsd-warn{color:#fbbf24}',
            '.vpsd-toast{position:fixed;right:20px;bottom:20px;z-index:13000;max-width:min(460px,calc(100vw - 40px));' +
                'background:#12161b;border:1px solid #343b45;border-left:3px solid #3b82f6;color:#e8eaed;' +
                'border-radius:10px;padding:10px 13px;font-size:12px;line-height:1.6;opacity:0;' +
                'transform:translateY(8px);transition:.2s;pointer-events:none}',
            '.vpsd-toast.show{opacity:1;transform:none}',
            '.vpsd-toast.err{border-left-color:#ef4444}',
            /* modal */
            '.vpsd-overlay{position:fixed;inset:0;background:rgba(5,7,9,.78);z-index:12000;display:flex;' +
                'align-items:center;justify-content:center;padding:12px;box-sizing:border-box}',
            '.vpsd-overlay[hidden]{display:none}',
            '.vpsd-dialog{width:min(920px,calc(100vw - 24px));max-height:min(88dvh,920px);background:#0f1318;' +
                'border:1px solid #2b323b;border-radius:16px;display:flex;flex-direction:column;overflow:hidden;' +
                'box-shadow:0 24px 80px rgba(0,0,0,.7);color:#e8eaed}',
            '.vpsd-head{display:flex;flex:0 0 auto;align-items:flex-start;gap:12px;padding:14px 16px 10px;border-bottom:1px solid #232a32;' +
                'min-width:0}',
            '.vpsd-head-main{min-width:0;flex:1 1 auto}',
            '.vpsd-head-title{font-size:15px;font-weight:700;display:flex;align-items:center;gap:8px;flex-wrap:wrap;' +
                'overflow-wrap:anywhere}',
            '.vpsd-head-sub{font-size:11px;color:#7f8996;margin-top:4px;overflow-wrap:anywhere}',
            '.vpsd-x{background:none;border:0;color:#8b95a1;font-size:24px;line-height:1;cursor:pointer;padding:0 4px;' +
                'flex:0 0 auto}',
            '.vpsd-x:hover{color:#fff}',
            '.vpsd-tabs{display:flex;flex:0 0 auto;gap:4px;padding:8px 12px;border-bottom:1px solid #232a32;flex-wrap:nowrap;' +
                'overflow-x:auto;scrollbar-width:none}',
            '.vpsd-tabs::-webkit-scrollbar{display:none}',
            '.vpsd-tab{background:transparent;border:1px solid transparent;color:#9ba3ad;border-radius:8px;' +
                'padding:6px 12px;font-size:12px;cursor:pointer;white-space:nowrap;font-family:inherit}',
            '.vpsd-tab.active{background:rgba(243,244,246,.08);border-color:#343b45;color:#fff}',
            '.vpsd-body{padding:14px 16px;overflow-y:auto;overflow-x:hidden;min-height:0;flex:1 1 auto;' +
                'scrollbar-width:thin;scrollbar-color:#2b323b #0f1318}',
            '.vpsd-body::-webkit-scrollbar{width:8px}',
            '.vpsd-body::-webkit-scrollbar-thumb{background:#2b323b;border-radius:8px}',
            '.vpsd-section{display:none}',
            '.vpsd-section.active{display:block}',
            '.vpsd-hero{border:1px solid #2b323b;border-radius:12px;padding:12px 14px;background:#12161b;' +
                'border-left-width:4px}',
            '.vpsd-hero[data-level="ok"]{border-left-color:#22c55e}',
            '.vpsd-hero[data-level="warn"]{border-left-color:#f59e0b}',
            '.vpsd-hero[data-level="err"]{border-left-color:#ef4444}',
            '.vpsd-hero[data-level=""]{border-left-color:#4b5563}',
            '.vpsd-hero p{margin:0;font-size:13.5px;line-height:1.7;overflow-wrap:anywhere}',
            '.vpsd-kv{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin-top:12px}',
            '.vpsd-kv > div{background:#12161b;border:1px solid #232a32;border-radius:10px;padding:9px 11px;min-width:0}',
            '.vpsd-kv .k{font-size:10.5px;color:#7f8996}',
            '.vpsd-kv .v{font-size:12.5px;margin-top:3px;overflow-wrap:anywhere}',
            '.vpsd-h{font-size:12px;color:#9ba3ad;font-weight:600;margin:16px 0 8px;display:flex;align-items:center;gap:7px}',
            '.vpsd-list{margin:0;padding-left:18px;font-size:12.5px;line-height:1.75;color:#cfd5dc}',
            '.vpsd-list li{margin-bottom:4px;overflow-wrap:anywhere}',
            '.vpsd-list.warn li::marker{color:#f59e0b}',
            '.vpsd-timeline{display:flex;flex-direction:column;gap:6px}',
            '.vpsd-tl-row{display:flex;gap:10px;font-size:12px;color:#cfd5dc;align-items:baseline}',
            '.vpsd-tl-row .t{font-family:Consolas,monospace;color:#7f8996;min-width:92px}',
            '.vpsd-chip{display:inline-block;font-size:10.5px;border:1px solid #343b45;border-radius:999px;' +
                'padding:2px 8px;color:#9ba3ad;margin:0 4px 4px 0}',
            '.vpsd-net{display:grid;grid-template-columns:1fr 1fr;gap:12px}',
            '.vpsd-netcol{background:#12161b;border:1px solid #232a32;border-radius:12px;padding:10px 12px;min-width:0}',
            '.vpsd-netcol h4{margin:0 0 8px;font-size:12.5px;color:#e8eaed}',
            '.vpsd-row{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:8px;padding:6px 0;' +
                'border-bottom:1px solid #1b2129;font-size:12px;align-items:baseline}',
            '.vpsd-row:last-child{border-bottom:none}',
            '.vpsd-row .k{color:#9ba3ad;min-width:0;overflow-wrap:anywhere}',
            '.vpsd-row .v{text-align:right;font-family:Consolas,monospace;font-size:11.5px;overflow-wrap:anywhere}',
            '.vpsd-note{font-size:11.5px;color:#7f8996;line-height:1.6;margin-top:8px}',
            '.vpsd-table{width:100%;border-collapse:collapse;table-layout:fixed;font-size:11.5px}',
            '.vpsd-table th,.vpsd-table td{border-bottom:1px solid #1b2129;padding:6px 6px;text-align:left;' +
                'vertical-align:top;overflow-wrap:anywhere;word-break:break-word}',
            '.vpsd-table th{color:#7f8996;font-weight:600;font-size:10.5px}',
            '.vpsd-table tr.last td{background:rgba(245,158,11,.09);color:#fbbf24}',
            '.vpsd-cmd{border:1px solid #232a32;border-radius:10px;margin-bottom:8px;background:#0b0f14;overflow:hidden}',
            '.vpsd-cmd summary{cursor:pointer;padding:8px 10px;font-size:12px;color:#cfd5dc;overflow-wrap:anywhere}',
            '.vpsd-cmd summary .st{font-family:Consolas,monospace;font-size:10.5px;margin-left:6px}',
            '.vpsd-pre{margin:0;padding:10px;max-height:240px;overflow:auto;font-family:Consolas,monospace;' +
                'font-size:11px;line-height:1.55;color:#cfd5dc;white-space:pre-wrap;overflow-wrap:anywhere;' +
                'border-top:1px solid #1b2129}',
            '.vpsd-empty{padding:28px 12px;text-align:center;color:#8b95a1;font-size:12.5px;line-height:1.8}',
            '.vpsd-foot{display:flex;flex:0 0 auto;gap:8px;align-items:center;justify-content:flex-end;flex-wrap:wrap;' +
                'padding:10px 12px;border-top:1px solid #232a32;background:#0c1015}',
            '.vpsd-foot .hint{margin-right:auto;font-size:11px;color:#7f8996;overflow-wrap:anywhere}',
            '@media(max-width:720px){' +
                '.vpsd-overlay{padding:0}' +
                '.vpsd-dialog{width:100vw;height:100dvh;max-height:100dvh;border-radius:0;border:0}' +
                '.vpsd-head{padding:12px 12px 8px}' +
                '.vpsd-tabs{padding:6px 8px}' +
                '.vpsd-body{padding:12px}' +
                '.vpsd-net{grid-template-columns:1fr}' +
                '.vpsd-card{padding:12px;gap:10px}' +
                '.vpsd-actions{width:100%}' +
                '.vpsd-actions .vpsd-btn{flex:1 1 auto}' +
                '.vpsd-foot{justify-content:stretch}' +
                '.vpsd-foot .hint{width:100%}' +
                '.vpsd-foot .vpsd-btn{flex:1 1 45%}' +
            '}' +
            '@media(max-width:720px){body.vpsd-home-mounted #jmHealthStack{display:none!important}}'
        ].join('');
        var st = document.createElement('style');
        st.id = 'vpsdStyle';
        st.textContent = css;
        (document.head || document.documentElement).appendChild(st);
    }

    /* ---------------- 卡片 ---------------- */
    function blankState() {
        return {
            level: '', summary: '未检测：点「一键诊断」检查本机到服务器的线路，全程只在本机探测。',
            confidence: '', ts: 0, verdict: '', name: '', host: '', port: '', elapsed_ms: 0,
            scope: [], ssh: 0, running: false
        };
    }

    function currentRow() {
        var d = S.state || {};
        var rows = d.servers || [];
        for (var i = 0; i < rows.length; i++) {
            if (rows[i].id === S.sid) return rows[i];
        }
        return null;
    }

    function cardData() {
        var r = S.result && S.result.conclusion ? {
            level: levelOf(S.result.conclusion),
            summary: S.result.conclusion.summary || '',
            confidence: S.result.conclusion.confidence || '',
            verdict: S.result.conclusion.verdict || '',
            ts: S.result.finished || 0,
            name: S.result.name || '',
            host: S.result.host || '',
            port: S.result.port || '',
            elapsed_ms: S.result.elapsed_ms || 0,
            scope: S.result.conclusion.scope || [],
            ssh: (S.result.ssh && S.result.ssh.ran) ? 1 : 0
        } : (currentRow() || blankState());
        if (!r.name && S.result) r.name = S.result.name || '';
        return r;
    }

    function cardHtml() {
        var d = cardData();
        var lv = S.running ? 'warn' : (d.level || '');
        var summary = S.running ? '正在诊断…' : (d.summary || blankState().summary);
        var meta = [];
        if (S.running) {
            meta.push('<span class="vpsd-warn">诊断进行中，最多 25 秒</span>');
        } else if (d.ts) {
            meta.push('诊断 ' + esc(fmtTime(d.ts)));
            if (d.elapsed_ms) meta.push('耗时 ' + (Number(d.elapsed_ms) / 1000).toFixed(1) + ' 秒');
            if (d.ssh) meta.push('含 SSH 深度诊断');
            else meta.push('未运行深度诊断');
        } else {
            meta.push('本机探测 · 不接第三方 · 不自动 SSH');
        }
        var name = d.name || d.host || '';
        if (d.host && name !== d.host) name += '（' + d.host + (d.port ? ':' + d.port : '') + '）';
        return '' +
            '<div class="vpsd-card" data-level="' + esc(lv) + '">' +
                '<div class="vpsd-main">' +
                    '<div class="vpsd-line">' +
                        '<span class="vpsd-dot"></span>' +
                        '<span class="vpsd-title">VPS 诊断</span>' +
                        (name ? '<span class="vpsd-name">' + esc(name) + '</span>' : '') +
                        (d.confidence && !S.running ? confBadge(d.confidence) : '') +
                        '<span class="vpsd-conf">' + esc(S.running ? '诊断中' : (LEVEL_LABEL[lv] || '未检测')) + '</span>' +
                    '</div>' +
                    '<div class="vpsd-summary' + (S.running ? ' running' : '') + '" data-role="summary">' + esc(summary) + '</div>' +
                    '<div class="vpsd-meta">' + meta.join(' · ') + '</div>' +
                '</div>' +
                '<div class="vpsd-actions">' +
                    '<button type="button" class="vpsd-btn primary" data-act="run"' + (S.running ? ' disabled' : '') + '>' +
                        (S.running ? '诊断中…' : '一键诊断') + '</button>' +
                    '<button type="button" class="vpsd-btn" data-act="detail">查看详细</button>' +
                    '<button type="button" class="vpsd-btn" data-act="copy">复制给 AI</button>' +
                '</div>' +
            '</div>';
    }

    function renderCard() {
        if (!S.host) return;
        S.host.innerHTML = cardHtml();
    }

    function renderRunning() {
        if (!S.host) return;
        var el = S.host.querySelector('.vpsd-card');
        if (!el) { renderCard(); return; }
        el.setAttribute('data-level', 'warn');
        var sum = el.querySelector('[data-role="summary"]');
        if (sum) {
            var sec = Math.max(0, (Date.now() - S.runT0) / 1000);
            sum.textContent = '正在诊断… ' + sec.toFixed(1) + ' 秒 / 25 秒（本地探测，不自动 SSH）';
            sum.className = 'vpsd-summary running';
        }
        var btns = el.querySelectorAll('button');
        for (var i = 0; i < btns.length; i++) btns[i].disabled = true;
    }

    function startRunTimer() {
        stopRunTimer();
        S.runT0 = Date.now();
        S.runTimer = setInterval(renderRunning, 200);
    }

    function stopRunTimer() {
        if (S.runTimer) { clearInterval(S.runTimer); S.runTimer = null; }
    }

    function bindHost() {
        if (!S.host || S.host._vpsdBound) return;
        S.host._vpsdBound = true;
        S.host.addEventListener('click', function (e) {
            var b = e.target.closest ? e.target.closest('[data-act]') : null;
            if (!b) return;
            var act = b.getAttribute('data-act');
            if (act === 'run') runDiag(false);
            else if (act === 'detail') openDetail();
            else if (act === 'copy') copyText('short');
        });
    }

    function mount(host, opts) {
        if (!host) return;
        injectStyle();
        S.host = host;
        S.autoServer = !!(opts && opts.autoServer);
        bindHost();
        renderCard();
        if (S.autoServer) loadState();
        startStatePoll();
    }

    function setServer(sid) {
        if (!sid) return;
        if (String(sid) === String(S.sid)) {
            if (!S.result) loadLast();
            return;
        }
        S.sid = String(sid);
        S.result = null;
        renderCard();
        loadLast();
        loadState();
    }

    function startStatePoll() {
        if (S.pollTimer) clearInterval(S.pollTimer);
        S.pollTimer = setInterval(function () {
            if (document.hidden) return;
            loadState();
        }, S.running ? RUN_POLL_MS : STATE_POLL_MS);
    }

    function loadState() {
        return apiGet('/diag/state').then(function (d) {
            if (!d || d.ok === false) return;
            S.state = d;
            if (!S.sid) {
                var rows = d.servers || [];
                if (rows.length) S.sid = rows[0].id;
            }
            var row = currentRow();
            if (row && row.running && !S.running) {
                S.running = true;
                if (!S.runT0) S.runT0 = Date.now();
                startRunTimer();
                renderCard();
                // 别的页面/标签在诊断，2 秒后回来看结果
                setTimeout(function () { loadState(); }, RUN_POLL_MS);
                return;
            }
            if (!S.running) renderCard();
            if (row && row.ts && (!S.result || row.ts > (S.result.finished || 0))) loadLast();
        }).catch(function () {});
    }

    function loadLast() {
        if (!S.sid) return Promise.resolve();
        return apiGet('/diag/last?id=' + encodeURIComponent(S.sid)).then(function (d) {
            if (d && d.ok && !d.empty && d.result) {
                S.result = d.result;
                if (S.running) {
                    S.running = false;
                    stopRunTimer();
                }
                renderCard();
            }
        }).catch(function () {});
    }

    function runDiag(deep) {
        if (S.running) return;
        if (!S.sid) {
            toast('还没有服务器配置', true);
            return;
        }
        S.running = true;
        S.result = null;
        renderCard();
        startRunTimer();
        if (S.modal && !S.modal.hidden) renderModal();
        var url = '/diag?id=' + encodeURIComponent(S.sid) + (deep ? '&ssh=1' : '');
        apiPost(url).then(function (d) {
            if (!d || d.ok === false) throw new Error((d && d.error) || '诊断失败');
            S.result = d.result || null;
            S.running = false;
            stopRunTimer();
            renderCard();
            if (S.modal && !S.modal.hidden) renderModal();
            var r = (S.result || {}).conclusion || {};
            toast(d.cached ? '已返回 60 秒内缓存结果' : ('诊断完成：' + (r.summary || '').slice(0, 60)), !d.cached && r.level === 'err');
            loadState();
        }).catch(function (e) {
            S.running = false;
            stopRunTimer();
            renderCard();
            toast('诊断失败：' + e.message, true);
        });
    }

    /* ---------------- 详情弹窗 ---------------- */
    function ensureModal() {
        if (S.modal) return S.modal;
        injectStyle();
        var o = document.createElement('div');
        o.className = 'vpsd-overlay';
        o.hidden = true;
        o.innerHTML = '' +
            '<div class="vpsd-dialog" role="dialog" aria-modal="true" aria-label="VPS 诊断详情">' +
                '<div class="vpsd-head">' +
                    '<div class="vpsd-head-main">' +
                        '<div class="vpsd-head-title" id="vpsdTitle">VPS 诊断</div>' +
                        '<div class="vpsd-head-sub" id="vpsdSub">—</div>' +
                    '</div>' +
                    '<button type="button" class="vpsd-x" data-act="close" aria-label="关闭">×</button>' +
                '</div>' +
                '<div class="vpsd-tabs">' +
                    '<button type="button" class="vpsd-tab active" data-tab="overview">概览</button>' +
                    '<button type="button" class="vpsd-tab" data-tab="network">网络</button>' +
                    '<button type="button" class="vpsd-tab" data-tab="route">路由</button>' +
                    '<button type="button" class="vpsd-tab" data-tab="service">服务</button>' +
                '</div>' +
                '<div class="vpsd-body">' +
                    '<section class="vpsd-section active" data-sec="overview"></section>' +
                    '<section class="vpsd-section" data-sec="network"></section>' +
                    '<section class="vpsd-section" data-sec="route"></section>' +
                    '<section class="vpsd-section" data-sec="service"></section>' +
                '</div>' +
                '<div class="vpsd-foot">' +
                    '<span class="hint" id="vpsdHint">复制内容会自动脱敏：UUID、私钥、密码、token、本机 IP。</span>' +
                    '<button type="button" class="vpsd-btn" data-act="copyShort">复制简短结论</button>' +
                    '<button type="button" class="vpsd-btn primary" data-act="copyFull">复制完整证据</button>' +
                '</div>' +
            '</div>';
        document.body.appendChild(o);
        o.addEventListener('click', function (e) {
            if (e.target === o) closeModal();
            var b = e.target.closest ? e.target.closest('[data-act],[data-tab]') : null;
            if (!b) return;
            var act = b.getAttribute('data-act');
            if (act === 'close') closeModal();
            else if (act === 'copyShort') copyText('short');
            else if (act === 'copyFull') copyText('full');
            else if (act === 'runDeep') runDiag(true);
            else if (act === 'run') runDiag(false);
            var tab = b.getAttribute('data-tab');
            if (tab) setTab(tab);
        });
        document.addEventListener('keydown', function (e) {
            if (e.key === 'Escape' && S.modal && !S.modal.hidden) closeModal();
        });
        S.modal = o;
        return o;
    }

    function openDetail() {
        var o = ensureModal();
        o.hidden = false;
        document.body.style.overflow = 'hidden';
        setTab('overview');
        renderModal();
        if (S.sid && !S.result) {
            loadLast().then(function () { renderModal(); });
        }
    }

    function closeModal() {
        if (!S.modal) return;
        S.modal.hidden = true;
        document.body.style.overflow = '';
    }

    function setTab(tab) {
        S.tab = tab || 'overview';
        if (!S.modal) return;
        var tabs = S.modal.querySelectorAll('[data-tab]');
        for (var i = 0; i < tabs.length; i++) {
            tabs[i].classList.toggle('active', tabs[i].getAttribute('data-tab') === S.tab);
        }
        var secs = S.modal.querySelectorAll('[data-sec]');
        for (var j = 0; j < secs.length; j++) {
            secs[j].classList.toggle('active', secs[j].getAttribute('data-sec') === S.tab);
        }
        renderModal();
    }

    function renderModal() {
        if (!S.modal) return;
        var title = S.modal.querySelector('#vpsdTitle');
        var sub = S.modal.querySelector('#vpsdSub');
        var r = S.result;
        var d = cardData();
        if (title) {
            title.innerHTML = 'VPS 诊断 · ' + esc(d.name || d.host || S.sid || '');
            if (d.confidence) title.innerHTML += ' ' + confBadge(d.confidence);
        }
        if (sub) {
            var parts = [];
            if (d.host) parts.push(d.host + (d.port ? ':' + d.port : ''));
            if (d.ts) parts.push('诊断 ' + fmtTime(d.ts));
            if (r && r.elapsed_ms) parts.push('耗时 ' + (Number(r.elapsed_ms) / 1000).toFixed(1) + ' 秒');
            parts.push(S.running ? '诊断进行中' : (LEVEL_LABEL[d.level] || '未检测'));
            sub.textContent = parts.join(' · ');
        }
        var secs = S.modal.querySelectorAll('[data-sec]');
        for (var i = 0; i < secs.length; i++) {
            var name = secs[i].getAttribute('data-sec');
            if (name === 'overview') secs[i].innerHTML = overviewHtml();
            else if (name === 'network') secs[i].innerHTML = networkHtml();
            else if (name === 'route') secs[i].innerHTML = routeHtml();
            else if (name === 'service') secs[i].innerHTML = serviceHtml();
        }
        var hint = S.modal.querySelector('#vpsdHint');
        if (hint) hint.textContent = S.lastHint || '复制内容会自动脱敏：UUID、私钥、密码、token、本机 IP。';
    }

    function emptyHtml() {
        if (S.running) {
            return '<div class="vpsd-empty">正在诊断…<br><span class="vpsd-muted">最多 25 秒；完成后这里会自动刷新。</span></div>';
        }
        return '<div class="vpsd-empty">还没有诊断结果。<br><br>' +
            '<button type="button" class="vpsd-btn primary" data-act="run">运行一键诊断</button>' +
            '<div class="vpsd-note" style="margin-top:10px">默认只做本机探测；在「服务」标签里可以单独运行 SSH 深度诊断。</div></div>';
    }

    function overviewHtml() {
        var r = S.result;
        if (!r || !r.conclusion) return emptyHtml();
        var c = r.conclusion;
        var lv = levelOf(c);
        var h = '';
        h += '<div class="vpsd-hero" data-level="' + esc(lv) + '"><p>' + esc(c.summary || '') + '</p></div>';
        h += '<div class="vpsd-kv">';
        h += '<div><div class="k">判定</div><div class="v">' + esc(c.verdict || '—') + '</div></div>';
        h += '<div><div class="k">置信度</div><div class="v">' + esc(CONF_LABEL[c.confidence] || c.confidence || '—') + '</div></div>';
        h += '<div><div class="k">影响范围</div><div class="v">' + ((c.scope || []).map(function (x) {
            return '<span class="vpsd-chip">' + esc(SCOPE_LABEL[x] || x) + '</span>';
        }).join('') || '无') + '</div></div>';
        h += '<div><div class="k">诊断时间</div><div class="v">' + esc(fmtTime(r.finished)) + '</div></div>';
        h += '<div><div class="k">耗时</div><div class="v">' + (Number(r.elapsed_ms || 0) / 1000).toFixed(1) + ' 秒 / 25 秒</div></div>';
        h += '<div><div class="k">SSH 自检</div><div class="v">' + (r.ssh && r.ssh.ran ? (r.ssh.ok ? '成功' : '失败') : '未运行') + '</div></div>';
        h += '</div>';

        if (r.timeline && r.timeline.length) {
            h += '<div class="vpsd-h">时间线</div><div class="vpsd-timeline">';
            r.timeline.forEach(function (t) {
                h += '<div class="vpsd-tl-row"><span class="t">+' + esc(t.start_ms) + ' ms</span>' +
                    '<span>' + esc(t.step) + '</span><span class="vpsd-muted">' + esc(t.ms) + ' ms' +
                    (t.ok ? '' : '（有错误）') + '</span></div>';
            });
            h += '</div>';
        }
        h += '<div class="vpsd-h">建议</div>';
        h += '<ol class="vpsd-list">' + (c.suggestions || []).map(function (x) {
            return '<li>' + esc(x) + '</li>';
        }).join('') + '</ol>';
        h += '<div class="vpsd-h">证据</div>';
        h += '<ul class="vpsd-list">' + (c.evidence || []).map(function (x) {
            return '<li>' + esc(x) + '</li>';
        }).join('') + '</ul>';
        h += '<div class="vpsd-h">不知道 / 未测</div>';
        h += '<ul class="vpsd-list warn">' + (c.unknown || []).map(function (x) {
            return '<li>' + esc(x) + '</li>';
        }).join('') + '</ul>';
        return h;
    }

    function cell(v) {
        if (!v) return '<span class="vpsd-muted">—</span>';
        if (v.skipped) return '<span class="vpsd-muted">未测</span>';
        if (v.ok) {
            var extra = v.ms != null ? '<span class="vpsd-muted"> ' + esc(v.ms) + ' ms</span>' : '';
            return '<span class="vpsd-ok">通</span>' + extra;
        }
        var txt = esc(v.error || '失败');
        var ms = v.ms != null ? '<span class="vpsd-muted"> ' + esc(v.ms) + ' ms</span>' : '';
        return '<span class="vpsd-bad">' + txt + '</span>' + ms;
    }

    function netRows(fam) {
        var r = S.result;
        if (!r) return '';
        var tgt = r.target || {};
        var icmp = (tgt.icmp || {})[fam] || {};
        var tcp = (tgt.tcp || {})[fam] || {};
        var ports = tgt.ports || [];
        var cfg = String(tgt.port || '');
        var rows = [];
        rows.push(['ICMP', cell(icmp)]);
        var shown = {};
        ['22', '443', '80'].forEach(function (p) {
            if (ports.indexOf(Number(p)) < 0) return;
            shown[p] = 1;
            rows.push(['TCP ' + p + (cfg === p ? '（配置端口）' : ''), cell(tcp[p])]);
        });
        if (!shown[cfg] && cfg) rows.push(['TCP ' + cfg + '（配置端口）', cell(tcp[cfg])]);
        var tls = tgt.tls || {};
        var tf = tls[fam];
        if (tf) {
            rows.push(['TLS ' + (tf.port || tls.port || ''), cell(tf)]);
        } else if (tls.tested && tls.family === fam) {
            rows.push(['TLS ' + (tls.port || ''), cell(tls)]);
        } else {
            rows.push(['TLS', '<span class="vpsd-muted">未测</span>']);
        }
        return rows.map(function (row) {
            return '<div class="vpsd-row"><span class="k">' + esc(row[0]) + '</span><span class="v">' + row[1] + '</span></div>';
        }).join('');
    }

    function networkHtml() {
        var r = S.result;
        if (!r) return emptyHtml();
        var tgt = r.target || {};
        var res = tgt.resolved || {};
        var h = '<div class="vpsd-net">';
        h += '<div class="vpsd-netcol"><h4>IPv4' + (res.v4 && res.v4.length ? ' · ' + esc(res.v4[0]) : '') + '</h4>' + netRows('v4') + '</div>';
        h += '<div class="vpsd-netcol"><h4>IPv6' + (res.v6 && res.v6.length ? ' · ' + esc(res.v6[0]) : '') + '</h4>' + netRows('v6') +
            ((res.v6 && res.v6.length) ? '' : '<div class="vpsd-note">这台服务器没有解析到 IPv6 地址，未做 IPv6 探测。</div>') + '</div>';
        h += '</div>';
        var tls = tgt.tls || {};
        h += '<div class="vpsd-h">TLS</div>';

        function tlsBlock(label, t) {
            if (!t) return '';
            var out = '<div class="vpsd-netcol" style="margin-top:10px">';
            out += '<h4>' + esc(label) + '</h4>';
            out += '<div class="vpsd-row"><span class="k">端口 ' + esc(t.port || tls.port || '') +
                '</span><span class="v">' + cell(t) + '</span></div>';
            if (t.ok) {
                out += '<div class="vpsd-row"><span class="k">subject</span><span class="v">' + esc(t.subject || '—') + '</span></div>';
                out += '<div class="vpsd-row"><span class="k">issuer</span><span class="v">' + esc(t.issuer || '—') + '</span></div>';
                out += '<div class="vpsd-row"><span class="k">有效期</span><span class="v">' + esc(t.not_before || '—') + ' → ' + esc(t.not_after || '—') + '</span></div>';
                out += '<div class="vpsd-row"><span class="k">剩余</span><span class="v">' + esc(t.days_left) + ' 天 · ' + esc(t.protocol || '') + '</span></div>';
            }
            out += '</div>';
            return out;
        }

        if (tls.tested) {
            if (tls.v4 || tls.v6) {
                h += tlsBlock('IPv4', tls.v4) + tlsBlock('IPv6', tls.v6);
            } else {
                h += tlsBlock('目标', tls);
            }
        } else {
            h += '<div class="vpsd-note">' + esc(tls.reason || '未测试') + '</div>';
        }
        h += '<div class="vpsd-h">本机环境</div>';
        var loc = r.local || {};
        h += '<div class="vpsd-netcol">';
        h += '<div class="vpsd-row"><span class="k">代理进程</span><span class="v">' + esc((loc.proxy_processes || []).map(function (p) {
            return (p.name || '') + (p.pid ? ' (PID ' + p.pid + ')' : '');
        }).join('、') || '未发现') + '</span></div>';
        var tunLine;
        if ((loc.tun_adapters || []).length) {
            tunLine = loc.tun_adapters.map(function (a) {
                return (a.desc || a.name || '') + (a.status ? '（' + a.status + '）' : '');
            }).join('、');
            if (!loc.tun_up) tunLine += '；均未活动';
        } else {
            tunLine = '未发现';
        }
        h += '<div class="vpsd-row"><span class="k">TUN 网卡</span><span class="v">' + esc(tunLine) + '</span></div>';
        var sp = loc.sysproxy || {};
        h += '<div class="vpsd-row"><span class="k">系统代理</span><span class="v">' + esc(sp.enabled ? ('开启 ' + (sp.server || '')) : '关闭') + '</span></div>';
        h += '<div class="vpsd-row"><span class="k">PAC</span><span class="v">' + esc(sp.pac || '无') + '</span></div>';
        h += '<div class="vpsd-row"><span class="k">DNS v4</span><span class="v">' + esc(((loc.dns || {}).v4 || []).join('、') || '—') + '</span></div>';
        h += '<div class="vpsd-row"><span class="k">DNS v6</span><span class="v">' + esc(((loc.dns || {}).v6 || []).join('、') || '—') + '</span></div>';
        h += '</div>';
        return h;
    }

    function routeTable(fam) {
        var rt = (S.result.route || {})[fam] || {};
        var label = fam === 'v4' ? 'IPv4' : 'IPv6';
        if (!rt || !rt.hops || !rt.hops.length) {
            return '<div class="vpsd-h">' + label + '</div><div class="vpsd-note">没有路由结果（' +
                (fam === 'v6' ? '服务器无 IPv6 地址或探测失败' : '探测失败或超时') + '）。</div>';
        }
        var lastIp = rt.last_ip || '';
        var lastHop = null;
        (rt.hops || []).forEach(function (h) { if (h.ip && h.ip === lastIp) lastHop = h.n; });
        var h = '<div class="vpsd-h">' + label + ' · 最后响应 ' + esc(lastIp || '无') +
            ' · ' + (rt.reached ? '<span class="vpsd-ok">已到达目标</span>' : '<span class="vpsd-warn">未到达目标</span>') + '</div>';
        h += '<table class="vpsd-table"><thead><tr><th style="width:56px">跳</th><th>IP</th><th style="width:78px">耗时</th></tr></thead><tbody>';
        (rt.hops || []).forEach(function (hop) {
            var cls = (hop.ip && hop.n === lastHop) ? ' class="last"' : '';
            h += '<tr' + cls + '><td>' + esc(hop.n) + '</td><td>' + esc(hop.ip || '*') + '</td><td>' +
                (hop.rtt_ms != null ? esc(hop.rtt_ms) + ' ms' : '—') + '</td></tr>';
        });
        h += '</tbody></table>';
        if (rt.timed_out) h += '<div class="vpsd-note">路由探测在 12.5 秒预算内没有跑完，表格只包含已返回的跳。</div>';
        return h;
    }

    function routeHtml() {
        var r = S.result;
        if (!r) return emptyHtml();
        return routeTable('v4') + routeTable('v6');
    }

    function serviceHtml() {
        var r = S.result;
        if (!r) return emptyHtml();
        var ss = r.ssh || {};
        if (!ss.ran) {
            return '<div class="vpsd-empty">未运行深度诊断。<br><span class="vpsd-muted">' +
                esc(ss.skipped || 'SSH 自检只在你点按钮后运行，命令白名单固定、全部只读。') + '</span><br><br>' +
                '<button type="button" class="vpsd-btn primary" data-act="runDeep"' + (S.running ? ' disabled' : '') + '>' +
                (S.running ? '诊断中…' : '运行深度诊断（SSH，只读）') + '</button></div>';
        }
        var h = '';
        h += '<div class="vpsd-hero" data-level="' + (ss.ok ? 'ok' : 'err') + '"><p>' +
            (ss.ok ? 'SSH 自检成功' : ('SSH 自检失败：' + esc(ss.error || '未知错误'))) +
            ' <span class="vpsd-muted">耗时 ' + esc(ss.elapsed_ms || 0) + ' ms</span></p></div>';
        if (!ss.commands || !ss.commands.length) {
            h += '<div class="vpsd-note">没有拿到命令输出。</div>';
            return h;
        }
        (ss.commands || []).forEach(function (c) {
            h += '<details class="vpsd-cmd"' + (c.label === 'uname' || c.ok === false ? ' open' : '') + '>';
            h += '<summary>$ ' + esc(c.cmd || c.label) +
                (c.skipped ? ' <span class="st vpsd-muted">[跳过]</span>' :
                    (c.error ? ' <span class="st vpsd-bad">[错误]</span>' :
                        ' <span class="st ' + (c.ok ? 'vpsd-ok' : 'vpsd-bad') + '">rc=' + esc(c.rc) + '</span>')) +
                ' <span class="st vpsd-muted">' + esc(c.elapsed_ms || 0) + ' ms</span></summary>';
            if (c.error) h += '<pre class="vpsd-pre">' + esc(c.error) + '</pre>';
            else if (c.skipped) h += '<pre class="vpsd-pre">' + esc(c.skipped) + '</pre>';
            else h += '<pre class="vpsd-pre">' + esc((c.stdout || '') + (c.stderr ? ('\n[stderr]\n' + c.stderr) : '')) + '</pre>';
            h += '</details>';
        });
        return h;
    }

    /* ---------------- 复制 ---------------- */
    function writeClipboard(text) {
        if (navigator.clipboard && window.isSecureContext) {
            return navigator.clipboard.writeText(text);
        }
        return new Promise(function (resolve, reject) {
            try {
                var ta = document.createElement('textarea');
                ta.value = text;
                ta.setAttribute('readonly', '');
                ta.style.position = 'fixed';
                ta.style.left = '-9999px';
                document.body.appendChild(ta);
                ta.select();
                var ok = document.execCommand('copy');
                document.body.removeChild(ta);
                if (ok) resolve(); else reject(new Error('浏览器拒绝复制'));
            } catch (e) { reject(e); }
        });
    }

    function copyText(mode) {
        if (!S.sid) { toast('还没有服务器配置', true); return; }
        apiGet('/diag/copy?id=' + encodeURIComponent(S.sid) + '&mode=' + encodeURIComponent(mode)).then(function (d) {
            if (!d || d.ok === false) throw new Error((d && d.error) || '没有诊断结果');
            return writeClipboard(d.text).then(function () {
                var msg = '已复制' + (mode === 'full' ? '完整证据' : '简短结论') + '（' + d.text.length + ' 字符）';
                S.lastHint = msg + ' · 脱敏：UUID、私钥、密码、token、本机 IP';
                toast(msg);
                if (S.modal && !S.modal.hidden) {
                    var hint = S.modal.querySelector('#vpsdHint');
                    if (hint) hint.textContent = S.lastHint;
                }
            });
        }).catch(function (e) {
            toast('复制失败：' + e.message, true);
        });
    }

    /* ---------------- 启动 ---------------- */
    function boot() {
        injectStyle();
        // 【20261124】诊断只挂在「远程服务器」页里，首页不再单独开卡片。
        // 首页只保留心跳/诊断的通知（server_health.js 的通知栈）。
    }

    window.JMVpsDiag = {
        mount: mount,
        setServer: setServer,
        refresh: function () { loadState(); if (S.sid) loadLast(); },
        open: openDetail,
        run: runDiag,
        copy: copyText,
        state: function () { return { sid: S.sid, result: S.result, state: S.state, running: S.running }; }
    };

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', boot);
    } else {
        boot();
    }
})();
