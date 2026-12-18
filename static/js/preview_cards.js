/* ===== 20261121 首页预览卡：标题 / 摘要 / 关键指标 =====
   原来的 1120px 界面克隆缩到 214px，正文只有 2.5px，读不了。
   第三层改成 2–4 行关键指标（12.5px），数据全部从页面现有 DOM 和接口状态读取，拿不到就写 “—”。 */
(function () {
    'use strict';

    var RESUME_STAGGER = 120;
    var PREVIEW_MIN_MS = 2000;
    var PREVIEW_MAX_MS = 60000;
    var PREVIEW_DEFAULT_MS = 5000;
    var ALL_STATES = [];
    var CARD_SIZE_KEY = 'jm.cardSize';
    /* 【20261209】默认 250 → 240。
       实测（20261209）：1336 视口下网格宽 1034px，
       4 列每列只有 249.5px，差 0.5px 卡在 minmax(250px) 的门槛上，
       结果只排 3 列。改成 240 就能稳定排 4 列。 */
    var CARD_SIZE_DEFAULT = 240;
    var cardSizeSaveTimer = null;
    var cardSizePendingSave = null;

    window.__jmPvStats = window.__jmPvStats || {
        rebuilds: 0,
        polls: 0,
        hiddenRebuilds: 0,
        cards: {}
    };
    var PVS = window.__jmPvStats;
    window.__jmFrozen = !!window.__jmFrozen;

    function $(id) { return document.getElementById(id); }

    function removeEl(el) {
        if (el && el.parentNode) el.parentNode.removeChild(el);
    }

    /* ---------- 摘要：只用 1–2 行，选最有辨识度的实时信息 ---------- */

    /* ---------- 摘要：结构化行 ----------
       【20261209】卡片改成方形后，第二行有约 200px 可用。
       统一四种行：lead（主结论）/ line（标签+值）/ meter（进度条）/ foot（脚注）。 */

    function seg(html) {
        return '<span class="jm-sum-seg">' + html + '</span>';
    }
    function sep() {
        return '<span class="jm-sum-sep">·</span> ';
    }
    function joinSegs(list) {
        var out = [];
        for (var i = 0; i < list.length; i++) {
            if (list[i]) out.push(list[i]);
        }
        return out.join('<span class="jm-sum-sep"> · </span>');
    }

    function sLead(html) {
        return '<div class="jm-sum-lead">' + html + '</div>';
    }
    function sLine(label, value) {
        return '<div class="jm-sum-line"><span>' + esc(label) + '</span><b>' +
            value + '</b></div>';
    }
    function sWide(value, full) {
        return '<div class="jm-sum-line jm-sum-line-full"' +
            (full ? ' title="' + esc(full) + '"' : '') + '><b>' + value + '</b></div>';
    }
    function sMeter(ratio, cls) {
        var w = Math.max(0, Math.min(100, Math.round((Number(ratio) || 0) * 100)));
        return '<div class="jm-sum-meter ' + (cls || '') + '"><u style="width:' +
            w + '%"></u></div>';
    }
    function sFoot(html) {
        return '<div class="jm-sum-foot">' + html + '</div>';
    }

    /* ---- 硬件监控（独立卡）----
       【20261209】从 #jmMonStrip 读实时数据（每秒刷新）。
       这张卡只放实时占用，静态型号归「电脑硬件信息」卡。 */
    function hwMonitorSummary() {
        function stripVal(key) {
            var el = document.querySelector('#jmMonStrip [data-key="' + key + '"]');
            return el ? (el.textContent || '').replace(/\s+/g, ' ').trim() : '';
        }
        function pctOf(s) {
            var m = String(s || '').match(/(\d+(?:\.\d+)?)\s*%/);
            return m ? Number(m[1]) : null;
        }

        var cpu = stripVal('cpu'), cpuF = stripVal('cpu_freq'), cpuT = stripVal('cpu_temp');
        var gpu = stripVal('gpu'), gpuC = stripVal('gpu_clock'), gpuT = stripVal('gpu_temp');
        var mem = stripVal('mem'), net = stripVal('net');

        var html = '';
        var cpuP = pctOf(cpu);
        html += sLead('CPU <b>' + esc(cpu.replace(/^CPU\s*/, '') || '—') + '</b>' +
            (cpuT ? ' · ' + esc(cpuT) : ''));
        if (cpuP != null) html += sMeter(cpuP / 100, 'cpu');
        if (cpuF) html += sLine('频率', esc(cpuF));

        var gpuP = pctOf(gpu);
        html += sLine('GPU', esc(gpu.replace(/^GPU\s*/, '') || '—') +
            (gpuT ? ' · ' + esc(gpuT) : ''));
        if (gpuP != null) html += sMeter(gpuP / 100, 'gpu');

        var memP = pctOf(mem);
        html += sLine('内存', esc(mem.replace(/^内存\s*/, '') || '—'));
        if (memP != null) html += sMeter(memP / 100, 'mem');

        if (net) html += sLine('网速', esc(net));
        html += sFoot('点开调整任务栏显示');
        return html;
    }

    /* ---- 电脑硬件信息：静态型号 + 磁盘（实时数据归硬件监控卡）---- */
    function hwSummary() {
        var secs = document.querySelectorAll('#hwList .hw-sec');
        var cpuModel = '', mem = '', gpu = '', board = '';
        for (var i = 0; i < secs.length; i++) {
            var t = secs[i].querySelector('.hw-sec-title');
            var b = secs[i].querySelector('.hw-row b');
            if (!t || !b) continue;
            var k = t.textContent.trim();
            var v = b.textContent.replace(/\s+/g, ' ').trim();
            if (k === '处理器') cpuModel = v.replace(/\s+\d+-Core.*$/i, '');
            else if (k === '内存') mem = v;
            else if (k === '显卡') gpu = v.replace(/^NVIDIA GeForce\s+/i, '')
                .replace(/（.*?）/g, '').replace(/\s+/g, ' ');
            else if (k === '主板') board = v;
        }
        var disk = textOf('diskMax', '—');

        var html = '';
        html += sLead(esc(cpuModel || '处理器 —'));
        if (gpu) html += sLine('显卡', esc(gpu));
        if (mem) html += sLine('内存', esc(mem));
        if (board) html += sLine('主板', esc(board));
        if (disk && disk !== '—') html += sLine('磁盘', esc(disk));
        return html;
    }

    /* ---- 下载器（独立卡）----
       【20261209】从文件传输卡拆出来，单独一张。
       数据源：mergeDownloader 每 2 秒刷新的 #jmDownloadMeta / #jmDownloadTasks。 */
    function downloadSummary() {
        var dlRows = document.querySelectorAll('#jmDownloadTasks .jm-dl-row');
        var meta = $('jmDownloadMeta');
        var metaTxt = meta ? meta.textContent.replace(/\s+/g, ' ').trim() : '';
        var barFill = $('jmDownloadBar');
        var barPct = 0;
        if (barFill && barFill.style && barFill.style.width) {
            var m = String(barFill.style.width).match(/(\d+(?:\.\d+)?)/);
            if (m) barPct = Number(m[1]);
        }

        var idle = !dlRows.length;
        var html = sLead(idle ? '<b>空闲</b>' : '<b>' + dlRows.length + '</b> 个任务');
        if (!idle && barPct > 0) html += sMeter(barPct / 100, 'dl');

        /* 最多 3 个任务 */
        for (var i = 0; i < dlRows.length && i < 3; i++) {
            var row = dlRows[i];
            var nameEl = row.querySelector('.name, .jm-dl-name');
            var pctEl = row.querySelector('.pct, .jm-dl-pct');
            var nm = nameEl ? nameEl.textContent.trim()
                : row.textContent.replace(/\s+/g, ' ').trim();
            var pc = pctEl ? pctEl.textContent.trim() : '';
            html += sLine(nm.slice(0, 10), esc(pc || '—'));
        }
        html += sFoot(idle ? '点开添加任务' : '点开管理下载');
        return html;
    }

    /* ---- 网络诊断 ---- */
    function netDiagSummary() {
        var ring = textOf('diagRingNum', '—');
        var v4 = textOf('diagMiniV4', '');
        var wan = textOf('diagMiniWan', '');

        var rows = document.querySelectorAll('#topo-unified-body [id^="topo-row-"]');
        var hops = [];
        var slowest = null;
        for (var i = 0; i < rows.length; i++) {
            var cells = rows[i].children;
            if (cells.length < 3) continue;
            var txt = cells[2] ? cells[2].textContent.replace(/\s+/g, ' ') : '';
            var ipM = txt.match(/(\d{1,3}(?:\.\d{1,3}){3})/);
            var avgM = txt.match(/均\s*(\d+(?:\.\d+)?)\s*ms/);
            var ms = avgM ? Number(avgM[1]) : null;
            hops.push({
                no: (cells[0] || {}).textContent || String(i + 1),
                addr: ipM ? ipM[1] : txt.replace(/[^\w.:]/g, '').slice(0, 15),
                ms: ms
            });
            if (ms != null && (!slowest || ms > slowest)) slowest = ms;
        }

        var l2 = document.querySelectorAll(
            '#lan-devices-area .l2-row, #lan-devices-area .l2-dev-row');
        var online = 0;
        for (var k = 0; k < l2.length; k++) {
            if (!l2[k].classList.contains('l2-offline')) online++;
        }

        var html = '';
        html += sLead('健康 <b style="color:' +
            (ring && ring !== '—' && Number(ring) < 60 ? '#ef4444'
                : (Number(ring) < 80 ? '#d4a72c' : '#22c55e')) + '">' +
            esc(ring) + '</b>' + (v4 ? ' · ' + esc(v4) : ''));
        if (wan) html += sLine('出口', esc(wan));
        if (rows.length) html += sLine('路由', rows.length + ' 跳');
        if (online) html += sLine('设备', online + ' 在线');
        if (slowest != null) html += sLine('最慢', slowest + ' ms');
        /* 前三跳 */
        for (var h = 0; h < hops.length && h < 3; h++) {
            html += sLine(hops[h].no + '. ' + hops[h].addr,
                hops[h].ms != null ? hops[h].ms + ' ms' : '—');
        }
        html += sFoot(rows.length ? '点开查看完整路由表' : '点开运行诊断');
        return html;
    }

    function chatSummary() {
        var tags = document.querySelectorAll('#userList .user-tag');
        var msgs = document.querySelectorAll('#chatMsgs .msg');
        var html = sLead('在线 <b>' + tags.length + '</b> 人');
        var start = Math.max(0, msgs.length - 3);
        for (var i = start; i < msgs.length; i++) {
            var t = msgs[i].textContent.replace(/\s+/g, ' ').trim();
            t = t.replace(/\s*\(\d{1,2}:\d{2}(?::\d{2})?\)\s*$/, '').trim();
            html += sWide(esc(t), t);
        }
        if (!msgs.length) html += sFoot('还没有消息，点开开始聊');
        else html += sFoot('共 ' + msgs.length + ' 条消息');
        return html;
    }

    function logSummary() {
        var items = document.querySelectorAll('#logList .log-item');
        var html = sLead('<b>' + items.length + '</b> 条记录');
        for (var i = 0; i < items.length && i < 5; i++) {
            var tm = items[i].querySelector('.log-time');
            var ac = items[i].querySelector('.log-action');
            var t = tm ? tm.textContent.trim() : '';
            var a = ac ? ac.textContent.replace(/^\[|\]$/g, '').trim() : '';
            html += sLine(t, esc(a.slice(0, 14)));
        }
        if (!items.length) html += sFoot('还没有日志');
        return html;
    }

    /* 【20261209】文件传输：文件数 + 磁盘条 + 最近文件 */
    function fileSummary() {
        var rows = document.querySelectorAll('#fileList tr');
        var n = isFinite(Number(window._jmFileCount)) ? Number(window._jmFileCount) : rows.length;
        var free = textOf('diskFree', '—');
        var html = sLead('<b>' + n + '</b> 个文件');

        /* 磁盘占用条：从「剩余」反推已用比例 */
        var usedRatio = 0;
        var m = String(free).match(/([\d.]+)\s*(GB|MB|TB)/i);
        var totalM = textOf('diskTotal', '');
        if (m && totalM) {
            var unit = m[2].toUpperCase();
            var num = parseFloat(m[1]);
            var freeB = num * (unit === 'TB' ? 1099511627776 : unit === 'GB' ? 1073741824 : 1048576);
            var tm = String(totalM).match(/([\d.]+)\s*(GB|MB|TB)/i);
            if (tm) {
                var tu = tm[2].toUpperCase();
                var tb = parseFloat(tm[1]) *
                    (tu === 'TB' ? 1099511627776 : tu === 'GB' ? 1073741824 : 1048576);
                if (tb > 0) usedRatio = (tb - freeB) / tb;
            }
        }
        if (free && free !== '—' && free !== '-') {
            html += sLine('剩余', esc(free));
            if (usedRatio > 0) html += sMeter(usedRatio, 'disk');
        }

        /* 最近 3 个文件 */
        for (var i = 0; i < rows.length && i < 3; i++) {
            var nameCell = rows[i].querySelector('.file-name');
            var szCell = rows[i].children[1];
            var fn = nameCell ? nameCell.textContent.trim() : '';
            var fs = szCell ? szCell.textContent.trim() : '';
            if (fn) html += sLine(fn.slice(0, 12), esc(fs.slice(0, 10)));
        }
        if (!rows.length) html += sFoot('还没有文件，点开上传');
        return html;
    }

    function esc(s) {
        return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
            return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
        });
    }

    function safeHtmlOf(id, fallback) {
        var el = $(id);
        if (!el) return esc(fallback);
        var out = '';
        function walk(node) {
            for (var i = 0; i < node.childNodes.length; i++) {
                var n = node.childNodes[i];
                if (n.nodeType === 3) out += esc(n.nodeValue);
                else if (n.nodeType === 1) {
                    if (n.tagName === 'BR') out += ' · ';
                    else if (n.tagName === 'B' || n.tagName === 'STRONG') out += '<b>' + esc(n.textContent) + '</b>';
                    else out += esc(n.textContent);
                }
            }
        }
        walk(el);
        out = out.replace(/\s+/g, ' ').trim();
        return out || esc(fallback);
    }

    function rowsSummary(id, fallback) {
        var box = $(id);
        if (!box) return esc(fallback);
        var empty = box.querySelector('.live-empty');
        if (empty) {
            var eb = empty.querySelector('b');
            var es = empty.querySelector('span');
            return '<b>' + esc(eb ? eb.textContent.trim() : '') + '</b>' +
                (es ? ' · ' + esc(es.textContent.trim()) : '');
        }
        var rows = box.querySelectorAll('.lr');
        if (rows.length) {
            var parts = [];
            for (var i = 0; i < rows.length && i < 2; i++) {
                var s = rows[i].querySelector('span');
                var b = rows[i].querySelector('b');
                if (b) parts.push((s ? esc(s.textContent.trim()) + ' ' : '') + esc(b.textContent.trim()));
            }
            if (parts.length) return parts.join(' · ');
        }
        var t = box.textContent.replace(/\s+/g, ' ').trim();
        return t ? esc(t) : esc(fallback);
    }

    /* ---------- 关键指标：每张卡 2–4 行，12.5px，左对齐 ---------- */

    function textOf(id, fb) {
        var el = $(id);
        var v = el ? el.textContent.replace(/\s+/g, ' ').trim() : '';
        return v || (fb == null ? '—' : fb);
    }

    function metricLine(html, plain) {
        return '<div class="jm-pv-metric" title="' + esc(plain == null ? '' : plain) + '">' + html + '</div>';
    }

    function mb(s) { return '<b>' + esc(s) + '</b>'; }

    function jmFmtBytes(bytes) {
        bytes = Number(bytes) || 0;
        if (bytes >= 1073741824) return (bytes / 1073741824).toFixed(1) + ' GB';
        if (bytes >= 1048576) return (bytes / 1048576).toFixed(1) + ' MB';
        if (bytes >= 1024) return (bytes / 1024).toFixed(1) + ' KB';
        return bytes + ' B';
    }

    function metricsNetDiag() {
        var v4 = textOf('diagMiniV4', '待检测');
        v4 = v4.replace(/\s*-\s*ms$/i, '').trim();
        var wan = textOf('diagMiniWan', '待检测');
        var lat = '—';
        var net = window._lastNetInfo || null;
        if (net && net.v4_test && net.v4_test.ms !== null && net.v4_test.ms !== undefined) {
            lat = net.v4_test.ms + ' ms';
        } else if (net && net.latency_ms !== null && net.latency_ms !== undefined) {
            lat = net.latency_ms + ' ms';
        } else {
            var m = v4.match(/(\d+)\s*ms/);
            if (m) lat = m[1] + ' ms';
        }
        var v6 = textOf('diagMiniV6', '—');
        return metricLine('延迟 ' + mb(lat), '延迟 ' + lat) +
            metricLine('丢包 ' + mb('—'), '丢包 —') +
            metricLine('IPv6 ' + mb(v6), 'IPv6 ' + v6);
    }

    function hwValueBySection(name) {
        var secs = document.querySelectorAll('#hwList .hw-sec');
        for (var i = 0; i < secs.length; i++) {
            var t = secs[i].querySelector('.hw-sec-title');
            var v = secs[i].querySelector('.hw-row b');
            if (t && v && t.textContent.trim() === name) return v.textContent.replace(/\s+/g, ' ').trim();
        }
        return '';
    }

    function metricsHw() {
        var cpuEl = document.querySelector('.jm-mon-item[data-key="cpu"]');
        var memEl = document.querySelector('.jm-mon-item[data-key="mem"]');
        var cpu = cpuEl ? cpuEl.textContent.trim() : '—';
        var mem = memEl ? memEl.textContent.trim() : '—';
        /* 摘要里已经有 CPU/内存/显卡型号，这里只放占用和磁盘，避免重复 */
        var gpuEl = document.querySelector('.jm-mon-item[data-key="gpu"]');
        var gpu = gpuEl ? gpuEl.textContent.replace(/\s+/g, ' ').trim() : '';
        if (!gpu) {
            gpu = hwValueBySection('显卡').replace(/^NVIDIA GeForce\s+/i, '').replace(/（.*?）/g, '').replace(/\s+/g, ' ').trim();
        }
        if (!gpu) gpu = '—';
        var disk = textOf('diskMax', '—');
        return metricLine(esc(cpu + ' · ' + mem), cpu + ' · ' + mem) +
            metricLine(esc(gpu), gpu) +
            metricLine('磁盘 ' + mb(disk), '磁盘 ' + disk);
    }

    function metricsChat() {
        var n = document.querySelectorAll('#userList .user-tag').length;
        var msgs = document.querySelectorAll('#chatMsgs .msg');
        var last = msgs.length ? msgs[msgs.length - 1].textContent.replace(/\s+/g, ' ').trim() : '';
        last = last.replace(/\s*\(\d{1,2}:\d{2}(?::\d{2})?\)\s*$/, '').trim();
        if (last.length > 34) last = last.slice(0, 34) + '…';
        return metricLine(msgs.length + ' 条消息', msgs.length + ' 条消息') +
            metricLine(esc(last ? ('最新：' + last) : '还没有消息'), last ? ('最新：' + last) : '还没有消息');
    }

    function metricsLog() {
        var items = document.querySelectorAll('#logList .log-item');
        var first = items.length ? items[0] : null;
        var t = first ? first.querySelector('.log-time') : null;
        var a = first ? first.querySelector('.log-action') : null;
        var time = t ? t.textContent.trim() : '—';
        var action = a ? a.textContent.trim() : '—';
        return metricLine('最近：' + esc(time), '最近：' + time) +
            metricLine('动作：' + esc(action), '动作：' + action);
    }

    function metricsFile() {
        var n = Number(window._jmFileCount);
        if (!isFinite(n)) n = document.querySelectorAll('#fileList tr').length;
        var bytes = Number(window._jmFileBytes);
        if (!isFinite(bytes) || !bytes) {
            bytes = 0;
            var rows = document.querySelectorAll('#fileList tr');
            for (var i = 0; i < rows.length; i++) {
                var cell = rows[i].children[1];
                var m = cell && cell.textContent.trim().match(/([\d.]+)\s*(GB|MB|KB|B)/i);
                if (!m) continue;
                var v = parseFloat(m[1]);
                var u = m[2].toUpperCase();
                bytes += v * (u === 'GB' ? 1073741824 : u === 'MB' ? 1048576 : u === 'KB' ? 1024 : 1);
            }
        }
        var free = textOf('diskFree', '—');
        var dl = document.querySelectorAll('#jmDownloadTasks .jm-dl-row').length;
        return metricLine('磁盘剩余 ' + mb(free), '磁盘剩余 ' + free) +
            metricLine('下载任务 ' + mb(String(dl)), '下载任务 ' + dl);
    }

    /* 影院 / 远程服务器 / MCP：摘要取第一行，指标取其余行，避免两段说同一句话 */
    function liveRows(id) {
        var box = $(id);
        var out = [];
        if (!box) return out;
        var rows = box.querySelectorAll('.lr');
        for (var i = 0; i < rows.length; i++) {
            var s = rows[i].querySelector('span');
            var b = rows[i].querySelector('b');
            if (s && b) out.push([s.textContent.replace(/\s+/g, ' ').trim(), b.textContent.replace(/\s+/g, ' ').trim()]);
        }
        return out;
    }

    function liveSummary(id, emptyHtml) {
        var rows = liveRows(id);
        if (!rows.length) return emptyHtml;
        /* 【20261209】改成结构化行：第一行 lead，其余用 line */
        var html = sLead(esc(rows[0][0]) + ' <b>' + esc(rows[0][1]) + '</b>');
        for (var i = 1; i < rows.length && i < 5; i++) {
            html += sLine(rows[i][0], esc(rows[i][1]));
        }
        return html;
    }

    function metricsLive(id, fallback) {
        var rows = liveRows(id);
        var out = '';
        for (var i = 1; i < rows.length && i < 4; i++) {
            out += metricLine(esc(rows[i][0] + ' ' + rows[i][1]), rows[i][0] + ' ' + rows[i][1]);
        }
        if (out) return out;
        for (var j = 0; j < fallback.length; j++) {
            out += metricLine(esc(fallback[j]), fallback[j]);
        }
        return out;
    }

    function metricsFromSummary(def) {
        var tmp = document.createElement('div');
        tmp.innerHTML = def.summary ? def.summary() : '';
        var text = temp_text(tmp).replace(/\s+/g, ' ').trim();
        if (!text) return metricLine('—', '—');
        var parts = text.split(/\s+·\s+/).filter(Boolean).slice(0, 3);
        var out = '';
        for (var i = 0; i < parts.length; i++) out += metricLine(esc(parts[i]), parts[i]);
        return out;
    }

    function temp_text(el) {
        return (el.textContent || '').replace(/\u00a0/g, ' ');
    }

    var METRICS = {
        netDiagSection: metricsNetDiag,
        hwCard: metricsHw,
        communitySection: metricsChat,
        logSection: metricsLog,
        fileTransferSection: metricsFile,
        cinemaSection: function () { return metricsLive('liveCinema', ['房间 —', '观众 —', 'IPv6 可用']); },
        serverCard: function () { return metricsLive('liveServer', ['连接 —', '延迟 —', '点开管理']); },
        mcpEntryCard: function () { return metricsLive('liveMcp', ['钥匙 —', '权限 —', '日志 —']); }
    };

    function metricsHtml(def) {
        var fn = METRICS[def.id];
        return fn ? fn() : metricsFromSummary(def);
    }

    /* ===== 【20261208】第三行：结构化小预览 =====
       为什么不用 iframe：
         1. 首页这 5 张卡的 DOM 本来就在本页里，用 iframe 会嵌首页自己，
            而本脚本没有防嵌套判断 → 无限递归（已单独加守卫兜底）
         2. 影院/服务器/MCP 三张虽然有独立页面，但：
            - 影院页面没有 embed 处理，会带页头和 IPv6 面板
            - 服务器 iframe 会让 SSH 轮询从 60 秒变成 5 秒（12 倍）
            - 缩放 0.2 后文字只有 2.5px，看不清
         3. 用本页已有的 DOM 数据渲染，零额外请求、零额外定时器

       设计原则：
         - 一眼看出这块在做什么
         - 结构优先于数据密度（有形状、有位置，不是一坨字）
         - 空状态要明确说"点开开始"，不留空框
         - 高度固定，不撑高整行
    */

    function miniWrap(inner, rowLayout) {
        return '<div class="jm-pv-mini' + (rowLayout ? ' jm-mini-row-layout' : '') + '">' +
            inner + '</div>';
    }

    function miniRow(label, value, cls) {
        return '<div class="jm-pv-mini-row' + (cls ? ' ' + cls : '') + '">' +
            '<span>' + esc(label) + '</span><b>' + value + '</b></div>';
    }

    function miniBar(ratio, cls) {
        var w = Math.max(2, Math.min(100, Math.round((Number(ratio) || 0) * 100)));
        return '<i class="jm-pv-mini-bar' + (cls ? ' ' + cls : '') + '">' +
            '<u style="width:' + w + '%"></u></i>';
    }

    /* ---- 【20261209】Shadow DOM 克隆：把真实界面缩成缩略图 ----
       为什么用 Shadow DOM：
         首页有 216 条 .jm-home-card 相关 CSS 规则，其中带 * 和 !important 的
         会把嵌进去的元素强制改成 13px。实测（20261209）：
           contain / all:initial 都挡不住选择器匹配，只有 Shadow DOM 能隔离。
         实测结果：shadow 内 computedFontSize=10px，没被外部污染。

       为什么要裁剪再缩放：
         整页缩放不可行。实测 traceCard 是 715×414，
         整块缩到 450px 宽只有 0.63 倍，字变 6px（勉强）；
         再算上 lanDevicesCard 并排 1210px，就只有 0.37 倍，字变 3.7px（噪点）。
         所以这里只克隆、只显示上半部分，不追求全景。

       安全过滤（Savant 提醒的）：
         删掉 iframe/video/audio/script/style/link/object/embed，
         否则克隆会二次加载甚至重新拉流。
         实测（20261209）：traceCard 里这些元素数量为 0，但过滤器要留着防将来。 */
    var SHADOW_CSS =
        ':host{all:initial;display:block;width:100%;height:100%;overflow:hidden;' +
        'background:transparent;position:relative;}' +
        '.jm-shot{position:absolute;top:0;left:0;width:100%;height:100%;' +
        'overflow:hidden;}' +
        '.jm-shot-inner{position:absolute;top:0;left:0;display:flex;gap:8px;' +
        'align-items:flex-start;transform-origin:top left;}' +
        '.jm-shot *{font-family:"Microsoft YaHei UI","Segoe UI",sans-serif !important;}' +
        '.jm-shot::-webkit-scrollbar{display:none;}' +
        '.jm-shot *::-webkit-scrollbar{display:none;}';

    var SHADOW_DROP = ['iframe', 'video', 'audio', 'script', 'style', 'link',
        'object', 'embed', 'canvas'];

    function buildShadowShot(host, sources, scale) {
        try {
            if (!host || !sources || !sources.length) return false;
            var shadow = host.shadowRoot || host.attachShadow({ mode: 'open' });
            shadow.innerHTML = '<style>' + SHADOW_CSS + '</style>' +
                '<div class="jm-shot"></div>';
            var shot = shadow.querySelector('.jm-shot');

            var box = document.createElement('div');
            box.className = 'jm-shot-inner';
            box.style.cssText = 'display:flex;gap:8px;align-items:flex-start;' +
                'position:absolute;top:0;left:0;transform-origin:top left;';

            for (var i = 0; i < sources.length; i++) {
                var src = sources[i];
                if (!src || !src.el) continue;
                var clone = src.el.cloneNode(true);
                /* 删掉会二次加载的元素 */
                for (var d = 0; d < SHADOW_DROP.length; d++) {
                    var bad = clone.querySelectorAll(SHADOW_DROP[d]);
                    for (var b = 0; b < bad.length; b++) {
                        if (bad[b].parentNode) bad[b].parentNode.removeChild(bad[b]);
                    }
                }
                /* 删掉交互元素，预览只负责看 */
                var inter = clone.querySelectorAll('button,input,select,textarea,a');
                for (var n = 0; n < inter.length; n++) {
                    if (inter[n].parentNode) inter[n].parentNode.removeChild(inter[n]);
                }
                /* 清掉定位类样式，避免脱离文档流 */
                clone.style.position = 'relative';
                clone.style.margin = '0';
                clone.style.flex = '0 0 auto';
                if (src.width) clone.style.width = src.width + 'px';
                box.appendChild(clone);
            }

            shot.appendChild(box);
            /* 缩放到目标宽度 */
            var targetW = host.clientWidth || 450;
            var contentW = 0;
            for (var k = 0; k < sources.length; k++) {
                contentW += (sources[k].width || 0) + (k ? 8 : 0);
            }
            if (!contentW) contentW = 1210;
            var s = Math.min(scale || 1, targetW / contentW);
            box.style.transform = 'scale(' + s + ')';
            box.style.width = contentW + 'px';
            return true;
        } catch (e) {
            return false;
        }
    }

    /* ---- 网络诊断：窗口骨架（像界面的文字）----
       【20261209 重做】上一版用 Shadow DOM 克隆真实界面缩到 0.33 倍，
       实测最小字号 8px × 0.33 = 2.6px，跌破可读阈值（Savant 给的平台下限是
       10pt/14px/18px，2.6px 比最激进的下限还低三到七倍）。
       现在改成「用界面的语法，不用界面的像素」：
         保留窗口头（三个圆点）、表头、列对齐、行号、状态色，
         但字号保持 10.5px，保证每个数字都能读。 */
    function miniNetDiag() {
        var ring = textOf('diagRingNum', '—');
        var v4 = textOf('diagMiniV4', '');

        /* 路由：取前三跳 + 找出最慢的一跳 */
        var hops = [];
        var rows = document.querySelectorAll('#topo-unified-body [id^="topo-row-"]');
        for (var i = 0; i < rows.length; i++) {
            var cells = rows[i].children;
            if (cells.length < 3) continue;
            var hopNo = cells[0] ? cells[0].textContent.trim() : '';
            var addrRaw = cells[2] ? cells[2].textContent.replace(/\s+/g, ' ').trim() : '';
            var ipM = addrRaw.match(/(\d{1,3}(?:\.\d{1,3}){3})/);
            /* 【20261209 修】实测真实格式是「192.168.1.1 ➕丢10% 均1ms 新1ms 快1 慢1 收9/发10」，
               延迟前面是「均」不是空格，原来的 \s*ms 匹配不到。
               优先取「均Xms」，没有就取任意 X ms。 */
            var avgM = addrRaw.match(/均\s*(\d+(?:\.\d+)?)\s*ms/);
            var anyM = addrRaw.match(/(\d+(?:\.\d+)?)\s*ms/);
            var msVal = avgM ? Number(avgM[1]) : (anyM ? Number(anyM[1]) : null);
            var lossM = addrRaw.match(/丢\s*(\d+(?:\.\d+)?)\s*%/);
            hops.push({
                no: hopNo,
                addr: ipM ? ipM[1] : addrRaw.replace(/[^\w.:]/g, '').slice(0, 15),
                ms: msVal,
                loss: lossM ? Number(lossM[1]) : 0
            });
            if (hops.length >= 3) break;
        }

        /* 设备：两个选择器都要算（实测 app.js:6775 还会生成 .l2-dev-row） */
        var l2 = document.querySelectorAll(
            '#lan-devices-area .l2-row, #lan-devices-area .l2-dev-row');
        var online = 0;
        for (var k = 0; k < l2.length; k++) {
            if (!l2[k].classList.contains('l2-offline')) online++;
        }

        /* 健康分：0-100 是绿，60-79 黄，<60 红 */
        var score = parseInt(ring, 10);
        var dotCls = 'jm-dot-ok';
        if (isFinite(score)) {
            if (score < 60) dotCls = 'jm-dot-bad';
            else if (score < 80) dotCls = 'jm-dot-warn';
        }

        var html = '';
        /* 窗口头：只放三个圆点，不再写标题（标题已经在卡片顶部了） */
        html += '<div class="jm-pv-mini-bar-head"><i></i><i></i><i></i></div>';

        /* 第一行：健康分 + 状态点。
           右边留空，不再显示延迟 —— 摘要行已经有「IPv4 在线 X ms」了。 */
        html += '<div class="jm-pv-mini-row jm-pv-mini-lead">';
        html += '<span><i class="jm-pv-mini-dot ' + dotCls + '"></i>健康</span>';
        html += '<b>' + esc(ring) + '</b>';
        html += '<em></em>';
        html += '</div>';

        /* 中间三行：路由跳，像表格一样对齐 */
        if (hops.length) {
            for (var h = 0; h < hops.length; h++) {
                var hh = hops[h];
                var slow = hh.ms != null && hh.ms >= 100;
                /* 【20261209】丢包阈值提到 30%。
                   实测数据里每跳都是「丢10%」，那是 10 个探测包丢 1 个的正常抖动，
                   不是异常。标黄的门槛太低就变成全黄，失去提示作用。 */
                var lossy = hh.loss != null && hh.loss >= 30;
                var cls = 'jm-pv-mini-hop';
                if (slow) cls += ' jm-hop-slow';
                else if (lossy) cls += ' jm-hop-loss';
                html += '<div class="' + cls + '">' +
                    '<em>' + esc(hh.no || String(h + 1)) + '</em>' +
                    '<span>' + esc(hh.addr) + '</span>' +
                    '<b>' + (hh.ms != null ? hh.ms + ' ms' : '—') + '</b></div>';
            }
        } else {
            html += '<div class="jm-pv-mini-empty">点开运行诊断</div>';
        }

        /* 脚注：设备和跳数总计 */
        var foot = [];
        if (online) foot.push('设备 ' + online + ' 在线');
        if (rows.length) foot.push('路由 ' + rows.length + ' 跳');
        if (foot.length) {
            html += '<div class="jm-pv-mini-foot">' + esc(foot.join(' · ')) + '</div>';
        }
        return miniWrap(html);
    }

    /* 填充所有 shadow host。每次重建预览后调用。 */
    function fillShadowShots(root) {
        var scopeEl = root || document;
        var hosts = scopeEl.querySelectorAll('.jm-shadow-host[data-shot="netdiag"]');
        for (var i = 0; i < hosts.length; i++) {
            var host = hosts[i];
            var trace = $('traceCard');
            var lan = $('lanDevicesCard');
            if (!trace || !lan) continue;
            buildShadowShot(host, [
                { el: trace, width: 715 },
                { el: lan, width: 490 }
            ], 1);
        }
    }

    /* ---- 旧版网络诊断（保留，未使用）---- */
    function miniNetDiagLegacy() {
        var ring = textOf('diagRingNum', '—');
        var v4 = textOf('diagMiniV4', '');
        var wan = textOf('diagMiniWan', '');

        /* 路由：取前 3 跳 */
        var hops = [];
        var rows = document.querySelectorAll('#topo-unified-body [id^="topo-row-"]');
        for (var i = 0; i < rows.length; i++) {
            var cells = rows[i].children;
            if (cells.length < 3) continue;
            var hopNo = cells[0] ? cells[0].textContent.trim() : '';
            var addrRaw = cells[2] ? cells[2].textContent.replace(/\s+/g, ' ').trim() : '';
            /* 只保留 IP 和延迟，去掉丢包图标、箭头等装饰字符 */
            var ipM = addrRaw.match(/(\d{1,3}(?:\.\d{1,3}){3})/);
            var msM = addrRaw.match(/(\d+(?:\.\d+)?)\s*ms/);
            hops.push({
                no: hopNo,
                addr: ipM ? ipM[1] : addrRaw.replace(/[^\w.:]/g, '').slice(0, 15),
                ms: msM ? msM[1] : ''
            });
            if (hops.length >= 3) break;
        }
        var hopTotal = rows.length;

        /* 局域网设备 */
        var devs = [];
        var l2 = document.querySelectorAll('#lan-devices-area .l2-row');
        var online = 0;
        for (var j = 0; j < l2.length; j++) {
            if (l2[j].classList.contains('l2-offline')) continue;
            online++;
            if (devs.length < 2) {
                var al = l2[j].querySelector('.alias-label');
                var ipEl = l2[j].querySelector('[data-ip], .l2-ip');
                var nm = al ? al.textContent.trim() : '';
                var ipAddr = ipEl ? ipEl.textContent.trim() : '';
                if (!nm) nm = l2[j].textContent.replace(/\s+/g, ' ').trim().slice(0, 12);
                devs.push({ name: nm || '设备', ip: ipAddr });
            }
        }

        var html = '';
        /* 左：健康环 */
        html += '<div class="jm-pv-mini-col jm-pv-mini-ring">';
        html += '<b>' + esc(ring) + '</b>';
        html += '</div>';

        /* 中：路由 */
        html += '<div class="jm-pv-mini-col jm-pv-mini-grow">';
        if (hops.length) {
            html += '<div class="jm-pv-mini-cap">路由 ' + hopTotal + ' 跳</div>';
            for (var k = 0; k < hops.length; k++) {
                html += '<div class="jm-pv-mini-hop">' +
                    '<em>' + esc(hops[k].no || String(k + 1)) + '</em>' +
                    '<span>' + esc(hops[k].addr) + '</span>' +
                    '<b>' + (hops[k].ms ? hops[k].ms + 'ms' : '—') + '</b></div>';
            }
        } else {
            html += '<div class="jm-pv-mini-empty">点开运行诊断</div>';
        }
        html += '</div>';
        /* 右：局域网 */
        html += '<div class="jm-pv-mini-col jm-pv-mini-grow">';
        if (online) {
            html += '<div class="jm-pv-mini-cap">局域网 ' + online + ' 在线</div>';
            for (var m = 0; m < devs.length; m++) {
                html += '<div class="jm-pv-mini-dev">' +
                    '<i class="jm-pv-mini-dot"></i>' +
                    '<span>' + esc(devs[m].name.slice(0, 7)) + '</span></div>';
            }
            if (online > devs.length) {
                html += '<div class="jm-pv-mini-more">+' + (online - devs.length) + ' 台</div>';
            }
        } else {
            html += '<div class="jm-pv-mini-cap">局域网</div>';
            html += '<div class="jm-pv-mini-empty">点开启动扫描</div>';
        }
        html += '</div>';

        /* 【20261208】不再加底部那行 IPv4/出口 ——
           摘要行（.jm-pv-sum）已经显示了「IPv4 在线 13 ms · 出口 ...」，
           再放一次是重复。三行结构里第二行已经承担了这个信息。 */
        return miniWrap(html, true);
    }

    /* ---- 硬件：完整监控数据（百分比 + 频率 + 温度 + 网速）---- */
    function miniHw() {
        /* 【20261209】数据源改成 #jmMonStrip 的 [data-key] 项。
           原来只读 .jm-mon-item[data-key] 的百分比，丢了频率、温度和网速。
           实测（20261209）顶部监控条有这些 key：
             cpu / cpu_freq / cpu_temp / gpu / gpu_clock / gpu_temp /
             mem / mem_speed / net
           它是 selfupdate.js 每秒刷新的，所以这里读到的是实时值。 */
        function stripVal(key) {
            var el = document.querySelector('#jmMonStrip [data-key="' + key + '"]');
            if (!el) return '';
            return (el.textContent || '').replace(/\s+/g, ' ').trim();
        }
        function pct(s) {
            var m = String(s || '').match(/(\d+(?:\.\d+)?)\s*%/);
            return m ? m[1] : '';
        }
        function meterRow(label, mainTxt, extraTxt, cls) {
            var p = pct(mainTxt);
            var bar = p ? '<i class="jm-pv-mini-bar ' + cls + '"><u style="width:' +
                Math.max(2, Math.min(100, Math.round(Number(p)))) + '%"></u></i>' : '';
            var val = esc(mainTxt || '—');
            if (extraTxt) val += '<em>' + esc(extraTxt) + '</em>';
            return '<div class="jm-pv-mini-row jm-pv-mini-tight">' +
                '<span>' + esc(label) + '</span>' +
                '<b class="jm-pv-mini-meter">' + val + bar + '</b></div>';
        }

        var cpu = stripVal('cpu'), cpuF = stripVal('cpu_freq'), cpuT = stripVal('cpu_temp');
        var gpu = stripVal('gpu'), gpuC = stripVal('gpu_clock'), gpuT = stripVal('gpu_temp');
        var mem = stripVal('mem'), memS = stripVal('mem_speed');
        var net = stripVal('net');
        var disk = textOf('diskMax', '—');

        var html = '<div class="jm-pv-mini-bar-head"><i></i><i></i><i></i></div>';
        var cpuExtra = [cpuF, cpuT].filter(Boolean).join(' · ');
        if (cpu) html += meterRow('CPU', cpu.replace(/^CPU\s*/, ''), cpuExtra, 'jm-bar-cpu');
        var gpuExtra = [gpuC, gpuT].filter(Boolean).join(' · ');
        if (gpu) html += meterRow('GPU', gpu.replace(/^GPU\s*/, ''), gpuExtra, 'jm-bar-gpu');
        if (mem) html += meterRow('内存', mem.replace(/^内存\s*/, ''), memS, 'jm-bar-mem');
        if (net) html += miniRow('网速', esc(net), 'jm-pv-mini-tight');
        if (disk) html += miniRow('磁盘', esc(disk), 'jm-pv-mini-tight');

        if (!html) {
            /* 监控条还没起来时退回原来的读法 */
            function monVal(key) {
                var el = document.querySelector('.jm-mon-item[data-key="' + key + '"]');
                if (!el) return '';
                var m = el.textContent.match(/(\d+(?:\.\d+)?)\s*%/);
                return m ? m[1] : '';
            }
            var c2 = monVal('cpu'), g2 = monVal('gpu'), m2 = monVal('mem');
            if (c2) html += meterRow('CPU', c2 + '%', '', 'jm-bar-cpu');
            if (g2) html += meterRow('GPU', g2 + '%', '', 'jm-bar-gpu');
            if (m2) html += meterRow('内存', m2 + '%', '', 'jm-bar-mem');
            if (disk) html += miniRow('磁盘', esc(disk), 'jm-pv-mini-tight');
        }
        return miniWrap(html);
    }

    /* ---- 聊天：窗口骨架 + 在线人 + 消息 ---- */
    function miniChat() {
        var tags = document.querySelectorAll('#userList .user-tag');
        var msgs = document.querySelectorAll('#chatMsgs .msg');
        var html = '<div class="jm-pv-mini-bar-head"><i></i><i></i><i></i></div>';

        /* 首行：在线人数。
           右边不写「N 条消息」——卡片摘要「N 人在线」已经在上方，
           这里只保留人数，把空间留给下面的在线人和消息。 */
        html += '<div class="jm-pv-mini-row jm-pv-mini-lead">' +
            '<span><i class="jm-pv-mini-dot ' +
            (tags.length ? 'jm-dot-ok' : 'jm-dot-idle') + '"></i>在线</span>' +
            '<b>' + tags.length + '</b>' +
            '<em></em></div>';

        /* 在线的人：去重 */
        var seen = {};
        var shown = 0;
        for (var u = 0; u < tags.length && shown < 2; u++) {
            var raw = tags[u].textContent.replace(/\s+/g, ' ').trim();
            var m = raw.match(/^(\S+)\s*(服主|管理员|访客)?/);
            var who = m ? (m[2] || '') : '';
            var addr = (m ? m[1] : raw.slice(0, 14)).replace(/^::ffff:/, '');
            if (seen[addr]) continue;
            seen[addr] = 1;
            shown++;
            html += '<div class="jm-pv-mini-dev"><i class="jm-pv-mini-dot jm-dot-ok"></i>' +
                '<span>' + esc(addr.slice(0, 12)) +
                (who ? ' · ' + esc(who) : '') + '</span></div>';
        }

        /* 最近一条消息 */
        var last = msgs.length ? msgs[msgs.length - 1] : null;
        if (last) {
            var t = last.textContent.replace(/\s+/g, ' ').trim();
            t = t.replace(/\s*\(\d{1,2}:\d{2}(?::\d{2})?\)\s*$/, '').trim();
            html += '<div class="jm-pv-mini-line"><em>' + esc(t.slice(0, 26)) + '</em></div>';
        } else {
            html += '<div class="jm-pv-mini-empty">还没有消息</div>';
        }
        return miniWrap(html);
    }

    /* ---- 日志：窗口骨架 + 最近几条 ---- */
    function miniLog() {
        var items = document.querySelectorAll('#logList .log-item');
        var html = '<div class="jm-pv-mini-bar-head"><i></i><i></i><i></i></div>';
        html += '<div class="jm-pv-mini-row jm-pv-mini-lead">' +
            '<span><i class="jm-pv-mini-dot jm-dot-ok"></i>记录</span>' +
            '<b>' + items.length + '</b>' +
            '<em></em></div>';
        for (var i = 0; i < items.length && i < 3; i++) {
            var tm = items[i].querySelector('.log-time');
            var ac = items[i].querySelector('.log-action');
            html += '<div class="jm-pv-mini-hop jm-hop-close"><em>' +
                esc(tm ? tm.textContent.trim() : '—') + '</em><span></span><b>' +
                esc((ac ? ac.textContent.trim() : '—').replace(/^\[|\]$/g, '')) +
                '</b></div>';
        }
        if (!items.length) html += '<div class="jm-pv-mini-empty">还没有日志</div>';
        return miniWrap(html);
    }

    /* ---- 文件：窗口骨架 + 下载器 + 文件 ---- */
    function miniFile() {
        var html = '<div class="jm-pv-mini-bar-head"><i></i><i></i><i></i></div>';

        /* 首行：下载器状态 */
        var meta = $('jmDownloadMeta');
        var metaTxt = meta ? meta.textContent.replace(/\s+/g, ' ').trim() : '';
        var barFill = $('jmDownloadBar');
        var barPct = 0;
        if (barFill && barFill.style && barFill.style.width) {
            var m = String(barFill.style.width).match(/(\d+(?:\.\d+)?)/);
            if (m) barPct = Number(m[1]);
        }
        var dlRows = document.querySelectorAll('#jmDownloadTasks .jm-dl-row');
        var idle = !dlRows.length;
        var bar = barPct > 0
            ? '<i class="jm-pv-mini-bar jm-bar-dl"><u style="width:' +
              Math.max(2, Math.min(100, Math.round(barPct))) + '%"></u></i>'
            : '';
        html += '<div class="jm-pv-mini-row jm-pv-mini-lead">' +
            '<span><i class="jm-pv-mini-dot ' +
            (idle ? 'jm-dot-idle' : 'jm-dot-ok') + '"></i>下载器</span>' +
            '<b>' + esc(idle ? '空闲' : (metaTxt || dlRows.length + ' 个')) + '</b>' +
            '<em>' + bar + '</em></div>';

        /* 有任务时显示第一个 */
        if (dlRows.length) {
            var first = dlRows[0];
            var nameEl = first.querySelector('.name, .jm-dl-name');
            var pctEl = first.querySelector('.pct, .jm-dl-pct');
            var nm = nameEl ? nameEl.textContent.trim() : first.textContent.replace(/\s+/g, ' ').trim();
            var pc = pctEl ? pctEl.textContent.trim() : '';
            html += '<div class="jm-pv-mini-line"><em>' +
                esc((nm || '').slice(0, 18)) + (pc ? ' ' + esc(pc) : '') + '</em></div>';
        }

        /* 文件列表：最多 2 个 */
        var rows = document.querySelectorAll('#fileList tr');
        var n = isFinite(Number(window._jmFileCount)) ? Number(window._jmFileCount) : rows.length;
        for (var i = 0; i < rows.length && i < 2; i++) {
            var nameCell = rows[i].querySelector('.file-name');
            var szCell = rows[i].children[1];
            var fname = nameCell ? nameCell.textContent.trim() : '';
            var fsize = szCell ? szCell.textContent.trim() : '';
            html += '<div class="jm-pv-mini-hop jm-hop-close"><em>' +
                esc(fname.slice(0, 14)) + '</em><span></span>' +
                '<b>' + esc(fsize.slice(0, 9)) + '</b></div>';
        }
        if (!rows.length && !dlRows.length) {
            html += '<div class="jm-pv-mini-empty">还没有文件</div>';
        }

        var free = textOf('diskFree', '—');
        html += '<div class="jm-pv-mini-foot">' + n + ' 个文件 · 剩余 ' + esc(free) + '</div>';
        return miniWrap(html);
    }

    /* ---- 影院 / 服务器 / MCP：窗口骨架 + live 行 ---- */
    function miniLive(id, fallbackRows, capText) {
        var box = $(id);
        var html = '<div class="jm-pv-mini-bar-head"><i></i><i></i><i></i></div>';

        /* 空状态：读 .live-empty 的真实文案 */
        var empty = box ? box.querySelector('.live-empty') : null;
        if (empty && !box.querySelector('.lr')) {
            var eb = empty.querySelector('b');
            var es = empty.querySelector('span');
            html += '<div class="jm-pv-mini-row jm-pv-mini-lead">' +
                '<span><i class="jm-pv-mini-dot jm-dot-idle"></i>状态</span>' +
                '<b>' + esc(eb ? eb.textContent.trim() : '—') + '</b></div>';
            if (es) {
                html += '<div class="jm-pv-mini-line"><em>' +
                    esc(es.textContent.trim().slice(0, 30)) + '</em></div>';
            }
            return miniWrap(html);
        }

        var rows = liveRows(id);
        if (rows.length) {
            /* 第一行做成 lead（带状态点），其余用普通行 */
            var first = rows[0];
            html += '<div class="jm-pv-mini-row jm-pv-mini-lead">' +
                '<span><i class="jm-pv-mini-dot jm-dot-ok"></i>' +
                esc(first[0]) + '</span>' +
                '<b>' + esc(first[1]) + '</b></div>';
            for (var i = 1; i < rows.length && i < 5; i++) {
                html += miniRow(rows[i][0], esc(rows[i][1]), 'jm-pv-mini-tight');
            }
        } else {
            for (var j = 0; j < fallbackRows.length; j++) {
                html += '<div class="jm-pv-mini-line">' + esc(fallbackRows[j]) + '</div>';
            }
        }
        return miniWrap(html);
    }

    var MINI = {
        netDiagSection: miniNetDiag,
        hwCard: miniHw,
        communitySection: miniChat,
        logSection: miniLog,
        fileTransferSection: miniFile,
        cinemaSection: function () {
            return miniLive('liveCinema', ['当前没有房间', '点开建房或加入'], '');
        },
        serverCard: function () {
            return miniLive('liveServer', ['连接 —', '延迟 —'], '');
        },
        mcpEntryCard: function () {
            return miniLive('liveMcp', ['钥匙 —', '调用 —'], '');
        }
    };

    function miniHtml(def) {
        var fn = MINI[def.id];
        if (fn) {
            try { return fn(); } catch (e) { return miniWrap(''); }
        }
        return metricsFromSummary(def);
    }


    /* ---------- 卡片定义 ---------- */

    var DEFS = [
        {
            id: 'netDiagSection', title: '网络诊断', icon: 'fa-heartbeat',
            summary: netDiagSummary
        },
        { id: 'hwCard', title: '硬件信息', icon: 'fa-microchip', summary: hwSummary },
        /* 【20261209】硬件监控独立成卡。它是 taskbar_card.js 动态创建的，
           id 固定是 jmTaskbarCard。 */
        { id: 'jmTaskbarCard', title: '硬件监控', icon: 'fa-tachometer-alt',
          summary: hwMonitorSummary },
        { id: 'communitySection', title: '聊天', icon: 'fa-users', summary: chatSummary },
        { id: 'logSection', title: '操作日志', icon: 'fa-history', summary: logSummary },
        {
            id: 'fileTransferSection', title: '文件传输', icon: 'fa-folder-open',
            summary: fileSummary
        },
        {
            id: 'downloadCard', title: '下载器', icon: 'fa-download',
            summary: downloadSummary
        },
        {
            id: 'cinemaSection', title: 'P2P影院', icon: 'fa-film',
            summary: function () { return liveSummary('liveCinema', '<b>当前没有房间</b> · 点开建房或加入'); },
            iframe: '/cinema/?embed=1'
        },
        {
            id: 'serverCard', title: '服务器', icon: 'fa-server',
            summary: function () { return liveSummary('liveServer', '服务器状态'); },
            iframe: function () { return '/apps/server/?embed=1&preview=1&poll=' + previewIntervalMs(); }
        },
        {
            id: 'mcpEntryCard', title: 'MCP 接入', icon: 'fa-robot',
            summary: function () {
                return liveSummary('liveMcp',
                    sLead('还没有 MCP 钥匙') + sFoot('点开创建钥匙，让 AI 接进来'));
            },
            iframe: '/apps/mcp/?embed=1'
        }
    ];

    /* ---------- 建卡片：标题 / 摘要 / 缩略图 / 真实内容 ---------- */

    function prepare(card) {
        card.querySelectorAll('.jm-preview-tag').forEach(removeEl);
        card.querySelectorAll(':scope > .jm-preview-sum, :scope > .jm-preview-thumb, :scope > .jm-preview-head').forEach(removeEl);
        card.querySelectorAll(':scope > .jm-pv-title, :scope > .jm-pv-sum, :scope > .jm-pv-thumb, :scope > .jm-pv-metrics, :scope > .jm-pv-dlbar').forEach(removeEl);
        var real = card.querySelector(':scope > .jm-real');
        if (!real) {
            real = document.createElement('div');
            real.className = 'jm-real';
            while (card.firstChild) real.appendChild(card.firstChild);
            card.appendChild(real);
        } else {
            Array.prototype.slice.call(card.children).forEach(function (ch) {
                if (ch === real) return;
                if (ch.classList.contains('jm-pv-title') || ch.classList.contains('jm-pv-sum') || ch.classList.contains('jm-pv-thumb')) return;
                real.appendChild(ch);
            });
        }
        return real;
    }

    function build(def, card) {
        if (!card || card.getAttribute('data-jm-pv-built') === '1') return;
        // 嵌入式硬件监控不再走预览卡，避免重复标题/摘要
        if (card.classList.contains('jm-embedded-block')) return;
        card.setAttribute('data-jm-pv-built', '1');
        card.classList.add('jm-pv-card');
        card.classList.remove('jm-three-card');

        var real = prepare(card);
        real.querySelectorAll('.jm-three-title').forEach(function (e) { e.classList.remove('jm-three-title'); });
        ['diagSum', 'fileSum'].forEach(function (id) {
            var e = $(id);
            if (e) {
                e.classList.remove('jm-three-sum');
                e.classList.add('jm-pv-legacy-sum');
            }
        });
        var fileThumb = $('fileThumb');
        if (fileThumb) fileThumb.classList.remove('jm-three-thumb');

        var title = document.createElement('div');
        title.className = 'jm-pv-title';
        title.innerHTML = '<i class="fas ' + (def.icon || 'fa-square') + '"></i><span></span>';
        title.querySelector('span').textContent = def.title;
        title.querySelector('span').title = def.title;

        var sum = document.createElement('div');
        sum.className = 'jm-pv-sum';
        sum.innerHTML = def.summary ? def.summary() : '';

        /* 【20261209】去掉了 .jm-pv-dlbar 那条 26px 的折叠条。
           原因：下载器的内容已经整合进第三行（miniFile 里的「下载器」那一行），
           再留一条折叠条就是同一个信息出现两次，而且吃掉 26px 高度。

           实测（20261209）：去掉后第三行从 44px 可用变成 70px，
           文件传输卡能多显示两行文件。 */
        var dlbar = null, dlmeta = null, dlfill = null;

        /* 20261215：.jm-pv-metrics 已全局 display:none，不再生成，
           避免每 5 秒对每张卡做一次 innerHTML 解析和 DOM 重建。 */
        var metrics = null;

        card.insertBefore(title, real);
        card.insertBefore(sum, real);
        if (dlbar) card.insertBefore(dlbar, real);

        var state = {
            def: def,
            card: card,
            real: real,
            title: title,
            sum: sum,
            dlbar: dlbar,
            dlmeta: dlmeta,
            dlfill: dlfill,
            metrics: metrics,
            dirty: false,
            inView: true,
            paused: isPaused(),
            pollTimer: null,
            rebuildTimer: null
        };
        card._jmPvState = state;
        ALL_STATES.push(state);

        rebuild(state);
        watch(state);

        /* 影院展开会把 card.innerHTML 整体换掉，收起时只还原字符串，标题/摘要层不会回来。
           这里盯住卡片结构：标题或摘要层被换掉才重建。
           20261215：不再生成 .jm-pv-metrics；原来按“指标层丢失”判断，
           指标层为空时会 build→rebuild→DOM 变化→再次回调，主线程死循环。
           现在按标题/摘要元素判断，重建后两个元素都在，循环不会发生。 */
        var guard = new MutationObserver(function () {
            if (card.classList.contains('cinema-expanded') || card.classList.contains('chat-expanded')) return;
            var tt = card.querySelector(':scope > .jm-pv-title');
            var ss = card.querySelector(':scope > .jm-pv-sum');
            if (tt && tt === state.title && ss && ss === state.sum) return;
            if (state.guard) state.guard.disconnect();
            if (state.mo) state.mo.disconnect();
            if (state.mo2) state.mo2.disconnect();
            if (state.targetMos) state.targetMos.forEach(function (mo) { mo.disconnect(); });
            if (state.io) state.io.disconnect();
            if (state.pollTimer) clearTimeout(state.pollTimer);
            if (state.rebuildTimer) clearTimeout(state.rebuildTimer);
            ALL_STATES = ALL_STATES.filter(function (s) { return s !== state; });
            card.removeAttribute('data-jm-pv-built');
            build(def, card);
        });
        guard.observe(card, { childList: true });
        state.guard = guard;
    }

    function syncDlbar(state) {
        if (!state.dlbar) return;
        var meta = $('jmDownloadMeta');
        var bar = $('jmDownloadBar');
        var txt = meta ? meta.textContent.replace(/\s+/g, ' ').trim() : '';
        txt = txt.replace(/^没有下载任务$/, '0 任务').replace(/^(\d+)\s*个任务$/, '$1 任务');
        state.dlmeta.textContent = txt || '0 任务';
        state.dlfill.style.width = (bar && bar.style.width) ? bar.style.width : '0%';
        var d = $('downloadCard');
        state.dlbar.classList.toggle('jm-fold-collapsed', !!(d && d.classList.contains('jm-fold-collapsed')));
    }

    function previewIntervalMs() {
        var ms = Number(window._jmRefreshMs);
        if (!isFinite(ms) || ms <= 0) {
            try { ms = parseInt(localStorage.getItem('jm_refresh_ms'), 10); } catch (e) {}
        }
        if (!isFinite(ms) || ms <= 0) ms = PREVIEW_DEFAULT_MS;
        return Math.max(PREVIEW_MIN_MS, Math.min(PREVIEW_MAX_MS, ms));
    }

    function isPaused() {
        return !!(document.hidden || window.__jmFrozen);
    }

    function startPoll(state) {
        if (isPaused()) return;
        if (state.pollTimer) clearTimeout(state.pollTimer);
        state.pollTimer = setTimeout(function () { poll(state); }, previewIntervalMs());
    }

    function poll(state) {
        state.pollTimer = null;
        if (!state.card.isConnected || isPaused()) return;
        // 【20261218 提速】离屏卡片保持定时器但不重建摘要，滚回视口时由 IntersectionObserver 立即补一次。
        if (state.inView === false) { startPoll(state); return; }
        PVS.polls++;
        state.sum.innerHTML = state.def.summary ? state.def.summary() : '';
        if (state.metrics) { state.metrics.innerHTML = miniHtml(state.def); fillShadowShots(state.metrics); }
        if (state.dlbar) syncDlbar(state);
        if (!state.def.iframe && state.dirty && state.inView !== false) {
            scheduleRebuild(state, 0);
        }
        startPoll(state);
    }

    function scheduleRebuild(state, delay) {
        if (isPaused() || state.inView === false) return;
        if (state.rebuildTimer) return;
        state.rebuildTimer = setTimeout(function () {
            state.rebuildTimer = null;
            if (isPaused() || state.inView === false) return;
            if (state.card._jmPvState !== state) return;
            if (!state.dirty) return;
            rebuild(state);
        }, delay == null ? 0 : delay);
    }

    function markDirty(state) {
        state.dirty = true;
        /* 冻结/隐藏/离屏时只置脏；由轮询或恢复逻辑统一重建 */
    }

    function rebuild(state) {
        var def = state.def;
        PVS.rebuilds++;
        PVS.cards[def.id] = (PVS.cards[def.id] || 0) + 1;
        if (document.hidden || window.__jmFrozen) PVS.hiddenRebuilds++;
        state.dirty = false;
        state.sum.innerHTML = def.summary ? def.summary() : '';
        syncDlbar(state);
        if (state.metrics) { state.metrics.innerHTML = miniHtml(def); fillShadowShots(state.metrics); }
    }

    function notifyPreviewFrame(kind, payload) {
        /* 20261121 首页不再嵌入 iframe 预览，保留函数给旧调用方。 */
    }

    function sendServerPoll(ms) {
        notifyPreviewFrame('serverCard', { type: 'jm-preview-poll', ms: ms });
    }

    function pauseAll() {
        notifyPreviewFrame('serverCard', { type: 'jm-occluded', value: true });
        ALL_STATES.forEach(function (st) {
            st.paused = true;
            if (st.pollTimer) { clearTimeout(st.pollTimer); st.pollTimer = null; }
            if (st.rebuildTimer) { clearTimeout(st.rebuildTimer); st.rebuildTimer = null; }
        });
    }

    function resumeAll() {
        if (isPaused()) return;
        notifyPreviewFrame('serverCard', { type: 'jm-occluded', value: false });
        var delay = 0;
        ALL_STATES.forEach(function (st) {
            st.paused = false;
            if (!st.card.isConnected) return;
            (function (s, d) {
                setTimeout(function () {
                    if (isPaused() || s.card._jmPvState !== s) return;
                    poll(s);
                }, d);
            })(st, delay);
            delay += RESUME_STAGGER;
        });
    }

    function setFrozen(v) {
        v = !!v;
        if (v === !!window.__jmFrozen) return;
        window.__jmFrozen = v;
        if (v) pauseAll();
        else if (!document.hidden) resumeAll();
    }
    window.__jmSetFrozen = setFrozen;

    function onVisibilityChange() {
        if (document.hidden) pauseAll();
        else if (!window.__jmFrozen) resumeAll();
    }
    document.addEventListener('visibilitychange', onVisibilityChange);

    try {
        if (window.chrome && window.chrome.webview && window.chrome.webview.addEventListener) {
            window.chrome.webview.addEventListener('message', function (e) {
                var d = e.data;
                if (typeof d === 'string') {
                    try { d = JSON.parse(d); } catch (err) { return; }
                }
                if (d && d.type === 'jm-occluded') setFrozen(!!d.value);
            });
        }
    } catch (e) {}

    function onRefreshIntervalChange() {
        var ms = previewIntervalMs();
        sendServerPoll(ms);
        var delay = 500;
        ALL_STATES.forEach(function (st) {
            if (st.pollTimer) { clearTimeout(st.pollTimer); st.pollTimer = null; }
            if (st.rebuildTimer) { clearTimeout(st.rebuildTimer); st.rebuildTimer = null; }
            if (isPaused()) return;
            (function (s, d) {
                setTimeout(function () {
                    if (isPaused() || s.card._jmPvState !== s) return;
                    poll(s);
                }, d);
            })(st, delay);
            delay += 80;
        });
    }
    window.addEventListener('jm-refresh-interval', onRefreshIntervalChange);

    function mutationRelevant(state, m) {
        var n = m.target;
        if (n && n.nodeType !== 1) n = n.parentElement;
        if (!n || !n.closest) return true;
        /* 摘要源（#diagSum/#fileSum）由 5 秒轮询单独更新，不必为它整卡重建 */
        if (n.closest('.jm-pv-legacy-sum')) return false;
        /* 这些区域要么不进入缩略图，要么每秒刷数值但不影响结构 */
        if (n.closest('#diagThumb')) return false;
        if (n.closest('#myIdentity')) return false;
        if (n.closest('#jmTaskbarCard')) return false;
        if (state.def.id === 'communitySection' && n.closest('#userList')) return false;
        /* 文件传输的下载器已经从缩略图里去掉，它的进度变化由 syncDlbar 单独同步 */
        if (state.def.id === 'fileTransferSection' && n.closest('#downloadCard')) return false;
        return true;
    }

    function watchTarget(state, el, options) {
        if (!el) return;
        var mo = new MutationObserver(function () { markDirty(state); });
        mo.observe(el, options);
        state.targetMos = state.targetMos || [];
        state.targetMos.push(mo);
    }

    function watch(state) {
        state.dirty = false;
        state.inView = true;
        state.paused = isPaused();

        if (window.IntersectionObserver) {
            var io = new IntersectionObserver(function (entries) {
                var was = state.inView;
                state.inView = entries[0].isIntersecting;
                if (state.inView && was === false && !isPaused()) {
                    if (state.pollTimer) { clearTimeout(state.pollTimer); state.pollTimer = null; }
                    poll(state);
                }
            }, { threshold: 0 });
            io.observe(state.card);
            state.io = io;
        }

        if (state.def.iframe) {
            /* iframe 是活的，永远不重建；摘要按用户间隔轮询，隐藏/冻结时暂停 */
            startPoll(state);
            return;
        }

        var mo = new MutationObserver(function (mutations) {
            var relevant = mutations.filter(function (m) { return mutationRelevant(state, m); });
            if (relevant.length) markDirty(state);
        });
        mo.observe(state.real, { childList: true, subtree: true, characterData: true });
        state.mo = mo;

        if (state.def.id === 'netDiagSection') {
            var v = $('netDiagView');
            if (v) {
                var mo2 = new MutationObserver(function () { markDirty(state); });
                mo2.observe(v, { childList: true, subtree: true, characterData: true });
                state.mo2 = mo2;
            }
        }

        /* 少数必须跟 class/style 走的状态，单独观察，避免整棵子树每次变样式都置脏 */
        if (state.def.id === 'hwCard') {
            watchTarget(state, $('jmTaskbarCard'), { attributes: true, attributeFilter: ['class'] });
        }
        if (state.def.id === 'communitySection') {
            watchTarget(state, $('chatNormal'), { attributes: true, attributeFilter: ['style'] });
            watchTarget(state, $('aiChatPanel'), { attributes: true, attributeFilter: ['style'] });
            watchTarget(state, state.card.querySelector('.chat-mode-tabs'),
                { attributes: true, subtree: true, attributeFilter: ['class'] });
        }

        startPoll(state);
    }

    /* ---------- 启动 ---------- */

    function normalizeCardSize(v) {
        var n = Number(v);
        if (!isFinite(n)) n = CARD_SIZE_DEFAULT;
        n = Math.round(n);
        return Math.max(180, Math.min(360, n));
    }

    var cardSizeRaf = 0;
    var cardSizeTarget = null;
    var cardSizeCurrent = null;
    var cardSizeLastTs = 0;
    var cardSizeCols = 0;
    var cardSizeGridW = 0;
    var cardSizeResizeRaf = 0;
    var cardSizeRO = null;
    var CARD_SIZE_COLS_MAX = 4;
    var CARD_SIZE_COLS_SLACK = 24;

    function cardSizeGrid() {
        return document.querySelector('.main-grid');
    }

    /* 主机/管理员桌面 ≥821：自己算列数（最多 4 列）并写 --jm-cols。
       变大时按实际放得下的列数立即换行；变小时要多留 24px 余量才恢复更多列，
       这样在换行阈值附近来回抖滑杆不会反复换行抽搐。 */
    function cardSizeColsFit(grid, w, slack) {
        var W = grid && grid.clientWidth ? grid.clientWidth : 0;
        if (!W) {
            try { W = grid ? grid.getBoundingClientRect().width : 0; } catch (e) { W = 0; }
        }
        if (!(W > 0) || !(w > 0)) return cardSizeCols || CARD_SIZE_COLS_MAX;
        var gap = 12;
        try {
            var g = parseFloat(getComputedStyle(grid).columnGap);
            if (isFinite(g)) gap = g;
        } catch (e) {}
        var usable = W - (slack || 0);
        var n = CARD_SIZE_COLS_MAX;
        while (n > 1 && n * w + (n - 1) * gap > usable + 0.5) n--;
        return n;
    }

    function updateCardSizeCols(grid, w, hard) {
        if (!grid) return;
        // 固定全宽项（工具栏/行标题）的宽度：显式列轨总宽会随卡片尺寸变化，
        // 但工具栏应始终与整块主网格等宽，不跟着滑杆左右移动。
        var gw = grid.clientWidth || 0;
        if (gw > 0 && gw !== cardSizeGridW) {
            cardSizeGridW = gw;
            grid.style.setProperty('--jm-grid-w', gw + 'px');
        }
        var n;
        if (hard || !cardSizeCols) {
            n = cardSizeColsFit(grid, w, 0);
        } else {
            n = cardSizeCols;
            var minFit = cardSizeColsFit(grid, w, 0);
            if (n > minFit) {
                n = minFit;
            } else {
                var slackFit = cardSizeColsFit(grid, w, CARD_SIZE_COLS_SLACK);
                if (slackFit > n) n = slackFit;
            }
        }
        if (n !== cardSizeCols || !grid.style.getPropertyValue('--jm-cols')) {
            cardSizeCols = n;
            grid.style.setProperty('--jm-cols', String(n));
        }
        grid.classList.add('jm-cols-ready');
    }

    function refreshCardSizeCols(hard) {
        var grid = cardSizeGrid();
        if (!grid) return;
        var w = cardSizeCurrent == null ? currentGridCardSize(grid) : cardSizeCurrent;
        updateCardSizeCols(grid, w, hard !== false);
    }

    /* 角色恢复、侧栏布局切换、滚动条显隐都会改变主网格可用宽，ResizeObserver 软重算列数 */
    function observeCardSizeGrid() {
        if (typeof ResizeObserver !== 'function') return;
        var grid = cardSizeGrid();
        if (!grid) return;
        if (cardSizeRO) { try { cardSizeRO.disconnect(); } catch (e) {} }
        cardSizeRO = new ResizeObserver(function () {
            if (cardSizeResizeRaf) return;
            cardSizeResizeRaf = requestAnimationFrame(function () {
                cardSizeResizeRaf = 0;
                var g = cardSizeGrid();
                if (!g) return;
                refreshCardSizeCols(false);
            });
        });
        try { cardSizeRO.observe(grid); } catch (e) { cardSizeRO = null; }
    }

    function cardSizeReduceMotion() {
        try {
            return !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
        } catch (e) {
            return false;
        }
    }

    function currentGridCardSize(grid) {
        if (!grid) return CARD_SIZE_DEFAULT;
        var raw = grid.style.getPropertyValue('--jm-card-size');
        var n = parseFloat(raw);
        if (isFinite(n)) return n;
        try {
            var cs = getComputedStyle(grid).getPropertyValue('--jm-card-size');
            var n2 = parseFloat(cs);
            if (isFinite(n2)) return n2;
        } catch (e) {}
        return CARD_SIZE_DEFAULT;
    }

    function cardSizeSetLabel(n) {
        var range = $('jmCardSizeRange');
        if (range && String(range.value) !== String(n)) range.value = n;
        var val = $('jmCardSizeVal');
        if (val) val.textContent = n + ' px';
    }

    function cardSizeLayoutItems(grid) {
        if (!grid) return [];
        var list = grid.querySelectorAll('.jm-home-card, .jm-row-label, .jm-home-topbar');
        var out = [];
        for (var i = 0; i < list.length; i++) {
            var el = list[i];
            if (el.closest && el.closest('#jmZoomOverlay')) continue;
            if (el.classList.contains('jm-zoomed') || el.classList.contains('cinema-expanded') || el.classList.contains('chat-expanded')) continue;
            var cs = getComputedStyle(el);
            if (cs.display === 'none' || cs.display === 'contents' || cs.visibility === 'hidden') continue;
            if (el.offsetWidth <= 0 && el.offsetHeight <= 0) continue;
            out.push(el);
        }
        return out;
    }

    function captureCardSizeLayout(grid) {
        var map = new Map();
        cardSizeLayoutItems(grid).forEach(function (el) {
            // 用页面坐标的布局位置（扣掉正在播放的 FLIP 位移），网格居中导致自身 x 变化时也不会漏算
            var r = el.getBoundingClientRect();
            var cur = readCardFlipTranslate(el);
            map.set(el, { x: r.left - cur.x, y: r.top - cur.y, w: r.width });
        });
        return map;
    }

    function cancelCardSizeFlips(grid) {
        if (!grid || !grid.querySelectorAll) return;
        var nodes = grid.querySelectorAll('.jm-home-card, .jm-row-label, .jm-home-topbar, .jm-zoom-placeholder');
        for (var i = 0; i < nodes.length; i++) {
            var el = nodes[i];
            if (!el._jmCardFlip) continue;
            try { el._jmCardFlip.cancel(); } catch (e) {}
            el._jmCardFlip = null;
        }
    }

    function readCardFlipTranslate(el) {
        if (!el || !el._jmCardFlip) return { x: 0, y: 0 };
        try {
            var tr = getComputedStyle(el).translate;
            if (tr && tr !== 'none') {
                var p = tr.trim().split(/\s+/);
                var x = parseFloat(p[0]);
                // 只有一个值表示 y=0（不是 y=x）
                var y = p.length > 1 ? parseFloat(p[1]) : 0;
                if (isFinite(x) || isFinite(y)) return { x: isFinite(x) ? x : 0, y: isFinite(y) ? y : 0 };
            }
        } catch (e) {}
        return { x: 0, y: 0 };
    }

    function flipCardSizeItems(prev, next) {
        if (!prev || !next || cardSizeReduceMotion()) return;
        // 卡片放大时高度会跟着变，下方各行每帧自然下移（位移约等于宽度增量）；
        // 只有换行造成的额外纵向跳动（远大于宽度增量）才做 FLIP，避免和逐帧平滑缩放打架。
        var maxDw = 0;
        next.forEach(function (n, el) {
            if (!el.classList || !el.classList.contains('jm-home-card')) return;
            var o = prev.get(el);
            if (o) maxDw = Math.max(maxDw, Math.abs(n.w - o.w));
        });
        var jumpThreshold = maxDw * 2.2 + 8;
        next.forEach(function (n, el) {
            var o = prev.get(el);
            if (!o) return;
            var rawDx = o.x - n.x;
            var rawDy = o.y - n.y;
            // 换行时首行卡片虽然纵向没动，但行变短后会横向重新居中跳一大步；横纵都要判断。
            if (Math.abs(rawDx) <= jumpThreshold && Math.abs(rawDy) <= jumpThreshold) return;
            // 从卡片当前视觉位置续接（包括尚未播完的旧 FLIP 位移），快速反向拖动不会先跳回旧槽位
            var cur = readCardFlipTranslate(el);
            var dx = (o.x + cur.x) - n.x;
            var dyFromCur = (o.y + cur.y) - n.y;
            var dist = Math.sqrt(dx * dx + dyFromCur * dyFromCur);
            // 跨整行的大位移直接落到新位置，不做横穿其它卡片的长距离飞行；只让同列/小幅位移平滑滑动
            if (dist > 420) {
                if (el._jmCardFlip) {
                    try { el._jmCardFlip.cancel(); } catch (e) {}
                    el._jmCardFlip = null;
                }
                return;
            }
            try {
                if (el._jmCardFlip) {
                    try { el._jmCardFlip.cancel(); } catch (e) {}
                }
                // 用独立 translate 属性做位移动画，不覆盖卡片 hover 的 transform: translateY(-2px)
                var dur = Math.round(Math.max(220, Math.min(380, 200 + dist * 0.45)));
                var anim = el.animate(
                    [{ translate: dx.toFixed(2) + 'px ' + dyFromCur.toFixed(2) + 'px' }, { translate: '0px 0px' }],
                    { duration: dur, easing: 'cubic-bezier(.37,0,.63,1)' }
                );
                el._jmCardFlip = anim;
                anim.addEventListener('finish', function () { if (el._jmCardFlip === anim) el._jmCardFlip = null; });
                anim.addEventListener('cancel', function () { if (el._jmCardFlip === anim) el._jmCardFlip = null; });
            } catch (e) {}
        });
    }

    function cardSizeStep(ts) {
        cardSizeRaf = 0;
        var grid = cardSizeGrid();
        if (!grid || cardSizeTarget == null) return;
        var target = cardSizeTarget;
        var cur = cardSizeCurrent == null ? target : cardSizeCurrent;
        var dt = cardSizeLastTs ? Math.min(48, Math.max(1, ts - cardSizeLastTs)) : 16.67;
        cardSizeLastTs = ts;
        var diff = target - cur;
        if (Math.abs(diff) <= 0.08) {
            cur = target;
        } else {
            // 帧率无关的指数缓动：16.7ms 约走 34%，约 150–250ms 追到目标；单帧最多 14px，
            // 点击滑杆远端或快速反向时也逐帧过渡，不会一帧瞬移、网格重排也不会过猛。
            var alpha = 1 - Math.pow(1 - 0.34, dt / 16.67);
            var move = diff * alpha;
            if (move > 14) move = 14;
            else if (move < -14) move = -14;
            cur = cur + move;
            if (Math.abs(target - cur) < 0.08) cur = target;
        }
        var prev = captureCardSizeLayout(grid);
        var px = Math.round(cur * 100) / 100;
        updateCardSizeCols(grid, px, false);
        grid.style.setProperty('--jm-card-size', (Math.abs(px - Math.round(px)) < 0.005 ? Math.round(px) : px) + 'px');
        var next = captureCardSizeLayout(grid);
        flipCardSizeItems(prev, next);
        cardSizeCurrent = cur;
        if (cur !== target) {
            cardSizeRaf = requestAnimationFrame(cardSizeStep);
        } else {
            cardSizeLastTs = 0;
        }
    }

    function applyCardSize(v, persist) {
        var n = normalizeCardSize(v);
        cardSizeSetLabel(n);
        if (persist) {
            cardSizePendingSave = n;
            if (cardSizeSaveTimer) clearTimeout(cardSizeSaveTimer);
            cardSizeSaveTimer = setTimeout(function () {
                cardSizeSaveTimer = null;
                cardSizePendingSave = null;
                try { localStorage.setItem(CARD_SIZE_KEY, String(n)); } catch (e) {}
            }, 200);
        }
        var grid = cardSizeGrid();
        if (!grid) return;
        cardSizeTarget = n;
        if (cardSizeCurrent == null) cardSizeCurrent = currentGridCardSize(grid);
        // 手机/窄屏（≤820）卡片固定单列，滑杆不改变卡片尺寸，直接落值，避免空跑双布局采样
        if (cardSizeReduceMotion() || window.innerWidth <= 820) {
            if (cardSizeRaf) { cancelAnimationFrame(cardSizeRaf); cardSizeRaf = 0; }
            cancelCardSizeFlips(grid);
            cardSizeCurrent = n;
            updateCardSizeCols(grid, n, true);
            grid.style.setProperty('--jm-card-size', n + 'px');
            return;
        }
        if (!cardSizeRaf) {
            cardSizeLastTs = 0;
            cardSizeRaf = requestAnimationFrame(cardSizeStep);
        }
    }
    /* 200ms 防抖保存期间刷新/关页时补写最后一次值，避免丢掉刚拖到的尺寸 */
    window.addEventListener('pagehide', function () {
        if (!cardSizeSaveTimer || cardSizePendingSave == null) return;
        clearTimeout(cardSizeSaveTimer);
        cardSizeSaveTimer = null;
        var v = cardSizePendingSave;
        cardSizePendingSave = null;
        try { localStorage.setItem(CARD_SIZE_KEY, String(v)); } catch (e) {}
    });

    window.jmCardSizeApply = function (v) { applyCardSize(v, true); };
    window.jmCardSizeRefresh = function () {
        var grid = cardSizeGrid();
        if (!grid) return;
        cancelCardSizeFlips(grid);
        refreshCardSizeCols(true);
    };

    function initCardSize() {
        var raw = null;
        try { raw = localStorage.getItem(CARD_SIZE_KEY); } catch (e) {}
        var saved = raw == null ? CARD_SIZE_DEFAULT : parseInt(raw, 10);
        if (!isFinite(saved)) saved = CARD_SIZE_DEFAULT;
        saved = normalizeCardSize(saved);
        var grid = cardSizeGrid();
        if (grid) grid.style.setProperty('--jm-card-size', saved + 'px');
        cardSizeCurrent = saved;
        cardSizeTarget = saved;
        refreshCardSizeCols();
        observeCardSizeGrid();
        cardSizeSetLabel(saved);
        if (raw == null) {
            try { localStorage.setItem(CARD_SIZE_KEY, String(saved)); } catch (e) {}
        }
    }

    window.addEventListener('resize', function () {
        if (cardSizeResizeRaf) return;
        cardSizeResizeRaf = requestAnimationFrame(function () {
            cardSizeResizeRaf = 0;
            var grid = cardSizeGrid();
            if (!grid) return;
            // 滚动条出现/消失也会触发 resize；软重算保留滞回，不取消正在播放的同列滑动动画
            refreshCardSizeCols(false);
        });
    });

    function initCollapsibleControls() {
        var groups = [
            { el: $('jmRefreshCtrl'), key: 'jm.ctrl.refreshOpen' },
            { el: $('jmCardSizeCtrl'), key: 'jm.ctrl.sizeOpen' }
        ];
        groups.forEach(function (g) {
            if (!g.el) return;
            var head = g.el.querySelector('.jm-sb-head');
            var open = false;
            try { open = localStorage.getItem(g.key) === '1'; } catch (e) {}
            function setOpen(v, persist) {
                g.el.classList.toggle('open', !!v);
                if (head) head.setAttribute('aria-expanded', v ? 'true' : 'false');
                if (persist) {
                    try { localStorage.setItem(g.key, v ? '1' : '0'); } catch (e) {}
                }
            }
            setOpen(open, false);
            if (head) head.addEventListener('click', function () {
                setOpen(!g.el.classList.contains('open'), true);
            });
        });
    }

    /* ---------- 文件传输放大态：右侧预览由 file_preview.js 接管（2026-12-18） ---------- */

    function initFileDetail() {
        if (typeof window.jmFilePreviewInit === 'function') {
            try { window.jmFilePreviewInit(); } catch (e) {}
        }
    }

    /* 【20261217】访客（或角色尚未确认）只构建允许的三张卡：
       管理卡不生成摘要层、不挂轮询、不提前拉接口；服务端首帧也已隐藏它们。
       极端回退页上角色由无 class 变成 host/admin 时，app.js 会再调用一次本函数补建管理卡预览。 */
    function buildCardsForRole() {
        var byId = {};
        DEFS.forEach(function (d) { byId[d.id] = d; });

        var guestOnly = document.body.classList.contains('jm-guest') ||
            document.body.classList.contains('jm-role-guest') ||
            !(document.body.classList.contains('jm-role-host') || document.body.classList.contains('jm-role-admin'));
        var guestKeep = { fileTransferSection: 1, communitySection: 1, cinemaSection: 1 };

        var all = document.querySelectorAll('.jm-home-card');
        var used = {};
        for (var i = 0; i < all.length; i++) {
            var card = all[i];
            if (card.closest('.jm-pv-thumb')) continue;
            if (card.getRootNode && card.getRootNode() !== document) continue;
            var def = byId[card.id];
            if (!def) continue;
            if (guestOnly && !guestKeep[card.id]) continue;
            used[card.id] = true;
            build(def, card);
        }

        DEFS.forEach(function (def) {
            if (used[def.id]) return;
            if (guestOnly && !guestKeep[def.id]) return;
            var card = $(def.id);
            if (card && !card.closest('.jm-pv-thumb')) build(def, card);
        });
    }
    window.__jmPvBuildCards = buildCardsForRole;

    function boot() {
        /* 【20261208 新增】防嵌套守卫。
           这个脚本会被 transfer.html 加载，而 transfer.html 也可能被
           当成 iframe 的目标（比如预览卡、应用浮层）。

           原来没有任何防嵌套判断（全文没有 window.top / parent / frameElement）。
           如果哪条路径把首页嵌进首页，子文档会再跑一遍本脚本、
           再建一次卡片预览、再嵌一层，无限递归直到内存耗尽。

           实测（20261208）：全文搜 window.top === 0 处命中。 */
        try {
            if (window.top !== window.self) {
                /* 在 iframe 里：不建预览卡，但保留卡片本身的可用性。 */
                window.__jmPvEmbedded = true;
                return;
            }
        } catch (e) {
            /* 跨域访问 window.top 会抛异常，说明确实在别人的 iframe 里 */
            window.__jmPvEmbedded = true;
            return;
        }

        initCollapsibleControls();
        initCardSize();
        initFileDetail();
        buildCardsForRole();
    }

    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
    else boot();
})();
