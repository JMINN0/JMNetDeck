/* 【20261212】MCP 钥匙操作指示
 * 只在有操作进行时显示：整页边缘光圈 + 右上角常驻提示。
 * pointer-events:none，不挡任何点击和内容。
 */
(function () {
    'use strict';
    var overlay = null;
    var badge = null;
    var timer = null;

    function esc(s) {
        return String(s == null ? '' : s)
            .replace(/&/g, '&amp;').replace(/</g, '&lt;')
            .replace(/>/g, '&gt;').replace(/"/g, '&quot;');
    }

    function ensure() {
        if (overlay) return;
        ensureStyle();
        overlay = document.createElement('div');
        overlay.id = 'jmKeyActiveOverlay';
        overlay.style.cssText = 'position:fixed;inset:0;pointer-events:none;z-index:9997;display:none;';
        badge = document.createElement('div');
        badge.id = 'jmKeyActiveBadge';
        badge.style.cssText = 'position:fixed;top:10px;right:14px;z-index:9998;display:none;pointer-events:none;' +
            'background:rgba(18,22,28,.94);color:#fbbf24;border:1px solid #f59e0b;border-radius:8px;' +
            'padding:6px 10px;font:12px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif;' +
            'box-shadow:0 4px 18px rgba(0,0,0,.45);max-width:46vw;';
        document.body.appendChild(overlay);
        document.body.appendChild(badge);
    }

    function ensureStyle() {
        if (document.getElementById('jmKeyActiveStyle')) return;
        var st = document.createElement('style');
        st.id = 'jmKeyActiveStyle';
        st.textContent = [
            '@property --jm-key-ang { syntax: "<angle>"; initial-value: 0deg; inherits: false; }',
            '@keyframes jmKeySpin { to { --jm-key-ang: 360deg; } }',
            '#jmKeyActiveOverlay {',
            '  padding: 3px;',
            '  background: conic-gradient(from var(--jm-key-ang, 0deg),',
            '    #22d3ee, #3b82f6, #a855f7, #ec4899, #f59e0b, #22d3ee);',
            '  -webkit-mask: linear-gradient(#000 0 0) content-box, linear-gradient(#000 0 0);',
            '  -webkit-mask-composite: xor;',
            '  mask: linear-gradient(#000 0 0) content-box, linear-gradient(#000 0 0);',
            '  mask-composite: exclude;',
            '  animation: jmKeySpin 2.4s linear infinite;',
            '  filter: drop-shadow(0 0 12px rgba(56,189,248,.65));',
            '}',
            '@media (prefers-reduced-motion: reduce) {',
            '  #jmKeyActiveOverlay { animation-duration: 8s; }',
            '}'
        ].join('\n');
        document.head.appendChild(st);
    }

    function fmt(ts) {
        if (!ts) return '';
        var d = new Date(ts * 1000);
        function p(n) { return (n < 10 ? '0' : '') + n; }
        return p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
    }

    function render(items) {
        ensure();
        items = items || [];
        if (!items.length) {
            overlay.style.display = 'none';
            badge.style.display = 'none';
            return;
        }
        var top = items[items.length - 1];
        var color = top.perm === 'full' ? '#ef4444'
            : (top.perm === 'write' ? '#f59e0b' : '#38bdf8');
        badge.style.borderColor = color;
        badge.style.color = color;
        var extra = items.length > 1 ? (' +' + (items.length - 1)) : '';
        badge.innerHTML = '<b>正在被密钥操作</b>' + extra +
            '<br><span style="color:#cbd5e1">' + esc(top.key_name || top.key_id || '') +
            ' · ' + esc(top.perm || '') + ' · ' + esc(top.tool || '') +
            ' · 起始 ' + esc(fmt(top.started_at)) + '</span>';
        overlay.style.display = 'block';
        badge.style.display = 'block';
    }

    function poll() {
        if (document.hidden) return;
        if (document.body.classList.contains('jm-guest')) return;
        fetch('/apps/mcp/api/active', { cache: 'no-store' })
            .then(function (r) { return r.ok ? r.json() : null; })
            .then(function (d) { render(d && d.active ? d.active : []); })
            .catch(function () { render([]); });
    }

    function schedule() {
        if (timer) clearTimeout(timer);
        timer = setTimeout(function () {
            poll();
            schedule();
        }, 5000 + Math.floor(Math.random() * 1000));
    }

    function start() {
        if (timer) return;
        poll();
        schedule();
    }

    document.addEventListener('visibilitychange', function () {
        if (!document.hidden) poll();
    });

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', start);
    } else {
        start();
    }

    // 测试用：允许页面直接渲染一组假数据
    window.jmKeyActiveRender = render;
})();
