// 功能注册表(单点维护,所有模块引用)
    const FEATURES = [
        { id: 'fileTransfer', name: '文件传输', icon: 'fa-folder-open', color: '#f3f4f6', i18n: 'file_transfer' },
        { id: 'cinema', name: 'P2P影院', icon: 'fa-film', color: '#d7dbe0', i18n: 'cinema' },
        { id: 'chat', name: '聊天', icon: 'fa-comments', color: '#22c55e', i18n: 'chat' },
        { id: 'netDiag', name: '网络诊断', icon: 'fa-network-wired', color: '#9ba3ad', i18n: 'net_diag' },
        // 未来新功能直接在这里添加,自动同步到所有界面
    ];

    // ===== 全局物理去垢器:将IP地址转换为CSS安全的选择器ID =====
    window.resolveToSafeId = function(ip) {
        if (!ip || typeof ip !== 'string') return 'unknown';
        return ip.replace(/\./g, '_').replace(/:/g, '_').replace(/\*/g, 'timeout');
    };

    // ===== 铁律: 打开浏览器验证方法 =====
    // Chrome路径: C:\Program Files (x86)\Google\Chrome\Application\chrome.exe
    // PowerShell: Start-Process -FilePath "...chrome.exe" -ArgumentList "http://[::1]:2356/"
    // Python: subprocess.Popen(["cmd","/c","start","","http://[::1]:2356/"])
    // 截图目录: <项目根>/图片/

    // ========== 全局连接探针(服务器重启自动刷新) ==========
    let isServerDead = false;
    let resurrectionProbeId = null;
    let probeAttempts = 0;

    function showServerDeadOverlay() {
        if (document.getElementById('serverDeadOverlay')) return;
        const overlay = document.createElement('div');
        overlay.id = 'serverDeadOverlay';
        overlay.style.cssText = 'position:fixed; top:0; left:0; width:100vw; height:100vh; background:rgba(0,0,0,0.85); z-index:99999; display:flex; flex-direction:column; justify-content:center; align-items:center; color:#e06c6c; font-family:monospace;';
        overlay.innerHTML = `
        <i class="fas fa-server" id="serverDeadIcon" style="font-size: 40px; margin-bottom: 20px; animation: blink 1s infinite;"></i>
        <h2 id="serverDeadTitle">[ TCP 连接断开 ]</h2>
        <p id="serverDeadText" style="color:#aaa; margin-top:10px;">检测到后端底层引擎已停机,正在探测服务器重启状态...</p>
        `;
        document.body.appendChild(overlay);
    }

    function startResurrectionProbe() {
        // 【20261219】自更新重启期间由更新进度环接管等待和刷新，避免全局监控提前刷新打断进度。
        if (window.__jmUpdatingServer) { isServerDead = false; return; }
        if (isServerDead) return;
        isServerDead = true;
        probeAttempts = 0;
        console.warn("[全局监控] WS 断开,先确认服务器是否在线...");
        fetch('/transfer/password_status', { cache: 'no-cache' }).then(r => {
            if (r.ok || r.status === 403) {
                // 【20261016 修复】服务器在线:绝大多数是后台标签页心跳被压慢/掐断造成的瞬时掉线,
                // 静默重连即可,不弹全屏遮罩、不刷新页面(密码与状态都还在)。
                isServerDead = false;
                console.log("[全局监控] 服务器在线,判定为瞬时掉线,执行静默重连。");
                try { if ((!ws || ws.readyState > 1) && typeof doJoinChat === 'function') doJoinChat(); } catch (e) {}
                try { if ((!notifyWs || notifyWs.readyState > 1) && typeof connectNotify === 'function') connectNotify(); } catch (e) {}
                return;
            }
            startServerDeadLoop();
        }).catch(() => {
            startServerDeadLoop();
        });
    }

    function startServerDeadLoop() {
        if (window.__jmUpdatingServer) return;
        if (document.getElementById('serverDeadOverlay')) return;
        showServerDeadOverlay();
        console.warn("[全局监控] 服务器无响应,进入复活探测...");
        resurrectionProbeId = setInterval(async () => {
            if (window.__jmUpdatingServer) return;
            probeAttempts++;
            if (probeAttempts > 60) {
                clearInterval(resurrectionProbeId);
                const icon = document.getElementById('serverDeadIcon');
                if(icon) icon.style.animation = 'none';
                const title = document.getElementById('serverDeadTitle');
                if(title) title.innerText = '[ 服务器已离线 ]';
                const text = document.getElementById('serverDeadText');
                if(text) text.innerText = '探测超时。服务器可能已关闭。请手动重启后刷新。';
                return;
            }
            try {
                const r = await fetch('/transfer/password_status', { cache: 'no-cache' });
                if (r.ok || r.status === 403) {
                    console.log("[全局监控] 服务器恢复运行,执行全局刷新。");
                    clearInterval(resurrectionProbeId);
                    window.location.reload();
                }
            } catch (e) {
                // 继续等待复活
            }
        }, 1000);
    }

    // 【V82 修复】WS 关闭分类: 鉴权类关闭不当作服务器死亡, 避免手机端"断开-刷新"死循环
    function handleWsClosed(evt, tag) {
        var code = (evt && typeof evt.code === 'number') ? evt.code : 1006;
        if (code === 4401 || code === 4403 || code === 1008) {
            console.log('[WS关闭] ' + tag + ' code=' + code + ' 鉴权类关闭, 回到锁屏, 不触发复活探针');
            if (!isLocalhost) {
                // 【20261217】1008 也可能是封禁/临时封禁踢线：先确认封禁状态，
                // 真被封就只弹封禁框，不要把“已被封禁”误报成“请输入访问密码”。
                var _fallbackLock = function () {
                    if (!isLocalhost) {
                        verified = false;
                        showGlobalLock('请输入访问密码');
                    }
                };
                try {
                    if (typeof checkBlacklisted === 'function') {
                        checkBlacklisted().then(function (banned) {
                            if (!banned) _fallbackLock();
                        }).catch(_fallbackLock);
                    } else {
                        _fallbackLock();
                    }
                } catch (e) { _fallbackLock(); }
            }
            return false;
        }
        if (code === 1000 || code === 1001) {
            console.log('[WS关闭] ' + tag + ' code=' + code + ' 正常关闭, 不触发复活探针');
            return false;
        }
        console.log('[WS关闭] ' + tag + ' code=' + code + ' 触发复活探针');
        startResurrectionProbe();
        return true;
    }

    // 【20261217】后台/锁屏回来时，旧 WebSocket 可能已经是“僵尸 OPEN”：
    // readyState 还是 1，但心跳早已断。先主动丢掉超过 9 秒没收到 pong 的旧连接，
    // 再让 __jmJoinChat 重连，避免回到前台后发送区被旧连接状态卡住。
    var _chatLastPong = 0;
    function _jmDropStaleChatSocket() {
        try {
            if (ws && ws.readyState === 1 && _chatLastPong && (Date.now() - _chatLastPong) > 9000) {
                var old = ws;
                ws = null;
                try { old.onclose = null; old.onmessage = null; old.onopen = null; old.close(); } catch (e) {}
                _chatLastPong = 0;
            }
        } catch (e) {}
    }

    // 【20261016 修复】标签页回到前台时自检连接:后台被浏览器压慢/掐断的连接,一回到前台立刻重连。
    function jmResumeChat() {
        _jmDropStaleChatSocket();
        try { if (window.__jmJoinChat) window.__jmJoinChat(); } catch (e) {}
        try { if ((!notifyWs || notifyWs.readyState > 1) && typeof connectNotify === 'function') connectNotify(); } catch (e) {}
    }
    document.addEventListener('visibilitychange', function() {
        if (document.visibilityState === 'visible') jmResumeChat();
    });
    window.addEventListener('pageshow', jmResumeChat);
    window.addEventListener('focus', jmResumeChat);
    window.addEventListener('online', jmResumeChat);
    setInterval(function() {
        if (document.visibilityState === 'visible') jmResumeChat();
    }, 12000);

    // 【20260917 JMINNO】地址显示：按实际形态显示（IPv6 带方括号，[::1] 就显示 [::1]，双栈各形态分别列出）
    window.fmtIp = function(ip) {
        ip = String(ip || '');
        if (ip.indexOf(':') >= 0 && ip.indexOf('.') < 0 && ip.charAt(0) !== '[') return '[' + ip + ']';
        return ip;
    };

    // 【20260915】IPv4-mapped 显示美化 (仅显示层, 身份/黑名单匹配值不动)
    window.prettyIp = function(ip) {
        var s = String(ip || '');
        var low = s.toLowerCase();
        if (low.indexOf('::ffff:') === 0) {
            var v4 = s.slice(7);
            if (/^\d{1,3}(\.\d{1,3}){3}$/.test(v4)) return v4;
        }
        if (low === '::1') return '127.0.0.1';
        return s;
    };
    // 【20260915】设备卡片 IPv6 小字 (纯 HTML 生成, 三处渲染共用)
    window.devIpv6Html = function(dev) {
        var list = (dev && dev.ipv6) || [];
        for (var i = 0; i < list.length; i++) {
            var a = list[i] || '';
            var low = a.toLowerCase();
            if (!a || low.indexOf('fe80') === 0 || low.indexOf('ff') === 0 || a === (dev.ip || '')) continue;
            var short = a.length > 26 ? a.slice(0, 26) + '…' : a;
            return '<div class="dev-v6" data-copy-ip="' + a + '" title="' + a + '（点击复制）" style="font-size:9px;color:#6b7280;font-family:monospace;cursor:pointer;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:100%">' + short + '</div>';
        }
        return '';
    };
    // 【20260915】IPv6 点击复制 (事件委托)
    document.addEventListener('click', function(e) {
        var el = e.target && e.target.closest ? e.target.closest('[data-copy-ip]') : null;
        if (!el) return;
        var ip = el.getAttribute('data-copy-ip') || '';
        if (!ip) return;
        if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(ip).then(function() {
                if (typeof showToast === 'function') showToast('IPv6 已复制', 'success');
            }).catch(function() {});
        }
    });
    // 【20260915】"仅 v6"标注 (纯 HTML 片段)
    window.devV6OnlyTag = function(dev) {
        if (!dev || !dev.ipv6_only) return '';
        return '<span style="color:#d4a72c;font-size:9px;margin-left:4px">仅v6</span>';
    };
    // 【20260915】"上次诊断 N 台"徽章
    window.setLastScanBadge = function(count, ts) {
        var el = document.getElementById('lastScanBadge');
        if (!el || !count) return;
        var age = '';
        if (ts) {
            var d = Math.max(0, Date.now() - ts);
            if (d < 60000) age = '刚刚';
            else if (d < 3600000) age = Math.floor(d / 60000) + ' 分钟前';
            else if (d < 86400000) age = Math.floor(d / 3600000) + ' 小时前';
            else age = Math.floor(d / 86400000) + ' 天前';
        }
        el.innerText = '上次诊断 ' + count + ' 台' + (age ? ' · ' + age : '');
        el.style.display = '';
    };
    // 服主/管理员页面才能访问管理诊断/网络开关面板接口；访客视图没有这些卡片
    function _jmCanUseAdminPanels() {
        try {
            return !!(document.body && (
                document.body.classList.contains('jm-role-host') ||
                document.body.classList.contains('jm-role-admin')));
        } catch (e) { return false; }
    }
    window.loadLastScanBadge = function() {
        if (!_jmCanUseAdminPanels()) return;
        fetch('/net_diag/last_scan').then(function(r) { return r.ok ? r.json() : null; }).then(function(d) {
            if (d && d.count) window.setLastScanBadge(d.count, d.ts);
        }).catch(function() {});
    };
    // 【20260915】IPv6 三态状态面板（诊断卡=详细证据；网络开关面板=一行小结+开关，共享 _ipv6Last）
    window._ipv6Last = null;
    function _ipv6StateText(state, long) {
        var map = {
            ok:         {s: 'IPv6：正常', l: 'IPv6：正常（有地址、有出口）'},
            off:        {s: 'IPv6：已被关闭', l: 'IPv6：已被关闭（网卡绑定被关）'},
            no_address: {s: 'IPv6：无地址', l: 'IPv6：没拿到地址（上游/路由器没下发）'},
            no_route:   {s: 'IPv6：无出口', l: 'IPv6：有地址但出不了网'}
        };
        var m = map[state] || {s: 'IPv6：未知', l: 'IPv6：未知'};
        return long ? m.l : m.s;
    }
    function _ipv6Color(state) {
        return {ok: '#22c55e', off: '#e06c6c', no_address: '#d4a72c', no_route: '#d4a72c'}[state] || '#888';
    }
    // 【20260915】态序：恶化（ok>no_route>no_address>off）需两次采样确认，防瞬时探测失败粘住错误结论
    function _ipv6Rank(state) {
        return state === 'ok' ? 3 : (state === 'no_route' ? 2 : (state === 'no_address' ? 1 : 0));
    }
    function _ipv6ResetPending() {
        window._ipv6SwitchState = {pending: null};
        var ob = document.getElementById('ipv6-btn-off'), nb = document.getElementById('ipv6-btn-on');
        var isOff = !!(window._ipv6Last && window._ipv6Last.state === 'off');
        if (ob) { ob.className = 'proxy-btn' + (isOff ? ' active-off' : ''); ob.innerText = '关'; ob.disabled = false; }
        if (nb) { nb.className = 'proxy-btn' + (!isOff ? ' active-on' : ''); nb.innerText = '开'; nb.disabled = false; }
        var hint = document.getElementById('ipv6-btn-hint');
        if (hint) hint.innerText = '';
    }
    // 【20260915】首行副行统一渲染：延迟 + IPv4 + IPv6（IPv6 以 ipv6_status 结论为准）
    window.renderHeroNetSub = function() {
        var _hSub = document.getElementById('heroNetSub');
        if (!_hSub) return;
        var d = window._lastNetInfo;
        if (!d) return;
        var _lat = (d.latency_ms === null || d.latency_ms === undefined) ? null : d.latency_ms;
        var _tgt = d.latency_target || '223.5.5.5';
        var _latTxt = (_lat === null) ? ('服务器 → ' + _tgt + ' 延迟超时') : ('服务器 → ' + _tgt + ' 延迟 ' + _lat + ' ms');
        var _latColor = (_lat === null) ? '#e06c6c' : (_lat < 10 ? '#22c55e' : (_lat < 50 ? '#9ba3ad' : '#d4a72c'));
        var _v4ok = d.v4_test ? d.v4_test.ok : d.v4_online;
        var _v4ip = ((d.v4_test && d.v4_test.target) || '223.5.5.5:53').split(':')[0];
        var v6s = window._ipv6Last;
        var v6Html;
        if (v6s && v6s.state) {
            var ccol = _ipv6Color(v6s.state);
            var okProbe = (v6s.probes || []).filter(function(p) { return p.ok; })[0];
            var tgtTxt = okProbe ? (' · ' + okProbe.target.replace(/:53$/, '')) : '';
            v6Html = '<span style="color:' + ccol + '">' + _ipv6StateText(v6s.state, true) + '</span>' + tgtTxt;
        } else {
            var _v6ok = _v6NetOK(!!(d.v6_test ? d.v6_test.ok : d.v6_online));
            var _v6ip = (d.v6_test && d.v6_test.target) ? d.v6_test.target.replace(/:53$/, '') : '2400:3200::1';
            v6Html = 'IPv6 ' + (_v6ok ? '通' : '断') + ' · ' + _v6ip;
        }
        _hSub.innerHTML = '<span style="color:' + _latColor + '">' + _latTxt + '</span> · ' +
            'IPv4 ' + (_v4ok ? '通' : '断') + ' · ' + _v4ip + ' · ' + v6Html;
        if (window.jmUpdateDiagMini) setTimeout(window.jmUpdateDiagMini, 30);
    };
    window.loadIpv6Status = function() {
        if (!_jmCanUseAdminPanels()) return;
        var switchLine0 = document.getElementById('ipv6-switch-line');
        fetch('/net_diag/ipv6_status', {cache: 'no-store'}).then(function(r) { return r.ok ? r.json() : null; }).then(function(d) {
            var switchLine = document.getElementById('ipv6-switch-line');
            if (!d || !d.state) {
                window._ipv6Last = null;
                if (window.renderHeroNetSub) window.renderHeroNetSub();
                if (switchLine) { switchLine.innerText = 'IPv6：未验证，先输入密码'; switchLine.style.color = '#888'; }
                var ob0 = document.getElementById('ipv6-btn-off'), nb0 = document.getElementById('ipv6-btn-on');
                if (ob0) ob0.disabled = true; if (nb0) nb0.disabled = true;
                return;
            }
            var _prev6 = window._ipv6Last;
            var _bypass6 = !!window._ipv6ConfirmBypass || (window._ipv6ExpectUntil && Date.now() < window._ipv6ExpectUntil);
            window._ipv6ConfirmBypass = false;
            if (!_bypass6 && _prev6 && _prev6.state && _ipv6Rank(d.state) < _ipv6Rank(_prev6.state)) {
                if (!window._ipv6ConfirmTimer) {
                    window._ipv6ConfirmTimer = setTimeout(function() {
                        window._ipv6ConfirmTimer = null;
                        window._ipv6ConfirmBypass = true;
                        window.loadIpv6Status();
                    }, 2500);
                }
                return;
            }
            if (window._ipv6ConfirmTimer) { clearTimeout(window._ipv6ConfirmTimer); window._ipv6ConfirmTimer = null; }
            window._ipv6Last = d;
            if (window.renderHeroNetSub) window.renderHeroNetSub();
            var _expOff = (window._ipv6Expect === 'off' && window._ipv6ExpectUntil && Date.now() < window._ipv6ExpectUntil);
            if (d.state !== 'off' && !_expOff && window.hideIpv6RestoreBar) window.hideIpv6RestoreBar();
            var expectTxt = '';
            if (window._ipv6ExpectUntil && Date.now() < window._ipv6ExpectUntil) {
                if (window._ipv6Expect === 'off' && d.state !== 'off') {
                    expectTxt = '正在生效（等待网卡关闭）…';
                } else if (window._ipv6Expect === 'notoff' && d.state === 'off') {
                    expectTxt = '正在开启（等待获取地址）…';
                } else {
                    window._ipv6ExpectUntil = 0; window._ipv6Expect = '';
                }
            }
            if (expectTxt) {
                if (switchLine0) { switchLine0.innerText = 'IPv6：' + expectTxt; switchLine0.style.color = '#d4a72c'; }
                // 【v151b】待确认期间不重置按钮, 防止刷新打断"取消/确定"两步操作
                if (!(window._ipv6SwitchState && window._ipv6SwitchState.pending !== null)) _ipv6ResetPending();
                return;
            }
            var dtEl = document.getElementById('ipv6Detail');
            if (dtEl) {
                var dcTxt = '';
                if (typeof d.disabled_components === 'number') {
                    dcTxt = d.disabled_components === 0 ? '系统设置正常'
                        : ('系统设置 DisabledComponents=' + d.disabled_components + (d.disabled_components === 32 ? '（优先 IPv4，加速器常改）' : ''));
                }
                var probeTxt = (d.probes || []).map(function(p) { return p.target + (p.ok ? (' 通 ' + p.ms + 'ms') : ' 不可达'); }).join(' · ');
                var addrTxt = (d.global_addrs || []).length ? (d.global_addrs.length + ' 个全局地址') : '无全局地址';
                dtEl.innerText = addrTxt + ' · 出口测试: ' + (probeTxt || '-') + (dcTxt ? ' · ' + dcTxt : '') + (d.is_admin === false ? ' · 提示：工具箱非管理员运行，开关可能失败' : '');
            }
            var crEl = document.getElementById('ipv6Credibility');
            if (crEl) {
                if (d.credible === false) {
                    crEl.style.display = '';
                    crEl.innerText = '⚠ 当前处于代理/TUN 环境，IPv6 结论可能失真' + ((d.tun_adapters && d.tun_adapters.length) ? ('（' + d.tun_adapters.slice(0, 2).join('、') + '）') : '');
                } else { crEl.style.display = 'none'; }
            }
            if (switchLine) {
                var addrShort = (d.global_addrs || []).length ? ((d.global_addrs || []).length + ' 地址') : '无地址';
                var okProbe = (d.probes || []).filter(function(p) { return p.ok; })[0];
                var exShort = (d.state === 'off') ? '出口未测' : (okProbe ? ('出口通 ' + okProbe.ms + 'ms') : '出口不可达');
                switchLine.innerText = _ipv6StateText(d.state, false) + '（' + addrShort + ' · ' + exShort + '）';
                switchLine.style.color = _ipv6Color(d.state);
            }
            // 【v151b】待确认期间不重置按钮, 防止刷新打断"取消/确定"两步操作
            if (!(window._ipv6SwitchState && window._ipv6SwitchState.pending !== null)) _ipv6ResetPending();
            if (window.restoreDiagOnLoad) window.restoreDiagOnLoad();
        }).catch(function() {
            var switchLine = document.getElementById('ipv6-switch-line');
            if (switchLine) { switchLine.innerText = 'IPv6：未验证，先输入密码'; switchLine.style.color = '#888'; }
            if (window.restoreDiagOnLoad) window.restoreDiagOnLoad();
        });
    };
    document.addEventListener('visibilitychange', function () {
        if (document.visibilityState === 'visible' && window.restoreDiagOnLoad) window.restoreDiagOnLoad();
    });
    window.ipv6SwitchClick = function(which) {
        var d = window._ipv6Last;
        var st = window._ipv6SwitchState || (window._ipv6SwitchState = {pending: null});
        var ob = document.getElementById('ipv6-btn-off'), nb = document.getElementById('ipv6-btn-on'), hint = document.getElementById('ipv6-btn-hint');
        if (!d) { if (hint) hint.innerText = '状态未知，先刷新'; return; }
        var isOff = d.state === 'off';
        if (st.pending === null) {
            if (which === 'off' && isOff) { if (hint) hint.innerText = '已是关闭状态'; return; }
            if (which === 'on' && !isOff && d.state === 'ok') { if (hint) hint.innerText = '已开启'; return; }
            st.pending = which;
            // 【v151】按 JMINNO 的交互: 点击侧变"取消", 另一侧变"确定"; 点确定执行, 点取消放弃
            if (ob && nb) {
                ob.className = 'proxy-btn ' + (which === 'off' ? 'cancel' : 'confirm');
                nb.className = 'proxy-btn ' + (which === 'on' ? 'cancel' : 'confirm');
                ob.innerText = which === 'off' ? '取消' : '确定';
                nb.innerText = which === 'on' ? '取消' : '确定';
            }
            if (hint) hint.innerText = '点"确定"执行, 点"取消"放弃';
            return;
        }
        if (st.pending === which) { _ipv6ResetPending(); return; }
        var action = st.pending;
        _ipv6ResetPending();
        var msg = '';
        if (action === 'on') {
            var dc = d.disabled_components;
            var onNames = (d.bindings || []).filter(function(b) { return !b.enabled && b.physical !== false; }).map(function(b) { return b.name; });
            msg = '确认开启 IPv6？\n将启用以下网卡（虚拟网卡不动）：\n' + (onNames.length ? onNames.slice(0, 6).join('\n') : '（当前没有需要开启的网卡）')
                + ((typeof dc === 'number' && dc !== 0) ? ('\n并把系统设置 DisabledComponents 从 ' + dc + ' 改为 0（可回退）') : '');
        } else {
            var names = (d.bindings || []).filter(function(b) {
                if (!b.enabled) return false;
                if (b.physical === false) return false;
                return true;
            }).map(function(b) { return b.name; });
            msg = '关闭后本机 IPv6 访问中断；若你当前正通过 IPv6 访问本工具箱，确认后会立即切断连接（需改用 IPv4 或到本机恢复）。\n\n将关闭以下物理网卡：\n'
                + (names.length ? names.slice(0, 6).join('\n') : '（没有可关闭的物理网卡）') + '\n（虚拟网卡不动；若 v6 由 TUN/虚拟网卡提供则关不掉）';
        }
        if (!window.confirm(msg)) return;
        window.doIpv6Toggle(action);
    };
    window.doIpv6Toggle = function(action) {
        var fd = new FormData(); fd.append('action', action); fd.append('confirm', '1');
        fetch('/net_diag/ipv6_toggle', {method: 'POST', body: fd}).then(function(r) { return r.json(); }).then(function(res) {
            if (res && res.ok) {
                if (res.msg && (!res.changed || !res.changed.length) && typeof showToast === 'function') {
                    showToast(res.msg, 'info');
                } else if (res.partial && typeof showToast === 'function') {
                    showToast('部分成功（失败 ' + res.failed.length + ' 项，可再点一次重试）', 'error');
                } else if (typeof showToast === 'function') {
                    showToast('IPv6 已' + (action === 'on' ? '开启，等待获取地址（最多 30 秒）' : '关闭'), 'success');
                }
                if (action === 'off') window.showIpv6RestoreBar();
                else if (window.hideIpv6RestoreBar) window.hideIpv6RestoreBar();
                window._ipv6Expect = (action === 'on') ? 'notoff' : 'off';
                window._ipv6ExpectUntil = Date.now() + 25000;
                setTimeout(window.loadIpv6Status, 3000);
                setTimeout(window.loadIpv6Status, 12000);
                setTimeout(window.loadIpv6Status, 25000);
            } else {
                var m = (res && res.msg) ? res.msg : '操作失败';
                if (res && res.need_admin) m += '：请右键以管理员身份运行 启动服务器.bat，或在 Windows 网络适配器里手动操作';
                if (typeof showToast === 'function') showToast(m, 'error');
            }
        }).catch(function() {
            if (typeof showToast === 'function') showToast('请求失败', 'error');
        });
    };
    window.showIpv6RestoreBar = function() {
        var bar = document.getElementById('ipv6-restore-bar');
        if (!bar) return;
        bar.style.display = '';
        var left = 60;
        if (window._ipv6RestoreTimer) clearInterval(window._ipv6RestoreTimer);
        function tick() {
            if (left <= 0) { clearInterval(window._ipv6RestoreTimer); bar.style.display = 'none'; return; }
            bar.innerHTML = 'IPv6 已关闭 · ' + left + ' 秒内可 <span style="color:#22c55e;cursor:pointer;text-decoration:underline" onclick="window.doIpv6Toggle(\'on\')">一键恢复</span>';
            left--;
        }
        tick();
        window._ipv6RestoreTimer = setInterval(tick, 1000);
    };
    // 【20260915】修复: 恢复/已非关闭态时立即隐藏还原条（此前只在倒计时归零时消失，会出现"状态正常+已关闭可一键恢复"并存的矛盾显示）
    window.hideIpv6RestoreBar = function() {
        var bar = document.getElementById('ipv6-restore-bar');
        if (bar) bar.style.display = 'none';
        if (window._ipv6RestoreTimer) { clearInterval(window._ipv6RestoreTimer); window._ipv6RestoreTimer = null; }
    };
    // 【20260915】静默自动诊断完成后的"悬浮结果条"（常驻直到点击或关闭）
    window.showDiagResultBar = function() {
        var ackKey = '';
        try { ackKey = JSON.stringify(window._lastDiagOverall || {}); } catch (e) {
            ackKey = 'score:' + ((window._lastDiagOverall && window._lastDiagOverall.score) || '');
        }
        try {
            if (ackKey && localStorage.getItem('jm_diag_ack') === ackKey) {
                var oldBar = document.getElementById('diagResultBar');
                if (oldBar) {
                    oldBar.style.display = 'none';
                    document.body.classList.remove('jm-diag-bar-on');
                    if (oldBar._jmHideTimer) { clearTimeout(oldBar._jmHideTimer); oldBar._jmHideTimer = null; }
                }
                return;
            }
        } catch (e) {}
        var bar = document.getElementById('diagResultBar');
        if (!bar) {
            bar = document.createElement('div');
            bar.id = 'diagResultBar';
            var mob = window.innerWidth <= 768;
            bar.style.cssText = 'position:fixed;z-index:8400;display:flex;align-items:center;gap:10px;' +
                'background:#12161b;border:1px solid #22c55e;border-radius:10px;padding:10px 14px;' +
                'box-shadow:0 6px 20px rgba(0,0,0,.5);font-size:12px;color:#d7dbe0;white-space:nowrap;' +
                'bottom:calc(16px + env(safe-area-inset-bottom, 0px));' +
                (mob ? 'left:auto;right:16px;width:min(560px,calc(100vw - 32px));' : 'right:16px;width:min(560px,calc(100vw - 32px));');
            var _ov = window._lastDiagOverall;
            bar.innerHTML = '<span class="jm-drb-lead"><span style="color:#22c55e;font-weight:bold">诊断完成</span>' +
                '<span style="color:#4b5563;margin:0 6px">·</span>' +
                '<span id="diagResultBarScore" style="color:#d7dbe0">' + (_ov ? (_ov.score + ' 分') : '') + '</span></span>' +
                '<span id="diagResultBarGo" style="cursor:pointer;color:#22c55e;margin-left:auto">查看</span>' +
                '<span id="diagResultBarClose" style="cursor:pointer;color:#888;font-size:18px;padding:0 2px" title="关闭">×</span>';
            document.body.appendChild(bar);
            document.getElementById('diagResultBarGo').onclick = function() {
                try {
                    var _k = JSON.stringify(window._lastDiagOverall || {});
                    if (_k && _k !== '{}') localStorage.setItem('jm_diag_ack', _k);
                } catch (e) {}
                // 【20261027】诊断面板现在跟着网络诊断卡片放大后展示
                if (window.jmOpenCardById) {
                    window.jmOpenCardById('netDiagSection');
                    setTimeout(function () {
                        var el = document.getElementById('detail-full_radar');
                        if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' });
                    }, 420);
                } else {
                    var ndv = document.getElementById('netDiagView');
                    if (ndv) ndv.style.display = 'flex';
                }
                window.hideDiagResultBar();
            };
            document.getElementById('diagResultBarClose').onclick = function() {
                try {
                    var _k = JSON.stringify(window._lastDiagOverall || {});
                    if (_k && _k !== '{}') localStorage.setItem('jm_diag_ack', _k);
                } catch (e) {}
                window.hideDiagResultBar();
            };
        }
        bar.dataset.ackKey = ackKey;
        var _sc = document.getElementById('diagResultBarScore');
        var _ovNow = window._lastDiagOverall;
        if (_sc) _sc.textContent = _ovNow ? (_ovNow.score + ' 分') : '';
        bar.style.display = 'flex';
        document.body.classList.add('jm-diag-bar-on');
        /* 【20261121 P0-5】通知条最多停留 8 秒；重复 show 不重新计时 */
        if (!bar._jmHideTimer) {
            bar._jmHideTimer = setTimeout(function () { window.hideDiagResultBar(); }, 8000);
        }
    };
    window.hideDiagResultBar = function() {
        var b = document.getElementById('diagResultBar');
        if (!b) return;
        b.style.display = 'none';
        document.body.classList.remove('jm-diag-bar-on');
        if (b._jmHideTimer) { clearTimeout(b._jmHideTimer); b._jmHideTimer = null; }
    };
    // 把最近一次手动/自动诊断的关键结果留一份，刷新后还能看到分数和明细
    window._jmSaveDiagSnapshot = function() {
        try {
            var detail = document.getElementById('detail-full_radar');
            var badge = document.getElementById('diagOverallBadge');
            var devices = document.getElementById('lan-devices-area');
            var topo = document.getElementById('topo-unified-body');
            var devicesHtml = devices ? devices.innerHTML : '';
            var topoHtml = topo ? topo.innerHTML : '';
            var devicesText = devices ? (devices.textContent || '') : '';
            var topoText = topo ? (topo.textContent || '') : '';
            var devicesOk = !!devicesHtml && devicesText.indexOf('启动「单独监测') < 0 && devicesText.indexOf('开始扫描') < 0;
            var topoOk = !!topoHtml && topoText.indexOf('等待路由') < 0 && topoText.indexOf('路由追踪无数据') < 0;
            var audit = {};
            ['dns_audit', 'proxy_audit', 'site_matrix', 'leak_audit'].forEach(function(id) {
                var st = document.getElementById('audit-status-' + id);
                var sm = document.getElementById('audit-summary-' + id);
                if (st || sm) audit[id] = {
                    status: st ? st.innerText : '',
                    statusColor: st ? st.style.color : '',
                    summary: sm ? sm.innerText : '',
                    summaryColor: sm ? sm.style.color : ''
                };
            });
            var ips = [];
            try {
                document.querySelectorAll('#ip-monitor-section .probe-tower').forEach(function(el) {
                    var ip = el.getAttribute('data-ip');
                    if (ip) ips.push(ip);
                });
            } catch (e) {}
            var snap = {
                ts: Date.now(),
                overall: window._lastDiagOverall || null,
                badge: badge ? badge.innerText : '',
                badgeColor: badge ? badge.style.color : '',
                detail: detail ? detail.innerHTML : '',
                devices: devicesOk ? devicesHtml : '',
                topo: topoOk ? topoHtml : '',
                ips: ips,
                lanCount: window._jmLanCount || 0,
                audit: audit
            };
            if (snap.overall || snap.detail || snap.devices || snap.topo || snap.ips.length) {
                localStorage.setItem('jm_diag_last', JSON.stringify(snap));
            }
        } catch (e) {}
    };
    window._jmRestoreDiagSnapshot = function() {
        try {
            /* 【20261121 P0-5】同一时间只保留一条重试链，避免多个入口并行重置计数器 */
            if (window._jmRestoreTimer) { clearTimeout(window._jmRestoreTimer); window._jmRestoreTimer = null; }
            var raw = localStorage.getItem('jm_diag_last');
            if (!raw) return;
            var snap = JSON.parse(raw);
            if (!snap) return;
            window._jmDiagIpsSaved = snap.ips || [];
            if (snap.lanCount) window._jmLanCount = snap.lanCount;
            if (snap.overall) window._lastDiagOverall = snap.overall;
            if (window.jmApplyHealthBorder) setTimeout(window.jmApplyHealthBorder, 80);
            if (window.jmUpdateDiagMini) setTimeout(window.jmUpdateDiagMini, 120);
            var badge = document.getElementById('diagOverallBadge');
            if (badge && snap.badge) { badge.innerText = snap.badge; if (snap.badgeColor) badge.style.color = snap.badgeColor; }
            var detail = document.getElementById('detail-full_radar');
            if (detail && snap.detail && !detail.innerHTML.trim()) detail.innerHTML = snap.detail;
            var devices = document.getElementById('lan-devices-area');
            if (devices && snap.devices) {
                var dt = devices.textContent || '';
                if (!devices.innerHTML.trim() || dt.indexOf('启动「单独监测') >= 0 || dt.indexOf('开始扫描') >= 0) {
                    devices.innerHTML = snap.devices;
                }
            }
            var topo = document.getElementById('topo-unified-body');
            if (topo && snap.topo) {
                var tt = topo.textContent || '';
                if (!topo.innerHTML.trim() || tt.indexOf('等待路由') >= 0 || tt.indexOf('路由追踪无数据') >= 0) {
                    topo.innerHTML = snap.topo;
                }
            }
            if (snap.audit) {
                ['dns_audit', 'proxy_audit', 'site_matrix', 'leak_audit'].forEach(function(id) {
                    var a = snap.audit[id]; if (!a) return;
                    var st = document.getElementById('audit-status-' + id);
                    var sm = document.getElementById('audit-summary-' + id);
                    if (st && a.status) { st.innerText = a.status; if (a.statusColor) st.style.color = a.statusColor; }
                    if (sm && a.summary) { sm.innerText = a.summary; if (a.summaryColor) sm.style.color = a.summaryColor; }
                });
            }
            if (snap.overall) {
                /* 刷新恢复只弹一次结果条；后续重试不再重复弹出，保证 8 秒后能消失 */
                if (!window._jmRestoreBarShown) {
                    window._jmRestoreBarShown = true;
                    window.showDiagResultBar();
                }
                var sc = document.getElementById('diagResultBarScore');
                if (sc) sc.innerText = snap.overall.score + ' 分';
            }
            var needRetry = !detail || !devices || !topo ||
                (snap.topo && topo && (topo.textContent || '').indexOf('等待路由') >= 0);
            if (needRetry && (window._jmDiagRestoreTries || 0) < 12) {
                window._jmDiagRestoreTries = (window._jmDiagRestoreTries || 0) + 1;
                window._jmRestoreTimer = setTimeout(function() { window._jmRestoreTimer = null; window._jmRestoreDiagSnapshot(); }, 700);
            } else {
                window._jmDiagRestoreTries = 0;
            }
        } catch (e) {}
    };
    function _isMobileView() {
        var ua = navigator.userAgent || '';
        if (/Android|iPhone|iPad|iPod|Mobile/i.test(ua)) return true;
        return !!(window.matchMedia && window.matchMedia('(max-width: 768px) and (pointer: coarse)').matches);
    }
    // 【20260916】自动诊断（合并版）：本机（本地IP）每次打开/刷新自动跑一次深度诊断；默认开（'0' 为显式关闭）
    window.refreshAutoDiagUI = function() {
        var on = true;
        try { on = localStorage.getItem('jm_autodiag') !== '0'; } catch (e) {}
        var ob = document.getElementById('autodiag-btn-off'), nb = document.getElementById('autodiag-btn-on'), hint = document.getElementById('autodiag-btn-hint');
        var mob = _isMobileView();
        if (ob) { ob.className = 'proxy-btn' + (on ? '' : ' active-off'); ob.disabled = mob; }
        if (nb) { nb.className = 'proxy-btn' + (on ? ' active-on' : ''); nb.disabled = mob; }
        if (hint) { hint.innerText = mob ? '移动端手动' : (on ? '开：本机每次打开/刷新自动跑' : '关：不自动跑'); hint.title = mob ? '移动端请手动点「开始诊断」' : '本机（本地IP）专用：每次打开或刷新页面自动做一次深度诊断，完成后右下角出结果条。局域网访客不自动跑；关闭后仅手动「开始诊断」'; }
        // 【20260915】修复: 确认/取消后按钮文字未复位（此前只复位样式与提示，文字卡在"取消/确认关"）
        if (ob) ob.innerText = '关';
        if (nb) nb.innerText = '开';
    };
    window.autoDiagSwitchClick = function(which) {
        var st = window._autoDiagState || (window._autoDiagState = {pending: null});
        var ob = document.getElementById('autodiag-btn-off'), nb = document.getElementById('autodiag-btn-on'), hint = document.getElementById('autodiag-btn-hint');
        if (st.pending === null) {
            st.pending = which;
            if (ob && nb) {
                ob.className = 'proxy-btn ' + (which === 'off' ? 'confirm' : 'cancel');
                nb.className = 'proxy-btn ' + (which === 'on' ? 'confirm' : 'cancel');
                ob.innerText = which === 'off' ? '确认关' : '取消';
                nb.innerText = which === 'on' ? '确认开' : '取消';
            }
            if (hint) hint.innerText = '再点一次确认';
            return;
        }
        if (st.pending !== which) { st.pending = null; window.refreshAutoDiagUI(); return; }
        st.pending = null;
        try {
            if (which === 'on') localStorage.setItem('jm_autodiag', '1'); else localStorage.setItem('jm_autodiag', '0');
        } catch (e) {}
        window.refreshAutoDiagUI();
        if (which === 'on' && window.maybeAutoDiagnose) window.maybeAutoDiagnose();
    };
    window.maybeAutoDiagnose = function() {
        try {
            var on = true;
            try { on = localStorage.getItem('jm_autodiag') !== '0'; } catch (e) {}
            if (!on) return;
            if (_isMobileView()) return;
            if (document.visibilityState !== 'visible') return;
            if (!isLocalhost) return;                       // 仅本机（本地IP）自动跑；局域网访客不触发
            if (window._autoDiagRanThisLoad) return;        // 本次页面加载只跑一次（内存态，刷新即重置）
            if (window._autoDiagPending) return;
            window._autoDiagPending = true;
            var tries = 0;
            var go = function() {
                if (window._autoDiagRanThisLoad) { window._autoDiagPending = false; return; }
                var net = window._lastNetInfo;
                if (!net && tries < 20) { tries++; setTimeout(go, 500); return; }
                window._autoDiagPending = false;
                if (!net) return;
                window._autoDiagRanThisLoad = true;
                window._autoDiagQuiet = true;
                // 【v154c】_diagWasAuto 改由 triggerDiagnostic 在锁通过后置位(自动路径 isAuto=true)
                // 【20260916 JMINNO】自动诊断开启时诊断区直接自动显示(不再需要点浮条才出现); 浮条只作完成提示+快速下滑
                // 【20261027】诊断面板改为网络诊断卡片放大后展示，首页不再自动铺开整块面板
                var _online = (net.v4_online || (net.v4_test && net.v4_test.ok));
                // 【20261030】后端已经有上一轮结果时，restoreDiagOnLoad 会先显示并置位，不会走到这里。
                if (typeof showToast === 'function') showToast(_online ? '自动诊断已开始（本机进入/刷新自动运行）…' : '自动诊断已开始（注意：本次诊断时网络不通）…');
                window.diagRunTestWithTargets('full_radar', true);
            };
            /* 【20261106】自动诊断去重：后端 10 分钟内跑过就跳过，避免多标签/反复刷新叠加 full_radar。 */
            fetch('/net_diag/auto_diag_done', { cache: 'no-store' }).then(function (r) {
                return r.json();
            }).then(function (d) {
                if (!d || d.safe !== true) {
                    window._autoDiagPending = false;
                    window._autoDiagRanThisLoad = true;
                    console.log('[自动诊断] 后端诊断模块还是旧版，已暂停自动诊断，重启工具箱后恢复');
                    return;
                }
                var age = d ? d.age_s : null;
                if (age !== null && age !== undefined && age < 600) {
                    window._autoDiagPending = false;
                    window._autoDiagRanThisLoad = true;
                    console.log('[自动诊断] 10 分钟内已经跑过，本次跳过');
                    return;
                }
                go();
            }).catch(function () {
                window._autoDiagPending = false;
                window._autoDiagRanThisLoad = true;
                console.log('[自动诊断] 读不到后端诊断状态，本次跳过');
            });
        } catch (e) {}
    };

    /* 【20261030】把后端已经跑完的诊断结果直接渲染到前端。
       换浏览器、刷新、另一个标签页只要后端结果还在，就不再是空白。 */
    window.applyDiagStatus = function (d) {
        if (!d || !d.results) return false;
        var keys = Object.keys(d.results);
        if (!keys.length) return false;
        var handler = window.handleDiagMessage;
        if (typeof handler !== 'function') return false;
        var prevQuiet = window._autoDiagQuiet;
        window._autoDiagQuiet = true;
        for (var i = 0; i < keys.length; i++) {
            try { handler({ type: 'test_complete', test_id: keys[i], data: d.results[keys[i]] }); } catch (e) {}
        }
        if (d.overall) {
            try { handler({ type: 'complete', overall: d.overall }); } catch (e) {}
        }
        window._autoDiagQuiet = prevQuiet;
        if (window.jmUpdateDiagMini) setTimeout(window.jmUpdateDiagMini, 80);
        if (window.jmApplyHealthBorder) setTimeout(window.jmApplyHealthBorder, 100);
        return true;
    };

    window.restoreDiagOnLoad = function () {
        // 访客视图没有网络诊断卡，不读取管理诊断状态（切后台回来也一样）
        if (document.body.classList.contains('jm-guest') ||
            document.body.classList.contains('jm-role-guest') ||
            !(document.body.classList.contains('jm-role-host') || document.body.classList.contains('jm-role-admin'))) return;
        if (window._diagRestoreTried) return;
        window._diagRestoreTried = true;
        fetch('/net_diag/status', { cache: 'no-store' }).then(function (r) { return r.json(); }).then(function (d) {
            var has = !!(d && d.results && d.results.full_radar);
            if (has) {
                window._autoDiagRanThisLoad = true;
                var ok = window.applyDiagStatus(d);
                console.log('[自动诊断] 后端已有结果，直接显示' + (ok ? '' : '（渲染失败）'));
                return;
            }
            if (window.maybeAutoDiagnose) window.maybeAutoDiagnose();
        }).catch(function () {
            if (window.maybeAutoDiagnose) window.maybeAutoDiagnose();
        });
    };

    
    // 【架构级初始化】全局身份变量,防止异步溢出
    var myRole = 'guest';      // 当前用户角色 (host/admin/guest)
    // 服务端正常会在 <body> 上注入角色 class；记录首帧是否已注入，仅用于极端回退页的角色切换恢复。
    var _jmRoleInjected = !!(document.body && (
        document.body.classList.contains('jm-role-host') ||
        document.body.classList.contains('jm-role-admin') ||
        document.body.classList.contains('jm-role-guest')));
    var _jmAdminRecovered = false;
    function _jmRecoverAdminView() {
        try {
            if (typeof window.loadLastScanBadge === 'function') window.loadLastScanBadge();
            if (typeof window.loadIpv6Status === 'function') window.loadIpv6Status();
            if (typeof window.refreshAutoDiagUI === 'function') window.refreshAutoDiagUI();
            loadNetInfo();
            loadDisk();
            loadHardware();
            (function () {
                var card = document.getElementById('netInfoCard');
                var drawer = document.getElementById('netDetail');
                if (card && drawer) drawer.insertBefore(card, drawer.firstChild);
            })();
            loadWan();
            loadNetDetail();
            loadLogs();
            loadBlacklist();
            loadUploadDir();
            loadFiles();
            loadOnline();
            setInterval(loadWan, 60000);
            if (typeof window.__jmPvBuildCards === 'function') {
                try { window.__jmPvBuildCards(); } catch (e) {}
            }
            if (typeof window.jmCardSizeRefresh === 'function') {
                try { window.jmCardSizeRefresh(); } catch (e) {}
            }
        } catch (e) {}
    }
    // 【20261217】角色同步到 body：服务端已按真实角色写首帧 class；JS 确认后保持一致。
    function jmSetBodyRole(role) {
        try {
            var b = document.body;
            if (!b) return;
            var hadAdmin = b.classList.contains('jm-role-host') || b.classList.contains('jm-role-admin');
            var r = (role === 'host' || role === 'admin') ? role : 'guest';
            var roleSame = (r === 'host' && b.classList.contains('jm-role-host')) ||
                (r === 'admin' && b.classList.contains('jm-role-admin')) ||
                (r === 'guest' && b.classList.contains('jm-role-guest'));
            b.classList.remove('jm-role-guest', 'jm-role-host', 'jm-role-admin');
            b.classList.add('jm-role-' + r);
            if (r === 'guest') b.classList.add('jm-guest');
            else b.classList.remove('jm-guest');
            // 极端回退：服务端注入失败时页面首帧没有角色 class，初始化按访客跳过；
            // 一旦确认是服主/管理员，补跑被跳过的加载和卡片预览。
            if (r !== 'guest' && !hadAdmin && !_jmRoleInjected && !_jmAdminRecovered) {
                _jmAdminRecovered = true;
                _jmRecoverAdminView();
            }
            if (!roleSame && typeof window.jmCardSizeRefresh === 'function') {
                // 角色真的变化时才强制重算列数；5 秒轮询重复确认同一角色不能打断滑块滞回
                try { window.jmCardSizeRefresh(); } catch (e) {}
            }
        } catch (e) {}
    }
    var myUid = '';            // 当前设备的对外编号（dev 的哈希）
    var _logMax = 1000;        // 操作日志当前保留条数
    var _logSource = '';       // 当前日志来源；空=总日志
    var _logCurrentSource = '';// 从哪个卡片点进来的
    var _logScope = '';        // ''=当前来源；others=其他卡片
    var _logLimitView = 200;   // 当前一次拉取的日志条数

    // 【20261211】聊天卡片边缘提示：新消息绿色，有人加入蓝色
    var _chatJoinTimer = null;
    var _chatUnread = { msg: 0, join: 0, blacklist: 0 };
    var _chatUnreadKey = 'jm_chat_unread_v1';
    var _jmBlacklistSeen = null;
    var _jmBootId = null;
    var _chatUnreadRestored = false;

    function _chatOpenVisible() {
        var card = document.getElementById('communitySection');
        if (!card || document.hidden) return false;
        return card.classList.contains('chat-expanded') || card.classList.contains('jm-zoomed');
    }

    function _chatUnreadLoad(allowStored) {
        _chatUnread.msg = 0;
        _chatUnread.join = 0;
        _chatUnread.blacklist = 0;
        if (!allowStored) return;
        try {
            var d = JSON.parse(localStorage.getItem(_chatUnreadKey) || '{}');
            _chatUnread.msg = Math.max(0, Number(d.msg) || 0);
            // 加入提示只在本页有效，不跨刷新恢复，避免重连/多标签把数字越堆越高
            _chatUnread.join = 0;
            _chatUnread.blacklist = Math.max(0, Number(d.blacklist) || 0);
        } catch (e) {}
    }

    function _chatUnreadSave() {
        try { localStorage.setItem(_chatUnreadKey, JSON.stringify(_chatUnread)); } catch (e) {}
    }

    function _chatEnsureDots() {
        var card = document.getElementById('communitySection');
        if (!card) return null;
        var box = document.getElementById('jmChatUnreadDots');
        if (box) return box;
        box = document.createElement('div');
        box.id = 'jmChatUnreadDots';
        ['msg', 'join', 'blacklist'].forEach(function (kind) {
            var dot = document.createElement('span');
            dot.className = 'jm-chat-dot ' + kind;
            dot.setAttribute('data-kind', kind);
            dot.title = kind === 'msg' ? '未读消息' : (kind === 'join' ? '有人加入' : '黑名单变化');
            dot.addEventListener('click', function (ev) {
                ev.preventDefault();
                ev.stopPropagation();
                _chatUnreadClearAll();
                try { if (typeof showToast === 'function') showToast('聊天提示已全部标记为已读'); } catch (e) {}
                try { if (typeof toggleChatExpand === 'function') toggleChatExpand(); } catch (e) {}
            });
            box.appendChild(dot);
        });
        card.appendChild(box);
        return box;
    }

    function _chatUnreadRender() {
        var box = _chatEnsureDots();
        if (!box) return;
        var card = document.getElementById('communitySection');
        // 预览卡会把内容移进 .jm-real，点必须留在卡片本体上才看得见
        if (card && box.parentElement !== card) card.appendChild(box);
        var _icons = { msg: '💬', join: '👤', blacklist: '🚫' };
        var _labels = { msg: '未读消息', join: '有人加入', blacklist: '黑名单变化' };
        ['msg', 'join', 'blacklist'].forEach(function (kind) {
            var dot = box.querySelector('.jm-chat-dot.' + kind);
            if (!dot) return;
            var n = _chatUnread[kind] || 0;
            dot.style.display = n > 0 ? '' : 'none';
            dot.textContent = _icons[kind] + (n > 99 ? '99+' : String(n));
            dot.title = _labels[kind] + '：' + n + ' 条（点击已读）';
            dot.setAttribute('aria-label', dot.title);
        });
        var total = (_chatUnread.msg || 0) + (_chatUnread.join || 0) + (_chatUnread.blacklist || 0);
        if (card) card.classList.toggle('jm-chat-has-unread', total > 0);
    }

    function chatUnreadAdd(kind) {
        if (_chatOpenVisible()) {
            _chatUnread[kind] = 0;
        } else {
            _chatUnread[kind] = (_chatUnread[kind] || 0) + 1;
        }
        _chatUnreadSave();
        _chatUnreadRender();
    }

    function _chatUnreadClearAll() {
        _chatUnread.msg = 0;
        _chatUnread.join = 0;
        _chatUnread.blacklist = 0;
        _chatUnreadRender();
        _chatUnreadSave();
    }
    window._chatUnreadClearAll = _chatUnreadClearAll;

    function jmChatAlert(kind) {
        var card = document.getElementById('communitySection');
        if (!card) return;
        var open = card.classList.contains('chat-expanded') || card.classList.contains('jm-zoomed');
        if (open && !document.hidden) return;
        if (kind === 'join') {
            card.classList.remove('jm-chat-join');
            void card.offsetWidth;
            card.classList.add('jm-chat-join');
            if (_chatJoinTimer) clearTimeout(_chatJoinTimer);
            _chatJoinTimer = setTimeout(function () {
                card.classList.remove('jm-chat-join');
            }, 3000);
        } else {
            card.classList.add('jm-chat-alert');
        }
    }
    function jmChatAlertClear() {
        var card = document.getElementById('communitySection');
        if (card) card.classList.remove('jm-chat-alert', 'jm-chat-join');
        _chatUnreadClearAll();
    }

    _chatUnreadLoad();
    _chatUnreadRender();
    setTimeout(_chatUnreadRender, 800);
    setInterval(_chatUnreadRender, 2500);
    // 不在标签之间同步未读数值：每个标签都收到同一批 WS 事件，
    // 各自计一次即可；同步会把别的标签的 +1 叠加到本标签，数量翻倍。
    // 服务器重启由 boot_id（重连时 sniff）统一清零。
    // 预览克隆会把点搬进 .jm-real；一变就搬回卡片本体，不等 2.5 秒
    try {
        var _chatCard = document.getElementById('communitySection');
        if (_chatCard && window.MutationObserver) {
            new MutationObserver(function () {
                var b = document.getElementById('jmChatUnreadDots');
                if (b && b.parentElement !== _chatCard) _chatCard.appendChild(b);
            }).observe(_chatCard, { childList: true, subtree: true });
        }
    } catch (e) {}
    // 调试/测试入口
    window.jmChatUnreadAdd = chatUnreadAdd;
    window.jmChatUnreadClear = _chatUnreadClearAll;
    window.jmChatUnreadState = _chatUnread;
    // 【20261211】提权密码遮罩输入框
    function askPromotePassword(title) {
        return new Promise(function (resolve) {
            var m = document.getElementById('promoteModal');
            var inp = document.getElementById('promotePwd');
            document.getElementById('promoteTitle').textContent = title || '提升为管理员';
            inp.value = '';
            m.style.display = 'flex';
            setTimeout(function () { inp.focus(); }, 30);
            function done(val) {
                m.style.display = 'none';
                inp.value = '';
                document.getElementById('promoteOk').removeEventListener('click', ok);
                document.getElementById('promoteCancel').removeEventListener('click', cancel);
                inp.removeEventListener('keydown', onkey);
                resolve(val);
            }
            function ok() { done(inp.value); }
            function cancel() { done(''); }
            function onkey(e) {
                if (e.key === 'Enter') { e.preventDefault(); ok(); }
                else if (e.key === 'Escape') { cancel(); }
            }
            document.getElementById('promoteOk').addEventListener('click', ok);
            document.getElementById('promoteCancel').addEventListener('click', cancel);
            inp.addEventListener('keydown', onkey);
        });
    }

    // 点聊天卡片（含放大/展开按钮）就清掉边缘提示
    document.addEventListener('click', function (e) {
        if (e.target.closest && e.target.closest('#communitySection')) {
            jmChatAlertClear();
        }
    }, true);

    // 状态
    var pendingAction = null;  // 待执行的操作
    var verified = false;      // 是否已验证
    let ws = null;
let pendingChat = "";
    let notifyWs = null;  // 实时通知 WebSocket
    let _notifyHeartbeatTimer = null;
    var passwordSet = false;   // 密码是否已设置
    var isLocalhost = false;   // 是否为本地环回访问
    var globalLocked = false;  // 全界面锁定状态(非服主用户)
    var myIPv6 = null;         // 当前用户的IPv6地址(用于影院P2P)
    var myIPv4 = null;         // 当前用户的IPv4地址(用于IP关联封禁)
    var myIP = null;           // 当前用户的IP地址

    // 渲染解锁界面功能列表(从注册表读取)
    function renderLockedFeatures() {
        const container = document.getElementById('lockedFeaturesList');
        if (!container) return;
        container.innerHTML = FEATURES.map(f => `
            <div style="background:#12161b;padding:8px 12px;border-radius:6px;font-size:13px;display:flex;align-items:center;gap:6px">
                <i class="fas ${f.icon}" style="color:${f.color}"></i> ${f.name}
            </div>
        `).join('');
    }

    // 检查密码状态(先检查黑名单)
    async function checkPasswordStatus() {
        // 【20261219】自更新重启期间暂停状态轮询，避免重启后密码清空的清缓存刷新抢在进度环前面。
        if (window.__jmUpdatingServer) return;
        // 【20261218 提速】封禁状态由心跳统一检查；密码状态轮询不再每 5 秒重复拉网络信息+心跳。
        try {
            const r = await fetch('/transfer/password_status');
            const d = await r.json();
            passwordSet = d.password_set;
            // 【20261214】服务器重启后 boot_id 变，清掉上一次进程留下的未读计数
            try {
                var _boot = d.boot_id || '';
                var _lastBoot = localStorage.getItem('jm_chat_unread_boot');
                if (_boot && _jmBootId && _boot !== _jmBootId) {
                    _chatUnreadClearAll();
                    _chatUnreadRestored = true;
                }
                if (_boot && _lastBoot !== _boot) {
                    _chatUnreadClearAll();
                    localStorage.setItem('jm_chat_unread_boot', _boot);
                    _chatUnreadRestored = true;
                } else if (_boot && !_chatUnreadRestored) {
                    // 同一个服务器进程内刷新：只在本次加载恢复一次未读；
                    // 每 5 秒的状态轮询不能再读，否则会把刚加的计数抹掉。
                    _chatUnreadLoad(true);
                    _chatUnreadRender();
                    _chatUnreadRestored = true;
                }
                if (_boot) _jmBootId = _boot;
            } catch (e) {}
            // 【V90 安全二期】令牌判定: 切网/刷新后由服务端 cookie 维持验证态
            if (d.verified === true) { verified = true; }
            if (d.role) { myRole = d.role; jmSetBodyRole(d.role); }
            applyLogLimitVisibility();
            updatePwdBtn();

            // 【物理对齐补丁】
            // 客观事实:如果后端说密码没设置,但前端缓存却说已验证,绝对是后端经历了重启(失忆)
            if (!d.password_set && sessionStorage.getItem('jm_verified') === '1') {
                console.warn('[状态撕裂] 检测到服务器已重启,正在清空前端旧缓存...');
                sessionStorage.clear();  // 清空旧缓存
                verified = false;
                window.location.reload();  // 强制重新构建 DOM 树和最新状态
                return;
            }

            // 检查是否为本地环回访问(IPv4 + IPv6 全形式)
            // 注意:浏览器 IPv6 hostname 带方括号,如 '[::1]' 而不是 '::1'
            const hostname = location.hostname;
            const rawHost = hostname.startsWith('[') && hostname.endsWith(']')
                           ? hostname.slice(1, -1)  // 去掉方括号
                           : hostname;
            isLocalhost = rawHost === '127.0.0.1'
                       || rawHost === 'localhost'
                       || rawHost === '::1'
                       || rawHost === '0:0:0:0:0:0:0:1'  // IPv6 完整形式
                       || rawHost.startsWith('127.')
                       || rawHost.startsWith('::ffff:127.');  // IPv4 映射到 IPv6

            if (!passwordSet) {
                // 密码未设置
                if (isLocalhost) {
                    // 本地访问,显示初始化界面（并确保之前的任何全局锁已关闭）
                    hideGlobalLock();
                    const modal = document.getElementById('initModal');
                    const wasHidden = !modal.classList.contains('show');
                    modal.classList.add('show');
                    if (wasHidden) {
                        document.getElementById('initPwdInput').focus();
                    }
                } else {
                    // 非本地访问,锁定全界面,显示等待提示
                    showGlobalLock('等待服主设置密码...');
                }
            } else {
                // 密码已设置
                document.getElementById('initModal').classList.remove('show');

                if (isLocalhost) {
                    // 本地访问(服主),自动有权限
                    verified = true;
                    unlockSections();
                    hideGlobalLock();
                } else {
                    // 非 localhost 用户
                    // 检查 sessionStorage 是否有已验证的密码
                    const savedPwd = sessionStorage.getItem('jm_pwd');
                    const savedVerified = sessionStorage.getItem('jm_verified');

                    if (savedPwd && savedVerified === '1' && !verified) {
                        // 有保存的密码且未验证,显示"正在验证"提示
                        showGlobalLock('正在自动验证...');
                        autoVerifyPassword(savedPwd);
                    } else if (verified) {
                        // 已验证(可能是自动验证成功)
                        unlockSections();
                        hideGlobalLock();
                    } else {
                        // 未验证,锁定全界面
                        showGlobalLock();
                    }
                }
            }

            // 设置网络诊断按钮状态(非localhost禁用)
            const netDiagBtn = document.getElementById('netDiagToggle');
            if (netDiagBtn) {
                if (!isLocalhost) {
                    netDiagBtn.disabled = true;
                    netDiagBtn.style.opacity = '0.5';
                    netDiagBtn.style.cursor = 'not-allowed';
                    netDiagBtn.innerHTML = '<i class="fas fa-lock"></i> 仅服务器本地可用';
                }
            }
        } catch(x) {
            console.error('检查密码状态失败', x);
        }
    }

    // 显示全界面锁定遮罩
    function showGlobalLock(msg) {
        // 【20260917 修复】本机(环回)在密码未设置时绝不显示全局锁：
        // 重启后本机应走"初始化密码"弹窗；此前先到的 401 会把本机锁在"需要验证密码"上且无处可退
        if (isLocalhost && !passwordSet) {
            return;
        }
        globalLocked = true;
        const modal = document.getElementById('globalLockModal');
        modal.style.display = 'flex';
        if (msg) {
            document.getElementById('globalLockError').textContent = msg;
            document.getElementById('globalLockError').style.color = '#888';
        } else {
            document.getElementById('globalLockError').textContent = '';
        }
        document.getElementById('globalPwdInput').focus();
    }

    // 隐藏全界面锁定遮罩
    function hideGlobalLock() {
        globalLocked = false;
        document.getElementById('globalLockModal').style.display = 'none';
    }

    // 自动验证(使用 sessionStorage 保存的密码)
    async function autoVerifyPassword(pwd) {
        try {
            const r = await fetch('/transfer/verify', {
                method: 'POST',
                headers: {'Content-Type': 'application/x-www-form-urlencoded'},
                body: `password=${encodeURIComponent(pwd)}`
            });
            const d = await r.json();

            if (d.ok) {
                // 验证成功,解锁界面
                verified = true;
                unlockSections();
                hideGlobalLock();
                console.log('自动验证成功');
            } else {
                // 验证失败,清除 sessionStorage
                sessionStorage.removeItem('jm_pwd');
                sessionStorage.removeItem('jm_verified');
                // 【20260917 修复】本机重启后密码丢失：直接回到初始化密码弹窗，而不是"密码已变更"死锁
                if (isLocalhost && !passwordSet) {
                    hideGlobalLock();
                    const modal = document.getElementById('initModal');
                    if (modal) modal.classList.add('show');
                    return;
                }
                showGlobalLock('密码已变更,请重新输入');
            }
        } catch(x) {
            console.error('自动验证失败', x);
            showGlobalLock();
        }
    }

    // 验证全界面锁定密码
    async function verifyGlobalPassword() {
        const pwd = document.getElementById('globalPwdInput').value;
        const errorEl = document.getElementById('globalLockError');
        const btn = document.getElementById('globalVerifyBtn');

        if (!pwd) {
            errorEl.textContent = '请输入密码';
            return;
        }

        btn.disabled = true;
        btn.textContent = '验证中...';
        errorEl.textContent = '';

        try {
            const r = await fetch('/transfer/verify', {
                method: 'POST',
                headers: {'Content-Type': 'application/x-www-form-urlencoded'},
                body: `password=${encodeURIComponent(pwd)}`
            });
            const d = await r.json();

            if (d.ok) {
                errorEl.style.color = '#22c55e';
                errorEl.textContent = '验证成功,正在刷新...';
                verified = true;
                // 保存密码到 sessionStorage(刷新不会清空)
                sessionStorage.removeItem('jm_pwd');
                sessionStorage.setItem('jm_verified', '1');
                // Gemini方案:验证成功后强制刷新,清除浏览器缓存
                setTimeout(() => window.location.reload(true), 800);
            } else {
                errorEl.style.color = '#e06c6c';
                errorEl.textContent = d.msg || '密码错误';
                btn.disabled = false;
                btn.textContent = '验证密码';
            }
        } catch(x) {
            errorEl.style.color = '#e06c6c';
            errorEl.textContent = '网络错误,请重试';
            console.error('[连接断开] 验证请求被强制中断:', x);
        } finally {
            // 【强制解锁补丁】无论成功、失败还是服务器爆炸,底层必须把按钮控制权还给用户
            btn.disabled = false;
            btn.textContent = '验证密码';
        }
    }

    // 初始化密码
    async function initPassword() {
        const pwd = document.getElementById('initPwdInput').value;
        const confirm = document.getElementById('initPwdConfirm').value;
        const errorEl = document.getElementById('initError');
        const btn = document.getElementById('initBtn');

        // 验证
        if (pwd.length < 8) {
            errorEl.textContent = '密码长度至少8位';
            return;
        }
        if (pwd !== confirm) {
            errorEl.textContent = '两次输入的密码不一致';
            return;
        }

        // 提交
        btn.disabled = true;
        btn.textContent = '设置中...';
        errorEl.textContent = '';

        try {
            const r = await fetch('/transfer/admin/init_password', {
                method: 'POST',
                headers: {'Content-Type': 'application/x-www-form-urlencoded', 'X-JM-Panel': '1'},
                body: `password=${encodeURIComponent(pwd)}`
            });
            const d = await r.json();

            if (d.ok) {
                errorEl.style.color = '#22c55e';
                errorEl.textContent = '密码设置成功';
                sessionStorage.removeItem('jm_pwd');
                sessionStorage.setItem('jm_verified', '1');
                // 【20260915】不再强制刷新页面；直接解锁并自动跑一遍诊断（页面不跳转、不滚动）
                verified = true;
                isLocalhost = true;
                passwordSet = true;
                updatePwdBtn();
                var initModal = document.getElementById('initModal');
                if (initModal) initModal.classList.remove('show');
                try { unlockSections(); } catch (e) {}
                try { hideGlobalLock(); } catch (e) {}
                try { if (window.restoreDiagOnLoad) window.restoreDiagOnLoad(); } catch (e) {}
            } else {
                errorEl.style.color = '#e06c6c';
                errorEl.textContent = d.msg || '设置失败';
                btn.disabled = false;
                btn.textContent = '设置密码';
            }
        } catch(x) {
            errorEl.style.color = '#e06c6c';
            errorEl.textContent = '网络错误,请重试';
            console.error('[连接断开] 请求被强制中断:', x);
        } finally {
            // 【强制解锁补丁】无论成功、失败还是服务器爆炸,底层必须把按钮控制权还给用户
            btn.disabled = false;
            btn.textContent = '设置密码';
        }
    }

    // 访问密码：没设置时打开初始化弹窗，已设置时走修改流程
    async function openPwdSettings() {
        if (myRole !== 'host') {
            showToast('只有服主能改访问密码');
            return;
        }
        if (!passwordSet) {
            var modal = document.getElementById('initModal');
            if (modal) {
                modal.classList.add('show');
                var inp = document.getElementById('initPwdInput');
                if (inp) inp.focus();
            }
            return;
        }
        var oldP = prompt('当前访问密码');
        if (oldP === null) return;
        var newP = prompt('新密码（至少 8 位）');
        if (newP === null) return;
        if (newP.length < 8) { showToast('密码长度至少 8 位'); return; }
        var again = prompt('再输一次新密码');
        if (again === null) return;
        if (newP !== again) { showToast('两次输入不一致'); return; }
        try {
            var r = await fetch('/transfer/admin/pwd', {
                method: 'POST',
                headers: {'Content-Type': 'application/x-www-form-urlencoded', 'X-JM-Panel': '1'},
                body: 'old=' + encodeURIComponent(oldP) + '&new=' + encodeURIComponent(newP)
            });
            var d = await r.json();
            if (d.ok) {
                showToast('访问密码已修改');
                passwordSet = true;
                updatePwdBtn();
            } else {
                showToast(d.msg || '修改失败');
            }
        } catch (e) {
            showToast('网络错误，请重试');
        }
    }

    function updatePwdBtn() {
        var b = document.getElementById('pwdSetBtn');
        if (!b) return;
        b.style.display = (myRole === 'host') ? '' : 'none';
        b.textContent = passwordSet ? '修改密码' : '设置密码';
    }
    window.openPwdSettings = openPwdSettings;

    // 初始化
    // 【20261219 提速】门禁检查立即执行（密码/封禁/角色）；其余数据分两批：
    // 下一帧发首屏核心数据，浏览器空闲（最多 450ms）后再发硬件/日志/黑名单等次级数据，
    // 先让窗口与骨架出来，重接口（硬件 PowerShell 等）不再与首帧抢主线程和后端。
    checkPasswordStatus();
    // 从 MCP/服务器页面点“总日志”过来时，直接打开首页总日志
    try {
        if (new URLSearchParams(location.search).get('log') === 'all') {
            setTimeout(function () { window.openCardLog(''); }, 1200);
        }
    } catch (e) {}
    // 【20261217】访客初始化只拉访客功能；管理接口、硬件、网络和日志轮询全部跳过，
    // 既避免访客首屏被一堆 403 拖慢，也避免管理员信息在 DOM 里被提前填充。
    var _jmGuestInit = document.body.classList.contains('jm-guest') ||
        !(document.body.classList.contains('jm-role-host') || document.body.classList.contains('jm-role-admin'));
    if (!_jmGuestInit) {
        // DOM 预摆位/自动诊断按钮 UI 不依赖网络，立即摆好，避免卡片晚些时候跳动
        (function() {
            var card = document.getElementById('netInfoCard');
            var drawer = document.getElementById('netDetail');
            if (card && drawer) drawer.insertBefore(card, drawer.firstChild);
        })();
        try { window.refreshAutoDiagUI(); } catch (e) {}
        // IPv6 结论 60 秒自愈轮询（不随刷新滑条变化，页面隐藏时暂停）
        try {
            setInterval(function() {
                if (document.hidden) return;
                try { window.loadIpv6Status(); } catch (e) {}
            }, 60000);
        } catch (e) {}
    }
    if (typeof window.jmRefreshInit === 'function') window.jmRefreshInit();  // 定义在下方, 此处仅容错调用
    setInterval(function () { if (!document.hidden) checkPasswordStatus(); }, 5000);  // 周期检查密码状态
    setInterval(sendHeartbeat, 10000);

    function _jmStartCoreData() {
        // 第一批：身份/在线、心跳、网络状态、磁盘、文件列表等首屏可见且轻量的数据
        try { loadOnline(); } catch (e) {}
        try { sendHeartbeat(); } catch (e) {}
        try { if (!_jmGuestInit) loadNetInfo(); } catch (e) {}
        try { loadDisk(); } catch (e) {}
        try { loadFiles(); } catch (e) {}
        try { connectNotify(); } catch (e) {}
    }
    function _jmStartSecondaryData() {
        if (_jmGuestInit) return;
        try { if (typeof window.loadLastScanBadge === 'function') window.loadLastScanBadge(); } catch (e) {}
        try { if (typeof window.loadIpv6Status === 'function') window.loadIpv6Status(); } catch (e) {}
        try { loadHardware(); } catch (e) {}
        try { loadWan(); } catch (e) {}
        try { setInterval(function () { if (!document.hidden) loadWan(); }, 60000); } catch (e) {}
        try { loadNetDetail(); } catch (e) {}
        try { loadLogs(); } catch (e) {}
        try { loadBlacklist(); } catch (e) {}
        try { loadUploadDir(); } catch (e) {}
    }
    (function () {
        var coreDone = false, secondaryDone = false;
        function runSecondary() {
            if (secondaryDone) return;
            secondaryDone = true;
            try { _jmStartSecondaryData(); } catch (e) {}
        }
        function runCore() {
            if (coreDone) return;
            coreDone = true;
            try { _jmStartCoreData(); } catch (e) {}
            if (window.requestIdleCallback) {
                try { requestIdleCallback(runSecondary, { timeout: 450 }); return; } catch (e) {}
            }
            setTimeout(runSecondary, 160);
        }
        if (window.requestAnimationFrame) requestAnimationFrame(function () { setTimeout(runCore, 0); });
        setTimeout(runCore, 80);  // 隐藏/最小化或 rAF 被节流时的兜底，只执行一次
    })();
    // 【20260915】主界面刷新间隔（统一注册表；滑条可调；sendHeartbeat/checkPasswordStatus 不纳入）
    function _clampRefreshMs(v) {
        v = parseInt(v, 10);
        if (!v || isNaN(v)) v = 5000;
        if (v < 2000) v = 2000;
        if (v > 60000) v = 60000;
        return v;
    }
    window._clampRefreshMs = _clampRefreshMs;
    try {
        window._jmRefreshMs = _clampRefreshMs(localStorage.getItem('jm_refresh_ms') || '5000');
    } catch (e) {
        window._jmRefreshMs = 5000;
    }
    window.registerJmTimers = function() {
        if (window._jmTimers && window._jmTimers.length) {
            window._jmTimers.forEach(function(id) { try { clearInterval(id); } catch (e) {} });
        }
        var ms = window._jmRefreshMs || 5000;
        window._jmTimers = [
            setInterval(function () {
                if (!document.hidden && !document.body.classList.contains('jm-guest')) loadNetInfo();
            }, ms),
            setInterval(function () { if (!document.hidden) loadFiles(); }, ms),
            setInterval(function () {
                if (!document.hidden && !document.body.classList.contains('jm-guest')) loadLogs();
            }, ms)
        ];
        if (window._proxyTimer) {
            clearInterval(window._proxyTimer);
            window._proxyTimer = setInterval(function() { if (!document.hidden) window.refreshProxyPanel(); }, ms);
        }
    };
    window.registerJmTimers();
    // 【20261218 提速】页面重新可见时立刻补一次刷新；隐藏期间暂停无意义的 DOM 轮询。
    document.addEventListener('visibilitychange', function () {
        if (document.hidden) return;
        try { checkPasswordStatus(); } catch (e) {}
        try { loadOnline(); } catch (e) {}
        if (document.body.classList.contains('jm-guest')) return;
        try { loadNetInfo(); } catch (e) {}
        try { loadFiles(); } catch (e) {}
        try { loadLogs(); } catch (e) {}
    });
    window.jmRefreshInit = function() {
        var sec = Math.round((window._jmRefreshMs || 5000) / 1000);
        var r = document.getElementById('jmRefreshRange');
        if (r) r.value = sec;
        var v = document.getElementById('jmRefreshVal');
        if (v) v.innerText = sec + ' 秒';
    };
    window.jmRefreshStep = function(dir) {
        var sec = Math.round((window._jmRefreshMs || 5000) / 1000) + dir;
        window.jmRefreshApply(sec);
    };
    window.jmRefreshApply = function(sec) {
        sec = parseInt(sec, 10);
        if (!sec || isNaN(sec)) sec = 5;
        if (sec < 2) sec = 2;
        if (sec > 60) sec = 60;
        window._jmRefreshMs = sec * 1000;
        try { localStorage.setItem('jm_refresh_ms', String(window._jmRefreshMs)); } catch (e) {}
        window.registerJmTimers();
        window.jmRefreshInit();
        if (typeof showToast === 'function') showToast('刷新间隔已设为 ' + sec + ' 秒（已立即刷新一次）');
        try { loadNetInfo(); } catch (e) {}
        try { loadFiles(); } catch (e) {}
        try { loadLogs(); } catch (e) {}
        try { if (window._proxyTimer && window.refreshProxyPanel) window.refreshProxyPanel(); } catch (e) {}
        try { window.dispatchEvent(new CustomEvent('jm-refresh-interval', { detail: { ms: window._jmRefreshMs } })); } catch (e) {}
    };
    window.jmRefreshInit();
    window.markUiVersion = function() {
        try {
            var src = (Array.from(document.scripts).map(function(s) { return s.src; }).filter(function(s) { return s.indexOf('app.js') >= 0; })[0]) || '';
            var m = src.match(/v=([0-9a-z_-]+)/i);
            var el = document.getElementById('jmUiVer');
            if (el && m) el.innerText = 'UI ' + m[1];
            // 【v178】主页右上角版本徽章
            // 【20261103】改由 selfupdate.js 接管：点击打开更新面板，不再复制版本号
            var elTop = document.getElementById('jmTopVer');
            if (elTop && m) {
                var mm = m[1].match(/^(\d{8})_v(\d+)$/i);
                if (!elTop.dataset.jmUpdBound) {
                    elTop.innerText = mm ? ('v' + mm[2]) : m[1];
                    elTop.title = '工具箱版本 ' + m[1];
                }
                elTop.style.cursor = 'pointer';
            }
        } catch (e) {}
    };

    // 【v178】状态小卡片点击详情: 吞吐 / IP冲突 / MAC劫持 / 风暴 / DHCP / DNS / 链路
    window.showCheckDetail = function(type) {
        try {
            var esc = function(s) { return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'); };
            var row = function(k, v, c) { return '<div style="display:flex;gap:10px;margin-bottom:7px;line-height:1.6"><span style="color:#9ba3ad;min-width:92px;flex-shrink:0">' + k + '</span><span style="color:' + (c || '#e8eaed') + ';word-break:break-all">' + v + '</span></div>'; };
            var sec = function(t) { return '<div style="color:#9ba3ad;font-size:11px;margin:14px 0 8px;border-top:1px solid #2a323c;padding-top:10px">' + t + '</div>'; };
            var okc = '#22c55e', warnc = '#d4a72c', badc = '#e06c6c';
            var rd = window._lastRadar || null;
            var dd = (rd && rd.DhcpDns) || {};
            var ddH = dd.dhcp || {};
            var ddD = dd.dns || {};
            var ev = dd.evidence || {};
            var noise = (rd && rd.L2_Environmental) || {};
            var nc = (rd && rd.Network_Context) || {};
            var devices = (rd && rd.L2_Devices) || [];
            var scanTime = window._lastRadarTs ? new Date(window._lastRadarTs).toLocaleString('zh-CN', { hour12: false }) : '尚无检测记录';
            var lvText = function(l) { return l === 'red' ? '异常' : (l === 'orange' ? '有问题' : (l === 'yellow' ? '可优化' : (l === 'none' ? '未检测' : '正常'))); };
            var lvColor = function(l) { return l === 'red' ? badc : (l === 'orange' ? '#e67e22' : (l === 'yellow' ? warnc : okc)); };
            var devLine = function(d, danger) {
                var s = '<div style="background:#12161b;border:1px solid #2a323c;border-left:3px solid ' + (danger ? badc : warnc) + ';border-radius:4px;padding:8px 10px;margin-bottom:8px">';
                s += '<div style="font-family:Consolas,monospace;font-size:12px;color:#fff">' + esc(d.ip || '?') + ' <span style="color:#888">' + esc(d.mac || '无MAC') + '</span></div>';
                s += '<div style="color:#aaa;font-size:11px;margin-top:3px">' + esc(d.vendor || '未知设备') + '</div>';
                var st = d.security_status || {};
                if (st.evidence) s += '<div style="color:' + (danger ? badc : warnc) + ';font-size:11px;margin-top:5px;line-height:1.55">' + esc(st.evidence) + '</div>';
                return s + '</div>';
            };
            var title = '详情';
            var body = '';
            var raw = null;
            if (!rd && type !== 'pillars' && type !== 'dns_audit' && type !== 'proxy_audit' && type !== 'site_matrix' && type !== 'leak_audit') {
                var _titles = { thru: '网卡吞吐 · 详细数据', ip: 'IP 冲突检测 · 详细数据', mac: 'MAC 劫持检测 · 详细数据', storm: '广播风暴检测 · 详细数据', dhcp: 'DHCP 体检 · 详细数据', dns: 'DNS 体检 · 详细数据' };
                title = _titles[type] || '详情';
                var ls = window._lastScan || null;
                var lsc = (ls && ls.checks) || null;
                if (type === 'thru') {
                    var nt = document.getElementById('nic-throughput-text');
                    body += row('当前显示', esc(nt ? nt.innerText : '-'));
                    body += row('说明', '网卡吞吐的判定来自「一键检测」的环境底噪采集：读取网卡计数器，统计速率和平均包长，不抓包、不占带宽。');
                } else if (lsc) {
                    body += row('扫描时间', ls.ts ? new Date(ls.ts).toLocaleString('zh-CN', { hour12: false }) : '-');
                    if (ls.count != null) body += row('发现设备', esc(ls.count) + ' 台');
                    if (type === 'ip') body += row('IP 冲突', lsc.ip_conflict ? '检测到冲突!' : '未发现冲突', lsc.ip_conflict ? badc : okc);
                    if (type === 'mac') body += row('MAC 劫持', lsc.mac_spoof ? '检测到劫持!' : (lsc.mac_warn ? '有设备需要核对' : '未发现异常'), lsc.mac_spoof ? badc : (lsc.mac_warn ? warnc : okc));
                    if (type === 'storm') body += row('广播风暴', lsc.storm ? '速率异常!' : '速率正常', lsc.storm ? badc : okc);
                    if (type === 'dhcp') { var dls = lsc.dhcp || {}; body += row('DHCP', lvText(dls.level), lvColor(dls.level)); if (dls.msg) body += row('说明', esc(dls.msg)); }
                    if (type === 'dns') { var dnls = lsc.dns || {}; body += row('DNS', lvText(dnls.level), lvColor(dnls.level)); if (dnls.msg) body += row('说明', esc(dnls.msg)); }
                }
                body += '<div style="color:' + warnc + ';line-height:1.6;margin-top:10px">要查看完整明细（实时速率、包长、设备清单、原始数据），先点一次「一键检测」，跑完后再点这张卡片。</div>';
            } else if (type === 'thru') {
                title = '网卡吞吐 · 详细数据';
                var isStorm2 = noise.status === 'danger';
                body += row('当前速率', esc(noise.pps) + ' p/s（每秒 ' + esc(noise.pps) + ' 个数据包）', isStorm2 ? badc : okc);
                body += row('平均包长', esc(noise.avg_packet_size) + ' 字节', isStorm2 ? badc : okc);
                body += row('判定结果', isStorm2 ? '异常，疑似广播风暴' : '正常', isStorm2 ? badc : okc);
                body += row('系统说明', esc(noise.msg || '-'));
                body += row('检测时间', scanTime);
                body += sec('这项数据怎么来的');
                body += row('采集口径', '读取系统网卡计数器，统计本次检测窗口内的收发包速率；不做抓包，不额外占带宽。');
                body += row('风暴阈值', '速率超过 3000 p/s 并且平均包长小于 200 字节，判为广播风暴。');
                body += row('监测网卡', esc(nc.interface || '未知') + '（网关 ' + esc(nc.gateway || '未知') + '）');
                raw = { L2_Environmental: noise, Network_Context: nc };
            } else if (type === 'storm') {
                title = '广播风暴检测 · 详细数据';
                var isStorm3 = noise.status === 'danger';
                body += row('判定结果', isStorm3 ? '异常，检测到广播风暴特征' : '正常，未发现风暴特征', isStorm3 ? badc : okc);
                body += row('当前速率', esc(noise.pps) + ' p/s', isStorm3 ? badc : okc);
                body += row('平均包长', esc(noise.avg_packet_size) + ' 字节', isStorm3 ? badc : okc);
                body += row('系统说明', esc(noise.msg || '-'));
                body += row('检测时间', scanTime);
                body += sec('判定规则与处理建议');
                body += row('判定规则', '速率超过 3000 p/s 并且平均包长小于 200 字节。大量小包高速率，是广播风暴的典型特征。');
                body += row('常见原因', '网线接成环路、劣质交换机、坏网卡反复广播、无线设备异常泛洪。');
                body += row('处理建议', isStorm3 ? '先拔掉可疑支路的网线观察速率是否下降，逐步缩小范围；重点排查新接的设备和环路。' : '暂不需要处理；网络出问题时再回来看这里的速率变化。');
                raw = { L2_Environmental: noise };
            } else if (type === 'ip') {
                title = 'IP 冲突检测 · 详细数据';
                var conf = devices.filter(function(d) { return (d.security_status || {}).type === 'IP_CONFLICT'; });
                if (conf.length === 0) {
                    body += row('检测结果', '未发现 IP 冲突', okc);
                    body += row('检测时间', scanTime);
                    body += sec('判定规则');
                    body += row('判定方法', '同一时间窗内，同一个 IP 地址对应到多个不同的 MAC 地址，判定为冲突。');
                } else {
                    body += row('检测结果', '发现 ' + conf.length + ' 处冲突', badc);
                    body += row('检测时间', scanTime);
                    body += sec('冲突设备明细');
                    conf.forEach(function(d) { body += devLine(d, true); });
                }
                raw = { conflicts: conf, all_devices: devices };
            } else if (type === 'mac') {
                title = 'MAC 劫持检测 · 详细数据';
                var spoof = devices.filter(function(d) { return (d.security_status || {}).type === 'MAC_SPOOFING'; });
                var warn = devices.filter(function(d) { var t = (d.security_status || {}).type; return (d.security_status || {}).level === 'warning' && (t === 'MAC_MULTI_IP' || t === 'GATEWAY_MULTI_IP'); });
                if (spoof.length === 0 && warn.length === 0) {
                    body += row('检测结果', '未发现异常', okc);
                    body += row('检测时间', scanTime);
                } else {
                    body += row('检测结果', (spoof.length ? '发现 ' + spoof.length + ' 处劫持警报' : '未发现劫持') + (warn.length ? '，' + warn.length + ' 台设备需要核对' : ''), spoof.length ? badc : warnc);
                    body += row('检测时间', scanTime);
                    if (spoof.length) {
                        body += sec('劫持警报明细');
                        spoof.forEach(function(d) { body += devLine(d, true); });
                    }
                    if (warn.length) {
                        body += sec('需要核对的设备');
                        warn.forEach(function(d) { body += devLine(d, false); });
                    }
                }
                body += sec('判定规则');
                body += row('判定方法', '一个 MAC 对应多个 IP、网关 MAC 对应多个 IP、或 MAC 与厂商特征不符，判定为可疑。多为虚拟机、多网卡设备或真劫持。');
                raw = { spoofing: spoof, warning: warn };
            } else if (type === 'dhcp') {
                title = 'DHCP 体检 · 详细数据';
                body += row('结论', lvText(ddH.level), lvColor(ddH.level));
                body += row('系统说明', esc(ddH.msg || '-'));
                body += row('检测时间', scanTime);
                body += sec('本机网络参数');
                body += row('本机 IP', esc(ev.local_ip || nc.interface || '-'));
                body += row('获取方式', ev.dhcp_enabled === true ? '自动获取（DHCP）' : (ev.dhcp_enabled === false ? '手动静态 IP' : '未能确认'));
                body += row('DHCP 服务器', esc(ev.dhcp_server || '-'));
                body += row('网关', esc(ev.gateway || nc.gateway || '-'));
                body += row('子网掩码', esc(ev.mask || '-'));
                raw = { dhcp: ddH, evidence: ev };
            } else if (type === 'dns') {
                title = 'DNS 体检 · 详细数据';
                body += row('结论', lvText(ddD.level), lvColor(ddD.level));
                body += row('系统说明', esc(ddD.msg || '-'));
                body += row('检测时间', scanTime);
                body += sec('DNS 参数');
                body += row('DNS 服务器', esc((ev.dns_servers || []).join('、') || '-'));
                body += sec('检测方式');
                body += row('检测方法', '对 www.baidu.com 和 www.qq.com 发 A 记录查询，检查是否正常应答、是否被解析到 fake-IP 或异常地址。');
                raw = { dns: ddD, evidence: ev };
            } else if (type === 'pillars') {
                title = '链路监控 · 详细数据';
                var pill = document.getElementById('check-pillars');
                var pillText = pill ? pill.innerText.replace(/\s+/g, ' ').trim() : '未知';
                var running = !!window.matrixThresholds;
                body += row('当前状态', esc(pillText), running ? okc : '#9ba3ad');
                body += row('监控运行', running ? '运行中' : '未启动', running ? okc : '#9ba3ad');
                body += row('自定义靶点', esc(window.customTargetIP || '无（使用默认目标）'));
                body += row('更新时机', '在「自检与开关 → IP 监控」启动后，这里显示实时链路质量；未启动时显示「未启动监控」。');
                body += sec('阈值设置（启动时生效）');
                body += row('当前阈值', window.matrixThresholds ? esc(JSON.stringify(window.matrixThresholds)) : '未设置');
                raw = { pillars_text: pillText, matrix_thresholds: window.matrixThresholds || null, custom_target_ip: window.customTargetIP || null };
            } else if (type === 'dns_audit' || type === 'proxy_audit' || type === 'site_matrix') {
                var na = (window._lastNetAudit || {})[type] || null;
                var naTitles = { dns_audit: 'DNS 泄露与劫持 · 详细数据', proxy_audit: '出口质量 · 详细数据', site_matrix: '外网连通性 · 详细数据' };
                title = naTitles[type] || '网络深度体检 · 详细数据';
                if (!na) {
                    body += row('状态', '尚未检测：点体检面板里的检测按钮，跑完后再来看这里。', warnc);
                } else {
                    var rawna = na.raw_data || {};
                    body += row('结论', esc(na.msg || '-'), na.status === 'ok' ? okc : (na.status === 'warning' ? warnc : badc));
                    body += row('详情', esc(na.detail || '-'));
                    if (type === 'dns_audit') {
                        body += row('本机 DNS', esc((rawna.system_dns || []).join('、') || '-'));
                        body += row('出口侧递归服务器', esc((rawna.resolver_ip || '-') + (rawna.resolver_geo ? '（' + rawna.resolver_geo + '）' : '')));
                        body += row('TUN 接管', rawna.tun_hijack ? '是（对照结果仅作参考）' : '否', rawna.tun_hijack ? warnc : okc);
                        body += sec('解析器对照');
                        try {
                            var mx = rawna.matrix || {};
                            Object.keys(mx).forEach(function(dom) {
                                body += '<div style="color:#9ba3ad;font-size:12px;margin:8px 0 4px">' + esc(dom) + '</div>';
                                body += '<div style="display:grid;grid-template-columns:150px 1fr;gap:4px 10px;font-size:12px">';
                                Object.keys(mx[dom]).forEach(function(srv) {
                                    var a = mx[dom][srv] || {};
                                    body += '<div style="color:#9ba3ad;word-break:break-all">' + esc(srv) + '</div>';
                                    body += '<div style="color:' + ((a.ips && a.ips.length) ? '#e8eaed' : warnc) + ';word-break:break-all">' + esc((a.ips || []).join('、') || a.note || '无应答') + '</div>';
                                });
                                body += '</div>';
                            });
                        } catch (e) {}
                        var fnd = rawna.findings || [];
                        if (fnd.length) { body += sec('信息与线索'); fnd.forEach(function(f) { body += row('·', esc(f)); }); }
                    } else if (type === 'proxy_audit') {
                        body += row('出口 IP', esc(rawna.ip || '-'));
                        body += row('归属', esc(rawna.geo || '-'));
                        body += row('ASN / ISP', esc((rawna.asn || '-') + ' / ' + (rawna.isp || '-')));
                        body += row('rDNS', esc(rawna.rdns || '无'));
                        body += row('机房特征', rawna.looks_idc ? '疑似机房' : '无明显机房特征', rawna.looks_idc ? warnc : okc);
                        body += row('代理标记', rawna.proxy_flag ? '被公开库标记为代理/VPN' : '未标记', rawna.proxy_flag ? warnc : okc);
                        body += row('风险分（Scamalytics）', esc(rawna.scamalytics_score || '未取到'));
                        var rk = rawna.risks || [];
                        if (rk.length) { body += sec('风险提示'); rk.forEach(function(f) { body += row('·', esc(f)); }); }
                    } else if (type === 'site_matrix') {
                        body += sec('站点明细');
                        var sites = rawna.sites || [];
                        sites.forEach(function(s) {
                            var c = (s.code >= 200 && s.code < 400) ? okc : ((s.code === 403 || s.code === 429) ? warnc : badc);
                            body += row(esc(s.name), 'HTTP ' + (s.code || '0') + ' · ' + (s.ms || 0) + ' ms' + (s.err ? ' · ' + esc(s.err) : ''), c);
                        });
                    }
                }
                raw = na || {};
            } else if (type === 'leak_audit') {
                var lk = (window._lastNetAudit || {}).leak_audit || null;
                title = 'IP 泄露检测 · 详细数据';
                if (!lk) {
                    body += row('状态', '尚未检测：点「IP 泄露」这一行右边的按钮。', warnc);
                } else {
                    var LD = lk.raw_data || {};
                    var g4 = LD.geo4 || {}, g6 = LD.geo6 || {}, gd = LD.geoDns || {};
                    var rtc = LD.rtc || {};
                    body += row('结论', esc(lk.msg || '-'), lk.status === 'ok' ? okc : (lk.status === 'warning' ? warnc : badc));
                    body += row('出口 IPv4', esc((LD.v4 && LD.v4.ip) || '没取到') + (g4.country ? '（' + esc(g4.country + ' ' + (g4.city || '')) + '）' : ''), LD.v4 ? okc : badc);
                    body += row('出口 IPv6', esc((LD.v6 && LD.v6.ip) || '没取到') + (g6.country ? '（' + esc(g6.country + ' ' + (g6.city || '')) + '）' : ''), LD.v6 ? okc : '#888');
                    body += row('DNS 解析器', esc((LD.dns && LD.dns.ip) || '没取到') + (gd.country ? '（' + esc(gd.country + ' ' + (gd.city || '')) + '）' : ''), LD.dns ? okc : warnc);
                    body += row('WebRTC 公网候选', esc((rtc.srflx || []).join('、') || '没有'), (rtc.srflx || []).length ? warnc : okc);
                    body += row('WebRTC 本机候选', esc((rtc.host || []).join('、') || '没有（浏览器已隐藏）'));
                    body += row('系统时区', esc(LD.tz || '-'));
                    body += row('出口时区', esc(g4.timezone || '-'), (g4.timezone && LD.tz && g4.timezone !== LD.tz) ? warnc : okc);
                    body += row('浏览器语言', esc(LD.lang || '-'));
                    if ((lk.raw_data || {}).issues && lk.raw_data.issues.length) {
                        body += sec('发现的问题');
                        lk.raw_data.issues.forEach(function(x) { body += row('·', esc(x.text), x.level === 'error' ? badc : warnc); });
                    }
                    body += sec('判定说明');
                    body += row('·', 'WebRTC 公网候选和出口 IP 不一致，说明 STUN 请求绕过了代理。', '#9ba3ad');
                    body += row('·', 'DNS 解析器归属和出口归属不一致，说明域名解析没跟出口走同一条线路。', '#9ba3ad');
                    body += row('·', 'IPv4 和 IPv6 归属不一致，说明双栈里有一条在直连。', '#9ba3ad');
                    body += row('·', '时区和出口归属对不上，风控会当成伪装信号，但它本身不算泄露。', '#9ba3ad');
                    raw = LD;
                }
            }
            var oldModal = document.getElementById('jmCheckDetail');
            if (oldModal) oldModal.remove();
            var modal = document.createElement('div');
            modal.id = 'jmCheckDetail';
            modal.style.cssText = 'position:fixed;top:0;left:0;width:100%;height:100%;background:rgba(0,0,0,0.78);z-index:99999;display:flex;align-items:center;justify-content:center;padding:16px;box-sizing:border-box';
            modal.onclick = function(e) { if (e.target === modal) modal.remove(); };
            var btnCss = 'padding:5px 14px;border-radius:4px;cursor:pointer;font-size:12px;border:1px solid #2a323c;background:#12161b;color:#9ba3ad';
            modal.innerHTML = '<div style="background:#1f262e;border:1px solid #333;border-radius:8px;max-width:620px;width:100%;max-height:84vh;display:flex;flex-direction:column;color:#fff;font-size:13px;box-shadow:0 8px 30px rgba(0,0,0,0.6)">' +
                '<div style="padding:14px 18px;border-bottom:1px solid #2a323c;display:flex;justify-content:space-between;align-items:center;flex-shrink:0">' +
                '<div style="font-weight:bold;font-size:14px">' + title + '</div>' +
                '<span style="cursor:pointer;color:#9ba3ad;font-size:18px;line-height:1;padding:0 4px" onclick="document.getElementById(\'jmCheckDetail\').remove()">×</span>' +
                '</div>' +
                '<div style="padding:16px 18px;overflow-y:auto">' + body + '</div>' +
                '<div style="padding:10px 18px;border-top:1px solid #2a323c;display:flex;justify-content:flex-end;gap:8px;flex-shrink:0">' +
                (raw ? '<button style="' + btnCss + '" onclick="try{navigator.clipboard.writeText(JSON.stringify(window._jmDetailRaw||{},null,2)).then(function(){if(typeof showToast===\'function\')showToast(\'详细数据已复制\',\'success\')})}catch(e){}">复制详细数据</button>' : '') +
                '<button style="' + btnCss + '" onclick="document.getElementById(\'jmCheckDetail\').remove()">关闭</button>' +
                '</div></div>';
            window._jmDetailRaw = raw || {};
            document.body.appendChild(modal);
        } catch (e) {
            try { if (typeof showToast === 'function') showToast('详情打开失败: ' + e, 'error'); } catch (e2) {}
        }
    };
    window.markUiVersion();

    // 连接实时通知 WebSocket
    function connectNotify() {
        notifyWs = new WebSocket(`${location.protocol === 'https:' ? 'wss:' : 'ws:'}//${location.host}/transfer/notify`);

        notifyWs.onmessage = e => {
            try {
                const d = JSON.parse(e.data);
                if (d.type === 'cinema_request') {
                    // 只有服主/管理员会收到这条推送
                    if (typeof cinemaIsStaff === 'function' && cinemaIsStaff()) {
                        showToast('有新开播申请：' + (d.room_name || ''));
                        if (typeof loadCinemaRequests === 'function') loadCinemaRequests();
                    }
                    return;
                }
                if (d.type === 'blacklisted') {
                    showToast('您已被管理员拉入黑名单');
                    var _bm1 = document.getElementById('blacklistedModal');
                    if (_bm1) _bm1.style.display = 'flex';
                    return;
                }
                if (d.type === 'blacklist_update') {
                    const ips = d.ips || [];
                    const autoIps = (d.auto_ips || []).map(function (x) { return x && x.ip; }).filter(Boolean);
                    // 检查自己是否被拉黑（持久黑名单或临时自动封禁都算）
                    var _selfRaw = String(myIP || '');
                    var _selfPretty = window.prettyIp ? window.prettyIp(_selfRaw) : _selfRaw;
                    var _allBl = ips.concat(autoIps);
                    var _selfHit = _selfRaw && _allBl.some(function (x) {
                        x = String(x);
                        return x === _selfRaw || x === _selfPretty || (window.prettyIp && window.prettyIp(x) === _selfPretty);
                    });
                    if (_selfHit) {
                        document.getElementById('blacklistedModal').style.display = 'flex';
                        if (ws) ws.close();
                        return;
                    }
                    // 黑名单变化只有服主需要看到；访客没有管理入口，不亮橙点
                    if (myRole !== 'host') {
                        loadOnline();
                        return;
                    }
                    // 新出现的黑名单 IP 才亮橙点；初次加载只记基线
                    if (_jmBlacklistSeen) {
                        var _added = ips.filter(function (x) { return _jmBlacklistSeen.indexOf(x) < 0; });
                        if (!_added.length && autoIps.length) _added = autoIps;
                        if (_added.length) chatUnreadAdd('blacklist');
                    }
                    _jmBlacklistSeen = ips.slice();
                    loadOnline();  // 立刻刷新用户列表
                    renderBlacklistData(d);  // 立刻刷新黑名单列表
                    return;  // 不显示toast
                }
                if (d.type === 'user_join') {
                    // 用户进入:直接渲染用户列表(瞬间同步)
                    if (d.users) renderUserList(d.users);
                    // myIP 还没赋值时先不算；否则自己刚连上会亮“加入”点
                    var _selfJoin = !myIP || !d.ip ||
                        String(window.prettyIp(d.ip)) === String(window.prettyIp(myIP));
                    if (!_selfJoin) {
                        jmChatAlert('join');
                        chatUnreadAdd('join');
                    }
                    return;
                }
                if (d.type === 'user_leave') {
                    // 用户离开:直接渲染用户列表(瞬间同步)
                    if (d.users) renderUserList(d.users);
                    return;
                }
                if (d.type === 'user_verified') {
                    // 用户验证成功:直接渲染用户列表(瞬间同步)
                    if (d.users) renderUserList(d.users);
                    return;
                }
                if (d.type === 'user_blacklisted') {
                    // 用户被拉黑:立刻刷新用户列表
                    loadOnline();
                    chatUnreadAdd('blacklist');
                    if (myIP && d.ips && d.ips.includes(myIP)) {
                        document.getElementById('blacklistedModal').style.display = 'flex';
                    }
                    return;
                }
                if (d.type === 'server_restart') {
                    if (window.__jmUpdatingServer) { window._serverRestarting = true; return; }
                    window._serverRestarting = true;
                    _chatUnreadClearAll();
                    try { localStorage.removeItem('jm_chat_unread_boot'); } catch (e) {}
                    sessionStorage.removeItem('jm_pwd');
                    sessionStorage.removeItem('jm_verified');
                    verified = false;
                    showToast('服务器正在重启...');
                    setTimeout(() => location.reload(), 5000);
                    return;
                }
                if (d.type === 'password_required') {
                    _chatUnreadClearAll();
                    try { localStorage.removeItem('jm_chat_unread_boot'); } catch (e) {}
                    if (!isLocalhost) {
                        verified = false;
                        sessionStorage.removeItem('jm_pwd');
                        sessionStorage.removeItem('jm_verified');
                        showGlobalLock('请输入访问密码');
                    }
                    return;
                }
            } catch(x) {}
        };

        notifyWs.onclose = async (evt) => {
            // 【V82】鉴权类关闭(未验证被门禁拒绝)不触发服务器复活探测, 否则手机端会死循环刷新
            var realDeath = handleWsClosed(evt, 'notify');
            if (!realDeath) return;

            console.log('[TCP断开] WebSocket断开,正在探测服务器状态...');
            setTimeout(checkPasswordStatus, 1500);
            if (!window._serverRestarting) {
                showToast('连接已断开,正在重新同步状态...');
            }
        };

        // 心跳保活：重连不能叠加 interval
        if (_notifyHeartbeatTimer) clearInterval(_notifyHeartbeatTimer);
        _notifyHeartbeatTimer = setInterval(() => {
            if (notifyWs && notifyWs.readyState === 1) {
                notifyWs.send('ping');
            }
        }, 15000);
    }

    // 检查是否被封禁(刷新时立即检查,发送IPv4+IPv6)
    async function checkBlacklisted() {
        try {
            // 获取网络信息
            await loadNetInfo();

            // 通过心跳接口检查黑名单状态(携带IPv4+IPv6)
            const formData = new FormData();
            // 空 FormData 会让 FastAPI 报 400「error parsing the body」
            formData.append('latency', '0');
            if (myIPv4) formData.append('ipv4', myIPv4);
            if (myIPv6) formData.append('ipv6', myIPv6);

            const r = await fetch('/transfer/heartbeat', {method: 'POST', body: formData});
            const d = await r.json().catch(() => ({}));
            if (d.blacklisted || d.code === 'blacklisted' || (r.status === 403 && /封禁/.test(d.msg || ''))) {
                // 显示封禁弹窗,阻挡一切操作
                document.getElementById('blacklistedModal').style.display = 'flex';
                // 阻止后续所有初始化
                return true;  // 返回true表示已封禁
            }
            return false;  // 返回false表示未封禁
        } catch(e) {
            return false;
        }
    }

    // 访客心跳(发送IPv4+IPv6用于关联封禁)
    // 【20261218 提速】原来每次连发两次 POST，第二次在同 IP 1.5 秒限速内必被后端 throttled 丢弃。
    // 现在只发一次，携带上一次实测 RTT（首次为 0），本次 RTT 留给下一次上报；同时合并封禁检查。
    var _lastHeartbeatLatency = 0;
    async function sendHeartbeat() {
        try {
            const start = performance.now();
            const formData = new FormData();
            formData.append('latency', String(_lastHeartbeatLatency || 0));
            if (myIPv4) formData.append('ipv4', myIPv4);
            if (myIPv6) formData.append('ipv6', myIPv6);

            const response = await fetch('/transfer/heartbeat', {method: 'POST', body: formData});
            const latency = Math.round(performance.now() - start);
            const data = await response.json().catch(() => ({}));
            if (data.blacklisted || data.code === 'blacklisted' || (response.status === 403 && /封禁/.test(data.msg || ''))) {
                document.getElementById('blacklistedModal').style.display = 'flex';
                return;
            }
            _lastHeartbeatLatency = latency;
            if (!document.hidden && Date.now() - (window._lastOnlineAt || 0) > 4000) loadOnline();
        } catch(e) {}
    }

    // 加载在线用户
    // 渲染用户列表(从数据直接渲染,不fetch)
    function renderUserList(users) {
        // 获取黑名单列表(用于检查)；访客拿不到管理接口，按空表渲染
        var blPromise = document.body.classList.contains('jm-guest')
            ? Promise.resolve({ ips: [], auto_ips: [] })
            : fetch('/transfer/admin/blacklist')
                .then(r => r.ok ? r.json() : { ips: [], auto_ips: [] })
                .catch(() => ({ ips: [], auto_ips: [] }));
        blPromise.then(d => {
            const blacklistedIPs = (d.ips || []).concat((d.auto_ips || []).map(function (x) { return x && x.ip; }).filter(Boolean));
            const container = document.getElementById('userList');
            if (!container) return;

            container.innerHTML = users.map(u => {
                const isServerOwner = u.ip === '127.0.0.1' || u.ip === '::1' || u.ip.startsWith('::ffff:127.');
                const isBlacklisted = blacklistedIPs.includes(u.ip);
                const roleNames = { host: '服主', admin: '管理员', guest: '访客' };
                let roleName, roleClass;

                if (isServerOwner) {
                    roleName = '服主';
                    roleClass = 'server-owner';
                } else if (isBlacklisted) {
                    roleName = '已拉黑';
                    roleClass = 'blacklisted';
                } else {
                    roleName = roleNames[u.role] || u.role;
                    roleClass = u.role;
                }

                const adminLeft = u.admin_until ? Math.max(0, Math.ceil((u.admin_until - Date.now() / 1000) / 60)) : 0;
                const uaText = uaLabel(u.ua);

                let html = `<div class="user-tag" style="${isBlacklisted ? 'background:rgba(224,108,108,0.2);border:1px solid #e06c6c' : ''}">
                    <i class="fas fa-user" style="color:${isServerOwner ? '#d4a72c' : isBlacklisted ? '#e06c6c' : '#f3f4f6'}"></i>
                    ${escAttr(window.fmtIp(u.disp || u.ip))}
                    <span class="role-badge ${roleClass}" style="${isServerOwner ? 'background:linear-gradient(135deg,#d4a72c,#d4a72c);color:#000' : isBlacklisted ? 'background:#e06c6c;color:#fff' : ''}">${roleName}${adminLeft ? ' ' + adminLeft + '分' : ''}</span>
                    ${u.verified ? '<span style="color:#22c55e;font-size:11px;margin-left:4px"><i class="fas fa-check-circle"></i>已验证</span>' : '<span style="color:#e06c6c;font-size:11px;margin-left:4px"><i class="fas fa-times-circle"></i>未验证</span>'}
                    <span class="latency">${escAttr(String(u.latency == null ? '-' : u.latency))}ms</span>
                    <span style="color:#9ba3ad;font-size:10px;margin-left:6px" title="观测 MAC（可能不准）">MAC ${escAttr(u.mac || '-')}</span>
                    <span style="color:#9ba3ad;font-size:10px;margin-left:6px" title="自称设备（UA）：${escAttr(u.ua || '')}">设备 ${uaText}</span>`;

                // 只允许服主提升/撤销管理员
                if (myRole === 'host' && u.role !== 'host' && !isBlacklisted && u.uid) {
                    if (u.role === 'guest') {
                        html += `<button class="role-btn promote" onclick="grantAdmin('${escAttr(String(u.uid || '').replace(/[^0-9a-fA-F]/g, ''))}')">↑管理员</button>`;
                    } else if (u.role === 'admin') {
                        html += `<button class="role-btn demote" onclick="revokeAdmin('${escAttr(String(u.uid || '').replace(/[^0-9a-fA-F]/g, ''))}')">↓访客</button>`;
                    }
                    html += `<button class="role-btn blacklist" onclick="addToBlacklist('${escAttr(String(u.ip || '').replace(/[^0-9A-Fa-f:.-]/g, ''))}')" style="border-color:#e06c6c;color:#e06c6c;background:rgba(224,108,108,0.15);font-weight:bold">拉黑</button>`;
                }

                html += `</div>`;
                return html;
            }).join('');
        });
    }

    async function loadOnline() {
        if (window._loadOnlineBusy) { window._loadOnlinePending = true; return; }
        window._loadOnlineBusy = true;
        try {
            await _loadOnlineInner();
            window._lastOnlineAt = Date.now();
        } finally {
            window._loadOnlineBusy = false;
        }
        if (window._loadOnlinePending) {
            window._loadOnlinePending = false;
            setTimeout(loadOnline, 40);
        }
    }

    async function _loadOnlineInner() {
        try {
            const r = await fetch('/transfer/online');
            const d = await r.json();
            var _ocEl = document.getElementById('onlineCount');
            if (_ocEl) _ocEl.textContent = d.count;   // 【20260917】元素已移除（人数不再展示），判空防中断后续身份渲染

            // 获取当前用户角色
            const myRoleR = await fetch('/transfer/myrole');
            const myRoleD = await myRoleR.json();
            // 【20261211】角色变了（提权/到期/撤销）就刷新一次，让界面跟着变。
            // 用 sessionStorage 记住上次角色，避免刷新后又触发一次。
            const _newRole = myRoleD.role || 'guest';
            const _lastRole = sessionStorage.getItem('jm_role') || '';
            if (_lastRole && _newRole !== _lastRole) {
                sessionStorage.setItem('jm_role', _newRole);
                window.location.reload();
                return;
            }
            sessionStorage.setItem('jm_role', _newRole);
            myRole = _newRole;
            jmSetBodyRole(_newRole);
            myUid = myRoleD.uid || myUid;
            applyLogLimitVisibility();
            const myIp = myRoleD.ip;
            myIP = myIp;  // 保存当前用户IP

            // 显示自己的身份和IP
            const identityEl = document.getElementById('myIdentity');
            if (identityEl) {
                // 本地访问 = 服主(服务器启动者)
                const isLocalhost = myIp === '127.0.0.1' || myIp === '::1' || myIp.startsWith('::ffff:127.');
                // 显示IP地址
                const ipDisplay = `<span style="color:#9ba3ad;font-size:12px;margin-right:8px"><i class="fas fa-map-marker-alt"></i> ${window.fmtIp(myIp)}</span>`;
                if (isLocalhost) {
                    identityEl.innerHTML = ipDisplay + '<span class="role-badge server-owner" style="background:linear-gradient(135deg,#d4a72c,#d4a72c);color:#000">服主</span>';
                } else {
                    const roleNames = { host: '房主', admin: '管理员', guest: '访客' };
                    identityEl.innerHTML = ipDisplay + `<span class="role-badge ${myRole}">${roleNames[myRole] || myRole}</span>`;
                }
            }

            // 只让本地环回地址看到"改路径"按钮
            const isLocalhost = myIp === '127.0.0.1' || myIp === '::1' || myIp.startsWith('::ffff:127.');
            document.getElementById('changeDirBtn').style.display = isLocalhost ? 'block' : 'none';

            // 渲染用户列表
            // 获取黑名单列表(用于检查在线用户是否被拉黑)；访客跳过管理接口
            let blacklistedIPs = [];
            if (!document.body.classList.contains('jm-guest')) {
                const blacklistR = await fetch('/transfer/admin/blacklist');
                if (blacklistR.ok) {
                    const blacklistD = await blacklistR.json();
                    blacklistedIPs = (blacklistD.ips || []).concat((blacklistD.auto_ips || []).map(function (x) { return x && x.ip; }).filter(Boolean));
                }
            }

            document.getElementById('userList').innerHTML = d.u.map(u => {
                // 判断是否为服主(本地环回地址)
                const isServerOwner = u.ip === '127.0.0.1' || u.ip === '::1' || u.ip.startsWith('::ffff:127.');
                // 判断是否在黑名单中
                const isBlacklisted = blacklistedIPs.includes(u.ip);
                const roleNames = { host: '服主', admin: '管理员', guest: '访客' };
                let roleName, roleClass;
                if (isServerOwner) {
                    roleName = '服主';
                    roleClass = 'server-owner';
                } else if (isBlacklisted) {
                    roleName = '已拉黑';
                    roleClass = 'blacklisted';
                } else {
                    roleName = roleNames[u.role] || u.role;
                    roleClass = u.role;
                }
                const adminLeft = u.admin_until ? Math.max(0, Math.ceil((u.admin_until - Date.now() / 1000) / 60)) : 0;
                const uaText = uaLabel(u.ua);
                let html = `<div class="user-tag" style="${isBlacklisted ? 'background:rgba(224,108,108,0.2);border:1px solid #e06c6c' : ''}">
                    <i class="fas fa-user" style="color:${isServerOwner ? '#d4a72c' : isBlacklisted ? '#e06c6c' : '#f3f4f6'}"></i>
                    ${escAttr(window.fmtIp(u.disp || u.ip))}
                    <span class="role-badge ${roleClass}" style="${isServerOwner ? 'background:linear-gradient(135deg,#d4a72c,#d4a72c);color:#000' : isBlacklisted ? 'background:#e06c6c;color:#fff' : ''}">${roleName}${adminLeft ? ' ' + adminLeft + '分' : ''}</span>
                    ${u.verified ? '<span style="color:#22c55e;font-size:11px;margin-left:4px"><i class="fas fa-check-circle"></i>已验证</span>' : '<span style="color:#e06c6c;font-size:11px;margin-left:4px"><i class="fas fa-times-circle"></i>未验证</span>'}
                    <span class="latency">${escAttr(String(u.latency == null ? '-' : u.latency))}ms</span>
                    <span style="color:#9ba3ad;font-size:10px;margin-left:6px" title="观测 MAC（可能不准）">MAC ${escAttr(u.mac || '-')}</span>
                    <span style="color:#9ba3ad;font-size:10px;margin-left:6px" title="自称设备（UA）：${escAttr(u.ua || '')}">设备 ${uaText}</span>`;

                // 只允许服主提升/撤销管理员
                if (myRole === 'host' && u.role !== 'host' && !isBlacklisted && u.uid) {
                    if (u.role === 'guest') {
                        html += `<button class="role-btn promote" onclick="grantAdmin('${escAttr(String(u.uid || '').replace(/[^0-9a-fA-F]/g, ''))}')">↑管理员</button>`;
                    } else if (u.role === 'admin') {
                        html += `<button class="role-btn demote" onclick="revokeAdmin('${escAttr(String(u.uid || '').replace(/[^0-9a-fA-F]/g, ''))}')">↓访客</button>`;
                    }
                    html += `<button class="role-btn blacklist" onclick="addToBlacklist('${escAttr(String(u.ip || '').replace(/[^0-9A-Fa-f:.-]/g, ''))}')" style="border-color:#e06c6c;color:#e06c6c;background:rgba(224,108,108,0.15);font-weight:bold">拉黑</button>`;
                }

                html += `</div>`;
                return html;
            }).join('');
        } catch(e) {}
    }

    // 设备名：浏览器拿不到电脑主机名，只能从 UA 判断系统和浏览器
    function uaLabel(ua) {
        var s = String(ua || '');
        if (!s) return '-';
        var os = /Windows NT 10/.test(s) ? 'Windows' :
                 /Windows/.test(s) ? 'Windows' :
                 /Mac OS X/.test(s) ? 'macOS' :
                 /Android/.test(s) ? 'Android' :
                 /iPhone|iPad|iPod/.test(s) ? 'iOS' :
                 /Linux/.test(s) ? 'Linux' : '未知系统';
        var br = /Edg\//.test(s) ? 'Edge' :
                 /OPR\//.test(s) ? 'Opera' :
                 /Chrome\//.test(s) ? 'Chrome' :
                 /Firefox\//.test(s) ? 'Firefox' :
                 /Safari\//.test(s) ? 'Safari' : '浏览器';
        return os + ' · ' + br;
    }

    function escAttr(s) {
        return String(s || '').replace(/&/g, '&amp;').replace(/"/g, '&quot;')
            .replace(/</g, '&lt;').replace(/>/g, '&gt;');
    }

    // 提升为管理员：服主输入开服密码确认
    async function grantAdmin(uid) {
        if (!uid) return;
        const pwd = await askPromotePassword('确认提升为管理员（60 分钟）');
        if (!pwd) return;
        try {
            const r = await fetch('/transfer/admin/grant', {
                method: 'POST',
                headers: {'Content-Type': 'application/json', 'X-JM-Panel': '1'},
                body: JSON.stringify({uid: uid, password: pwd, minutes: 60})
            });
            const d = await r.json();
            if (d.ok) {
                showToast('已提升为管理员，60 分钟');
                loadOnline();
            } else {
                showToast(d.msg || '提权失败');
            }
        } catch(e) {
            showToast('提权失败');
        }
    }

    // 撤销管理员
    async function revokeAdmin(uid) {
        if (!uid) return;
        try {
            const r = await fetch('/transfer/admin/revoke', {
                method: 'POST',
                headers: {'Content-Type': 'application/json', 'X-JM-Panel': '1'},
                body: JSON.stringify({uid: uid})
            });
            const d = await r.json();
            if (d.ok) {
                showToast('已撤销管理员');
                loadOnline();
            } else {
                showToast(d.msg || '撤销失败');
            }
        } catch(e) {
            showToast('撤销失败');
        }
    }

    // inline onclick 需要全局名字
    window.grantAdmin = grantAdmin;
    window.revokeAdmin = revokeAdmin;

    // 添加到黑名单
    async function addToBlacklist(ip) {
        if (!confirm(`确认将 ${ip} 加入黑名单?该用户将无法继续访问。`)) return;
        const pwd = document.getElementById('pwdInput').value;
        try {
            const r = await fetch(`/transfer/admin/blacklist/add?ip=${encodeURIComponent(ip)}`, {method: 'POST', headers: {'X-JM-Panel': '1'}});
            const d = await r.json();
            if (d.ok) {
                showToast(`${ip} 已加入黑名单`);
                loadOnline();
            } else {
                showToast(d.msg || '操作失败');
            }
        } catch(e) {
            showToast('操作失败');
        }
    }

    // 复制文本到剪贴板(兼容HTTP环境)
    function copy(text, btn) {
        // Clipboard API只在HTTPS或localhost可用,HTTP环境必须使用textarea fallback
        if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(text).then(() => {
                showToast('已复制: ' + text);
                if (btn) {
                    const originalText = btn.textContent;
                    btn.textContent = '已复制';
                    setTimeout(() => btn.textContent = originalText, 1500);
                }
            }).catch(() => {
                // fallback
                copyViaTextarea(text, btn);
            });
        } else {
            // HTTP环境直接使用textarea
            copyViaTextarea(text, btn);
        }
    }

    // textarea fallback
    function copyViaTextarea(text, btn) {
        const textarea = document.createElement('textarea');
        textarea.value = text;
        textarea.style.position = 'fixed';
        textarea.style.opacity = '0';
        document.body.appendChild(textarea);
        textarea.select();
        try {
            document.execCommand('copy');
            showToast('已复制: ' + text);
            if (btn) {
                const originalText = btn.textContent;
                btn.textContent = '已复制';
                setTimeout(() => btn.textContent = originalText, 1500);
            }
        } catch(e) {
            showToast('复制失败');
        }
        document.body.removeChild(textarea);
    }

    // 网络信息
    // 【20260917 JMINNO】v6 在线去抖器（供网络信息徽章与首行回退共用）
    window._v6NetDeb = window._v6NetDeb || { ok: null, fails: 0 };
    function _v6NetOK(rawOk) {
        var s = window._v6NetDeb;
        if (rawOk) { s.ok = true; s.fails = 0; return true; }
        if (s.ok === false) return false;
        s.fails += 1;
        if (s.fails >= 2) { s.ok = false; return false; }
        return (s.ok === null) ? false : true;
    }

    // 【20261218】首屏 /transfer/net、/transfer/hardware、/transfer/wan 并发去重：
// 冷启动时多个初始化路径同时拉同一接口，会把后端 PowerShell 探测重复跑多遍。
// 这里只合并“同一时刻正在进行”的 GET 请求，完成后立刻释放，后续轮询仍拿新数据。
var _jmSharedGetInflight;
function jmFetchSharedGet(url) {
	// 首次使用再建表：app.js 顶部的初始化调用早于本函数下方的赋值语句执行
	if (!_jmSharedGetInflight) _jmSharedGetInflight = {};
	var key = String(url || '');
	if (!_jmSharedGetInflight[key]) {
		var p = fetch(key, { cache: 'no-store' }).then(function (r) {
			try {
				return r.clone();
			} finally {
				setTimeout(function () { try { delete _jmSharedGetInflight[key]; } catch (e) {} }, 0);
			}
		}, function (e) {
			delete _jmSharedGetInflight[key];
			throw e;
		});
		_jmSharedGetInflight[key] = p;
	}
	return _jmSharedGetInflight[key].then(function (r) { return r.clone(); });
}

async function loadNetInfo() {
        // 访客视图没有网络信息卡，不去请求 /transfer/net（会 403）
        if (document.body.classList.contains('jm-guest')) return;
        try {
            const r = await jmFetchSharedGet('/transfer/net');
            if (!r.ok) return;
            const d = await r.json();
            window._lastNetInfo = d;

            if (document.getElementById('v4status')) {
                document.getElementById('v4status').className = d.v4_online ? 'status online' : 'status offline';
                document.getElementById('v4status').textContent = d.v4_online ? '已连接' : '未连接';
            }
            // 【20260917 JMINNO】v6 去抖：单次探测失败保持旧结论（与 IP 监控一致），连续两次失败才翻"未连接"
            var _v6okD = _v6NetOK(!!d.v6_online);
            if (document.getElementById('v6status')) {
                document.getElementById('v6status').className = _v6okD ? 'status online' : 'status offline';
                document.getElementById('v6status').textContent = _v6okD ? '已连接' : '未连接';
            }

            let v4html = '';
            d.v4.forEach(ip => {
                v4html += `<div class="ip-item"><code>${ip}:${d.port}</code><button class="btn-copy" onclick="copy('${ip}:${d.port}',this)">复制</button></div>`;
            });
            if (document.getElementById('ipv4List')) {
                document.getElementById('ipv4List').innerHTML = v4html || '<div style="color:#888;font-size:12px">无 IPv4</div>';
            }

            let v6html = '';
            d.v6.forEach(ip => {
                v6html += `<div class="ip-item"><code>[${ip}]:${d.port}</code><button class="btn-copy" onclick="copy('[${ip}]:${d.port}',this)">复制</button></div>`;
            });
            if (document.getElementById('ipv6List')) {
                document.getElementById('ipv6List').innerHTML = v6html || '<div style="color:#888;font-size:12px">无 IPv6</div>';
            }

            // 设置 myIPv6(选择第一个非本地的 IPv6 地址)
            if (d.v6 && d.v6.length > 0) {
                myIPv6 = d.v6.find(ip => !ip.startsWith('fe80') && !ip.startsWith('::1')) || d.v6[0];
            }
            // 设置 myIPv4(选择第一个非本地的 IPv4 地址)
            if (d.v4 && d.v4.length > 0) {
                myIPv4 = d.v4.find(ip => !ip.startsWith('127.')) || d.v4[0];
            }
            // 【V80d】存本机网段, 供路由节点分类使用
            window._localV4 = (d.v4 || []).slice();
            window._localV6 = (d.v6 || []).slice();
            // 【V80e 红队修正】真实掩码(CIDR), 不再假设 /24
            window._localV4Nets = (d.v4_subnets || []).slice();
            // 【V81 参考稿】左侧导航状态
            var _sideIp = document.getElementById('sideIp');
            if (_sideIp) _sideIp.innerText = (d.v4 && d.v4[0]) ? d.v4[0] : '-';
            var _sideSt = document.getElementById('sideNetStatus');
            if (_sideSt) {
                _sideSt.innerText = d.v4_online ? '已连接' : '未连接';
                _sideSt.style.color = d.v4_online ? '#22c55e' : '#e06c6c';
            }
            // 【V81 参考稿】系统信息 / 常用地址 填充 (数据来自已鉴权的 /transfer/net)
            var _lanNet = '';
            var _nets = d.v4_subnets || [];
            for (var _i = 0; _i < _nets.length; _i++) {
                if (/^(192\.168\.|10\.|172\.(1[6-9]|2[0-9]|3[01])\.)/.test(_nets[_i])) { _lanNet = _nets[_i]; break; }
            }
            var _sysSub = document.getElementById('sysSubnet');
            if (_sysSub) _sysSub.innerText = _lanNet || '-';
            var _sysIp = document.getElementById('sysLocalIp');
            if (_sysIp) _sysIp.innerText = (d.v4 && d.v4[0]) ? d.v4[0] : '-';
            var _sysPort = document.getElementById('sysPort');
            if (_sysPort) _sysPort.innerText = d.port || '-';
            var _sysPlat = document.getElementById('sysPlatform');
            if (_sysPlat) _sysPlat.innerText = (navigator.platform || '').indexOf('Win') >= 0 ? 'Windows' : (navigator.platform || '-');
            // 【V81 参考稿】顶部实时健康状态条
            var _hNet = document.getElementById('heroNetStatus');
            if (_hNet) {
                _hNet.innerText = d.v4_online ? '在线' : '离线';
                _hNet.className = 'v ' + (d.v4_online ? 'ok' : 'bad');
            }
            // 【20260915】首行副行统一渲染（loadNetInfo 与 loadIpv6Status 共用）
            window.renderHeroNetSub();
            var _lanIp = '';
            var _cand = d.v4 || [];
            // 【20261103】优先用后端算出的默认路由源地址，避开 WSL、Hyper-V 这些虚拟网卡
            if (d.v4_preferred) _lanIp = d.v4_preferred;
            // 兜底：跳过虚拟网卡常见的网段，再按 192.168 / 10 / 172.16-31 的顺序挑
            if (!_lanIp) {
                var _rank = function (ip) {
                    if (/^192\.168\./.test(ip)) return 3;
                    if (/^10\./.test(ip)) return 2;
                    if (/^172\.(1[6-9]|2[0-9]|3[01])\./.test(ip)) return 1;
                    return 0;
                };
                var _bestRank = 0;
                for (var _k = 0; _k < _cand.length; _k++) {
                    var _ip = _cand[_k];
                    if (/^(127\.|169\.254\.|198\.1[89]\.)/.test(_ip) || /^100\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\./.test(_ip)) continue;
                    var _r = _rank(_ip);
                    if (_r > _bestRank) { _bestRank = _r; _lanIp = _ip; }
                }
            }
            if (!_lanIp && _cand.length) _lanIp = _cand[0];
            var _v6okNow = d.v6_test ? d.v6_test.ok : d.v6_online;
            var _v6first = d.v6_best || ((d.v6 && d.v6.length) ? d.v6[0] : '');
            var _useV6 = !!(_v6first && _v6okNow);
            var _port = d.port || 2356;
            window._heroPort = _port;
            window._heroV4 = _lanIp || '';
            window._heroV6 = _v6first || '';
            var _h4 = document.getElementById('heroAddr4');
            var _h6 = document.getElementById('heroAddr6');
            var _c4 = document.getElementById('heroCopy4');
            var _c6 = document.getElementById('heroCopy6');
            // 【批次4 P1-12】地址和端口拆两个 span：端口 white-space:nowrap，窄屏不会在 235|6 中间断开
            function _addrHtml(prefix, host, port) {
                return '<span class="jm-addr-host">' + prefix + host + '</span><span class="jm-addr-port">:' + port + '/</span>';
            }
            if (_h4) {
                _h4.innerHTML = _lanIp ? _addrHtml('https://', _lanIp, _port) : '没有获取到 IPv4';
                _h4.classList.toggle('jm-addr-empty', !_lanIp);
            }
            if (_h6) {
                _h6.innerHTML = _v6first ? _addrHtml('https://[', _v6first + ']', _port) : '无 IPv6';
                _h6.classList.toggle('jm-addr-empty', !_v6first);
            }
            if (_c4) _c4.disabled = !_lanIp;
            if (_c6) _c6.disabled = !_v6first;
            var _hAddrSub = document.getElementById('heroAddrSub');
            if (_hAddrSub) {
                _hAddrSub.innerText = _v6first
                    ? 'IPv4 和 IPv6 都可以复制，给手机访问用'
                    : '无 IPv6，先用 IPv4 给手机访问';
            }
        } catch(e) { console.log(e); }
    }

    // 磁盘
    async function loadDisk() {
        try {
            const r = await fetch('/transfer/disk');
            const d = await r.json();
            document.getElementById('diskMax').textContent = fmtSize(d.max);
            document.getElementById('diskFree').textContent = fmtSize(d.free);
            var _sd = document.getElementById('sysDiskFree');  // 【V81】系统信息卡
            if (_sd) _sd.textContent = fmtSize(d.free);
            if (window.jmUpdateFileSum) window.jmUpdateFileSum();
        } catch(e) {}
    }

    // ===== 电脑硬件信息（网卡为重点, 含伪造/虚拟特征标记）=====
    function hwEsc(s) {
        return String(s == null ? '' : s).replace(/[&<>"']/g, function(c) {
            return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
        });
    }
    function hwBytes(n) {
        if (!n) return '-';
        var gb = n / 1073741824;
        return gb >= 1 ? gb.toFixed(1) + ' GB' : (n / 1048576).toFixed(0) + ' MB';
    }
    function hwSpeed(n) {
        if (!n) return '-';
        if (n >= 1000000000) return (n / 1000000000).toFixed(n % 1000000000 ? 1 : 0) + ' Gbps';
        if (n >= 1000000) return (n / 1000000).toFixed(0) + ' Mbps';
        return n + ' bps';
    }
    function hwRows(title, rows) {
        var body = rows.filter(function(r) { return r[1] !== undefined && r[1] !== null && r[1] !== ''; })
            .map(function(r) { return '<div class="hw-row"><span>' + hwEsc(r[0]) + '</span><b>' + hwEsc(r[1]) + '</b></div>'; }).join('');
        if (!body) return '';
        return '<div class="hw-sec"><div class="hw-sec-title">' + hwEsc(title) + '</div>' + body + '</div>';
    }
    function renderHardware(d) {
        var h = '';
        if (d.flags && d.flags.length) {
            h += '<div class="hw-sec"><div class="hw-sec-title">异常标记</div>' +
                 d.flags.map(function(f) { return '<span class="hw-flag">' + hwEsc(f) + '</span>'; }).join('') + '</div>';
        }
        var os = d.os || {}, cpu = d.cpu || {}, mem = d.mem || {}, board = d.board || {}, bios = d.bios || {};
        // 【20260916】默认视图只留"简单一行": 系统/处理器/内存/主板/显卡/磁盘/网卡; 详情(架构/Build/已用/驱动/总线/MAC/IPs)全部进 .hw-extra, 点"查看更多"才显示
        h += hwRows('系统', [['操作系统', (os.caption || '')]]);
        h += '<div class="hw-extra">' + hwRows('系统详情', [['版本 Build', os.build], ['架构', os.arch]]) + '</div>';
        h += hwRows('处理器', [['型号', cpu.name]]);
        h += '<div class="hw-extra">' + hwRows('处理器详情', [['核心/线程', (cpu.cores || '-') + ' 核 / ' + (cpu.threads || '-') + ' 线程'],
                               ['最高频率', cpu.mhz ? cpu.mhz + ' MHz' : ''], ['当前占用', (cpu.usage !== undefined && cpu.usage !== null) ? cpu.usage + ' %' : '']]) + '</div>';
        h += hwRows('内存', [['总容量', hwBytes(mem.total)]]);
        var stickRows = (mem.sticks || []).map(function(s, i) { return ['内存条 ' + (i + 1) + (s.loc ? ' · ' + s.loc : ''), hwBytes(s.size) + (s.speed ? ' ' + s.speed + 'MHz' : '') + (s.pn ? ' ' + s.pn : '')]; });
        var memExtraRows = [['已用', mem.total ? (hwBytes(mem.used) + ' (' + mem.percent + '%)') : '']].concat(stickRows);
        h += '<div class="hw-extra">' + hwRows('内存详情', memExtraRows) + '</div>';
        h += hwRows('主板', [['厂商/型号', [board.mfr, board.product].filter(Boolean).join(' ')]]);
        h += '<div class="hw-extra">' + hwRows('主板/BIOS 详情', [['序列号', (board.serial || '-') + (board.serial_ok ? '' : ' [!]')],
                                  ['BIOS', [bios.mfr, bios.version].filter(Boolean).join(' ')]]) + '</div>';
        if (d.gpu && d.gpu.length) {
            // 【20260916 JMINNO】默认视图压成单行汇总, 明细进展开
            var _phys = d.gpu.filter(function(g) { return !g.virtual; });
            var _show = _phys.length ? _phys : d.gpu.slice(0, 1);
            var _gpuTxt = _show.map(function(g) { return g.name + (g.note ? '（' + g.note + '）' : ''); }).join(' / ')
                + ((d.gpu.length > _show.length) ? ('（另 ' + (d.gpu.length - _show.length) + ' 个虚拟显示）') : '');
            h += hwRows('显卡', [['型号', _gpuTxt]]);
            h += '<div class="hw-extra">' + hwRows('显卡详情', d.gpu.map(function(g, i) { return ['显卡 ' + (i + 1), g.name + (g.virtual ? '（虚拟显示）' : '') + ' · 驱动 ' + (g.driver || '-')]; })) + '</div>';
        }
        if (d.disks && d.disks.length) {
            var _diskTotal = d.disks.reduce(function(a, k) { return a + (k.size || 0); }, 0);
            h += hwRows('硬盘', [['数量/总容量', d.disks.length + ' 块 · ' + hwBytes(_diskTotal)]]);
            h += '<div class="hw-extra">' + hwRows('磁盘详情', d.disks.map(function(k, i) { return ['磁盘 ' + (i + 1), (k.model || '-') + ' · ' + hwBytes(k.size) + (k.bus ? ' · ' + k.bus : '')]; })) + '</div>';
        }
        if (d.nics && d.nics.length) {
            var _nicHtml = function(n) {
                var detail = (n.conn ? '连接: ' + hwEsc(n.conn) + ' · ' : '') +
                           'MAC ' + hwEsc(n.mac || '-') + ' · ' + hwEsc(hwSpeed(n.speed));
                if (n.ips && n.ips.length) detail += '<br>' + n.ips.map(hwEsc).join(', ');
                var flagHtml = (n.flags && n.flags.length) ? n.flags.map(function(f) { return '<span class="hw-flag">' + hwEsc(f) + '</span>'; }).join('') : '';
                return '<div class="hw-nic"><div class="hw-nic-name">' + hwEsc(n.name || '未知网卡') +
                       (n.vendor ? ' <span class="hw-vendor">· ' + hwEsc(n.vendor) + '</span>' : '') + '</div>' +
                       '<div class="hw-nic-meta">' + (n.up ? '<span class="hw-ok">已连接</span>' : '未连接') +
                       '<div class="hw-extra">' + detail + '</div>' + flagHtml + '</div></div>';
            };
            var _upNics = d.nics.filter(function(n) { return n.up; });
            var _restNics = d.nics.filter(function(n) { return !n.up; });
            var _nicTxt = _upNics.length
                ? (_upNics.slice(0, 2).map(function(n) { return n.name; }).join(' / ') + (_upNics.length > 2 ? (' 等 ' + _upNics.length + ' 个') : '') + (_restNics.length ? ('（另 ' + _restNics.length + ' 个未连接/虚拟）') : ''))
                : ('无已连接（共 ' + d.nics.length + ' 个，展开查看）');
            h += hwRows('网卡', [['已连接', _nicTxt]]);
            // 【v144】网卡明细分块加标题（搬入展开区后不再是无头信息），并让其在全宽视图里横铺
            h += '<div class="hw-extra"><div class="hw-sec-title">网卡明细（' + d.nics.length + ' 个 · 含未连接/虚拟/隧道）</div>' + d.nics.map(_nicHtml).join('') + '</div>';
        }
        return h || '<div class="hw-empty">无数据</div>';
    }
    async function loadHardware() {
        var box = document.getElementById('hwList');
        if (!box) return;
        try {
            var r = await jmFetchSharedGet('/transfer/hardware');
            if (!r.ok) { box.innerHTML = '<div class="hw-empty">通过密码验证后显示硬件信息</div>'; return; }
            var d = await r.json();
            box.innerHTML = renderHardware(d);
            // 【20260917 JMINNO】硬件明细(.hw-extra)移到卡片底部独立容器：网络信息在上、明细垫底
            var wrap = document.getElementById('hwExtraWrap');
            if (wrap) {
                wrap.innerHTML = '';
                // 【v144 修复】只搬"顶层" .hw-extra（此前 querySelectorAll 把网卡卡片内部的嵌套明细也掏了出来，
                // 导致展开区出现一堆无框裸信息、网卡在单格内竖堆）
                Array.prototype.slice.call(box.children).forEach(function(el) {
                    if (el.classList && el.classList.contains('hw-extra')) wrap.appendChild(el);
                });
            }
        } catch (e) {
            box.innerHTML = '<div class="hw-empty">硬件信息读取失败</div>';
        } finally {
            if (window.applyHwCollapse) window.applyHwCollapse();
        }
    }
    // 【20260915】硬件卡: 默认收起明细, "查看更多"展开 (展开态存 DOM class, 刷新后保留)
    // 【v144】FLIP 位移动画：让"飞到页尾/飞回左列"是平滑移动而不是瞬间跳变
    function _hwFlip(card, mutate) {
        try {
            if (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
                mutate();
                // 【v145 红队[93]】不绕过无障碍设置：无位移动画时用 600ms 高亮让人感知"位置变了"
                try {
                    card.classList.remove('hw-flash'); void card.offsetWidth; card.classList.add('hw-flash');
                    setTimeout(function() { card.classList.remove('hw-flash'); }, 700);
                } catch (e3) {}
                return;
            }
            var r1 = card.getBoundingClientRect();
            mutate();
            var r2 = card.getBoundingClientRect();
            var dx = r1.left - r2.left, dy = r1.top - r2.top;
            if (!dx && !dy) return;
            card.style.transition = 'none';
            card.style.transform = 'translate(' + dx + 'px,' + dy + 'px)';
            void card.offsetWidth;
            card.style.transition = 'transform 280ms ease';
            card.style.transform = '';
            setTimeout(function() { card.style.transition = ''; card.style.transform = ''; }, 320);
        } catch (e) { try { mutate(); } catch (e2) {} }
    }

    // 【v146 JMINNO】展开/收起时重排卡内顺序：展开=[网络信息+出口与链路详情 并列置顶, 硬件摘要+明细合并到下方]；收起=还原初始静态序
    // 【v146 红队[94] H1】改为"按固定序列重建"：不依赖当前排布、幂等，收起也能回到与静态 HTML 一致的序（修复"只判 previousElementSibling"的脆弱还原）
    function _hwReorder(expanded) {
        try {
            var card = document.getElementById('hwCard');
            var nd = document.getElementById('netDetail');
            var box = document.getElementById('hwList');
            var wrap = document.getElementById('hwExtraWrap');
            var row = document.getElementById('hwToggleRow');
            if (!card || !nd || !box || !wrap || !row) {
                // 【v146 红队[94] H4】前置缺失不再静默：留痕便于排查
                console.warn('[hwReorder] 前置节点缺失', {card: !!card, nd: !!nd, box: !!box, wrap: !!wrap, row: !!row});
                return;
            }
            // 【v146 红队[95]】重排前提=卡内只有 header+这4个节点；将来加新节点会导致顺序偏移，先留廉价断言
            if (card.children.length !== 5) console.warn('[hwReorder] 卡片子节点数异常 ' + card.children.length + '（预期5），重排可能偏离静态序');
            // 展开: 网络卡对 → 硬件摘要 → 硬件明细 → 收起钮；收起: 还原静态 HTML 原序（明细在 nd 之后、按钮垫底）
            var seq = expanded ? [nd, box, wrap, row] : [box, nd, wrap, row];
            for (var i = 0; i < seq.length; i++) card.appendChild(seq[i]);
        } catch (e) {
            console.warn('[hwReorder] 重排失败', e);
        }
    }

    window.toggleHwDetail = function() {
        var card = document.getElementById('hwCard');
        var box = document.getElementById('hwList');
        if (!box) return;
        var doToggle = function() {
            box.classList.toggle('collapsed');
            // 【20260916 JMINNO】与"网络信息"合并：展开=同时打开"出口与链路详情"
            var nd = document.getElementById('netDetail');
            if (nd) {
                var expand = !box.classList.contains('collapsed');
                nd.style.display = expand ? 'block' : 'none';
                if (expand && typeof loadNetDetail === 'function') loadNetDetail();
                _hwReorder(expand);
            }
            window.applyHwCollapse();
        };
        // 【20260917 JMINNO】桌面端：展开=移到页面最后并铺满整行（多列利用两侧空间）；移动端保持原位
        var canFull = card && window.innerWidth > 900 && !(window.matchMedia && window.matchMedia('(pointer: coarse)').matches);
        var isCollapsed = box.classList.contains('collapsed');
        if (canFull) {
            if (isCollapsed) {
                // 展开 → 全宽置底（FLIP 平滑飞行）
                try {
                    if (!card._hwPlaceholder) {
                        card._hwPlaceholder = document.createComment('hw-ph');
                        card.parentNode.insertBefore(card._hwPlaceholder, card);
                    }
                    var slot = document.getElementById('hwExpandSlot');
                    if (slot) {
                        _hwFlip(card, function() {
                            doToggle();
                            slot.appendChild(card);
                            card.classList.add('hw-fullwidth');
                        });
                        setTimeout(function() { slot.scrollIntoView({ behavior: 'smooth', block: 'start' }); }, 90);
                        return;
                    }
                } catch (e) {}
            } else if (card.classList.contains('hw-fullwidth')) {
                // 收起 → 放回左列原位（FLIP 平滑飞回）
                // 【v146 红队[94] H3】顺序有耦合：必须先 remove('hw-fullwidth') 再 doToggle()，
                // 否则 .hw-fullwidth #netDetail{display:grid !important} 会压过收起时写入的 inline display:none。勿插 await/timer。
                try {
                    _hwFlip(card, function() {
                        card.classList.remove('hw-fullwidth');
                        if (card._hwPlaceholder && card._hwPlaceholder.parentNode) {
                            card._hwPlaceholder.parentNode.insertBefore(card, card._hwPlaceholder);
                            card._hwPlaceholder.remove();
                        }
                        card._hwPlaceholder = null;
                        doToggle();
                    });
                    setTimeout(function() { card.scrollIntoView({ behavior: 'smooth', block: 'start' }); }, 90);
                    return;
                } catch (e) {}
            }
        }
        // 【20260917 JMINNO】原位展开/收起动画（纯 CSS transition，零额外资源；尊重系统"减少动态效果"设置）
        try {
            if (card && !(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches)) {
                var h1 = card.offsetHeight;
                doToggle();
                var h2 = card.offsetHeight;
                if (h1 !== h2) {
                    card.style.overflow = 'hidden';
                    card.style.height = h1 + 'px';
                    void card.offsetHeight;
                    card.style.transition = 'height 300ms ease';
                    card.style.height = h2 + 'px';
                    setTimeout(function() { card.style.height = ''; card.style.transition = ''; card.style.overflow = ''; }, 340);
                    return;
                }
            }
        } catch (e) {}
        doToggle();
    };
    window.applyHwCollapse = function() {
        var box = document.getElementById('hwList');
        if (!box) return;
        var collapsed = box.classList.contains('collapsed');
        var wrap = document.getElementById('hwExtraWrap');
        if (wrap) wrap.style.display = collapsed ? 'none' : '';
        var row = document.getElementById('hwToggleRow');
        if (row) row.style.display = '';
        var btn = document.getElementById('hwToggleBtn');
        if (btn) btn.innerText = collapsed ? '查看更多（硬件明细 · 网络信息） ▾' : '收起（硬件明细 · 网络信息） ▴';
    };

    // ===== 首行卡片: 本机地址复制 / 网络详情抽屉 / 公网出口 =====
    function copyHeroAddr(which) {
        var ip = which === '6' ? (window._heroV6 || '') : (window._heroV4 || '');
        if (!ip) {
            showToast(which === '6' ? '没有 IPv6 地址' : '没有获取到 IPv4 地址');
            return;
        }
        var port = window._heroPort || 2356;
        var host = which === '6' ? ('[' + ip + ']') : ip;
        copy('https://' + host + ':' + port + '/');
    }
    function copyWanAddr() {
        var el = document.getElementById('heroWan');
        var ip = (window._wanInfo && window._wanInfo.ip) || '';
        if (!ip && el) ip = String(el.innerText || '').trim();
        if (!ip || /^(获取中|未获取|获取失败|--|-)$/.test(ip)) {
            showToast('还没有获取到公网 IP');
            return;
        }
        var btn = document.getElementById('heroCopyWan');
        copy(ip, btn);
        if (btn) {
            btn.classList.add('copied');
            setTimeout(function () { btn.classList.remove('copied'); }, 1500);
        }
    }
    function toggleNetDetail() {
        var box = document.getElementById('netDetail');
        var icon = document.getElementById('netDetailIcon');
        if (!box) return;
        var isOpen = box.style.display !== 'none';
        box.style.display = isOpen ? 'none' : 'block';
        if (icon) icon.className = isOpen ? 'fas fa-chevron-down' : 'fas fa-chevron-up';
        if (!isOpen) loadNetDetail();
    }
    async function loadWan() {
        var el = document.getElementById('heroWan');
        var sub = document.getElementById('heroWanSub');
        if (!el) return;
        try {
            var r = await jmFetchSharedGet('/transfer/wan');
            if (!r.ok) { el.innerText = '未获取'; if (sub) sub.innerText = '需要验证'; return; }
            var d = await r.json();
            window._wanInfo = d;
            el.innerText = d.ip || '未获取';
            el.title = [d.isp, d.country].filter(Boolean).join(' · ');
            if (sub) sub.innerText = (d.isp ? '运营商 ' + d.isp : (d.ip ? '已获取' : '获取失败')) + ' · 出口可能经代理';
            if (window.jmUpdateDiagMini) setTimeout(window.jmUpdateDiagMini, 30);
            if (window.jmUpdateWanThumb) window.jmUpdateWanThumb();
        } catch (e) {
            el.innerText = '未获取';
        }
    }

    // ===== 查看更多：出口与链路详情 =====
    function renderNetDetail(net, wan, hw) {
        var h = '';
        var wanIp = (wan && wan.ip) || '未获取';
        var wanMeta = [(wan && wan.isp) || '', (wan && wan.country) || ''].filter(Boolean).join(' · ');
        var latTxt = (net.latency_ms === null || net.latency_ms === undefined)
            ? ('服务器 → ' + (net.latency_target || '-') + ' 延迟超时')
            : ('服务器 → ' + (net.latency_target || '-') + '：' + net.latency_ms + ' ms');
        var v4t = net.v4_test || { ok: net.v4_online, ms: null, target: '223.5.5.5:53' };
        var v6t = net.v6_test || { ok: net.v6_online, ms: null, target: '2400:3200::1:53' };
        var v4line = (v4t.ok ? '通' : '断') + ' · ' + v4t.target + (v4t.ms !== null && v4t.ms !== undefined ? ' · ' + v4t.ms + ' ms' : '');
        var v6line = (v6t.ok ? '通' : '断') + ' · ' + v6t.target + (v6t.ms !== null && v6t.ms !== undefined ? ' · ' + v6t.ms + ' ms' : '');
        h += hwRows('出口与延迟', [
            ['公网 IPv4', wanIp + (wanMeta ? ' · ' + wanMeta : '')],
            ['连通延迟', latTxt],
            ['IPv4 连通', v4line],
            ['IPv6 连通', v6line]
        ]);
        var gws = net.gateways || [];
        var dns = net.dns || [];
        var subnets = net.v4_subnets || [];
        h += hwRows('网关与 DNS', [
            ['默认网关', gws.length ? gws.join(', ') : '-'],
            ['DNS 服务器', dns.length ? dns.slice(0, 4).join(', ') : '-'],
            ['服务器网段', subnets.length ? subnets.join(', ') : '-']
        ]);
        var px = net.proxy || {};
        var pxTxt = px.enabled ? ('开' + (px.server ? ' · ' + px.server : '')) : '关';
        if (px.pac) pxTxt += ' · PAC ' + px.pac;
        h += hwRows('系统代理', [['状态', pxTxt]]);
        // 【20260917 JMINNO】"网卡摘要"删除：与硬件卡里的网卡信息完全重复
        return h || '<div class="hw-empty">暂无详情</div>';
    }
    async function loadNetDetail() {
        var box = document.getElementById('netExtraList');
        if (!box) return;
        try {
            var rs = await Promise.all([
                jmFetchSharedGet('/transfer/net'),
                jmFetchSharedGet('/transfer/wan'),
                jmFetchSharedGet('/transfer/hardware')
            ]);
            var net = rs[0].ok ? await rs[0].json() : {};
            var wan = rs[1].ok ? await rs[1].json() : {};
            var hw = rs[2].ok ? await rs[2].json() : {};
            box.innerHTML = renderNetDetail(net, wan, hw);
        } catch (e) {
            box.innerHTML = '<div class="hw-empty">详情读取失败</div>';
        }
    }

    // 文件列表
    async function loadFiles() {
        try {
            const r = await fetch('/transfer/files');
            const files = await r.json();
            const tbody = document.getElementById('fileList');
            window._jmFileCount = files.length;
            window._jmFileBytes = files.reduce(function (a, f) { return a + (Number(f.size) || 0); }, 0);
            if (window.jmUpdateFileSum) window.jmUpdateFileSum();

            if (files.length === 0) {
                tbody.innerHTML = '<tr><td colspan="3" style="text-align:center;color:#888;padding:20px">无文件</td></tr>';
                if (window.jmFileListUpdated) window.jmFileListUpdated();
                return;
            }

            tbody.innerHTML = files.map(f => {
                const ext = f.name.split('.').pop().toLowerCase();
                const iconClass = getIconClass(ext);
                const icon = getIcon(f.name.toLowerCase());
                const canPreview = canPreviewFile(f.name);
                const nameHtml = escapeHtml(f.name);
                const fidJs = escapeJs(f.id);
                const fidAttr = escapeAttr(f.id);
                const nameAttr = escapeAttr(f.name);
                const sizeAttr = escapeAttr(String(Number(f.size) || 0));
                return `<tr class="jm-file-row" data-fid="${fidAttr}" data-name="${nameAttr}" data-size="${sizeAttr}">
                    <td class="file-name" style="cursor:pointer"><i class="fas ${icon} file-icon ${iconClass}"></i>${nameHtml}</td>
                    <td>${fmtSize(f.size)}</td>
                    <td>
                        <div class="file-actions">
                            ${canPreview ? `<button type="button" class="btn-action jm-file-preview-btn" title="在右侧预览"><i class="fas fa-play"></i></button>` : ''}
                            <div class="file-menu">
                                <button type="button" class="file-menu-btn" onclick="toggleFileMenu('${fidJs}')"><i class="fas fa-ellipsis-h"></i></button>
                                <div class="file-menu-dropdown" id="menu-${fidAttr}">
                                    <div class="file-menu-item" onclick="downloadFile('${fidJs}')"><i class="fas fa-download"></i>下载</div>
                                    <div class="file-menu-item" onclick="copyShareLink('${fidJs}')"><i class="fas fa-link"></i>复制链接</div>
                                    <div class="file-menu-divider"></div>
                                    <div class="file-menu-item danger" onclick="deleteFile('${fidJs}')"><i class="fas fa-trash"></i>删除</div>
                                </div>
                            </div>
                        </div>
                    </td>
                </tr>`;
            }).join('');
            if (window.jmFileListUpdated) window.jmFileListUpdated();
        } catch(e) {}
    }

    // 判断文件是否可预览（接受完整文件名，兼容旧的扩展名入参）
    function canPreviewFile(filename) {
        const s = String(filename || '').toLowerCase();
        if (/\.(zip|tar|tar\.gz|tgz|tar\.bz2|tbz2?|tar\.xz|txz|7z|rar)$/.test(s)) return true;
        const base = s.split('/').pop().split('\\').pop();
        if (base.indexOf('.') < 0 && ['readme', 'license', 'licence', 'makefile', 'dockerfile', 'procfile',
            'gemfile', 'rakefile', 'changelog', 'authors', 'notice', 'copying'].includes(base)) return true;
        const ext = s.indexOf('.') >= 0 ? s.split('.').pop() : s;
        const previewable = [
            // 视频
            'mp4', 'webm', 'mov', 'avi', 'mkv', 'm4v', '3gp',
            // 音频
            'mp3', 'wav', 'ogg', 'flac', 'aac', 'm4a', 'wma',
            // 图片
            'jpg', 'jpeg', 'png', 'gif', 'bmp', 'webp', 'svg', 'ico',
            // 文本
            'txt', 'md', 'markdown', 'json', 'xml', 'html', 'htm', 'css', 'scss', 'less', 'js', 'jsx', 'ts', 'tsx',
            'py', 'java', 'c', 'cpp', 'h', 'hpp', 'cs', 'go', 'rs', 'sh', 'bat', 'cmd', 'log', 'yaml', 'yml',
            'toml', 'ini', 'cfg', 'conf', 'env', 'csv', 'tsv', 'sql', 'srt', 'vtt', 'properties', 'lua', 'php',
            'vue', 'nfo', 'rst', 'tex', 'diff', 'patch', 'gitignore', 'dockerignore', 'editorconfig',
            // 文档
            'pdf'
        ];
        return previewable.includes(ext);
    }

    // 预览文件：统一委托给右侧预览（file_preview.js），不再打开整个 App 的全屏播放器层
    function previewFile(fid, filename, size) {
        function go() {
            if (typeof window.jmFilePreviewSelect === 'function') {
                window.jmFilePreviewSelect(fid, filename, size || 0);
                return true;
            }
            return false;
        }
        if (go()) return;
        const card = document.getElementById('fileTransferSection');
        if (card && !card.classList.contains('jm-zoomed') && window.jmOpenCardById) {
            window.jmOpenCardById('fileTransferSection');
            setTimeout(go, 380);
            return;
        }
        if (typeof showToast === 'function') showToast('右侧预览还没准备好，请再点一次');
    }

    // HTML转义
    function escapeHtml(text) {
        const div = document.createElement('div');
        div.textContent = text;
        return div.innerHTML;
    }

    // 放进 HTML 属性的转义（引号也转）
    function escapeAttr(text) {
        return escapeHtml(String(text == null ? '' : text))
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    // 放进内联 onclick 的单引号字符串的转义
    function escapeJs(text) {
        return String(text == null ? '' : text)
            .replace(/\\/g, '\\\\')
            .replace(/'/g, "\\'")
            .replace(/\r/g, '\\r')
            .replace(/\n/g, '\\n')
            .replace(/</g, '\\x3c')
            .replace(/>/g, '\\x3e');
    }

    // 切换文件菜单
    function toggleFileMenu(fid) {
        // 先关闭其他菜单
        document.querySelectorAll('.file-menu-dropdown.show').forEach(m => {
            if (m.id !== `menu-${fid}`) m.classList.remove('show');
        });
        const menu = document.getElementById(`menu-${fid}`);
        menu.classList.toggle('show');
    }

    // 复制分享链接
    function copyShareLink(fid) {
        const url = `${location.origin}/transfer/dl/${fid}`;
        navigator.clipboard.writeText(url).then(() => {
            showToast('链接已复制');
        }).catch(() => {
            showToast('复制失败');
        });
        // 关闭菜单
        document.getElementById(`menu-${fid}`).classList.remove('show');
    }

    // 点击其他地方关闭菜单
    document.addEventListener('click', (e) => {
        if (!e.target.closest('.file-menu')) {
            document.querySelectorAll('.file-menu-dropdown.show').forEach(m => m.classList.remove('show'));
        }
    });

    // 日志
    function applyLogLimitVisibility() {
        var b = document.getElementById('logLimitBtn');
        if (b) b.style.display = (myRole === 'host') ? '' : 'none';
        updatePwdBtn();
    }

    async function loadLogs() {
        // 访客没有日志卡，也不该轮询管理员日志接口
        if (document.body.classList.contains('jm-guest')) return;
        try {
            const srcSel = document.getElementById('logSource');
            if (srcSel) {
                const want = (_logScope === 'others') ? '__others__' : _logSource;
                if (srcSel.value !== want) srcSel.value = want;
                var _otherOpt = srcSel.querySelector('option[value="__others__"]');
                if (_otherOpt) _otherOpt.disabled = !_logCurrentSource;
            }
            const catSel = document.getElementById('logFilter');
            const cat = catSel ? catSel.value : 'all';
            const params = new URLSearchParams();
            if (_logSource) params.set('source', _logSource);
            if (_logScope === 'others') params.set('scope', 'others');
            if (cat && cat !== 'all') params.set('category', cat);
            params.set('limit', String(_logLimitView));
            const r = await fetch('/transfer/admin/logs?' + params.toString());
            if (!r.ok) {
                const c = document.getElementById('logList');
                if (c) c.innerHTML = '<div style="color:#e06c6c;text-align:center;padding:20px;font-size:13px">日志读取失败</div>';
                return;
            }
            const d = await r.json();
            const logs = d.logs || [];
            const container = document.getElementById('logList');
            _logMax = Number(d.max_logs || 1000);
            const _lh = document.getElementById('logLimitHint');
            if (_lh) _lh.textContent = '保留 ' + _logMax + ' 条';
            applyLogLimitVisibility();

            if (logs.length === 0) {
                container.innerHTML = '<div style="color:#888;text-align:center;padding:20px;font-size:13px">暂无记录</div>';
                return;
            }

            const catInfo = {
                people: { label: '人员', color: '#9ba3ad', icon: 'fa-user' },
                file: { label: '文件', color: '#22c55e', icon: 'fa-file' },
                network: { label: '网络', color: '#d4a72c', icon: 'fa-network-wired' },
                system: { label: '系统', color: '#888', icon: 'fa-gear' },
                security: { label: '安全', color: '#e06c6c', icon: 'fa-shield-halved' },
                mcp: { label: 'MCP', color: '#a78bfa', icon: 'fa-key' },
                server: { label: '服务器', color: '#38bdf8', icon: 'fa-server' },
                download: { label: '下载', color: '#34d399', icon: 'fa-download' },
                connection: { label: '连接', color: '#22d3ee', icon: 'fa-plug' },
                read: { label: '只读', color: '#38bdf8', icon: 'fa-eye' },
                write: { label: '可写', color: '#f59e0b', icon: 'fa-pen' },
                full: { label: '完全', color: '#ef4444', icon: 'fa-crown' },
                denied: { label: '拒绝', color: '#9ca3af', icon: 'fa-ban' },
                operation: { label: '操作', color: '#9ca3af', icon: 'fa-circle' },
                legacy: { label: '旧日志', color: '#6f7a85', icon: 'fa-clock' }
            };
            const roleInfo = {
                host: { label: '服主', icon: '👑', color: '#f5c542' },
                admin: { label: '管理员', icon: '🛡', color: '#60a5fa' },
                guest: { label: '访客', icon: '👤', color: '#9ba3ad' },
                ai: { label: 'AI', icon: '🔑', color: '#a78bfa' },
                system: { label: '系统', icon: '⚙', color: '#888' }
            };
            const actionIcons = {
                '上传': 'fa-upload', '下载': 'fa-download', '删除': 'fa-trash',
                '改路径': 'fa-folder', '登录': 'fa-sign-in-alt', '登出': 'fa-sign-out-alt',
                '登录成功': 'fa-lock-open', '登录失败': 'fa-lock', '初始化密码': 'fa-key',
                '改密码': 'fa-key', '提升管理员': 'fa-user-shield', '撤销管理员': 'fa-user-minus',
                '提权失败': 'fa-user-lock', '加入黑名单': 'fa-ban', '移除黑名单': 'fa-user-check',
                '自动封禁': 'fa-clock', '越权拉黑': 'fa-ban', '日志上限': 'fa-list-ol',
                '外部访问': 'fa-globe', '网络设置': 'fa-network-wired', '下载器取回': 'fa-download',
                'MCP 调用': 'fa-key', 'MCP 连接': 'fa-plug', 'MCP 申请钥匙': 'fa-key',
                'MCP 创建钥匙': 'fa-key', 'MCP 钥匙开关': 'fa-toggle-on'
            };

            container.innerHTML = logs.map(log => {
                const catKey = log.category || 'operation';
                const ci = catInfo[catKey] || catInfo.operation;
                const roleKey = log.role || (String(log.ip) === '系统' ? 'system' : 'guest');
                const ri = roleInfo[roleKey] || roleInfo.guest;
                const icon = actionIcons[log.action] || ci.icon;
                let time;
                const s = Number(log.started_at || log.start || 0);
                const e = Number(log.ended_at || log.end || 0);
                const _lt = function (ts, fallback) {
                    if (!ts) return fallback || '';
                    const d = new Date(ts * 1000), now = new Date();
                    const p = function (n) { return (n < 10 ? '0' : '') + n; };
                    const same = d.toDateString() === now.toDateString();
                    return (same ? '' : (p(d.getMonth() + 1) + '-' + p(d.getDate()) + ' ')) +
                           p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
                };
                if (s && (!e || log.status === 'running')) {
                    time = _lt(s) + ' → 目前';
                } else if (s && e && Math.abs(e - s) >= 2) {
                    time = _lt(s) + ' → ' + _lt(e);
                } else {
                    time = _lt(s, (log.time || ''));
                }
                const action = escapeHtml(log.action || '');
                const detail = escapeHtml(log.detail || '');
                const ip = escapeHtml(window.prettyIp(log.ip) || '');
                const src = escapeHtml(log.source_name || log.source || '总日志');
                return `<div class="log-item" data-category="${escapeAttr(catKey)}" data-source="${escapeAttr(log.source || '')}" data-tag="${escapeAttr(catKey)}">
                    <i class="fas ${icon}" style="color:${ci.color};width:14px" title="${escapeAttr(log.action || '')}"></i>
                    <span class="log-time">${escapeHtml(time)}</span>
                    <span class="log-role" style="color:${ri.color};border-color:${ri.color}55">${ri.icon} ${ri.label}</span>
                    <span class="log-source">${src}</span>
                    <span class="log-cat" style="color:${ci.color};border-color:${ci.color}55">${ci.label}</span>
                    <span class="log-action" style="color:${ci.color};font-size:11px;min-width:50px">[${action}]</span>
                    <span class="log-detail" style="flex:1">${detail}</span>
                    <span class="log-ip" style="color:#888;font-size:10px">${ip}</span>
                </div>`;
            }).join('');
            if (window.applyLogFilter) window.applyLogFilter();
        } catch(e) {}
    }

    // 切换日志来源：总日志 / 当前卡片
    window.onLogSourceChange = function() {
        var s = document.getElementById('logSource');
        var v = s ? s.value : '';
        _logLimitView = 200;
        if (v === '__others__') {
            if (!_logCurrentSource) {
                if (typeof showToast === 'function') showToast('先从卡片进入日志，才能看“其他卡片”');
                if (s) s.value = _logSource || '';
                return;
            }
            _logScope = 'others';
            _logSource = _logCurrentSource;
        } else {
            _logScope = '';
            _logSource = v;
            // 选“全部来源”时保留上次卡片，方便再切“其他卡片”
            if (v) _logCurrentSource = v;
        }
        var c = document.getElementById('logFilter');
        if (c) c.value = 'all';
        loadLogs();
    };

    // 从卡片进入日志：默认只看这个卡片的日志，可再切全部/其他
    window.openCardLog = function(source) {
        _logCurrentSource = source || '';
        _logSource = _logCurrentSource;
        _logScope = '';
        _logLimitView = 200;
        var s = document.getElementById('logSource');
        if (s) s.value = _logSource;
        var c = document.getElementById('logFilter');
        if (c) c.value = 'all';
        var card = document.getElementById('logSection');
        if (!card) { loadLogs(); return; }
        if (!card.classList.contains('jm-zoomed')) {
            // 不要用 card.click()：下载/服务器/MCP/聊天卡会被“点卡片直接打开应用”抢走
            // closeCard 在 transfer.html 的闭包里，只暴露成 window.jmCloseCard；
            // 直接调 closeCard() 是 undefined，会导致当前放大卡没关、日志也打不开。
            try { if (window.jmCloseCard) window.jmCloseCard(); } catch (e) {}
            if (window.jmOpenCardById) window.jmOpenCardById('logSection');
            else card.click();
        }
        setTimeout(function() {
            loadLogs();
            try { card.scrollIntoView({behavior: 'smooth', block: 'center'}); } catch (e) {}
        }, 220);
    };

    window.loadMoreLogs = function() {
        if (_logLimitView >= 2000) {
            if (typeof showToast === 'function') showToast('已经到 2000 条上限');
            return;
        }
        _logLimitView = Math.min(2000, _logLimitView + 200);
        loadLogs();
    };

    // 下载器附属到文件传输卡：独立卡隐藏，摘要留在文件卡里
    function installDownloadAttached() {
        var ft = document.getElementById('fileTransferSection');
        var row = document.getElementById('jmDlAttached');
        if (!ft || !row) return;
        if (row.parentElement !== ft) ft.appendChild(row);
        document.body.classList.add('jm-dl-attached');
        var dl = document.getElementById('downloadCard');
        if (dl) dl.style.display = 'none';
        if (!window._jmDlObserver && window.MutationObserver) {
            window._jmDlObserver = new MutationObserver(function () {
                var r = document.getElementById('jmDlAttached');
                var f = document.getElementById('fileTransferSection');
                if (r && f && r.parentElement !== f) f.appendChild(r);
            });
            window._jmDlObserver.observe(ft, { childList: true, subtree: true });
        }
    }
    installDownloadAttached();
    setTimeout(installDownloadAttached, 1200);
    setInterval(function () { if (!document.hidden) installDownloadAttached(); }, 10000);

    // 硬件监控附属到电脑硬件信息卡：预览层会把块搬进 .jm-real，搬回卡片本体
    function installHwMonitorAttached() {
        var hw = document.getElementById('hwCard');
        var block = document.getElementById('jmHwMonitorBlock');
        if (!hw || !block) return;
        if (block.parentElement !== hw) hw.appendChild(block);
        if (!window._jmHwObserver && window.MutationObserver) {
            window._jmHwObserver = new MutationObserver(function () {
                var b = document.getElementById('jmHwMonitorBlock');
                var h = document.getElementById('hwCard');
                if (b && h && b.parentElement !== h) h.appendChild(b);
            });
            window._jmHwObserver.observe(hw, { childList: true, subtree: true });
        }
    }
    installHwMonitorAttached();
    setTimeout(installHwMonitorAttached, 1200);
    setInterval(function () { if (!document.hidden) installHwMonitorAttached(); }, 10000);

    // 给主要卡片加一个“日志”入口；动态挂载的硬件监控卡也覆盖
    function installCardLogButtons() {
        if (document.body.classList.contains('jm-guest')) {
            document.querySelectorAll('.jm-card-log-btn').forEach(function (b) { b.remove(); });
            return;
        }
        var map = [
            ['fileTransferSection', 'transfer'],
            ['downloadCard', 'download'],
            ['serverCard', 'server'],
            ['mcpEntryCard', 'mcp'],
            ['netDiagSection', 'net'],
            ['communitySection', 'chat'],
            ['cinemaSection', 'cinema']
        ];
        map.forEach(function(item) {
            var card = document.getElementById(item[0]);
            if (!card) return;
            // 附件卡隐藏、嵌入式硬件监控不单独放日志按钮
            if (getComputedStyle(card).display === 'none' ||
                card.classList.contains('jm-embedded-block')) return;
            var existing = card.querySelector('.jm-card-log-btn');
            if (existing) {
                // 预览层会把 header 搬进 .jm-real；按钮只认卡片本体，搬走就重建
                if (existing.parentElement === card) return;
                existing.remove();
            }
            if (getComputedStyle(card).position === 'static') card.style.position = 'relative';
            var btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'btn-action jm-card-log-btn';
            btn.title = '查看这个卡片的日志';
            btn.innerHTML = '<i class="fas fa-list-ul" style="font-size:9px"></i><span>日志</span>';
            btn.style.cssText = 'position:absolute;right:8px;top:13px;' +
                'z-index:25;width:auto;min-width:44px;height:24px;min-height:24px;padding:0 7px;' +
                'font-size:10.5px;display:inline-flex;align-items:center;justify-content:center;gap:3px;' +
                'pointer-events:auto;border-radius:999px;';
            btn.addEventListener('click', function(ev) {
                ev.preventDefault();
                ev.stopPropagation();
                window.openCardLog(item[1]);
            });
            card.appendChild(btn);
        });
    }
    installCardLogButtons();
    setTimeout(installCardLogButtons, 1200);
    setInterval(function () { if (!document.hidden) installCardLogButtons(); }, 10000);

    // 【20260917 JMINNO】操作日志标签筛选
    window.applyLogFilter = function() {
        try {
            var v = (document.getElementById('logFilter') || {}).value || 'all';
            document.querySelectorAll('#logList .log-item').forEach(function(el) {
                var ok = (v === 'all') || (el.getAttribute('data-category') === v) ||
                         (el.getAttribute('data-tag') === v);
                el.style.display = ok ? '' : 'none';
            });
        } catch (e) {}
    };

    // 【20261212】修改操作日志保留条数（仅服主）
    (function () {
        var btn = document.getElementById('logLimitBtn');
        if (!btn) return;
        btn.addEventListener('click', async function () {
            if (myRole !== 'host') {
                showToast('只有服主能改日志上限');
                return;
            }
            var v = prompt('操作日志保留条数（100 到 100000）', String(_logMax || 1000));
            if (v === null) return;
            var n = parseInt(v, 10);
            if (!n || n < 100 || n > 100000) {
                showToast('请输入 100 到 100000 之间的数字');
                return;
            }
            try {
                var r = await fetch('/transfer/admin/log_limit', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json', 'X-JM-Panel': '1'},
                    body: JSON.stringify({limit: n})
                });
                var d = await r.json();
                if (d.ok) {
                    showToast('日志上限已改为 ' + d.limit + ' 条');
                    loadLogs();
                } else {
                    showToast(d.msg || '保存失败');
                }
            } catch (e) {
                showToast('保存失败');
            }
        });
    })();

    // 黑名单
    function _jmBlButton(label, ip) {
        var b = document.createElement('button');
        b.type = 'button';
        b.className = 'btn-action danger';
        b.textContent = label;
        b.addEventListener('click', function () { removeBlacklist(ip); });
        return b;
    }

    function _jmBlRow(ip, extraText, btnLabel) {
        var row = document.createElement('div');
        row.className = 'ip-item';
        var code = document.createElement('code');
        code.textContent = String(ip == null ? '' : ip);
        row.appendChild(code);
        if (extraText) {
            var span = document.createElement('span');
            span.style.cssText = 'font-size:10px;color:#d4a72c;white-space:nowrap';
            span.textContent = extraText;
            row.appendChild(span);
        }
        // 不用内联 onclick 拼字符串：HTML 实体在事件属性里会被解码，带引号的 IP 会被当脚本执行
        row.appendChild(_jmBlButton(btnLabel, ip));
        return row;
    }

    // 封禁名单统一渲染：持久黑名单 + 内存临时自动封禁。
    // 【20261217】之前自动封禁只存在内存，桌面封禁名单只读 blacklist.json，
    // 导致手机端被封禁时服主在名单里根本看不到对应 IP。现在两类都列出来，并都能移除/解除。
    function renderBlacklistData(d) {
        var container = document.getElementById('blacklist');
        if (!container) return;
        container.textContent = '';
        if (myRole !== 'host') {
            var only = document.createElement('div');
            only.className = 'blacklist-empty';
            only.textContent = '仅服主可查看';
            container.appendChild(only);
            return;
        }
        var ips = (d && d.ips) || [];
        var auto = (d && d.auto_ips) || [];
        if (!ips.length && !auto.length) {
            var none = document.createElement('div');
            none.className = 'blacklist-empty';
            none.textContent = '无黑名单';
            container.appendChild(none);
            return;
        }
        ips.forEach(function (ip) {
            container.appendChild(_jmBlRow(ip, '', '移除'));
        });
        auto.forEach(function (x) {
            var mins = Math.max(1, Math.ceil((Number(x && x.remaining) || 0) / 60));
            container.appendChild(_jmBlRow(x && x.ip, '临时封禁 · 剩余 ' + mins + ' 分钟', '解除'));
        });
    }

    async function loadBlacklist() {
        try {
            const container = document.getElementById('blacklist');
            if (!container) return;
            // 角色以服务端为准：启动时 myRole 还是默认值，不能直接拿来判断
            const roleR = await fetch('/transfer/myrole');
            const roleD = await roleR.json();
            if (roleD.role) { myRole = roleD.role; jmSetBodyRole(roleD.role); }
            if (myRole !== 'host') {
                container.innerHTML = '<div class="blacklist-empty">仅服主可查看</div>';
                return;
            }
            const r = await fetch('/transfer/admin/blacklist');
            if (!r.ok) return;
            const d = await r.json();
            const ips = d.ips || [];
            if (_jmBlacklistSeen === null) _jmBlacklistSeen = ips.slice();
            renderBlacklistData(d);
        } catch(e) {}
    }

    // 上传目录
    async function loadUploadDir() {
        try {
            const r = await fetch('/transfer/admin/config');
            const d = await r.json();
            document.getElementById('uploadDir').textContent = d.upload_dir;
        } catch(e) {}
    }

    function showUploadDirEdit() {
        document.getElementById('dirInput').value = document.getElementById('uploadDir').textContent;
        document.getElementById('uploadDirEdit').style.display = 'block';
        loadCommonPaths();
    }
    // 文件传输路径浏览函数 - 挂载到window供onclick调用
    window.loadTransferDirs = async function(path = "") {
        try {
            const resp = await fetch(`/transfer/admin/browse_dirs?path=${encodeURIComponent(path)}`);
            const result = await resp.json();
            if (result.ok) {
                const currentPathEl = document.getElementById('currentBrowsePath');
                if (currentPathEl) {
                    currentPathEl.textContent = path === "" ? "请选择盘符" : path;
                }
                // 【直接关联】点击盘符时同步到输入框
                const dirInputEl = document.getElementById('dirInput');
                if (dirInputEl && path) {
                    dirInputEl.value = path;
                }
                const browserEl = document.getElementById('dirBrowser');
                if (browserEl && result.dirs) {
                    if (result.dirs.length > 0) {
                        browserEl.innerHTML = result.dirs.map(d =>
                            `<div style="padding:4px 8px;cursor:pointer;border-radius:4px;margin:2px 0;background:#12161b" onclick="window.loadTransferDirs('${d.path.replace(/\\/g, '\\\\\\\\')}')">
                                <i class="fas fa-folder" style="color:#9ba3ad"></i> ${d.name}
                            </div>`
                        ).join('');
                    } else {
                        browserEl.innerHTML = '<div style="color:#888;font-size:12px">无子目录</div>';
                    }
                }
                window.currentTransferBrowsePath = path;
            } else {
                showToast('目录读取失败: ' + (result.msg || '未知错误'));
            }
        } catch (e) {
            showToast('API请求失败: ' + e.message);
        }
    };

    window.goParentTransferDir = async function() {
        const current = window.currentTransferBrowsePath || "";
        if (current === "") return;
        const lastSlash = current.lastIndexOf('\\');
        const upPath = lastSlash > 0 ? current.substring(0, lastSlash) : "";
        window.loadTransferDirs(upPath);
    };

    window.confirmTransferDir = async function() {
        // 【修正】优先读取手动输入框的值
        const manualInput = document.getElementById('dirInput').value.trim();
        const browsePath = window.currentTransferBrowsePath;

        // 手动输入优先,浏览路径次之
        const selectedPath = manualInput || browsePath;

        if (!selectedPath) {
            showToast('请先选择或输入路径');
            return;
        }

        // 同步到输入框和浏览路径
        document.getElementById('dirInput').value = selectedPath;
        window.currentTransferBrowsePath = selectedPath;

        await setUploadDir();
    };



    async function loadCommonPaths() {
        try {
            const r = await fetch('/transfer/admin/paths');
            const d = await r.json();
            const select = document.getElementById('pathSelect');
            select.innerHTML = '<option value="">选择常用路径...</option>';
            if (d.paths) {
                d.paths.forEach(p => {
                    const opt = document.createElement('option');
                    opt.value = p.path;
                    opt.textContent = p.name + ' (' + p.path + ')';
                    select.appendChild(opt);
                });
            }
        } catch(e) {}
    }

    function onPathSelect(value) {
        if (value) {
            document.getElementById('dirInput').value = value;
        }
    }

    async function setUploadDir() {
        const newDir = document.getElementById('dirInput').value.trim();
        if (!newDir) return;

        pendingAction = { type: 'setDir', newDir };
        if (!verified) {
            showToast('需要密码验证才能修改路径', 'warning');
            showPwdModal();
        } else {
            doSetUploadDir();
        }
    }

    async function doSetUploadDir() {
        const pwd = document.getElementById('pwdInput').value;
        const newDir = pendingAction.newDir;
        try {
            const r = await fetch(`/transfer/admin/config/upload_dir?new_dir=${encodeURIComponent(newDir)}`, {method:'POST', headers: {'X-JM-Panel': '1'}});
            const d = await r.json();
            if (d.ok) {
                showToast('路径已修改');
                document.getElementById('uploadDirEdit').style.display = 'none';
                loadUploadDir();
                loadDisk();  // 重新加载磁盘状态
                loadFiles(); // 重新加载文件列表(因为目录变了)
            } else {
                showToast(d.msg || '修改失败');
            }
        } catch(e) { showToast('修改失败'); }
    }

    // 文件选择
    function selectFile() {
        document.getElementById('fileInput').click();
    }

    function handleFile(file) {
        if (!file) return;
        pendingAction = { type: 'upload', file };
        if (!verified) {
            showToast('需要密码验证才能修改路径', 'warning');
            showPwdModal();
        } else {
            doUpload();
        }
    }

    async function doUpload() {
        const file = pendingAction.file;
        const pwd = document.getElementById('pwdInput').value;

        const fd = new FormData();
        fd.append('file', file);
        fd.append('password', pwd);

        document.getElementById('progress').classList.add('show');
        const xhr = new XMLHttpRequest();
        xhr.upload.onprogress = e => {
            if (e.lengthComputable) {
                const pct = (e.loaded / e.total * 100).toFixed(0);
                document.getElementById('progressFill').style.width = pct + '%';
                document.getElementById('progressPct').textContent = pct + '%';
            }
        };
        xhr.onload = () => {
            document.getElementById('progress').classList.remove('show');
            loadFiles();
            loadLogs();
        };
        xhr.open('POST', '/transfer/upload');
        xhr.send(fd);
    }

    // 下载
    function downloadFile(fid) {
        pendingAction = { type: 'download', fid };
        if (!verified) {
            showToast('需要密码验证才能修改路径', 'warning');
            showPwdModal();
        } else {
            doDownload();
        }
    }

    function doDownload() {
        const fid = pendingAction.fid;
        const pwd = document.getElementById('pwdInput').value;
        window.open(`/transfer/dl/${fid}`, '_blank');
        loadLogs();
    }

    // 删除
    function deleteFile(fid) {
        if (!confirm('确定删除?')) return;
        pendingAction = { type: 'delete', fid };
        if (!verified) {
            showToast('需要密码验证才能修改路径', 'warning');
            showPwdModal();
        } else {
            doDelete();
        }
    }

    async function doDelete() {
        const fid = pendingAction.fid;
        const pwd = document.getElementById('pwdInput').value;
        try {
            const r = await fetch(`/transfer/del/${fid}`, {method:'DELETE'});
            const d = await r.json();
            if (d.ok) {
                showToast('已删除');
                loadFiles();
                loadLogs();
            } else {
                showToast(d.msg || '删除失败');
            }
        } catch(e) { showToast('删除失败'); }
    }

    // 移除黑名单
    async function removeBlacklist(ip) {
        pendingAction = { type: 'removeBlacklist', ip };
        if (!verified) {
            showToast('需要密码验证才能修改路径', 'warning');
            showPwdModal();
        } else {
            doRemoveBlacklist();
        }
    }

    async function doRemoveBlacklist() {
        const ip = pendingAction.ip;
        const pwd = document.getElementById('pwdInput').value;
        try {
            const r = await fetch(`/transfer/admin/blacklist/remove?ip=${encodeURIComponent(ip)}`, {method:'POST', headers: {'X-JM-Panel': '1'}});
            const d = await r.json();
            if (d.ok) {
                loadBlacklist();
                loadLogs();
            }
        } catch(e) {}
    }

    // 密码弹窗
    function showPwdModal() {
        document.getElementById('pwdModal').classList.add('show');
        document.getElementById('pwdInput').value = '';
        document.getElementById('pwdError').style.display = 'none';
        document.getElementById('pwdInput').focus();
    }

    function closePwdModal() {
        document.getElementById('pwdModal').classList.remove('show');
        pendingAction = null;
    }

    async function confirmPwd() {
        const pwd = document.getElementById('pwdInput').value;
        try {
            const r = await fetch('/transfer/verify', {
                method: 'POST',
                headers: {'Content-Type': 'application/x-www-form-urlencoded'},
                body: `password=${encodeURIComponent(pwd)}`
            });
            const d = await r.json();
            if (d.ok) {
                verified = true;
                closePwdModal();
                unlockSections();  // 解锁文件传输和聊天区域
                executePending();
            } else {
                document.getElementById('pwdError').textContent = d.msg || '密码错误';
                document.getElementById('pwdError').style.display = 'block';
            }
        } catch(e) {
            document.getElementById('pwdError').textContent = '验证失败';
            document.getElementById('pwdError').style.display = 'block';
        }
    }

    // 解锁锁定区域
    // 【20261211】访客视图：只保留聊天、文件传输、P2P 三张卡
    function applyGuestView() {
        document.body.classList.add('jm-guest', 'jm-role-guest');
        document.body.classList.remove('jm-role-host', 'jm-role-admin');
        ['fileTransferSection', 'communitySection', 'cinemaSection'].forEach(function (id) {
            var el = document.getElementById(id);
            if (el) {
                el.classList.add('unlocked');
                el.style.display = 'block';
            }
        });
        var keep = { fileTransferSection: 1, communitySection: 1, cinemaSection: 1 };
        document.querySelectorAll('.main-grid .card, .main-grid .jm-home-card').forEach(function (el) {
            if (el.id && !keep[el.id] && el.parentNode) {
                el.parentNode.removeChild(el);
            }
        });
        // 不在主网格里的卡片也移除（比如动态挂上去的任务栏卡）
        ['netDiagSection', 'logSection', 'hwCard', 'serverCard', 'mcpEntryCard',
         'downloadCard', 'jmTaskbarCard'].forEach(function (id) {
            var el = document.getElementById(id);
            if (el && el.parentNode) el.parentNode.removeChild(el);
        });
        try { doJoinChat(); } catch (e) {}
    }

    function unlockSections() {
        // 解锁检查(静默执行)

        // 【规则】只要 verified 为 true,无论是不是本地,所有板块必须出来!
        // 移除 passwordSet 条件限制,确保验证成功后强制解锁
        if (!verified) {
            console.warn('[解锁失败] verified 为 false,跳过解锁');
            return;
        }

        // 【20261211】访客只保留聊天/文件传输/P2P，其他卡片从 DOM 移除
        if (myRole !== 'host' && myRole !== 'admin') {
            applyGuestView();
            return;
        }

        // 检查是否已经解锁
        if (document.getElementById('fileTransferSection').classList.contains('unlocked')) {
            // 已解锁,跳过重复执行
            return;  // 已经解锁,不再重复执行
        }

        // 【20260915】验证成功后补拉（仅 lock→unlock 转换时执行一次; 此前在 early-return 之前,
        // 被 checkPasswordStatus 的 5 秒心跳反复触发, 造成 ipv6_status(4.5~9.5s 冷快照)等重型轮询）
        // 【20260915】补拉"上次诊断 N 台"徽章 (非 localhost 首屏 /last_scan 会 401)
        if (typeof window.loadLastScanBadge === 'function') {
            try { window.loadLastScanBadge(); } catch (e) {}
        }
        // 【20260915】补拉 IPv6 状态与自动诊断开关
        if (typeof window.loadIpv6Status === 'function') {
            try { window.loadIpv6Status(); } catch (e) {}
        }
        if (typeof window.refreshAutoDiagUI === 'function') {
            try { window.refreshAutoDiagUI(); } catch (e) {}
        }
        if (typeof window.jmRefreshInit === 'function') {
            try { window.jmRefreshInit(); } catch (e) {}
        }

        // 显示被锁定的板块(穿透所有隐藏样式)
        document.getElementById('fileTransferSection').classList.add('unlocked');
        document.getElementById('fileTransferSection').style.display = 'block';

        document.getElementById('communitySection').classList.add('unlocked');
        document.getElementById('communitySection').style.display = 'block';

        document.getElementById('cinemaSection').classList.add('unlocked');
        document.getElementById('cinemaSection').style.display = 'block';

        document.getElementById('netDiagSection').classList.add('unlocked');
        document.getElementById('netDiagSection').style.display = 'block';

        document.getElementById('logSection').classList.add('unlocked');
        document.getElementById('logSection').style.display = 'block';

        console.log('[解锁成功] 所有板块已显示');

        // 本地访问显示改路径按钮
        if (isLocalhost) {
            document.getElementById('changeDirBtn').style.display = 'inline-block';
        }
        // 自动加入聊天
        doJoinChat();
    }

    // 解锁功能区密码验证
    async function unlockWithPassword() {
        const pwd = document.getElementById('unlockPwdInput').value;
        const errorEl = document.getElementById('unlockError');

        if (!pwd) {
            errorEl.textContent = '请输入密码';
            return;
        }

        try {
            const r = await fetch('/transfer/verify', {
                method: 'POST',
                headers: {'Content-Type': 'application/x-www-form-urlencoded'},
                body: `password=${encodeURIComponent(pwd)}`
            });
            const d = await r.json();
            if (d.ok) {
                verified = true;
                document.getElementById('pwdInput').value = pwd;  // 保存密码供其他功能使用
                unlockSections();
                showToast('功能已解锁');
            } else {
                errorEl.textContent = d.msg || '密码错误';
            }
        } catch(e) {
            errorEl.textContent = '验证失败';
        }
    }

    function executePending() {
        if (!pendingAction) return;
        const action = pendingAction;
        switch (action.type) {
            case 'upload': doUpload(); break;
            case 'download': doDownload(); break;
            case 'delete': doDelete(); break;
            case 'setDir': doSetUploadDir(); break;
            case 'removeBlacklist': doRemoveBlacklist(); break;
        }
    }

    // 聊天
    function joinChat() {
        if (!verified) {
            showToast('需要密码验证才能修改路径', 'warning');
            showPwdModal();
            pendingAction = { type: 'chat' };
        } else {
            doJoinChat();
        }
    }

    let chatPingInterval = null;  // 聊天心跳定时器
    let _chatPingSent = 0;        // 【20260917】RTT 测量：发出时刻

    function doJoinChat() {
        const ci = document.getElementById('chatInput');
        if (ws && (ws.readyState === 0 || ws.readyState === 1)) {
            if (ci) ci.style.display = 'flex';
            return;
        }

        // 如果已有旧连接，先摘掉回调再关，避免旧连接的 onclose 晚到把新连接刚恢复的发送区又藏掉
        if (ws) {
            var oldSock = ws;
            ws = null;
            try { oldSock.onclose = null; oldSock.onmessage = null; oldSock.onopen = null; oldSock.close(); } catch (e) {}
        }

        // 清除旧的定时器
        if (chatPingInterval) {
            clearInterval(chatPingInterval);
            chatPingInterval = null;
        }

        // 重连前清空旧聊天，服务端会重放历史，避免重复追加
        var _cmReset = document.getElementById('chatMsgs');
        if (_cmReset) _cmReset.innerHTML = '';

        const sock = new WebSocket(`${location.protocol === 'https:' ? 'wss:' : 'ws:'}//${location.host}/transfer/ws`);
        ws = sock;
        sock._jmAuthSent = false;
        sock._jmJoined = false;

        sock.onopen = () => {
            if (ws !== sock) return;
            // 【20261217】不再连上就自动发登录 JSON：服务端 ws_trusted 已按设备令牌放行，
            // 旧逻辑发出的空密码会被当失败密码尝试，几次重连就触发自动封禁。
            _chatLastPong = Date.now();
            if (ci) ci.style.display = 'flex';
        };

        sock.onmessage = e => {
            if (ws !== sock) return;
            try {
                const d = JSON.parse(e.data);
                if (d.type === 'error') {
                    showToast(d.msg);
                    try { sock.close(); } catch (e1) {}
                    return;
                }
                if (d.type === 'need_password') {
                    // 旧协议兼容：只在确实保存过密码时自动提交一次，绝不发送空密码刷失败次数
                    const savedPwd = sessionStorage.getItem('jm_pwd');
                    if (savedPwd && !sock._jmAuthSent) {
                        sock._jmAuthSent = true;
                        sock.send(JSON.stringify({password: savedPwd}));
                    } else {
                        sock._jmAuthSent = true;
                        if (!isLocalhost) {
                            verified = false;
                            showGlobalLock('请输入访问密码');
                        }
                        try { sock.close(); } catch (e1) {}
                    }
                    return;
                }
                if (d.type === 'blacklisted') {
                    var _bmod = document.getElementById('blacklistedModal');
                    if (_bmod) _bmod.style.display = 'flex';
                    try { sock.close(); } catch (e1) {}
                    return;
                }
                if (d.type === 'system' || d.type === 'chat') {
                    addChatMsg(d);
                    if (d.type === 'chat' && d.live) jmChatAlert('msg');
                }
                if (d.type === 'system' && !sock._jmJoined) {
                    sock._jmJoined = true;
                    _chatLastPong = Date.now();
                    if (ci) ci.style.display = 'flex';
                    if (pendingChat && sock.readyState === 1) {
                        try { sock.send('chat:' + pendingChat); } catch (e1) {}
                        const inp = document.getElementById('msgInput');
                        if (inp) inp.value = '';
                        pendingChat = '';
                    }
                }
                if (d.type === 'pong') {
                    _chatLastPong = Date.now();
                    // 【20260917 JMINNO】客户端 RTT：now - 发出时刻，不受两端时钟差影响；回报服务端供在线列表显示
                    if (_chatPingSent) {
                        var rtt = Date.now() - _chatPingSent;
                        _chatPingSent = 0;
                        if (rtt >= 0 && rtt <= 60000 && sock.readyState === 1) {
                            try { sock.send('rtt:' + rtt); } catch (e2) {}
                        }
                    }
                    // 【20261219 降耗】在线列表改为事件驱动为主，pong 最多 15 秒补刷一次，不再每 3 秒三连 GET
                    if (!document.hidden && Date.now() - (window._lastOnlineAt || 0) > 15000) loadOnline();
                }
                if (d.type === 'blacklist_update') {
                    const ips = d.ips || [];
                    const autoIps = (d.auto_ips || []).map(function (x) { return x && x.ip; }).filter(Boolean);
                    const allBl = ips.concat(autoIps);
                    var selfRaw = String(myIP || '');
                    var selfPretty = window.prettyIp ? window.prettyIp(selfRaw) : selfRaw;
                    var selfHit = selfRaw && allBl.some(function (x) {
                        x = String(x);
                        return x === selfRaw || x === selfPretty || (window.prettyIp && window.prettyIp(x) === selfPretty);
                    });
                    // 检查自己是否被拉黑（持久黑名单或临时自动封禁都算）
                    if (selfHit) {
                        // 显示封禁弹窗
                        document.getElementById('blacklistedModal').style.display = 'flex';
                        // 断开WebSocket
                        try { sock.close(); } catch (e1) {}
                        return;
                    }
                    // 更新黑名单显示；只有服主能看到名单和“移除”
                    renderBlacklistData(d);
                    showToast('黑名单已更新');
                }
                if (d.type === 'role_update') {
                    // 自己这台设备被提权/撤销：直接刷新，界面跟着变
                    if (d.uid && myUid && d.uid === myUid) {
                        location.reload();
                        return;
                    }
                    showToast('用户角色已更新');
                    loadOnline();
                }
            } catch(x) {}
        };

        sock.onclose = (evt) => {
            if (ws !== sock) return;
            ws = null;
            _chatLastPong = 0;
            // 【V82】同上: 鉴权类关闭不触发复活探针
            handleWsClosed(evt, 'chat');
            if (ci) ci.style.display = 'none';
            if (chatPingInterval) {
                clearInterval(chatPingInterval);
                chatPingInterval = null;
            }
        };

        if (ci) ci.style.display = 'flex';

        // 设置心跳定时器
        chatPingInterval = setInterval(() => {
            if (ws === sock && sock.readyState === 1) {
                _chatPingSent = Date.now();
                try { sock.send('ping:' + _chatPingSent); } catch (e1) {}
            }
        }, 3000);
    }

    function addChatMsg(d) {
        const div = document.createElement('div');
        div.className = 'msg' + (d.type === 'system' ? ' sys' : '');
        // 【20261213】未读红点：历史回放和自己发的消息不算
        if (!d.history && d.type !== 'system') {
            var _self = String(window.prettyIp ? window.prettyIp(myIP || '') : (myIP || '')).replace(/^::ffff:/, '');
            var _from = String(window.prettyIp ? window.prettyIp(d.ip || '') : (d.ip || '')).replace(/^::ffff:/, '');
            // myIP 还没拿到时无法判断是不是自己，按自己处理，避免刚开页就亮红点
            if (_self && _from !== _self) {
                if (_chatOpenVisible()) {
                    _chatUnread.msg = 0;
                    _chatUnreadSave();
                    _chatUnreadRender();
                } else {
                    chatUnreadAdd('msg');
                }
            }
        }
        const time = new Date(d.time * 1000).toLocaleTimeString();
        // 安全DOM注入 - 防御XSS
        if (d.type === 'system') {
            div.textContent = `[系统] ${d.msg} (${time})`; // 系统消息直接用textContent
        } else {
            var _role = d.role || (String(window.prettyIp(d.ip)) === '127.0.0.1' ? 'host' : 'guest');
            var _rm = { host: ['👑', '服主', '#f5c542'], admin: ['🛡', '管理员', '#60a5fa'], guest: ['👤', '访客', '#9ba3ad'], ai: ['🔑', 'AI', '#a78bfa'] };
            var _ri = _rm[_role] || _rm.guest;
            var roleSpan = document.createElement('span');
            roleSpan.className = 'msg-role ' + _role;
            roleSpan.textContent = _ri[0] + ' ' + _ri[1];
            roleSpan.style.cssText = 'font-size:10px;line-height:16px;padding:0 5px;border-radius:8px;' +
                'margin-right:4px;border:1px solid ' + _ri[2] + '66;color:' + _ri[2] + ';white-space:nowrap';
            const ipSpan = document.createElement('span');
            ipSpan.className = 'ip';
            ipSpan.textContent = window.prettyIp(d.ip); // 显示层美化 v4-mapped; 浏览器自动HTML实体转义
            const msgSpan = document.createElement('span');
            msgSpan.textContent = ': ' + d.msg;
            const timeSpan = document.createElement('span');
            timeSpan.style.cssText = 'color:#888;font-size:11px';
            timeSpan.textContent = ' ' + time;
            // 复制按钮 - 多层兼容处理
            const copyBtn = document.createElement('span');
            copyBtn.className = 'copy-btn';
            copyBtn.innerHTML = '⧉';
            copyBtn.title = '复制消息';
            copyBtn.onclick = function() {
                let success = false;
                // 方法1:现代 Clipboard API
                try {
                    if (navigator.clipboard && navigator.clipboard.writeText) {
                        navigator.clipboard.writeText(d.msg);
                        success = true;
                    }
                } catch(e) {}
                // 方法2:execCommand fallback
                if (!success) {
                    try {
                        const ta = document.createElement('textarea');
                        ta.value = d.msg;
                        ta.style.position = 'fixed';
                        ta.style.opacity = '0';
                        ta.style.left = '0';
                        ta.style.top = '0';
                        document.body.appendChild(ta);
                        ta.focus();
                        ta.select();
                        ta.setSelectionRange(0, 99999);
                        success = document.execCommand('copy');
                        document.body.removeChild(ta);
                    } catch(e) {}
                }
                // 显示结果
                if (success) {
                    copyBtn.innerHTML = '✓';
                    copyBtn.classList.add('copied');
                    setTimeout(() => {
                        copyBtn.innerHTML = '⧉';
                        copyBtn.classList.remove('copied');
                    }, 1500);
                } else {
                    alert('复制失败,请手动长按消息复制:\n' + d.msg);
                }
            };
            div.appendChild(roleSpan);
            div.appendChild(ipSpan);
            div.appendChild(msgSpan);
            div.appendChild(timeSpan);
            div.appendChild(copyBtn);
        }
        var _cm = document.getElementById('chatMsgs');
        _cm.appendChild(div);
        if (_cm._jmNear !== false) _cm.scrollTop = _cm.scrollHeight;
    }

    // 调试/测试入口
    window.jmAddChatMsg = addChatMsg;

    // 处理聊天键盘事件
    function handleMsgKey(e) {
        // 手机端:Enter直接发送
        if (e.key === 'Enter' && !e.shiftKey && !e.ctrlKey && !e.metaKey) {
            const isMobile = /Android|webOS|iPhone|iPad|iPod|BlackBerry|IEMobile|Opera Mini/i.test(navigator.userAgent);
            if (isMobile) {
                e.preventDefault();
                sendMsg();
                return;
            }
        }
        // PC端:Ctrl+Enter发送,普通Enter换行
        if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
            e.preventDefault();
            sendMsg();
        }
    }

    // 插入换行符(手机用)
    function insertNewline() {
        const input = document.getElementById('msgInput');
        const start = input.selectionStart;
        const end = input.selectionEnd;
        input.value = input.value.substring(0, start) + '\n' + input.value.substring(end);
        input.selectionStart = input.selectionEnd = start + 1;
        input.focus();
    }

    function sendMsg() {
        const msg = document.getElementById('msgInput').value.trim();
        if (!msg) return;
        if (ws && ws.readyState === 1) {
            ws.send('chat:' + msg);
            document.getElementById('msgInput').value = '';
        } else {
            pendingChat = msg;
            if (window.__jmJoinChat) window.__jmJoinChat();
            showToast('正在重连聊天，连上后自动发送');
        }
    }

    function closePlayer() {
        // 先停止所有媒体播放,释放网络连接
        const content = document.getElementById('playerContent');
        const videos = content.querySelectorAll('video');
        const audios = content.querySelectorAll('audio');

        videos.forEach(v => {
            v.pause();
            v.src = '';
            v.load();  // 停止下载
        });

        audios.forEach(a => {
            a.pause();
            a.src = '';
            a.load();  // 停止下载
        });

        // 然后清空内容
        document.getElementById('playerModal').classList.remove('show');
        content.innerHTML = '';
    }

    // ===== 远程影院 =====
    let cinemaWs = null;
    let cinemaRoom = null;
    let cinemaIsHost = false;
    let cinemaFile = null;
    let cinemaPeerCons = {};
    let cinemaDataChs = {};

    // 加载影院房间列表
    async function loadCinemaRooms() {
        try {
            const r = await fetch('/cinema/rooms', { cache: 'no-store' });
            const d = await r.json();
            const container = document.getElementById('cinemaRoomList');
            if (!container) return;
            container.innerHTML = '';

            if (!d.rooms || d.rooms.length === 0) {
                const empty = document.createElement('div');
                empty.className = 'rooms-empty';
                empty.textContent = '暂无影院房间';
                container.appendChild(empty);
                return;
            }
            d.rooms.forEach(function (room) {
                const row = document.createElement('div');
                row.className = 'cinema-room-row';
                row.style.cssText = 'background:#12161b;border-radius:6px;padding:10px;margin-bottom:8px;cursor:pointer;display:flex;justify-content:space-between;align-items:center;gap:10px';
                const left = document.createElement('div');
                left.style.minWidth = '0';
                const nameEl = document.createElement('div');
                nameEl.style.cssText = 'font-weight:600;color:#d7dbe0;word-break:break-all';
                nameEl.textContent = room.name || '房间';
                const subEl = document.createElement('div');
                subEl.style.cssText = 'font-size:11px;color:#888';
                subEl.textContent = (room.mine ? '我的房间 · ' : '') + (room.has_video ? '播放中' : '等待视频');
                left.appendChild(nameEl);
                left.appendChild(subEl);
                const right = document.createElement('div');
                right.style.cssText = 'font-size:12px;color:#888;flex-shrink:0';
                const icon = document.createElement('i');
                icon.className = 'fas fa-users';
                right.appendChild(icon);
                right.appendChild(document.createTextNode(' ' + (room.viewers || 0)));
                row.appendChild(left);
                row.appendChild(right);
                row.addEventListener('click', function () {
                    joinCinemaByName(room.name, !!room.mine, !!room.server_files_allowed);
                });
                container.appendChild(row);
            });
        } catch(e) {
            console.error('加载影院房间失败', e);
        }
    }

    // 进入影院
    function toggleCinema() {
        const section = document.getElementById('cinemaSection');
        if (!section) return;

        const isExpanded = section.dataset.expanded === 'true';
        if (isExpanded) {
            // 收起 = 离开影院：如果在房间里，先结束房间再还原卡片
            if (cinemaRoom || cinemaWs) {
                const wasHost = cinemaIsHost;
                const closingRoom = cinemaRoom;
                if (wasHost && closingRoom) {
                    try { fetch('/cinema/close', { method: 'POST' }).catch(function () {}); } catch (e) {}
                }
                closeCinemaPlayer();
            }
            stopCinemaRequestPolling();
            stopCinemaApprovalPolling();
            section.classList.remove('cinema-expanded');
            var bd = document.getElementById('cinemaBackdrop');
            if (bd) bd.remove();
            section.style.position = '';
            section.style.zIndex = '';
            section.style.background = '';
            section.innerHTML = section.dataset.original;
            document.body.style.overflow = '';
            delete section.dataset.expanded;
            delete section.dataset.original;
        } else {
            // 展开为悬浮窗；先收起聊天展开态，避免两套全屏层叠在一起
            const chatExpandedEl = document.getElementById('communitySection');
            if (chatExpandedEl && chatExpandedEl.classList.contains('chat-expanded') && typeof window.toggleChatExpand === 'function') {
                window.toggleChatExpand();
            }
            section.dataset.original = section.innerHTML;
            section.dataset.expanded = 'true';
            section.classList.add('cinema-expanded');
            if (!document.getElementById('cinemaBackdrop')) {
                var cb = document.createElement('div');
                cb.id = 'cinemaBackdrop';
                cb.className = 'cinema-backdrop';
                cb.addEventListener('click', function () { window.toggleCinema(); });
                document.body.appendChild(cb);
            }
            section.style.position = 'fixed';
            section.style.top = '0';
            section.style.left = '0';
            section.style.right = '0';
            section.style.bottom = '0';
            section.style.zIndex = '281';
            section.style.background = '';
            section.style.overflow = 'hidden';
            document.body.style.overflow = 'hidden';

            section.innerHTML = `
                <div class="cinema-fullscreen">
                    <!-- 头部 -->
                    <div class="cinema-header-bar">
                        <div class="cinema-logo"><i class="fas fa-film"></i> P2P影院</div>
                        <button class="cinema-close-btn" onclick="toggleCinema()"><i class="fas fa-times"></i></button>
                    </div>

                    <!-- 大厅内容 -->
                    <div id="cinemaLobby" class="cinema-lobby">
                        <div class="lobby-card">
                            <div class="lobby-header">
                                <i class="fas fa-door-open"></i>
                                <h2>选择影院房间</h2>
                            </div>

                            <!-- 创建房间 / 申请开播 -->
                            <div class="create-room-section">
                                <input type="text" id="cinemaRoomNameInput" class="room-input" placeholder="输入房间名创建影院..." maxlength="40" onkeypress="if(event.key==='Enter')createCinemaRoom()">
                                <button class="create-room-btn" onclick="createCinemaRoom()">
                                    <i class="fas fa-plus"></i> <span id="cinemaCreateBtnLabel">创建房间</span>
                                </button>
                            </div>

                            <!-- 访客申请状态 -->
                            <div id="cinemaRequestBox" class="cinema-notice" style="display:none"></div>

                            <!-- 服主/管理员审批区 -->
                            <div id="cinemaApprovalBox" class="cinema-approval" style="display:none">
                                <div class="cinema-approval-title"><i class="fas fa-user-check"></i> 访客开播申请</div>
                                <div id="cinemaApprovalList"></div>
                            </div>

                            <!-- 房间列表 -->
                            <div class="rooms-section">
                                <div class="rooms-title">
                                    <span><i class="fas fa-list"></i> 当前房间</span>
                                    <button class="refresh-btn" onclick="loadCinemaRooms()"><i class="fas fa-sync-alt"></i></button>
                                </div>
                                <div class="rooms-grid" id="cinemaRoomList">
                                    <div class="rooms-empty">暂无房间,创建一个开始观影</div>
                                </div>
                            </div>
                        </div>
                    </div>

                    <!-- 播放器 -->
                    <div id="cinemaPlayer" class="cinema-player" style="display:none">
                        <div class="player-header">
                            <div class="room-name">房间</div>
                            <div class="viewer-count"><i class="fas fa-users"></i> <span id="cinemaViewers">0</span> 人</div>
                        </div>
                        <!-- 服务器文件浏览器(服主/管理员可见) -->
                        <div id="serverFileBrowser" style="background:#12161b;padding:15px;margin:10px;border-radius:8px">
                            <div style="color:#d7dbe0;font-weight:600;margin-bottom:10px"><i class="fas fa-folder-open"></i> 选择服务器视频</div>
                            <!-- 常用目录快捷入口 -->
                            <div style="margin-bottom:10px;display:flex;gap:8px;flex-wrap:wrap">
                                <button class="btn-quick-dir" onclick="loadServerPath('')" style="background:#1f262e;color:#888;padding:6px 12px;border-radius:4px;border:none;cursor:pointer">根目录</button>
                            </div>
                            <div id="currentPathDisplay" style="color:#888;margin-bottom:10px">【根目录】</div>
                            <ul id="fileListContainer" style="list-style:none;padding:0;max-height:300px;overflow-y:auto"></ul>
                        </div>
                        <!-- 本机视频上传开播(访客房主/服主都可使用) -->
                        <div id="guestUploadPanel" style="display:none;background:#12161b;padding:15px;margin:10px;border-radius:8px">
                            <div style="color:#d7dbe0;font-weight:600;margin-bottom:10px"><i class="fas fa-upload"></i> 选择本机视频开播</div>
                            <div style="font-size:12px;color:#888;margin-bottom:10px">视频会先上传到服务器，再由服务器转播给房间里的观众（单个文件最大 2GB，建议 H.264/AAC 编码的 MP4）。</div>
                            <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap">
                                <button id="guestUploadBtn" onclick="selectGuestVideo()" style="background:#1f262e;color:#f3f4f6;padding:10px 16px;border-radius:6px;border:none;cursor:pointer"><i class="fas fa-folder-open"></i> 选择视频并开播</button>
                                <span id="guestUploadStatus" style="color:#9ba3ad;font-size:12px"></span>
                            </div>
                            <div id="guestUploadProgressWrap" style="display:none;margin-top:10px;height:6px;background:#1f262e;border-radius:3px;overflow:hidden"><div id="guestUploadProgress" style="height:100%;width:0%;background:linear-gradient(90deg,#a78bfa,#6d8cff);transition:width .2s"></div></div>
                        </div>
                        <div class="video-container">
                            <video id="cinemaVideo" controls></video>
                            <div id="cinemaPlaceholder" class="placeholder">等待房主开播...</div>
                        </div>
                    </div>
                </div>
            `;
            loadCinemaRooms();
            refreshCinemaLobbyRole();
        }
        // 渲染解锁界面功能列表
        renderLockedFeatures();
    }

    // ===== 影院开播审批与角色辅助 =====
    let cinemaRequestTimer = null;
    let cinemaApprovalTimer = null;
    let cinemaPendingReq = null;
    let cinemaServerFiles = false;

    function cinemaIsStaff() {
        if (document.body.classList.contains('jm-role-host') ||
            document.body.classList.contains('jm-role-admin')) return true;
        return myRole === 'host' || myRole === 'admin';
    }

    function stopCinemaRequestPolling() {
        if (cinemaRequestTimer) {
            clearInterval(cinemaRequestTimer);
            cinemaRequestTimer = null;
        }
    }

    function stopCinemaApprovalPolling() {
        if (cinemaApprovalTimer) {
            clearInterval(cinemaApprovalTimer);
            cinemaApprovalTimer = null;
        }
    }

    function showCinemaRequestBox(text, showCancel) {
        const box = document.getElementById('cinemaRequestBox');
        if (!box) return;
        box.innerHTML = '';
        const span = document.createElement('span');
        span.textContent = text;
        box.appendChild(span);
        if (showCancel) {
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'cinema-request-cancel';
            btn.textContent = '取消申请';
            btn.addEventListener('click', cancelCinemaRequest);
            box.appendChild(btn);
        }
        box.style.display = 'flex';
    }

    function hideCinemaRequestBox() {
        const box = document.getElementById('cinemaRequestBox');
        if (box) {
            box.style.display = 'none';
            box.innerHTML = '';
        }
    }

    function refreshCinemaLobbyRole() {
        const staff = cinemaIsStaff();
        const input = document.getElementById('cinemaRoomNameInput');
        if (input) input.placeholder = staff ? '输入房间名创建影院...' : '输入房间名申请开播...';
        const label = document.getElementById('cinemaCreateBtnLabel');
        if (label) label.textContent = staff ? '创建房间' : '申请开播';
        const box = document.getElementById('cinemaApprovalBox');
        if (box) {
            if (staff) {
                box.style.display = 'block';
                loadCinemaRequests();
                stopCinemaApprovalPolling();
                cinemaApprovalTimer = setInterval(function () {
                    if (!document.getElementById('cinemaApprovalBox')) return;
                    loadCinemaRequests();
                }, 4000);
            } else {
                box.style.display = 'none';
                stopCinemaApprovalPolling();
            }
        }
        if (staff) {
            stopCinemaRequestPolling();
            hideCinemaRequestBox();
            return;
        }
        stopCinemaApprovalPolling();
        stopCinemaRequestPolling();
        var saved = null;
        try { saved = JSON.parse(localStorage.getItem('jm_cinema_pending') || 'null'); } catch (e) { saved = null; }
        if (saved && saved.id && saved.room_name) {
            cinemaPendingReq = saved;
            showCinemaRequestBox('已提交开播申请（' + saved.room_name + '），等待管理员或服主同意', true);
            startCinemaRequestPolling(saved.id);
        } else {
            cinemaPendingReq = null;
        }
    }

    function startCinemaRequestPolling(id) {
        stopCinemaRequestPolling();
        let busy = false;
        const tick = async function () {
            if (busy || !id) return;
            if (!document.getElementById('cinemaLobby')) return;
            busy = true;
            try {
                const r = await fetch('/cinema/room_request_status?id=' + encodeURIComponent(id), { cache: 'no-store' });
                const d = await r.json().catch(function () { return {}; });
                if (r.status === 404 || !d.ok) {
                    stopCinemaRequestPolling();
                    cinemaPendingReq = null;
                    try { localStorage.removeItem('jm_cinema_pending'); } catch (e) {}
                    showCinemaRequestBox((d.msg || '申请已失效') + '，可以重新提交申请', false);
                    return;
                }
                if (d.status === 'pending') return;
                stopCinemaRequestPolling();
                try { localStorage.removeItem('jm_cinema_pending'); } catch (e) {}
                cinemaPendingReq = null;
                if (d.status === 'approved') {
                    hideCinemaRequestBox();
                    cinemaRoom = d.room_name;
                    cinemaIsHost = true;
                    cinemaServerFiles = !!d.server_files_allowed;
                    showToast('开播申请已通过，正在进入房间');
                    connectCinema(d.room_name);
                } else {
                    const reason = d.reason || (d.status === 'expired' ? '申请已超时，请重新提交' : '申请未通过');
                    showCinemaRequestBox(reason + '，可以重新提交申请', false);
                    showToast(reason);
                    loadCinemaRooms();
                }
            } catch (e) {
                // 网络抖动时下一轮再试
            } finally {
                busy = false;
            }
        };
        tick();
        cinemaRequestTimer = setInterval(tick, 1500);
    }

    async function cancelCinemaRequest() {
        const req = cinemaPendingReq;
        if (req && req.id) {
            try {
                await fetch('/cinema/room_request_cancel', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ id: req.id })
                });
            } catch (e) {}
        }
        stopCinemaRequestPolling();
        cinemaPendingReq = null;
        try { localStorage.removeItem('jm_cinema_pending'); } catch (e) {}
        hideCinemaRequestBox();
        showToast('已取消开播申请');
    }

    function renderCinemaRequests(reqs) {
        const list = document.getElementById('cinemaApprovalList');
        if (!list) return;
        list.innerHTML = '';
        if (!reqs || !reqs.length) {
            const empty = document.createElement('div');
            empty.className = 'cinema-approval-empty';
            empty.textContent = '暂无待审批的开播申请';
            list.appendChild(empty);
            return;
        }
        reqs.forEach(function (req) {
            const row = document.createElement('div');
            row.className = 'cinema-approval-item';
            const info = document.createElement('div');
            info.className = 'cinema-approval-info';
            const name = document.createElement('div');
            name.className = 'cinema-approval-room';
            name.textContent = req.room_name || '未命名房间';
            const meta = document.createElement('div');
            meta.className = 'cinema-approval-meta';
            meta.textContent = (req.ip || '') + (req.created_at ? ' · ' + new Date(req.created_at * 1000).toLocaleTimeString() : '');
            info.appendChild(name);
            info.appendChild(meta);
            const actions = document.createElement('div');
            actions.className = 'cinema-approval-actions';
            const okBtn = document.createElement('button');
            okBtn.type = 'button';
            okBtn.className = 'cinema-approve-btn';
            okBtn.textContent = '同意';
            okBtn.addEventListener('click', function () { decideCinemaRequest(req.id, true, okBtn); });
            const noBtn = document.createElement('button');
            noBtn.type = 'button';
            noBtn.className = 'cinema-reject-btn';
            noBtn.textContent = '拒绝';
            noBtn.addEventListener('click', function () { decideCinemaRequest(req.id, false, noBtn); });
            actions.appendChild(okBtn);
            actions.appendChild(noBtn);
            row.appendChild(info);
            row.appendChild(actions);
            list.appendChild(row);
        });
    }

    async function loadCinemaRequests() {
        if (!cinemaIsStaff()) return;
        const list = document.getElementById('cinemaApprovalList');
        if (!list) return;
        try {
            const r = await fetch('/cinema/room_requests', { cache: 'no-store' });
            const d = await r.json().catch(function () { return {}; });
            if (!r.ok || !d.ok) {
                list.textContent = d.msg || '读取待审批申请失败';
                return;
            }
            renderCinemaRequests(d.requests || []);
        } catch (e) {
            list.textContent = '读取待审批申请失败';
        }
    }

    async function decideCinemaRequest(id, approve, btn) {
        if (btn) btn.disabled = true;
        try {
            const r = await fetch('/cinema/room_requests/' + (approve ? 'approve' : 'reject'), {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'X-JM-Panel': '1' },
                body: JSON.stringify({ id: id })
            });
            const d = await r.json().catch(function () { return {}; });
            if (d.ok) showToast(approve ? '已同意开播申请' : '已拒绝开播申请');
            else showToast(d.msg || '操作失败');
        } catch (e) {
            showToast('操作失败');
        }
        loadCinemaRequests();
        loadCinemaRooms();
    }

    // 创建影院房间（访客提交开播申请，等管理员或服主同意后再建房）
    async function createCinemaRoom() {
        const roomName = document.getElementById('cinemaRoomNameInput')?.value?.trim();
        if (!roomName) { showToast('请输入房间名'); return; }
        if (roomName.length > 40) { showToast('房间名最长 40 个字'); return; }

        try {
            const r = await fetch(`/cinema/create?room_name=${encodeURIComponent(roomName)}&host_ipv6=${encodeURIComponent(myIPv6 || '')}`, {method:'POST'});
            const d = await r.json();
            if (d.ok && d.pending) {
                cinemaPendingReq = { id: d.request_id, room_name: d.room_name || roomName };
                try { localStorage.setItem('jm_cinema_pending', JSON.stringify(cinemaPendingReq)); } catch(e) {}
                showCinemaRequestBox((d.msg || '已提交开播申请，等待管理员或服主同意') + '（' + cinemaPendingReq.room_name + '）', true);
                showToast('已提交开播申请，等待同意');
                startCinemaRequestPolling(d.request_id);
                return;
            }
            if (d.ok) {
                stopCinemaRequestPolling();
                cinemaPendingReq = null;
                try { localStorage.removeItem('jm_cinema_pending'); } catch(e) {}
                hideCinemaRequestBox();
                cinemaRoom = d.room_name;
                cinemaIsHost = true;
                cinemaServerFiles = d.server_files_allowed !== false;
                showToast(`房间已创建: ${cinemaRoom}`);
                connectCinema(cinemaRoom);
            } else {
                showToast(d.msg || '创建失败');
            }
        } catch(e) { showToast('创建失败'); }
    }

    // 加入影院
    function joinCinemaByName(name, isMine, serverFilesAllowed) {
        cinemaRoom = name;
        cinemaIsHost = !!isMine;
        cinemaServerFiles = !!serverFilesAllowed;
        connectCinema(name);
    }

    // 房主/观众可见面板显隐
    function updateCinemaHostPanels() {
        const fileBrowser = document.getElementById('serverFileBrowser');
        const uploadPanel = document.getElementById('guestUploadPanel');
        if (fileBrowser) fileBrowser.style.display = (cinemaIsHost && cinemaServerFiles) ? 'block' : 'none';
        if (uploadPanel) uploadPanel.style.display = cinemaIsHost ? 'block' : 'none';
    }

    // 连接影院WebSocket
    function connectCinema(name) {
        // 先摘掉旧连接的回调再关，避免旧房间收尾打断新连接
        if (cinemaWs) {
            const oldSock = cinemaWs;
            cinemaWs = null;
            oldSock.onopen = null;
            oldSock.onmessage = null;
            oldSock.onclose = null;
            try { oldSock.close(); } catch (e) {}
        }
        const sock = new WebSocket(`${location.protocol === 'https:' ? 'wss:' : 'ws:'}//${location.host}/cinema/room/${encodeURIComponent(name)}`);
        cinemaWs = sock;
        sock.binaryType = 'arraybuffer';  // 接收二进制数据

        // MediaSource播放器变量
        let cinemaMediaSource = null;
        let cinemaSourceBuffer = null;
        let cinemaChunkQueue = [];
        let cinemaTimeHooked = false;

        function cinemaDrainChunks() {
            if (!cinemaSourceBuffer || cinemaSourceBuffer.updating) return;
            if (!cinemaMediaSource || cinemaMediaSource.readyState !== 'open') return;
            if (!cinemaChunkQueue.length) return;
            try {
                cinemaSourceBuffer.appendBuffer(cinemaChunkQueue.shift());
            } catch (err) {
                console.warn('appendBuffer失败', err);
            }
        }

        sock.onopen = async () => {
            if (cinemaWs !== sock) return;
            // 播放走服务器中转，不再要求访客访问 /transfer/net 或 IPv6
            sock.send(JSON.stringify({type:'init', ipv6:myIPv6 || ''}));

            // 切换界面:隐藏大厅,显示播放器
            const lobby = document.getElementById('cinemaLobby');
            const player = document.getElementById('cinemaPlayer');
            if (lobby) lobby.style.display = 'none';
            if (player) player.style.display = 'block';

            // 房主/观众 UI 差异
            updateCinemaHostPanels();
            if (cinemaIsHost && cinemaServerFiles) {
                loadServerPath('');  // 加载根目录(盘符列表)
            }

            // 更新网络信息
            const ipv4El = document.getElementById('cinemaIPv4');
            const ipv6El = document.getElementById('cinemaIPv6');
            if (ipv4El) ipv4El.textContent = myIPv4 || '-';
            if (ipv6El) ipv6El.textContent = myIPv6 || '-';

            // 更新房间信息显示
            const roomNameEl = document.querySelector('.cinema-player .room-name');
            if (roomNameEl) roomNameEl.textContent = cinemaRoom || '房间';
        };
        sock.onmessage = (e) => {
            if (cinemaWs !== sock) return;
            // 处理二进制数据(chunk)
            if (e.data instanceof ArrayBuffer) {
                cinemaChunkQueue.push(e.data);
                cinemaDrainChunks();
                return;
            }

            let msg;
            try { msg = JSON.parse(e.data); } catch (err) { return; }

            // 初始化段消息 → 创建MediaSource
            if (msg.type === 'init_segment') {
                const video = document.getElementById('cinemaVideo');
                cinemaSourceBuffer = null;
                cinemaChunkQueue = [];
                if (window._jmCinemaObjUrl) {
                    try { URL.revokeObjectURL(window._jmCinemaObjUrl); } catch (err) {}
                }

                // 创建MediaSource
                cinemaMediaSource = new MediaSource();
                window._jmCinemaObjUrl = URL.createObjectURL(cinemaMediaSource);
                video.src = window._jmCinemaObjUrl;
                video.style.display = 'block';
                const ph = document.getElementById('cinemaPlaceholder');
                if (ph) ph.style.display = 'none';

                cinemaMediaSource.addEventListener('sourceopen', function () {
                    const mimeCandidates = [
                        'video/mp4; codecs="avc1.64001f, mp4a.40.2"',
                        'video/mp4; codecs="avc1.4d401f, mp4a.40.2"',
                        'video/mp4; codecs="avc1.42E01E, mp4a.40.2"',
                        'video/mp4; codecs="avc1.64001f"',
                        'video/mp4'
                    ];
                    let lastErr = null;
                    for (let i = 0; i < mimeCandidates.length; i++) {
                        try {
                            if (window.MediaSource && MediaSource.isTypeSupported && !MediaSource.isTypeSupported(mimeCandidates[i])) continue;
                            cinemaSourceBuffer = cinemaMediaSource.addSourceBuffer(mimeCandidates[i]);
                            break;
                        } catch (err) {
                            lastErr = err;
                            cinemaSourceBuffer = null;
                        }
                    }
                    if (!cinemaSourceBuffer) {
                        console.warn('创建SourceBuffer失败', lastErr);
                        showToast('浏览器不支持这个视频的编码，请换 H.264/AAC 的 MP4');
                        addCinemaLog('视频编码不受浏览器支持');
                        return;
                    }
                    try { cinemaSourceBuffer.mode = 'sequence'; } catch (err) {}
                    cinemaSourceBuffer.addEventListener('updateend', cinemaDrainChunks);

                    if (!cinemaTimeHooked) {
                        cinemaTimeHooked = true;
                        // 内存回收:播放60秒后清理已播过的数据
                        video.addEventListener('timeupdate', () => {
                            const currentTime = video.currentTime;
                            if (currentTime > 60 && cinemaSourceBuffer && !cinemaSourceBuffer.updating) {
                                try {
                                    cinemaSourceBuffer.remove(0, currentTime - 30);
                                } catch (err) {
                                    // 忽略状态机错误
                                }
                            }
                        });
                    }

                    showToast('开始接收视频流...');
                    cinemaDrainChunks();
                    try { video.play().catch(function () {}); } catch (err) {}
                });
                return;
            }

            if (msg.type === 'joined') {
                if (msg.is_host === false && cinemaIsHost) {
                    cinemaIsHost = false;
                    cinemaServerFiles = false;
                    updateCinemaHostPanels();
                    showToast('未以房主身份进入房间');
                }
                const countEl = document.getElementById('cinemaViewers');
                if (countEl && msg.viewer_count != null) countEl.textContent = msg.viewer_count;
                if (msg.play_state) syncCinemaPlay(msg.play_state);
            }
            else if (msg.type === 'play_sync') syncCinemaPlay(msg);
            else if (msg.type === 'video_info') {
                // 观众收到视频信息
                const ph = document.getElementById('cinemaPlaceholder');
                if (ph) {
                    const nm = String(msg.name || '视频');
                    const sz = Number(msg.size) || 0;
                    const du = Number(msg.duration) || 0;
                    ph.innerHTML = `
                        <div style="text-align:center">
                            <div style="font-size:16px;margin-bottom:8px">${escapeHtml(nm)}</div>
                            <div style="font-size:12px;color:#888">${(sz/1024/1024).toFixed(1)} MB · ${formatCinemaTime(du)}</div>
                            <div style="font-size:11px;color:#888;margin-top:8px">等待视频流...</div>
                        </div>
                    `;
                }
            }
            else if (msg.type === 'viewer_count') {
                // 更新观众数量
                const el = document.getElementById('cinemaViewers');
                if (el) el.textContent = msg.count;
            }
            else if (msg.type === 'viewer_joined') {
                // 观众加入成功
                const el = document.getElementById('cinemaViewers');
                if (el && msg.viewer_count) el.textContent = msg.viewer_count;
                // 如果有播放状态,同步
                if (msg.play_state) {
                    syncCinemaPlay(msg.play_state);
                }
            }
            else if (msg.type === 'remux_started') {
                addCinemaLog('服务器已开始转播');
            }
            else if (msg.type === 'remux_finished') {
                addCinemaLog('视频播放结束');
                if (cinemaIsHost) {
                    const btn = document.getElementById('guestUploadBtn');
                    if (btn) btn.disabled = false;
                    const st = document.getElementById('guestUploadStatus');
                    if (st) st.textContent = '播放结束，可以再选一个视频';
                    const wrap = document.getElementById('guestUploadProgressWrap');
                    if (wrap) wrap.style.display = 'none';
                    updateCinemaHostPanels();
                    if (cinemaServerFiles) loadServerPath(currentBrowsePath || '');
                }
            }
            else if (msg.type === 'remux_stopped') {
                addCinemaLog('已停止转播');
            }
            else if (msg.type === 'remux_error') {
                const emsg = msg.msg || '视频无法播放';
                showToast(emsg);
                addCinemaLog('转播失败: ' + emsg);
                if (cinemaIsHost) {
                    const btn = document.getElementById('guestUploadBtn');
                    if (btn) btn.disabled = false;
                    const st = document.getElementById('guestUploadStatus');
                    if (st) st.textContent = '可以重新选择视频';
                    updateCinemaHostPanels();
                }
            }
            else if (msg.type === 'chat') {
                // 影院聊天消息
                addCinemaLog((msg.from || msg.sender || '观众') + ': ' + (msg.text || ''));
            }
            else if (msg.type === 'host_left') {
                showToast(msg.msg || '房主已断开');
                if (!cinemaIsHost) closeCinemaPlayer();
            }
            else if (msg.type === 'room_closed') { showToast(msg.msg); closeCinemaPlayer(); }
            else if (msg.type === 'error') showToast(msg.msg);
        };
        sock.onclose = (evt) => {
            if (cinemaWs !== sock) return;
            cinemaWs = null;
            if (handleWsClosed(evt, 'cinema')) showToast('连接断开');
        };
    }

    // 显示影院播放器
    function showCinemaPlayer() {
        // 创建全屏影院容器
        let cinemaContainer = document.getElementById('cinemaContainer');
        if (!cinemaContainer) {
            cinemaContainer = document.createElement('div');
            cinemaContainer.id = 'cinemaContainer';
            cinemaContainer.className = 'cinema-container';
            document.body.appendChild(cinemaContainer);
        }

        cinemaContainer.innerHTML = `
            <div class="cinema-header">
                <div class="cinema-title">
                    <i class="fas fa-film"></i> P2P影院
                </div>
                <button class="btn-action" onclick="closeCinemaUI()" style="background:rgba(255,255,255,0.1);color:#fff">
                    <i class="fas fa-times"></i> 关闭
                </button>
            </div>

            <!-- 大厅界面(选择房间) -->
            <div class="cinema-lobby" id="cinemaLobby">
                <div class="cinema-lobby-content">
                    <div class="lobby-title">
                        <i class="fas fa-door-open"></i>
                        <h2>选择影院房间</h2>
                        <p>创建新房间或加入现有房间</p>
                    </div>

                    <!-- 创建房间 -->
                    <div class="lobby-create">
                        <input type="text" id="newRoomName" placeholder="输入房间名创建影院..." onkeypress="if(event.key==='Enter')createCinemaRoom()">
                        <button class="btn-create" onclick="createCinemaRoom()">
                            <i class="fas fa-plus"></i> 创建房间
                        </button>
                    </div>

                    <!-- 房间列表 -->
                    <div class="lobby-rooms">
                        <div class="rooms-header">
                            <span><i class="fas fa-list"></i> 当前房间</span>
                            <button class="btn-refresh" onclick="loadCinemaRooms()">
                                <i class="fas fa-sync-alt"></i> 刷新
                            </button>
                        </div>
                        <div class="rooms-list" id="cinemaRoomList">
                            <div class="rooms-empty">暂无房间,创建一个开始观影</div>
                        </div>
                    </div>
                </div>
            </div>

            <!-- 播放界面(进入房间后) -->
            <div class="cinema-player" id="cinemaPlayer" style="display:none">
                <div class="cinema-main">
                    <!-- 左侧视频区 -->
                    <div class="cinema-video-section">
                        <div class="cinema-video-header">
                            <div class="room-info">
                                <span class="room-name">${cinemaRoom || '房间'}</span>
                                ${cinemaIsHost ? '<span class="host-badge">房主</span>' : '<span class="viewer-badge">观众</span>'}
                            </div>
                            <div class="video-actions">
                                ${cinemaIsHost ? '<button class="btn-select" onclick="selectCinemaVideo()"><i class="fas fa-folder-open"></i> 选择视频</button>' : ''}
                                <button class="btn-diagnostic" onclick="runCinemaDiagnostics()"><i class="fas fa-stethoscope"></i></button>
                                <button class="btn-leave" onclick="leaveCinemaRoom()"><i class="fas fa-sign-out-alt"></i> 离开</button>
                            </div>
                        </div>
                        <div class="cinema-video-wrapper">
                            <video id="cinemaVideo" controls></video>
                            <div class="video-stats">
                                <span><i class="fas fa-users"></i> <span id="cinemaViewers">1</span>人</span>
                                <span><i class="fas fa-signal"></i> <span id="cinemaBw">-</span></span>
                            </div>
                        </div>
                    </div>

                    <!-- 右侧面板 -->
                    <div class="cinema-sidebar">
                        <!-- 网络信息 -->
                        <div class="cinema-panel">
                            <div class="panel-title"><i class="fas fa-network-wired"></i> 网络状态</div>
                            <div class="net-status">
                                <div class="net-item"><span class="net-dot ipv4"></span> IPv4: <span id="cinemaIPv4">-</span></div>
                                <div class="net-item"><span class="net-dot ipv6"></span> IPv6: <span id="cinemaIPv6">-</span></div>
                            </div>
                        </div>

                        <!-- 实时聊天 -->
                        <div class="cinema-panel" style="flex:1">
                            <div class="panel-title"><i class="fas fa-comments"></i> 影院聊天</div>
                            <div class="chat-messages" id="cinemaChatMsgs"></div>
                            <div class="chat-input">
                                <input id="cinemaMsgInput" placeholder="发送消息..." onkeypress="if(event.key==='Enter')sendCinemaMsg()">
                                <button onclick="sendCinemaMsg()"><i class="fas fa-paper-plane"></i></button>
                            </div>
                        </div>

                        <!-- 操作日志 -->
                        <div class="cinema-panel">
                            <div class="panel-title"><i class="fas fa-history"></i> 操作日志</div>
                            <div class="log-list" id="cinemaLogList"></div>
                        </div>
                    </div>
                </div>

                <!-- 诊断面板 -->
                <div class="cinema-diagnostics" id="cinemaDiagnostics" style="display:none">
                    <div class="panel-title"><i class="fas fa-stethoscope"></i> 影院诊断</div>
                    <div id="diagnosticResults"></div>
                </div>
            </div>
        `;

        cinemaContainer.classList.add('active');
        loadCinemaRooms();
    }

    // 选择视频文件
    function selectCinemaVideo() {
        const input = document.createElement('input');
        input.type = 'file';
        input.accept = 'video/*';
        input.onchange = (e) => {
            if (e.target.files[0]) {
                cinemaFile = e.target.files[0];
                const video = document.getElementById('cinemaVideo');
                video.src = URL.createObjectURL(cinemaFile);
                video.style.display = 'block';
                addCinemaLog('已选择: ' + cinemaFile.name);

                // 广播视频信息
                if (cinemaWs && cinemaWs.readyState === 1) {
                    cinemaWs.send(JSON.stringify({
                        type: 'video_info',
                        name: cinemaFile.name,
                        size: cinemaFile.size,
                        duration: video.duration
                    }));
                }
            }
        };
        input.click();
    }

    // 关闭影院UI


    function closeCinemaUI() {
        const container = document.getElementById('cinemaContainer');
        if (container) container.classList.remove('active');
    }

    // 关闭影院播放器并回到大厅
    function closeCinemaPlayer() {
        const container = document.getElementById('cinemaContainer');
        if (container) container.classList.remove('active');

        stopCinemaApprovalPolling();
        stopCinemaRequestPolling();

        const sock = cinemaWs;
        cinemaWs = null;
        if (sock) {
            sock.onopen = null;
            sock.onmessage = null;
            sock.onclose = null;
            try { sock.close(); } catch (e) {}
        }

        const video = document.getElementById('cinemaVideo');
        if (video) {
            try { video.pause(); } catch (e) {}
            try { video.removeAttribute('src'); video.load(); } catch (e) {}
        }
        if (window._jmCinemaObjUrl) {
            try { URL.revokeObjectURL(window._jmCinemaObjUrl); } catch (e) {}
            window._jmCinemaObjUrl = null;
        }
        const ph = document.getElementById('cinemaPlaceholder');
        if (ph) { ph.style.display = ''; ph.textContent = '等待房主开播...'; }
        const st = document.getElementById('guestUploadStatus');
        if (st) st.textContent = '';
        const bar = document.getElementById('guestUploadProgress');
        if (bar) bar.style.width = '0%';
        const wrap = document.getElementById('guestUploadProgressWrap');
        if (wrap) wrap.style.display = 'none';
        const upBtn = document.getElementById('guestUploadBtn');
        if (upBtn) upBtn.disabled = false;

        cinemaRoom = null;
        cinemaIsHost = false;
        cinemaServerFiles = false;
        cinemaFile = null;

        const lobby = document.getElementById('cinemaLobby');
        const player = document.getElementById('cinemaPlayer');
        if (player) player.style.display = 'none';
        if (lobby) {
            lobby.style.display = '';
            refreshCinemaLobbyRole();
            loadCinemaRooms();
        }
    }

    // 离开影院房间
    async function leaveCinemaRoom() {
        const wasHost = cinemaIsHost;
        if (wasHost && cinemaRoom) {
            try { await fetch('/cinema/close', { method: 'POST' }); } catch (e) {}
        }
        closeCinemaPlayer();
    }

    // 关闭房间(仅房主)
    async function closeCinemaRoom() {
        if (!cinemaIsHost) { showToast('只有房主可以关闭房间'); return; }

        try {
            const r = await fetch('/cinema/close', {method:'POST'});
            const d = await r.json();
            if (d.ok) {
                showToast('房间已关闭');
                closeCinemaPlayer();
            } else {
                showToast(d.msg || '关闭失败');
            }
        } catch(e) {
            showToast('关闭失败');
        }
    }

    // 广播播放状态
    function broadcastCinemaPlay() {
        if (!cinemaWs || !cinemaIsHost) return;
        const video = document.getElementById('cinemaVideo');
        if (!video) return;
        cinemaWs.send(JSON.stringify({
            type: 'play_state',
            playing: !video.paused,
            current_time: video.currentTime,
            duration: video.duration
        }));
    }

    // 同步播放状态
    function syncCinemaPlay(state) {
        const video = document.getElementById('cinemaVideo');
        if (!video) return;
        if (cinemaIsHost) return;  // 房主不需要同步

        // 更新时间显示
        const timeEl = document.getElementById('cinemaTime');
        if (timeEl) {
            timeEl.textContent = formatCinemaTime(state.current_time || 0) + ' / ' + formatCinemaTime(state.duration || 0);
        }

        // 如果观众有视频源,同步播放
        if (video.src || video.srcObject) {
            if (Math.abs(video.currentTime - state.current_time) > 2) {
                video.currentTime = state.current_time;
            }
            if (state.playing && video.paused) {
                video.play().catch(()=>{});
            } else if (!state.playing && !video.paused) {
                video.pause();
            }
        }
    }

    // 初始化加载影院房间
    loadCinemaRooms();

    // 工具函数
    function fmtSize(b) {
        if (!b) return '0 B';
        const s = ['B', 'KB', 'MB', 'GB'];
        const i = Math.floor(Math.log(b) / Math.log(1024));
        return (b / Math.pow(1024, i)).toFixed(1) + ' ' + s[i];
    }

    function formatCinemaTime(s) {
        if (!s || isNaN(s)) return '0:00';
        const m = Math.floor(s / 60);
        const sec = Math.floor(s % 60);
        return `${m}:${sec.toString().padStart(2, '0')}`;
    }

    // 切换说明面板
    function toggleInfo(id) {
        const panel = document.getElementById(id + 'Info');
        if (panel) {
            panel.style.display = panel.style.display === 'none' ? 'block' : 'none';
        }
    }

    function showToast(msg) {
        const t = document.getElementById('toast');
        t.textContent = msg;
        t.classList.add('show');
        setTimeout(() => t.classList.remove('show'), 2000);
    }
    window.showToast = showToast;  // 【V68】批量Ping等全局函数需要

    function getIcon(ext) {
        const s = String(ext || '').toLowerCase();
        let key = s.indexOf('.') >= 0 ? s.split('.').pop() : s;
        if (/\.(tar\.gz|tar\.bz2|tar\.xz)$/.test(s)) key = 'tar';
        const icons = {
            mp4: 'fa-video', webm: 'fa-video', mov: 'fa-video', avi: 'fa-video', mkv: 'fa-video', m4v: 'fa-video', '3gp': 'fa-video',
            mp3: 'fa-music', wav: 'fa-music', ogg: 'fa-music', flac: 'fa-music', aac: 'fa-music', m4a: 'fa-music', wma: 'fa-music',
            jpg: 'fa-image', jpeg: 'fa-image', png: 'fa-image', gif: 'fa-image', bmp: 'fa-image', webp: 'fa-image', svg: 'fa-image',
            pdf: 'fa-file-pdf', doc: 'fa-file-word', docx: 'fa-file-word', xls: 'fa-file-excel',
            zip: 'fa-file-archive', rar: 'fa-file-archive', '7z': 'fa-file-archive',
            tar: 'fa-file-archive', tgz: 'fa-file-archive', gz: 'fa-file-archive', bz2: 'fa-file-archive', xz: 'fa-file-archive'
        };
        return icons[key] || 'fa-file';
    }

    function getIconClass(ext) {
        if (['mp4','webm','mov','avi','mkv'].includes(ext)) return 'video';
        if (['mp3','wav','flac','aac'].includes(ext)) return 'audio';
        if (['jpg','jpeg','png','gif','webp'].includes(ext)) return 'image';
        return 'other';
    }

    // ===== i18n国际化(使用i18n.js) =====
    // 页面加载时应用语言(调用i18n.js中的applyLang)
    document.addEventListener('DOMContentLoaded', applyLang);

    // ===== V77 网络开关面板常驻初始化 =====
    // 加载后立即拉取代理/TUN状态渲染,不再等检测到问题才显示
    document.addEventListener('DOMContentLoaded', function() {
        if (window.fetchProxyStatus) {
            window.fetchProxyStatus().then(function(status) {
                if (window.renderProxyPanel) window.renderProxyPanel(status, 'manual');
            }).catch(function() {});
        }
    });

    // ===== 影院诊断功能 =====
    async function runCinemaDiagnostics() {
        const results = document.getElementById('diagnosticResults');
        const panel = document.getElementById('cinemaDiagnostics');
        if (!panel) return;

        panel.style.display = 'block';
        results.innerHTML = '<div style="text-align:center;padding:20px;color:#888"><i class="fas fa-spinner fa-spin"></i> 正在诊断...</div>';

        const diagnostics = [];

        // 检测1: WebSocket连接
        if (cinemaWs && cinemaWs.readyState === 1) {
            diagnostics.push({status:'success', label:'WebSocket连接', detail:'已连接到服务器'});
        } else {
            diagnostics.push({status:'error', label:'WebSocket连接', detail:'未连接 (85%可能性)', suggestion:'检查launcher.py是否运行'});
        }

        // 检测2: IPv6地址
        if (myIPv6) {
            diagnostics.push({status:'success', label:'IPv6地址', detail:myIPv6});
        } else {
            diagnostics.push({status:'warning', label:'IPv6地址', detail:'未检测到IPv6 (60%可能性)', suggestion:'控制面板→网络→启用IPv6'});
        }

        // 检测3: MediaSource支持
        if (window.MediaSource) {
            diagnostics.push({status:'success', label:'MediaSource API', detail:'浏览器支持'});
        } else {
            diagnostics.push({status:'error', label:'MediaSource API', detail:'不支持 (45%可能性)', suggestion:'使用Chrome/Firefox最新版'});
        }

        // 检测4: 视频编解码器
        try {
            if (MediaSource.isTypeSupported('video/mp4; codecs="avc1.64001f, mp4a.40.2"')) {
                diagnostics.push({status:'success', label:'H.264/AAC编解码', detail:'支持'});
            } else {
                diagnostics.push({status:'warning', label:'H.264/AAC编解码', detail:'部分支持'});
            }
        } catch(e) {
            diagnostics.push({status:'warning', label:'H.264/AAC编解码', detail:'无法检测'});
        }

        // 检测5: 房主视频文件
        if (cinemaIsHost) {
            if (cinemaFile) {
                diagnostics.push({status:'success', label:'视频文件', detail:cinemaFile.name + ' (' + (cinemaFile.size/1024/1024).toFixed(1) + 'MB)'});
            } else {
                diagnostics.push({status:'warning', label:'视频文件', detail:'未选择视频'});
            }
        }

        // 检测6: 观众数量
        const viewerCount = document.getElementById('cinemaViewers')?.textContent || '1';
        diagnostics.push({status:'success', label:'当前观众', detail:viewerCount + '人'});

        // 渲染结果
        results.innerHTML = diagnostics.map(d => `
            <div class="diagnostic-item ${d.status}">
                <div class="diagnostic-icon">
                    <i class="fas fa-${d.status === 'success' ? 'check' : d.status === 'warning' ? 'exclamation-triangle' : 'times'}"></i>
                </div>
                <div class="diagnostic-text">
                    <div class="diagnostic-label">${d.label}</div>
                    <div class="diagnostic-detail">${d.detail}</div>
                    ${d.suggestion ? '<div style="color:#f3f4f6;font-size:10px;margin-top:2px">建议: ' + d.suggestion + '</div>' : ''}
                </div>
            </div>
        `).join('');

        // 添加到日志
        addCinemaLog('诊断完成,检测' + diagnostics.length + '项');
    }

    // 影院聊天
    function sendCinemaMsg() {
        const input = document.getElementById('cinemaMsgInput');
        const msg = input?.value?.trim();
        if (!msg || !cinemaWs || cinemaWs.readyState !== 1) return;

        cinemaWs.send(JSON.stringify({type:'chat', msg:msg}));
        input.value = '';
    }

    // 影院日志
    function addCinemaLog(text) {
        const logList = document.getElementById('cinemaLogList');
        if (!logList) return;

        const time = new Date().toLocaleTimeString();
        const logItem = document.createElement('div');
        logItem.style.cssText = 'padding:4px 0;border-bottom:1px solid #12161b';
        const timeEl = document.createElement('span');
        timeEl.style.color = '#888';
        timeEl.textContent = time;
        const textEl = document.createElement('span');
        textEl.style.color = '#aaa';
        textEl.textContent = String(text == null ? '' : text);
        logItem.appendChild(timeEl);
        logItem.appendChild(document.createTextNode(' '));
        logItem.appendChild(textEl);
        logList.appendChild(logItem);
        logList.scrollTop = logList.scrollHeight;
    }

    // ========== 服务器文件浏览器 - 文件浏览 ==========
    let currentBrowsePath = "";

    // 1. 请求后端拉取目录数据
    async function loadServerPath(path = "") {
        try {
            const resp = await fetch(`/cinema/browse?path=${encodeURIComponent(path)}`);
            const result = await resp.json();
            if (result.ok) {
                currentBrowsePath = path;
                const pathDisplay = document.getElementById('currentPathDisplay');
                if (pathDisplay) {
                    pathDisplay.innerText = path === "" ? "【根目录(盘符)】" : `当前路径: ${path}`;
                }
                renderFileList(result.data);
            } else {
                addCinemaLog("路径读取失败: " + result.msg);
            }
        } catch (e) {
            addCinemaLog("API请求失败: " + e.message);
        }
    }

    // 2. 渲染遥控器按钮
    function renderFileList(items) {
        const container = document.getElementById('fileListContainer');
        if (!container) return;
        container.innerHTML = "";

        // 返回上一级按钮
        if (currentBrowsePath !== "") {
            const lastSlash = currentBrowsePath.lastIndexOf('\\\\');
            const upPath = lastSlash > 0 ? currentBrowsePath.substring(0, lastSlash) : "";
            const upLi = document.createElement('li');
            upLi.style.margin = "5px 0";
            upLi.innerHTML = '<span style="color:#888">📁 </span><button class="btn-browse">返回上一级</button>';
            upLi.querySelector('button').addEventListener('click', () => loadServerPath(upPath));
            container.appendChild(upLi);
        }

        items.forEach(item => {
            const li = document.createElement('li');
            li.style.margin = "5px 0";
            if (item.type === "dir") {
                li.innerHTML = '<span style="color:#22c55e">📁 </span><button class="btn-browse">' + escapeHtml(item.name) + '</button>';
                li.querySelector('button').addEventListener('click', () => loadServerPath(item.path));
            } else {
                li.innerHTML = '<span style="color:#d7dbe0">🎬 </span><button class="btn-browse" style="color:#d7dbe0">' + escapeHtml(item.name) + '</button>';
                li.querySelector('button').addEventListener('click', () => triggerRemux(item.path));
            }
            container.appendChild(li);
        });
    }

    // 3. 房主发送物理开播指令（服务器文件，仅服主/管理员房间）
    function triggerRemux(absolutePath) {
        if (!cinemaServerFiles) {
            showToast('当前房间只能播放本机上传的视频');
            return;
        }
        if (!cinemaWs || cinemaWs.readyState !== WebSocket.OPEN) {
            addCinemaLog('WebSocket未连接');
            return;
        }
        cinemaWs.send(JSON.stringify({
            type: 'start_remux',
            video_path: absolutePath
        }));
        // 隐藏文件浏览器和上传区
        const browser = document.getElementById('serverFileBrowser');
        if (browser) browser.style.display = 'none';
        const uploadPanel = document.getElementById('guestUploadPanel');
        if (uploadPanel) uploadPanel.style.display = 'none';
        addCinemaLog('[指令下发] 已通知FFmpeg读取: ' + absolutePath);

        // 隐藏占位符,显示播放器
        const placeholder = document.getElementById('cinemaPlaceholder');
        if (placeholder) placeholder.style.display = 'none';
        const video = document.getElementById('cinemaVideo');
        if (video) video.style.display = 'block';
    }

    // ===== 房主本机视频上传开播（访客房主只能走这条路） =====
    function selectGuestVideo() {
        if (!cinemaIsHost) { showToast('只有房主可以选择视频'); return; }
        const input = document.createElement('input');
        input.type = 'file';
        input.accept = 'video/*';
        input.onchange = function () {
            if (input.files && input.files[0]) uploadHostVideo(input.files[0]);
        };
        input.click();
    }

    function readLocalVideoDuration(file) {
        return new Promise(function (resolve) {
            let done = false;
            let url = '';
            const finish = function (v) {
                if (done) return;
                done = true;
                try { if (url) URL.revokeObjectURL(url); } catch (e) {}
                resolve(v || 0);
            };
            try {
                const v = document.createElement('video');
                v.preload = 'metadata';
                url = URL.createObjectURL(file);
                v.src = url;
                v.onloadedmetadata = function () { finish(isFinite(v.duration) ? v.duration : 0); };
                v.onerror = function () { finish(0); };
                setTimeout(function () { finish(0); }, 3000);
            } catch (e) { finish(0); }
        });
    }

    function uploadHostVideo(file) {
        if (!cinemaIsHost || !cinemaRoom) { showToast('当前不是房主'); return; }
        const MAX_UPLOAD = 2 * 1024 * 1024 * 1024;
        if (file.size > MAX_UPLOAD) { showToast('视频超过 2GB 上限'); return; }
        const fileExt = (file.name.split('.').pop() || '').toLowerCase();
        if (!fileExt) { showToast('只支持上传视频文件'); return; }

        const statusEl = document.getElementById('guestUploadStatus');
        const wrapEl = document.getElementById('guestUploadProgressWrap');
        const barEl = document.getElementById('guestUploadProgress');
        const btnEl = document.getElementById('guestUploadBtn');
        if (btnEl) btnEl.disabled = true;
        if (wrapEl) wrapEl.style.display = 'block';
        if (barEl) barEl.style.width = '0%';
        if (statusEl) statusEl.textContent = '正在读取视频信息...';

        readLocalVideoDuration(file).then(function (duration) {
            if (!cinemaIsHost) return;
            if (statusEl) statusEl.textContent = '准备上传...';
            const xhr = new XMLHttpRequest();
            const url = '/cinema/upload_video?room_name=' + encodeURIComponent(cinemaRoom || '') +
                        '&filename=' + encodeURIComponent(file.name);
            xhr.open('POST', url, true);
            xhr.setRequestHeader('Content-Type', 'application/octet-stream');
            xhr.upload.onprogress = function (ev) {
                if (!ev.lengthComputable) return;
                const pct = Math.min(100, Math.round(ev.loaded / ev.total * 100));
                if (barEl) barEl.style.width = pct + '%';
                if (statusEl) statusEl.textContent = '正在上传 ' + pct + '% · ' + fmtSize(ev.loaded) + ' / ' + fmtSize(ev.total);
            };
            xhr.onerror = function () {
                if (btnEl) btnEl.disabled = false;
                if (statusEl) statusEl.textContent = '上传失败，请检查网络后重试';
                showToast('视频上传失败');
            };
            xhr.onload = function () {
                let d = {};
                try { d = JSON.parse(xhr.responseText || '{}'); } catch (e) {}
                if (xhr.status !== 200 || !d.ok) {
                    if (btnEl) btnEl.disabled = false;
                    const emsg = (d && d.msg) || '上传失败';
                    if (statusEl) statusEl.textContent = emsg;
                    showToast(emsg);
                    return;
                }
                if (barEl) barEl.style.width = '100%';
                if (statusEl) statusEl.textContent = '上传完成，正在开播...';
                if (!cinemaWs || cinemaWs.readyState !== WebSocket.OPEN) {
                    if (btnEl) btnEl.disabled = false;
                    if (statusEl) statusEl.textContent = '连接已断开';
                    showToast('连接已断开');
                    return;
                }
                cinemaWs.send(JSON.stringify({
                    type: 'video_info',
                    name: d.name || file.name,
                    size: d.size || file.size,
                    duration: duration
                }));
                triggerRemuxUpload(d.upload_id, d.name || file.name);
            };
            xhr.send(file);
        });
    }

    function triggerRemuxUpload(uploadId, name) {
        if (!cinemaWs || cinemaWs.readyState !== WebSocket.OPEN) {
            addCinemaLog('WebSocket未连接');
            return;
        }
        cinemaWs.send(JSON.stringify({ type: 'start_remux', upload_id: uploadId }));
        const uploadPanel = document.getElementById('guestUploadPanel');
        if (uploadPanel) uploadPanel.style.display = 'none';
        const browser = document.getElementById('serverFileBrowser');
        if (browser) browser.style.display = 'none';
        addCinemaLog('开始转播本机视频: ' + (name || '视频'));

        const placeholder = document.getElementById('cinemaPlaceholder');
        if (placeholder) placeholder.style.display = 'none';
        const video = document.getElementById('cinemaVideo');
        if (video) video.style.display = 'block';
    }

    // ============ 网络诊断模块 ============

    // 【Gemini预估时间】单一事实来源(必须放在所有函数之前)
    // 【修正】从后端 estimated_time 动态解析预估时间
    // 格式: '15s', '2s', '即时' 等
    function parseEstimatedTime(estStr) {
        if (!estStr) return 3;  // 默认 3 秒
        const match = estStr.match(/(\d+)/);
        if (match) {
            return parseInt(match[1]);  // 提取数字部分
        }
        return 3;  // '即时' 或无数字时默认 3 秒
    }

    // 【Gemini预估时间】后端 estimated_time 字典(从 test_start 动态更新)
    // 注意:这些是默认值,实际进度条时间由后端 test_start 的 estimated_time 动态绑定
    let DIAG_ESTIMATED_TIMES = {broadcast: 2, loop: 50, arp: 1, radar: 5, link_stability: 1, full_radar: 30};

    let netDiagPolling = null;  // 流量轮询定时器

    // 切换到网络诊断界面 + 启动探测 (JMINNO黄金并轨)
    async function toggleNetDiag() {
        // 检查是否为本地环回地址
        if (!isLocalhost) {
            showToast('仅服务器本地电脑可用', 'error');
            return;
        }

        window._autoDiagQuiet = false;  // 【20260915】手动路径清静默标记, 避免浮条误现
        // 【v154c】_diagWasAuto 由 triggerDiagnostic 在锁通过后清理
        console.log('[开始诊断] 展开诊断区 + 拉起探针...');

        // 显示主界面下方诊断区域
        const ndv = document.getElementById('netDiagView');
        ndv.style.display = 'flex';
        // 延迟等布局测算完毕再滚 (自动诊断静默模式下不滚动)
        if (!window._autoDiagQuiet) {
            setTimeout(() => {
                ndv.scrollIntoView({behavior:'smooth', block:'start'});
            }, 50);
        }

        // 初始化测试卡片
        diagInitTestCards();

        // 构建靶向参数(从左栏控制台读取)
        const customTrace = document.getElementById('diag-target')?.value?.trim() || 'www.bilibili.com';
        window._lastTraceTarget = customTrace;  // 【V80b】单一来源记录,导出统一读这里
        const targets = {
            local: '192.168.1.1',
            modem: '',
            domestic: '223.5.5.5',
            overseas: '8.8.8.8',
            custom: '',
            custom_trace: customTrace
        };

        console.log('%c[靶向参数] 探测目标已锁定', 'background:#f3f4f6;color:#fff;padding:2px 5px', targets);

        // 真正拉起雷达扫网 + 双栈路由探测
        triggerDiagnostic(['full_radar'], targets);
    }

    // 收起诊断界面
    function closeNetDiag() {
        document.getElementById('netDiagView').style.display = 'none';
        window.scrollTo({top:0, behavior:'smooth'});
    }

    window.toggleNetDiag = toggleNetDiag;
    window.closeNetDiag = closeNetDiag;

    // ========== 网络诊断卡片配置 ==========

    // 【Gemini示波器电竞级缓冲区】记录历史延迟数据
    const linkStabilityStats = {
        buffer: [],           // 最近100次延迟样本
        maxBufferSize: 100,   // 最大缓冲区大小
        maxLatency: null,     // 最高延迟
        minLatency: null,     // 最低延迟
        maxTime: null,        // 最高延迟记录时间
        minTime: null,        // 最低延迟记录时间
        avgLatency: null,     // 平均延迟
        onePercentLow: null   // 1% Low延迟
    };

    // 【Gemini 1% Low延迟计算】电竞级延迟分析
    function calculateOnePercentLow(samples) {
        if (!samples || samples.length === 0) return null;
        // 过滤无效值(超时/null)
        const validSamples = samples.filter(s => s !== null && s !== undefined && s > 0);
        if (validSamples.length === 0) return null;

        // 从大到小排序(延迟越大越差)
        const sorted = [...validSamples].sort((a, b) => b - a);

        // 取前1%(至少取1个)
        const onePercentCount = Math.max(1, Math.ceil(sorted.length * 0.01));
        const worstSamples = sorted.slice(0, onePercentCount);

        // 计算平均值
        const avg = worstSamples.reduce((a, b) => a + b, 0) / onePercentCount;
        return Math.round(avg);
    }

    const diagTests = [
        {
            id: 'full_radar',
            name: '网络检测',
            icon: 'fa-network-wired',
            desc: '探测本地网络活跃设备与路由路径',
            estimated: '30s',
            principle: '通过向子网掩码范围内所有IP发送UDP数据包,触发操作系统的ARPARP协议获取MAC地址表址映射表;同时执行异步ICMP追踪,通过解析TTL超时响应获取路由节点信息。',
            note: '[说明] 本模块用于探测本地网络中活跃的硬件MAC地址,检测IP冲突,并分析本机的外网路由出口路径。'
        }
    ];

    // 【链路延迟矩阵缓冲区】三大核心链路延迟统计
    const matrixBuffers = {
        local: { buffer: [], max: null, min: null, avg: null, onePercentLow: null, disconnects: 0, spikes: 0 },
        modem: { buffer: [], max: null, min: null, avg: null, onePercentLow: null, disconnects: 0, spikes: 0 },
        domestic: { buffer: [], max: null, min: null, avg: null, onePercentLow: null, disconnects: 0, spikes: 0 },
        overseas: { buffer: [], max: null, min: null, avg: null, onePercentLow: null, disconnects: 0, spikes: 0 },
        custom: { buffer: [], max: null, min: null, avg: null, onePercentLow: null, disconnects: 0, spikes: 0 }
    };

    // 【矩阵5%Low计算】统计学纠偏,增强波动感知
    function calcMatrixOnePercentLow(samples) {
        if (samples.length === 0) return null;
        const valid = samples.map(Number).filter(n => !isNaN(n) && n > 0);
        if (valid.length === 0) return null;
        if (valid.length < 20) return null;   // 【20260920】样本<20 时 5% 等于单个最差样本, 数字误导; 攒够再显示
        const sorted = [...valid].sort((a, b) => a - b); // 升序:小→大,取最差(最大延迟)5%
        const count = Math.max(1, Math.ceil(sorted.length * 0.05));
        // 取末尾(最差)的 count 个
        const sum = sorted.slice(-count).reduce((a, b) => a + b, 0);
        return parseFloat((sum / count).toFixed(1));
    }

    // 【V80e】IPv4 CIDR 归属判断
    function _ip4InCidr(ip, cidr) {
        try {
            var parts = String(cidr).split('/');
            if (parts.length !== 2) return false;
            var net = parts[0].split('.').map(Number);
            var mask = parseInt(parts[1], 10);
            var ipn = String(ip).split('.').map(Number);
            if (net.length !== 4 || ipn.length !== 4 || isNaN(mask)) return false;
            var maskBits = mask <= 0 ? 0 : ((0xFFFFFFFF << (32 - mask)) >>> 0);
            var ipInt = ((ipn[0] << 24) >>> 0) + (ipn[1] << 16) + (ipn[2] << 8) + ipn[3];
            var netInt = ((net[0] << 24) >>> 0) + (net[1] << 16) + (net[2] << 8) + net[3];
            return (ipInt & maskBits) === (netInt & maskBits);
        } catch (e) { return false; }
    }

    // 【v149 更新】结合本机网段区分: 本机网关 / 局域网 / 运营商大内网(私网/100.64 等) / 互联网
    // 旧版只按私有段判断,且 v6 消息会把 v4 的"局域网"行覆盖成"互联网"
    function classifyNodeAlias(ip, hopNum, ipOther) {
        if (!ip || ip === '*' || ip === 'unknown' || ip === '待探测') {
            if (ipOther && ipOther !== '*' && ipOther !== '待探测' && ipOther !== 'unknown') return classifyNodeAlias(ipOther, hopNum, null);
            return '待探测';
        }
        var t = String(ip).trim();
        // 【V80e】IPv6: 同 /64 = 同一链路(全局地址也一样), 优先于公私判断
        if (t.indexOf(':') >= 0) {
            var locals6 = window._localV6 || [];
            var pref = t.toLowerCase().split(':').slice(0, 4).join(':');
            for (var k = 0; k < locals6.length; k++) {
                if (String(locals6[k]).toLowerCase().indexOf(pref) === 0) return hopNum === 1 ? '本机网关' : '局域网';
            }
            if (/^fe80:/i.test(t) || /^f[cd]/i.test(t) || t === '::1') return hopNum === 1 ? '本机网关' : '运营商大内网';
            return '互联网';
        }
        // IPv4
        if (/^100\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\./.test(t)) return '运营商大内网';
        var isPrivate = /^10\./.test(t) || /^192\.168\./.test(t) || /^172\.(1[6-9]|2[0-9]|3[01])\./.test(t) || /^127\./.test(t) || /^169\.254\./.test(t);
        if (!isPrivate) return '互联网';
        if (hopNum === 1) return '本机网关';
        var nets = window._localV4Nets || [];
        for (var i = 0; i < nets.length; i++) {
            if (_ip4InCidr(t, nets[i])) return '局域网';
        }
        if (nets.length === 0) {
            var locals = window._localV4 || [];
            var p = t.split('.');
            if (p.length === 4) {
                var prefix4 = p[0] + '.' + p[1] + '.' + p[2] + '.';
                for (var j = 0; j < locals.length; j++) {
                    if (locals[j] && String(locals[j]).indexOf(prefix4) === 0) return '局域网';
                }
            }
        }
        return '运营商大内网';
    }

    // 【v149】运营商大内网提示条: 扫描路由追踪表的节点列, 任一跳标成"运营商大内网"就提示
    function updateCgnatNotice() {
        try {
            var box = document.getElementById('cgnat-notice');
            if (!box) return;
            var hit = null;
            var body = document.getElementById('topo-unified-body');
            if (body) {
                var rows = body.children;
                for (var i = 0; i < rows.length; i++) {
                    var cells = rows[i].children;
                    if (!cells || cells.length < 3) continue;
                    var alias = (cells[1].innerText || '').trim();
                    if (alias === '运营商大内网') {
                        var hop = (cells[0].innerText || '').trim();
                        var v4t = (cells[2] ? (cells[2].innerText || '') : '').trim().split(' ')[0];
                        var v6t = (cells[3] ? (cells[3].innerText || '') : '').trim().split(' ')[0];
                        var ip = (v4t && v4t !== '*' && v4t.indexOf('探测中') < 0) ? v4t : v6t;
                        hit = { hop: hop, ip: ip };
                        break;
                    }
                }
            }
            if (hit) {
                box.style.display = '';
                box.innerHTML = '⚠ 链路包含运营商大内网: 第 ' + hit.hop + ' 跳 ' + hit.ip + ' 是运营商内部地址; 公网直连开服需要申请公网地址、用穿透工具, 或者走 IPv6。';
            } else {
                // 【v183】两级私网提示：路径上出现 2 个以上内网跳 = 双重 NAT（电脑接在副路由 WAN 口、光猫与主路由都在路由模式这类）
                var _dn = 0;
                try {
                    var _v4n = (window._lastTopoNodes && window._lastTopoNodes.v4) || [];
                    _v4n.forEach(function(n) { if (n.priv) _dn++; });
                } catch (e) {}
                if (_dn >= 2) {
                    box.style.display = '';
                    box.innerHTML = '⚠ 路径上有 ' + _dn + ' 个内网跳（两级以上私网）：你可能在双重 NAT 后面，比如电脑插在副路由的 WAN 口，或者光猫和主路由都在路由模式。联机游戏、端口映射会受影响；把网线插到副路由标注 LAN 的口可以少一层 NAT。';
                } else {
                    box.style.display = 'none';
                    box.innerHTML = '';
                }
            }
        } catch (e) {}
    }
    window.updateCgnatNotice = updateCgnatNotice;
    window.classifyNodeAlias = classifyNodeAlias;

    // 【标准差计算】用于Jitter波动率审计
    function getStdDev(samples) {
        const valid = samples.filter(n => !isNaN(n) && n > 0);
        if (valid.length < 2) return 0;
        const avg = valid.reduce((a, b) => a + b, 0) / valid.length;
        const squareDiffs = valid.map(n => Math.pow(n - avg, 2));
        const avgSquareDiff = squareDiffs.reduce((a, b) => a + b, 0) / squareDiffs.length;
        return Math.sqrt(avgSquareDiff);
    }

    // 【Canvas极简波形示波器】原生折线渲染,零第三方依赖
    function drawMiniWaveform(key, buffer) {
        const canvas = document.getElementById(`canvas-${key}`);
        if (!canvas) return;
        const ctx = canvas.getContext('2d');
        ctx.clearRect(0, 0, canvas.width, canvas.height);

        const w = canvas.width, h = canvas.height;
        const padBottom = 2, padTop = 2;
        const plotH = h - padTop - padBottom;

        const valid = buffer.filter(n => !isNaN(n) && n > 0);
        if (valid.length < 1) return;

        const maxV = Math.max(...valid);
        const minV = Math.min(...valid);
        // 【50ms最小变幅保护】防止低延迟下Y轴压缩导致曲线爆炸抖动
        const range = Math.max(100, maxV - minV);
        // 中点对齐:以(range/2)为中心,minV为下限
        const mid = (maxV + minV) / 2;
        const yMin = mid - range / 2;

        const colorMap = {
            local: '#22c55e',
            modem: '#f3f4f6',
            domestic: '#f3f4f6',
            overseas: '#d4a72c',
            custom: '#9ba3ad'
        };

        ctx.beginPath();
        ctx.strokeStyle = colorMap[key] || '#888';
        ctx.lineWidth = 1.5;
        ctx.shadowColor = colorMap[key] || '#888';
        ctx.shadowBlur = 3;

        const step = w / (buffer.length - 1);
        let firstPoint = true;
        buffer.forEach((val, i) => {
            const x = i * step;
            let y = h - padBottom;
            if (!isNaN(val) && val > 0) {
                y = padTop + plotH - ((val - yMin) / range) * plotH;
                y = Math.max(padTop, Math.min(h - padBottom, y));
            }
            if (firstPoint) { ctx.moveTo(x, y); firstPoint = false; }
            else ctx.lineTo(x, y);
        });
        ctx.stroke();
        ctx.shadowBlur = 0;

        const stabEl = document.getElementById(`stab-${key}`);
        if (stabEl) {
            const total = buffer.length;
            const timeoutCount = buffer.filter(n => isNaN(n) || n <= 0).length;
            const stab = total > 0 ? (100 - (timeoutCount / total * 100)).toFixed(1) : 100;
            stabEl.textContent = stab + '%';
            stabEl.style.color = stab > 95 ? '#22c55e' : (stab > 80 ? '#d4a72c' : '#e06c6c');
        }
    }
    window.drawMiniWaveform = drawMiniWaveform;

    // 【Enter键即时更新目标IP】热更新接口
    function updateMatrixTargets() {
        if (!diagWs || diagWs.readyState !== WebSocket.OPEN) {
            showToast('WebSocket未连接', 'error');
            return;
        }
        const targets = {
            local: document.getElementById('target-local')?.value || '192.168.1.1',
            modem: document.getElementById('target-modem')?.value || '',
            domestic: document.getElementById('target-domestic')?.value || '223.5.5.5',
            overseas: document.getElementById('target-overseas')?.value || '8.8.8.8',
            custom: document.getElementById('target-custom')?.value || ''
        };
        diagWs.send(JSON.stringify({ type: 'update_targets', targets: targets }));
        showToast('目标已更新', 'success');
    }

    // 【链路延迟矩阵全局锁】
    var isMatrixRunning = false;

    // 【链路延迟矩阵双态切换函数】全参数化启动/停止状态机
    async function startMatrixHeartbeat() {
        // 【V66】启动中 spinner (用不同变量名避免与后面 const btn 重复)
        var startBtn = document.getElementById('matrixControlBtn');
        var startBtnText = document.getElementById('matrixControlBtnText');
        var startSpinner = document.getElementById('matrixStartSpinner');
        var l2spinner = document.getElementById('l2-scan-spinner');
        if (startBtn) { startBtn.disabled = true; startBtn.style.opacity = '0.6'; }
        if (startBtnText) startBtnText.innerText = '启动中...';
        if (startSpinner) startSpinner.style.display = '';
        if (l2spinner) l2spinner.style.display = '';
        // 读扫描间隔
        var scanInput = document.getElementById('lanScanInterval');
        var scanInterval = 10;
        if (scanInput) {
            var v = parseInt(scanInput.value);
            if (!isNaN(v) && v >= 2 && v <= 60) scanInterval = v;
        }
        // 【V78 保留扫描卡】路由追踪自动添加的卡(data-auto=1)与用户手动加的卡一起保留,是唯一监控对象
        // 【V78 五柱机制已删除】不再有 card-pillar-* 重建逻辑

        // 【V66】用户能乱点重启, 先停上一次
        try { if (window._diagWs && window._diagWs.readyState === 1) { try { window._diagWs.send(JSON.stringify({type: 'stop_matrix'})); } catch(x){} } } catch(x){}

        // 【空间折叠】展开卡片
        const card = document.getElementById('test-full_radar');
        if (card) card.classList.add('is-expanded');

        // 【V62 任务 1】启动 IP 监控时立即将所有 --ms 改成 "探测中...",给用户即时反馈
        try {
            document.querySelectorAll('.probe-tower').forEach(function(card) {
                const msEls = card.querySelectorAll('[id^="ms-v4-"], [id^="ms-v6-"]');
                msEls.forEach(function(el) {
                    if (el.innerText === '--ms' || el.innerText === '') {
                        el.innerText = '探测中...';
                        el.style.color = '#888';
                    }
                });
            });
        } catch(e) { /* 自愈安全气囊 */ }

        // 【连接保障】自动建立WebSocket连接
        try {
            await ensureDiagWsConnected();
        } catch(e) {
            showToast('WebSocket连接失败: ' + e.message, 'error');
            // 【V78 防御】启动失败也要恢复按钮/spinner,不能停在"启动中..."
            if (startBtn) { startBtn.disabled = false; startBtn.style.opacity = ''; }
            if (startBtnText) startBtnText.innerText = '启动IP监控';
            if (startSpinner) startSpinner.style.display = 'none';
            return;
        }

        const btn = document.getElementById('startMatrixBtn');
        // 【V77 恢复用户可设】间隔/超时从控制栏输入框读取(默认 500ms / 200ms)
        const intervalInput = document.getElementById('matrix-interval') || { value: 500 };
        const timeoutInput = document.getElementById('matrix-timeout') || { value: 200 };

        // 【V78 只监控用户/诊断添加的卡片】不再使用五柱 targets,只收集动态卡 IP
        const targets = { custom: '' };
        var dynIPs = [];
        document.querySelectorAll('[id^="card-dyn-"]').forEach(function(c) {
            var ip = c.getAttribute('data-ip');
            if (ip && dynIPs.indexOf(ip) === -1) dynIPs.push(ip);
        });
        if (dynIPs.length > 0) {
            targets.custom = dynIPs.join(',');
        }

        // 【V78 删五柱】thresholds 不再按五柱读取,统一用全局超时输入框值
        const thresholds = {};

        // 【抓取频率和超时】
        const intervalMs = parseInt(intervalInput.value) || 500;
        const timeoutMs = parseInt(timeoutInput.value) || 500;
        const intervalSec = Math.max(0.1, intervalMs / 1000);
        const timeoutSec = Math.max(0.1, timeoutMs / 1000);

        if (!diagWs || diagWs.readyState !== WebSocket.OPEN) {
            showToast('WebSocket连接未就绪', 'error');
            return;
        }

        if (isMatrixRunning) {
            // 【停止逻辑】软着陆 + 屏蔽看门狗
            window.isIntentionalClosure = true;  // 【标记】告诉看门狗:这是预谋的,不要刷新
            diagWs.send(JSON.stringify({ type: 'stop_matrix' }));
            // 【V67】停止后解除按钮禁用 (V66 漏了)
            if (startBtn) { startBtn.disabled = false; startBtn.style.opacity = ''; }
            // 【V78】停止后恢复按钮文字 + 隐藏 spinner (V77 漏了 spinner 复位,一直显示"启动中...")
            if (startBtnText) { startBtnText.innerText = '启动IP监控'; }
            if (startSpinner) startSpinner.style.display = 'none';
            // 【V66】停止后 spinner 复位
            var l2spinner2 = document.getElementById('l2-scan-spinner');
            if (l2spinner2) l2spinner2.style.display = 'none';
            var intervalSpan2 = document.getElementById('l2-scan-interval');
            if (intervalSpan2) intervalSpan2.style.display = 'none';
            if (btn) {
                btn.innerHTML = '<i class="fas fa-play"></i> <span>启动IP监控</span>';
                btn.style.background = 'linear-gradient(135deg, #f3f4f6, #9ba3ad)';
            }
            // 【v51b】同步更新netDiagView底部按钮 (V66: 保留 span 结构供 spinner 使用)
            var btnBot = document.getElementById('matrixControlBtn');
            if (btnBot) {
                var bIcon2 = btnBot.querySelector('i');
                var bSpan2 = btnBot.querySelector('span');
                if (bIcon2) bIcon2.className = 'fas fa-play';
                if (bSpan2) bSpan2.innerText = '启动IP监控';
                else btnBot.innerHTML = '<i class="fas fa-play"></i> <span>启动IP监控</span>';
                btnBot.style.background = 'linear-gradient(135deg, #f3f4f6, #9ba3ad)';
            }
            isMatrixRunning = false;
            // 【20260916】卡顿检测停止收尾: 恢复用户原间隔 + 复位按钮
            if (window._stutterEngineState && window._stutterEngineState.active) {
                window._stutterEngineState.active = false;
                var _ivR = document.getElementById('matrix-interval');
                var _prev = window._stutterPrevIntervalMs || 500;
                if (_ivR) _ivR.value = _prev;
                window._stutterPrevIntervalMs = null;
                var _bt = document.getElementById('stutterScanBtnText');
                if (_bt) _bt.innerText = '一键检测卡顿节点';
                var _hint = document.getElementById('stutterIntervalHint');
                if (_hint) _hint.innerText = '已停止 · 探测间隔已恢复 ' + _prev + 'ms';
                if (typeof showToast === 'function') showToast('卡顿检测已停止，探测间隔已恢复 ' + _prev + 'ms', 'info');
            }
            // 【自检徽章呼吸】停止时恢复绿色
            var pillBadgeS = document.getElementById('check-pillars');
            if (pillBadgeS) {
                pillBadgeS.innerHTML = '<span style="color:#22c55e">✓</span> 链路:监控已停止';
                pillBadgeS.style.boxShadow = '0 0 4px rgba(34,197,94,0.15)';
                pillBadgeS.style.borderColor = '#1f262e';
            }
            showToast('持续监控已停止', 'info');
        } else {
            // 【多维阈值全局存储】供 matrix_latency 处理时动态读取
            window.matrixThresholds = thresholds;
            // 【自定义靶点IP存储】供后端激活 + 前端渲染
            window.customTargetIP = targets.custom || null;

            // 【启动逻辑】全参数发送
            diagWs.send(JSON.stringify({
                type: 'start_matrix',
                targets: targets,
                thresholds: thresholds,
                interval: intervalSec,
                timeout: timeoutSec,
                lan_scan_interval: scanInterval
            }));
            // 【V66】启动后移除 spinner
            if (startBtn) { startBtn.disabled = false; startBtn.style.opacity = ''; }
            if (startBtnText) startBtnText.innerText = '停止IP监控';
            if (startSpinner) startSpinner.style.display = 'none';
            // l2 扫描中图标保持, 不消失
            if (btn) {
                btn.innerHTML = '<i class="fas fa-stop"></i> <span>停止IP监控</span>';
                btn.style.background = '#e06c6c';
            }
            // 【v51b】同步更新netDiagView底部按钮 (V66: 保留 span 结构供 spinner 使用)
            var btnBot2 = document.getElementById('matrixControlBtn');
            if (btnBot2) {
                var btnIcon = btnBot2.querySelector('i');
                var btnSpan = btnBot2.querySelector('span');
                if (btnIcon) btnIcon.className = 'fas fa-stop';
                if (btnSpan) btnSpan.innerText = '停止IP监控';
                else btnBot2.innerHTML = '<i class="fas fa-stop"></i> <span>停止IP监控</span>';
                btnBot2.style.background = '#e06c6c';
            }
            isMatrixRunning = true;

            // 【20260916】卡顿检测启动态: 同步按钮文字
            if (window._stutterEngineState && window._stutterEngineState.active) {
                var _btS = document.getElementById('stutterScanBtnText');
                if (_btS) _btS.innerText = '卡顿检测中…';
            }
            // 【自检徽章呼吸】启动时链路徽章变蓝色
            var pillBadge = document.getElementById('check-pillars');
            if (pillBadge) {
                pillBadge.innerHTML = '<span style="color:#9ba3ad">⚡</span> 链路:高频探测中...';
                pillBadge.style.boxShadow = '0 0 8px rgba(155,163,173,0.3)';
                pillBadge.style.borderColor = '#9ba3ad';
            }

            // 【清空统计】
            const logContent = document.getElementById('anomalyLogContent');
            if (logContent) logContent.innerHTML = '暂无异常记录';
            if (window.anomalyLogData) anomalyLogData.length = 0;

            // 【V78 再次启动清上次数据】清空所有动态卡 buffer + v6 buffer + 统计显示(用户保存过的不受影响,保存是导出快照)
            Object.keys(matrixBuffers).forEach(function(k) {
                if (k.indexOf('|') === -1) {  // 跳过 stack|ip 复合键
                    matrixBuffers[k] = { buffer: [], max: null, min: null, avg: null, onePercentLow: null, disconnects: 0, spikes: 0, unstables: 0 };
                }
            });
            if (window._v6Buffers) window._v6Buffers = {};
            document.querySelectorAll('[id^="card-dyn-"]').forEach(function(c) {
                var ip = c.getAttribute('data-ip');
                if (!ip) return;
                var safe = ip.replace(/\./g, '_').replace(/:/g, '_');
                ['max-v4-', 'min-v4-', 'avg-v4-', 'low-v4-', 'max-v6-', 'min-v6-', 'avg-v6-', 'low-v6-'].forEach(function(p) {
                    var el = document.getElementById(p + safe);
                    if (el) el.innerText = '--';
                });
                var dis = document.getElementById('dis-' + safe);
                if (dis) dis.innerText = '0';
                var msV4 = document.getElementById('ms-v4-' + safe);
                if (msV4) { msV4.innerText = '--'; msV4.style.color = '#22c55e'; }
                var msV6 = document.getElementById('ms-v6-' + safe);
                if (msV6) { msV6.innerText = '--'; msV6.style.color = '#9ba3ad'; }
                var canvas = document.getElementById('canvas-' + safe);
                if (canvas) { var ctx = canvas.getContext('2d'); ctx.clearRect(0, 0, canvas.width, canvas.height); }
            });

            showToast(`持续监控已启动 (${intervalMs}ms/${timeoutMs}ms)`, 'success');
        }
    }
    window.startMatrixHeartbeat = startMatrixHeartbeat;
    function jmResumeMatrix() {
        if (!isMatrixRunning) return;
        try { if (!diagWs || diagWs.readyState > 1) startMatrixHeartbeat(); } catch (e) { }
    }
    document.addEventListener('visibilitychange', function() {
        if (document.visibilityState === 'visible') jmResumeMatrix();
    });
    window.addEventListener('pageshow', jmResumeMatrix);

    // 【异常记录数组】
    const anomalyLogData = [];
    const maxAnomalyLogSize = 50;

    // 【异常记录函数 v2.0】包含设备名、真实IP、阈值
    // 【IP→别名映射】从五柱targets + device vendor反向查找
    function getPillarAlias(keyOrIP) {
        // 五柱名称映射
        const pillarNames = { local: '局域网(网关)', modem: '局域网(上行)', domestic: '互联网', overseas: '互联网', custom: '自定义靶点' };
        if (pillarNames[keyOrIP]) return pillarNames[keyOrIP];
        // 如果是真实IP,尝试从五柱targets反查
        const targetLocal = document.getElementById('target-local')?.value;
        const targetModem = document.getElementById('target-modem')?.value;
        const targetDomestic = document.getElementById('target-domestic')?.value;
        const targetOverseas = document.getElementById('target-overseas')?.value;
        const targetCustom = document.getElementById('target-custom')?.value;
        if (keyOrIP === targetLocal) return '局域网(网关)';
        if (keyOrIP === targetModem) return '局域网(上行)';
        if (keyOrIP === targetDomestic) return '互联网';
        if (keyOrIP === targetOverseas) return '互联网';
        if (keyOrIP === targetCustom) return '自定义靶点';
        // 尝试从设备vendor查找
        if (window._lastDevices) {
            for (const dev of window._lastDevices) {
                if (dev.ip === keyOrIP) return dev.vendor || dev.mac;
            }
        }
        return keyOrIP;
    }

    // 【异常记录函数 v2.2】含jitterType字段:jitter_up/jitter_settle/jitter_dn
    function recordMatrixAnomaly(ip, ms, threshold, jitterType) {
        if (ms === null || ms === undefined || ms === '--') return;

        const now = new Date();
        const timestamp = now.toLocaleTimeString('zh-CN', {hour12: false});
        const alias = getPillarAlias(ip) || ip;
        const entry = {
            timestamp,
            ip: ip,
            alias: alias,
            ms: ms || '超时',
            threshold,
            jitterType: jitterType || null
        };

        anomalyLogData.unshift(entry);
        if (anomalyLogData.length > maxAnomalyLogSize) {
            anomalyLogData.pop();
        }

        // 【自检徽章活体呼吸】异常时报警变色
        if (jitterType !== 'jitter_settle' && isMatrixRunning) {
            var pillBadgeA = document.getElementById('check-pillars');
            if (pillBadgeA && ms !== null && ms !== '超时') {
                pillBadgeA.innerHTML = '<span style="color:#d4a72c">⚠</span> 链路:延迟' + ms + 'ms超标';
                pillBadgeA.style.boxShadow = '0 0 8px rgba(212,167,44,0.3)';
                pillBadgeA.style.borderColor = '#d4a72c';
            } else if (pillBadgeA) {
                pillBadgeA.innerHTML = '<span style="color:#e06c6c">✗</span> 链路:检测到丢包';
                pillBadgeA.style.boxShadow = '0 0 8px rgba(224,108,108,0.3)';
                pillBadgeA.style.borderColor = '#e06c6c';
            }
        }

        updateAnomalyLogPanel();
    }

    // 【更新日志面板 v2.2】设备名 - 真实IP + 阈值,直白技术用语
    function updateAnomalyLogPanel() {
        const panel = document.getElementById('anomalyLogContent');
        if (!panel) return;

        if (anomalyLogData.length === 0) {
            panel.innerHTML = '暂无异常记录';
            return;
        }

        const lines = anomalyLogData.map(entry => {
            const label = entry.alias !== entry.ip ? `[${entry.alias} - ${entry.ip}]` : `[${entry.ip}]`;
            if (entry.jitterType === 'jitter_up') {
                return `<div style="color:#d4a72c;margin:2px 0">[${entry.timestamp}] ⚡ ${label} 链路突然剧烈抖动 | 波动范围: ±${entry.threshold}ms (当前: ${entry.ms}ms)</div>`;
            }
            if (entry.jitterType === 'jitter_settle') {
                return `<div style="color:#22c55e;margin:2px 0">[${entry.timestamp}] ✓ ${label} 链路抖动消失,恢复平稳 | 波动范围: ±${entry.threshold}ms</div>`;
            }
            if (entry.jitterType === 'jitter_dn') {
                return `<div style="color:#f3f4f6;margin:2px 0">[${entry.timestamp}] 🔻 ${label} 延迟瞬时下降 (当前: ${entry.ms}ms | 基线均值: ${entry.threshold}ms)</div>`;
            }
            const color = entry.ms === '超时' ? '#e06c6c' : '#d4a72c';
            if (entry.ms === '超时') {
                return `<div style="color:${color};margin:2px 0">[${entry.timestamp}] ⚠️ ${label} 连接超时 | 阈值: ${entry.threshold}ms</div>`;
            }
            return `<div style="color:${color};margin:2px 0">[${entry.timestamp}] ⚠️ ${label} 延迟飙高至 ${entry.ms}ms | 阈值: ${entry.threshold}ms</div>`;
        });

        panel.innerHTML = lines.join('');
    }

    var diagPollInterval = null;
    var diagContinuousTimer = null;
    var diagStats = { runs: 0, success: 0, errors: 0, latencies: [] };
    var diagState = { running: false };  // 【状态锁】全局运行状态
    var diagHistory = [];

    // 【20261213】诊断卡片边缘进度光圈：测试中蓝色闭环，结束绿/红
    function setDiagRing(percent, state) {
        var el = document.getElementById('netDiagSection');
        if (!el) return;
        var ring = document.getElementById('jmDiagRing');
        if (!ring) {
            ring = document.createElement('div');
            ring.id = 'jmDiagRing';
            ring.style.cssText = 'position:absolute;inset:0;z-index:2;border-radius:inherit;' +
                'padding:2px;pointer-events:none;opacity:0;transition:opacity .2s ease;' +
                '-webkit-mask:linear-gradient(#000 0 0) content-box,linear-gradient(#000 0 0);' +
                '-webkit-mask-composite:xor;mask-composite:exclude;';
            el.appendChild(ring);
        }
        var p = Math.max(0, Math.min(100, Number(percent) || 0));
        var color = state === 'success' ? '#22c55e' : (state === 'fail' ? '#ef4444' : '#38bdf8');
        ring.style.background = 'conic-gradient(from -90deg,' + color + ' 0deg ' +
            (p * 3.6) + 'deg, transparent ' + (p * 3.6) + 'deg 360deg)';
        // 完成后不要留一整圈高亮绿边，压到 3 成，结果看分数和提示
        var _op = !state ? '0' : (state === 'success' && p >= 100 ? '.3' : '1');
        ring.style.opacity = _op;
    }
    window.jmSetDiagRing = setDiagRing;

    async function runFullDiagnosis() {
        const progressBar = document.getElementById('diagProgressBar');
        const progressText = document.getElementById('diagProgressText');
        const progressGlow = document.getElementById('diagProgressGlow');
        const diagLog = document.getElementById('diagLog');
        const diagResults = document.getElementById('diagResults');

        if (!progressBar) {
            showToast('请先打开诊断界面', 'error');
            return;
        }

        // 重置状态
        setDiagRing(0, 'running');
        progressBar.style.width = '0%';
        progressText.textContent = '连接中...';
        progressGlow.style.display = 'block';
        diagLog.textContent = '正在建立WebSocket连接...';
        diagResults.innerHTML = '';

        try {
            const ws = new WebSocket(`${location.protocol === 'https:' ? 'wss:' : 'ws:'}//${location.host}/net_diag/ws`);

            ws.onopen = () => {
                diagLog.textContent = '连接成功,开始并行检测...';
            };

            ws.onmessage = (e) => {
                const d = JSON.parse(e.data);

                if (d.type === 'progress') {
                    progressBar.style.width = d.progress + '%';
                    progressText.textContent = d.progress + '%';
                    diagLog.textContent = d.log || '检测中...';
                    setDiagRing(d.progress, 'running');
                    if (d.result) addResultCard(d.check, d.result);
                } else if (d.type === 'complete') {
                    progressBar.style.width = '100%';
                    progressText.textContent = '完成';
                    progressGlow.style.display = 'none';
                    diagLog.textContent = '检测完成!';
                    var _ok = d.overall && (d.overall.status === 'ok' || Number(d.overall.score) >= 85);
                    setDiagRing(100, _ok ? 'success' : 'fail');
                    if (d.overall) {
                        const overall = document.createElement('div');
                        overall.style.cssText = `background:${d.overall.color};padding:15px;border-radius:8px;text-align:center;margin-top:10px;color:#fff;font-weight:bold`;
                        overall.innerHTML = `<i class="fas fa-${d.overall.status === 'ok' ? 'check-circle' : 'exclamation-triangle'}"></i> ${d.overall.msg} (${d.overall.score}分)`;
                        diagResults.appendChild(overall);
                    }
                    ws.close();
                } else if (d.type === 'error') {
                    diagLog.textContent = '错误: ' + d.msg;
                    progressText.textContent = '失败';
                    progressGlow.style.display = 'none';
                    setDiagRing(100, 'fail');
                }
            };

            ws.onerror = () => {
                diagLog.textContent = 'WebSocket连接失败';
                setDiagRing(100, 'fail');
                showToast('连接失败', 'error');
            };
        } catch (e) {
            diagLog.textContent = '检测失败: ' + e.message;
            setDiagRing(100, 'fail');
            showToast('检测失败', 'error');
        }
    }

    // 添加结果卡片
    function addResultCard(checkName, result) {
        const diagResults = document.getElementById('diagResults');
        if (!diagResults) return;

        const card = document.createElement('div');
        card.style.cssText = `background:#12161b;padding:15px;border-radius:8px;border:1px solid ${result.status === 'ok' ? '#22c55e' : result.status === 'warning' ? '#d4a72c' : '#e06c6c'};transition:all 0.3s`;

        const title = checkName === '广播风暴' ? '📡 广播风暴' : checkName === '网络环路' ? '🔄 网络环路' : '🎭 ARP欺骗';
        card.innerHTML = `
            <div style="display:flex;justify-content:space-between;margin-bottom:8px">
                <span style="color:#fff;font-weight:bold">${title}</span>
                <span style="font-size:18px">${result.icon || '✓'}</span>
            </div>
            <div style="color:${result.color || '#fff'};font-size:13px;margin-bottom:8px">${result.msg || '检测中'}</div>
            <div style="color:#888;font-size:11px;line-height:1.5">${result.detail || ''}</div>
        `;
        diagResults.appendChild(card);
    }

    // 流量监控(简化版)
    async function runTrafficDiag() {
        showToast('流量监控功能开发中', 'info');
    }

    // 环路检测(简化版)
    async function runLoopDiag() {
        showToast('环路检测功能开发中', 'info');
    }

    // ARP检测(简化版)
    window.toggleNetDiag = toggleNetDiag;
    window.runFullDiagnosis = runFullDiagnosis;
    window.runTrafficDiag = runTrafficDiag;
    window.runLoopDiag = runLoopDiag;
    window.addResultCard = addResultCard;
    window.toggleCinema = toggleCinema;
    window.selectFile = selectFile;
    window.handleMsgKey = handleMsgKey;
    window.sendMsg = sendMsg;
window.__jmJoinChat = doJoinChat;
    window.insertNewline = insertNewline;
    window.addToBlacklist = addToBlacklist;
    window.previewFile = previewFile;
    window.initPassword = initPassword;
    window.verifyGlobalPassword = verifyGlobalPassword;
    window.confirmPwd = confirmPwd;
    window.closePwdModal = closePwdModal;
    window.closePlayer = closePlayer;
    let diagLastLog = '';

    function diagInitTestCards() {
        const grid = document.getElementById('testsGrid');
        if (!grid) return;

        // 【Grid栅格化】每列最少320px,自动填充 + 行高度自动撑开防止重叠
        grid.style.cssText = 'display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:20px;align-items:start;width:100%;grid-auto-rows:min-content;';

        grid.innerHTML = diagTests.map(t => {
            // 【Gemini清理】禁止内联布局样式,完全交给CSS类名控制
            return `<div class="test-card" id="test-${t.id}" style="position:relative;overflow:visible;min-height:140px;box-sizing:border-box">
                <!-- 右上角预估时间(标记) -->
                <div class="test-estimated" style="position:absolute;top:8px;right:10px;color:#f3f4f6;font-family:'Consolas','Courier New',monospace;font-size:11px">
                    [预计 ${t.estimated || '未知'}]
                </div>
                <div class="test-header">
                    <div class="test-name">
                        <i class="fas ${t.icon}" style="color:#9ba3ad"></i>
                        <span style="font-family:'Consolas',monospace">${t.name}</span>
                        <span class="info-trigger" style="position:relative;cursor:pointer;color:#9ba3ad;margin-left:6px;font-size:12px;border:1px solid #9ba3ad;border-radius:50%;width:18px;height:18px;display:inline-flex;align-items:center;justify-content:center;font-weight:bold" onmouseenter="this.nextElementSibling.style.display='block'" onmouseleave="this.nextElementSibling.style.display='none'">?</span>
                        <div class="info-tooltip" style="display:none;position:absolute;top:28px;left:0;width:420px;max-width:90vw;background:#1f262e;border:1px solid #9ba3ad;border-radius:8px;padding:14px;z-index:9999;font-family:'Microsoft YaHei',sans-serif;font-size:12px;line-height:1.8;color:#ccc;box-shadow:0 4px 20px rgba(0,0,0,0.6)">
                            <div style="color:#9ba3ad;font-weight:bold;font-size:13px;margin-bottom:8px">📋 检测功能清单</div>
                            <div style="margin-bottom:6px"><span style="color:#22c55e">✅ 路由追踪:</span>逐跳展示访问目标网址经过的所有中转节点。第2跳如果是私有IP,说明光猫是路由模式(双重NAT)。</div>
                            <div style="margin-bottom:6px"><span style="color:#9ba3ad">✅ 局域网设备扫描:</span>ARP协议探测网段内所有在线设备MAC地址。若两设备同IP,提示IP冲突。</div>
                            <div style="margin-bottom:6px"><span style="color:#d4a72c">✅ 五柱延迟监控:</span>5个独立探针持续Ping各自目标。每柱可单独设置阈值(ms),超阈值自动记录。</div>
                            <div style="margin-bottom:6px"><span style="color:#d4a72c">⚠️ 瞬时波动检测:</span>对比短窗(10次)和长窗(50次)的标准差。突然剧烈抖动或突然恢复平稳均自动记录。</div>
                            <div style="margin-bottom:6px"><span style="color:#e06c6c">❌ IP冲突(多MAC共IP):</span>ARP表中同一IP对应多个MAC地址,表示网络中有设备IP重复。</div>
                            <div style="margin-bottom:6px"><span style="color:#e06c6c">❌ MAC冲突(ARP劫持):</span>同一MAC地址对应多个IP,可能是ARP欺骗攻击。</div>
                            <div style="margin-bottom:6px"><span style="color:#e06c6c">❌ 广播风暴检测:</span>网卡收发速率异常暴增(>2000pps),通常由网络环路引起。</div>
                            <div style="margin-bottom:6px"><span style="color:#e06c6c">❌ 网络环路检测:</span>同一MAC在多个VLAN出现,或包速率畸形增长。</div>
                            <div><span style="color:#888">💡 用法:</span>点击"开始测试"一次性扫描 → 完成后点"启动持续监控"后台实时刷新延迟 → 修改阈值后重启监控生效。</div>
                        </div>
                    </div>
                    <div class="test-status" id="status-${t.id}">
                        <!-- 【清空】初始状态为空白,由 diagUpdateTestCard 动态注入 -->
                    </div>
                </div>
                <!-- 【Gemini卡片说明书】淡灰色说明文字 -->
                ${t.note ? `<div style="color:#888;font-size:11px;margin:4px 0;padding:4px 6px;background:rgba(50,50,60,0.3);border-radius:3px;line-height:1.4">${t.note}</div>` : ''}
                <!-- 【控制中枢出土】始终可见,不受测试状态影响 -->
                <div id="radar-control-zone" style="margin:10px 0;padding:10px;background:rgba(10,10,15,0.8);border-radius:6px;border:1px solid #222;display:flex;align-items:center;gap:10px;flex-wrap:wrap">
                    <div style="display:flex;align-items:center;gap:6px;margin-left:auto">
                        <span style="color:#888;font-size:11px">追踪:</span>
                        <input type="text" id="traceTarget" value="www.bilibili.com" style="width:140px;background:#0b0e11;border:1px solid #333;color:#f3f4f6;font-family:Consolas;font-size:11px;padding:4px 6px;border-radius:3px" placeholder="目标">
                        <button onclick="window.diagRunTestWithTargets('full_radar')" style="height:30px;padding:4px 14px;background:linear-gradient(135deg,#9ba3ad,#9ba3ad);color:#fff;font-weight:bold;font-size:12px;border-radius:6px;cursor:pointer;border:none"><i class="fas fa-play"></i> 开始测试</button>
                    </div>
                </div>
                <!-- 【v30 精简】卡片内部仅保留 detail 容器用于路径统计面板 -->
                <div id="detail-${t.id}" style="display:block"></div>
<!-- 【Gemini激光进度条】预先占位底条 + 动态激光 -->
                <div class="laser-track" style="position:absolute;bottom:-3px;left:0;width:100%;height:3px;background:#12161b;border-radius:0 0 6px 6px;z-index:1"></div>
                <div class="laser-bar" id="laser-${t.id}" style="position:absolute;bottom:-3px;left:0;height:3px;width:0%;background:linear-gradient(90deg,#f3f4f6,#f3f4f6);border-radius:0 0 6px 6px;z-index:10"></div>
            </div>`;
        }).join('');

        // 【V66】网卡选择控件已删除 (tracert.exe 不支持源网卡, Clash TUN 会拦截流量)
    }

    // 【V66】网卡选择函数已删除 (无源网卡参数可传)
    function diagLoadInterfaces() { /* removed in V66 */ }
    function diagUpdateInterface() { /* removed in V66 */ }

    function diagPollStatus() {
        fetch('/net_diag/status')
            .then(r => r.json())
            .then(d => {
                if (d.error) {
                    diagAddLog(d.error, true);
                    if (typeof setDiagRing === 'function') setDiagRing(100, 'fail');
                    return;
                }

                const currentLog = d.log.join('|');
                if (currentLog !== diagLastLog) {
                    diagLastLog = currentLog;
                    diagUpdateProgress(d.progress, d.log[d.log.length - 1] || '检测中...');

                    for (const [testId, result] of Object.entries(d.results)) {
                        diagUpdateTestCard(testId, result);
                    }
                }

                if (!d.running && d.progress === 100) {
                    const glow = document.getElementById('progressGlow');
                    if (glow) glow.style.display = 'none';
                    if (d.overall) diagAddHistory(d.overall);
                    var _ok = d.overall && (d.overall.status === 'ok' || Number(d.overall.score) >= 85);
                    if (typeof setDiagRing === 'function') setDiagRing(100, _ok ? 'success' : 'fail');
                    if (diagPollInterval) {
                        clearInterval(diagPollInterval);
                        diagPollInterval = null;
                    }
                }
            })
            .catch(e => diagAddLog('状态获取失败: ' + e.message, true));
    }

    // 【Gemini视觉物理化】激光条激活函数(含DOM清空)
    // 【修正】支持 dynamicEst 参数,从后端 test_start 动态传入
    function activateLaserBar(testId, dynamicEst = null) {
        // 【动态绑定】如果后端提供了预估时间,直接使用;否则从字典获取
        let est;
        if (dynamicEst !== null) {
            est = parseEstimatedTime(dynamicEst);
            DIAG_ESTIMATED_TIMES[testId] = est;  // 更新字典(后续卡片显示用)
        } else {
            est = DIAG_ESTIMATED_TIMES[testId] || 3;
        }

        const bar = document.getElementById(`laser-${testId}`);

        // 【Gemini DOM清空】在激活前强制清空上一轮旧数据
        const resultEl = document.getElementById(`result-${testId}`);
        if (resultEl) resultEl.innerText = '';  // 清空结果文本
        const detailEl = document.getElementById(`detail-${testId}`);
        if (detailEl) {
            // 【v26 流式全视野】不清空详情面板,改为"检测中"占位
            if (detailEl.innerHTML.length < 10) {
                detailEl.innerHTML = '<div style="color:#d4a72c;font-style:italic;font-size:12px;padding:8px"><i class="fas fa-spinner fa-spin"></i> 全量并行探测中,双栈路由追踪数据将逐跳显示...</div>';
            }
        }

        // 【进度条归零重排】瞬间归零,禁止动画
        if (bar) {
            bar.style.transition = 'none';  // 禁用过渡
            bar.style.width = '0%';          // 归零
            bar.className = 'laser-bar';    // 移除所有状态类
            void bar.offsetWidth;            // 强制浏览器重绘(Reflow)
        }

        // 【重新激活】赋予预估时间的线性平滑过渡
        if (bar) {
            bar.style.transition = `width ${est}s linear`;  // 线性平滑
            bar.classList.add('running');
            requestAnimationFrame(() => {
                bar.style.width = '95%';  // 匀速向95%滑行
            });
        }

        // 卡片边框激活
        const card = document.getElementById(`test-${testId}`);
        if (card) card.style.borderColor = '#f3f4f6';

        // 原理文字激活
        const principle = document.getElementById(`principle-${testId}`);
        if (principle) principle.className = 'test-principle running';
    }

    // 【Gemini靶向参数函数】link_stability专属,抓取input值并发送
    async function diagRunTestWithTargets(testId, isAuto) {
        if (!isAuto) {
            try { localStorage.removeItem('jm_diag_ack'); } catch (e) {}
        }
        // 展开卡片
        const card = document.getElementById(`test-${testId}`);
        if (card) card.classList.add('is-expanded');

        // 抓取自定义路由目的地
        const traceTargetEl = document.getElementById('traceTarget');
        const customTrace = traceTargetEl ? traceTargetEl.value.trim() : 'www.bilibili.com';
        window._lastTraceTarget = customTrace;  // 【V80b】单一来源记录,导出统一读这里

        // 抓取五个input框的值
        const targets = {
            local: document.getElementById('target-local')?.value || '192.168.1.1',
            modem: document.getElementById('target-modem')?.value || '',
            domestic: document.getElementById('target-domestic')?.value || '223.5.5.5',
            overseas: document.getElementById('target-overseas')?.value || '8.8.8.8',
            custom: document.getElementById('target-custom')?.value || '',
            custom_trace: customTrace
        };

        console.log('%c[靶向参数] 探测目标已锁定', 'background:#f3f4f6;color:#fff;padding:2px 5px', targets);

        triggerDiagnostic([testId], targets, isAuto);
    }
    window.diagRunTestWithTargets = diagRunTestWithTargets;

    // 【Gemini核心归并】通用诊断触发函数
    async function triggerDiagnostic(ids, targets=null, isAuto=false) {
        // 防抖锁检查
        if (diagState.running) {
            diagAddLog('[防抖锁] 当前检测正在运行,请等待完成', true);
            return;
        }
        // 【v154c】锁通过之后才处理自动诊断标记: 被拒绝的点击不吞音效; 自动路径此时才置位
        if (isAuto) { window._diagWasAuto = true; } else { window._diagWasAuto = false; }
        window._lastDiagOverall = null;  // 【20260916】新一轮开始先清旧总分, 防浮条/徽章显示陈旧分数

        // 【v36 折叠控制】点击测试时展开IP监控 + 下方诊断面板
        var ipSec = document.getElementById('ip-monitor-section');
        if (ipSec) { ipSec.style.display = 'flex'; }
        var coll = document.getElementById('diag-collapsible-results');
        if (coll) { coll.style.display = 'flex'; }

        // 【20260926】整轮检测活动标记: 供「一键检测卡顿节点」在检测未完成时禁用
        try {
            if (ids && ids.includes('full_radar')) {
                window._fullRadarActive = true;
                clearTimeout(window._fullRadarT);
                window._fullRadarT = setTimeout(function() { window._fullRadarActive = false; }, 240000);
            }
        } catch (e) {}

        // 【已清空】full_radar 测试前清空旧数据,防止跨网段幽灵设备
        if (ids.includes('full_radar')) {
            const resultEl = document.getElementById('result-full_radar');
            if (resultEl) resultEl.innerHTML = '';
            // 清空设备列表容器
            const deviceContainer = document.getElementById('deviceListContainer');
            if (deviceContainer) deviceContainer.innerHTML = '';

            // 【v19 流式双栈路由表】点击瞬间预创建 topo-unified-body,确保 test_progress_dual 能实时写入
            window._tracertHopsV4 = {};
            window._tracertHopsV6 = {};
            // 清空流式雷达列表
            var streamDiv = document.getElementById('radar-topo-stream');
            if (streamDiv) streamDiv.innerHTML = '';
            // 【v30 物理单源】仅清空子容器内容,不覆写 radar-lists-container(其结构由transfer.html承载)
            var topoBody = document.getElementById('topo-unified-body');
            if (topoBody) {
                topoBody.innerHTML = '<div style="color:#d4a72c;font-style:italic;font-size:11px;padding:4px">正在启动双栈路由探测... <i class="fas fa-spinner fa-spin" style="margin-left:4px;color:#d4a72c"></i></div>';
            }
            var lanArea = document.getElementById('lan-devices-area');
            if (lanArea) lanArea.innerHTML = '<div style="color:#d4a72c;font-style:italic;font-size:11px;padding:4px">设备雷达正在并发扫网... <i class="fas fa-spinner fa-spin" style="margin-left:4px;color:#d4a72c"></i></div>';
            var drc = document.getElementById('diagReportContainer');
            if (drc) drc.innerHTML = '<div style="font-size:12px;color:#d4a72c;font-weight:bold"><i class="fas fa-shield-alt"></i> 自检中... <i class="fas fa-spinner fa-spin" style="margin-left:4px"></i></div>';

            diagAddLog('[已清空] 已清空旧设备列表,准备实时扫描');
        }

        try {
            // 【连接保障】Promise等待WebSocket OPEN
            await ensureDiagWsConnected();

            // 状态锁:禁用按钮
            diagState.running = true;
            window._diagExpected = Math.max(1, ids.length);
            window._diagDone = 0;
            if (typeof setDiagRing === 'function') setDiagRing(0, 'running');
            const firstId = ids[0];
            disableAllTestButtons(ids.length > 1 ? 'all' : firstId);

            // 统计计次
            diagStats.runs++;

            // 【修正】不在此处激活进度条!等 WebSocket test_start 传入 estimated_time 后再激活
            // ids.forEach(id => activateLaserBar(id));  // 移除这行!

            // 仅激活卡片边框和原理文字(不涉及进度条)
            ids.forEach(id => {
                const card = document.getElementById(`test-${id}`);
                if (card) card.style.borderColor = '#f3f4f6';
                const principle = document.getElementById(`principle-${id}`);
                if (principle) principle.className = 'test-principle running';
            });

            // 日志
            const modeStr = ids.length > 1 ? '全量并行' : '单项';
            diagAddLog(`[${modeStr}] 启动网络检测`);

            // 【Gemini多网卡参数】如果包含full_radar,获取用户选中的网卡IP
            let interfaceIp = null;
            if (ids.includes('full_radar')) {
                const select = document.getElementById('interfaceSelect');
                if (select && select.value) {
                    interfaceIp = select.value;
                    diagAddLog(`[网卡锁定] ${interfaceIp}`);
                }
            }

            // 【Gemini靶向参数注入】如果包含link_stability,获取用户自定义目标IP
            // 【Gemini靶向参数注入】传入targets到全量检测
            let targetsObj = null;
            if (targets) {
                targetsObj = targets;
                diagAddLog(`[靶向锁定] 本地:${targets.local} 光猫:${targets.modem} 国内:${targets.domestic} 国际:${targets.overseas} 自定义靶点:${targets.custom} 追踪:${targets.custom_trace||'(默认)'}`);
                // 【Tracert自动装填标记】等待test_complete后自动填入Hop1/2
                if (targets.custom_trace && ids.includes('full_radar')) {
                    window._pendingTraceAutoFill = targets;
                }
            }

            // 【原子化指令】统一发送
            const payload = ids.length > 1
                ? {type: 'start_all', interface_ip: interfaceIp, targets: targetsObj}
                : {type: 'start_single', test_id: ids[0], interface_ip: interfaceIp, targets: targetsObj};
            diagWs.send(JSON.stringify(payload));

        } catch (e) {
            diagAddLog('[检测异常] ' + e.message, true);
            diagState.running = false;
            enableAllTestButtons();
        }
    }

    // 【Gemini简化】单项检测按钮入口
    function diagRunTest(testId) {
        triggerDiagnostic([testId]);
    }

    // 【Gemini简化】一键并行测试入口
    // 【Gemini单一事实来源】动态提取全量测试ID
    function diagRunAllTests() {
        const allIds = diagTests.map(t => t.id);
        triggerDiagnostic(allIds);
    }

    // 【Gemini高频持续】链路波动示波器专属高频监控(100ms-1000ms)
    // 【Gemini对象句柄直连】切换高频持续测试 - 不依赖ID查询
    var highFreqRunning = false;  // 全局状态标记(var提升,evaluate可访问)

    function diagToggleHighFreqLinkTest(btn, testId) {
        // 【修复】使用WebSocket持续监控而不是旧轮询逻辑
        console.log('%c[持续监控] 启动WebSocket心跳循环', 'background:#f3f4f6;color:#fff;padding:2px 5px;font-weight:bold');
        startMatrixHeartbeat();
    }

    // 【保留旧函数兼容】
    function diagRunHighFreqLinkTest(btn, testId) {
        diagToggleHighFreqLinkTest(btn, testId);
    }

    // 【Gemini简化】普通卡片测试按钮入口
    function diagRunTest(testId) {
        triggerDiagnostic([testId]);
    }

    // 【Gemini物理结果处理】统一处理测试完成
    function handleTestComplete(testId, d) {
        diagState.running = false;
        enableAllTestButtons();

        if (d.error) {
            diagAddLog(d.error, true);
            handleTestError(testId);
            return;
        }

        // 【Gemini量子跳跃】瞬间拉到100%,transition改为0.2s
        const laserEnd = document.getElementById(`laser-${d.test_id}`);
        const statusClass = d.result.status === 'ok' ? 'complete' : d.result.status === 'error' ? 'error' : 'complete';
        if (laserEnd) {
            laserEnd.style.transition = 'width 0.2s ease-out';
            laserEnd.style.width = '100%';
            laserEnd.className = 'laser-bar ' + statusClass;
        }
        // 卡片边框变色
        const cardEnd = document.getElementById(`test-${d.test_id}`);
        if (cardEnd) {
            const borderColor = d.result.status === 'ok' ? '#22c55e' : d.result.status === 'error' ? '#e06c6c' : '#f3f4f6';
            cardEnd.style.borderColor = borderColor;
        }
        // 原理金黄确认
        const principleEnd = document.getElementById(`principle-${d.test_id}`);
        if (principleEnd) {
            principleEnd.className = 'test-principle complete';
        }
        diagUpdateTestCard(d.test_id, d.result);
        showGeekPanel(d.test_id, d.result);
        diagAddLog(`[${d.name}] ${d.result.msg}`);
    }

    function handleTestError(testId) {
        diagState.running = false;
        enableAllTestButtons();

        const laserErr = document.getElementById(`laser-${testId}`);
        if (laserErr) {
            laserErr.style.transition = 'width 0.2s ease-out';
            laserErr.style.width = '100%';
            laserErr.className = 'laser-bar error';
        }
        const cardErr = document.getElementById(`test-${testId}`);
        if (cardErr) {
            cardErr.style.borderColor = '#e06c6c';
        }
    }

    function disableAllTestButtons(runningTestId) {
        // 【Gemini按钮状态机】测试按钮显示"检测中...",持续按钮置灰
        document.querySelectorAll('.test-card').forEach(card => {
            const testId = card.id.replace('test-', '');
            const buttons = card.querySelectorAll('.test-actions button');
            if (buttons.length >= 2) {
                const testBtn = buttons[0];
                const continuousBtn = buttons[1];

                if (testId === runningTestId) {
                    // 当前检测的卡片:测试按钮显示"检测中..."
                    testBtn.disabled = true;
                    testBtn.textContent = '检测中...';
                    testBtn.style.opacity = '0.7';
                    continuousBtn.disabled = true;
                    continuousBtn.style.opacity = '0.4';
                } else {
                    // 其他卡片:全部置灰
                    testBtn.disabled = true;
                    testBtn.style.opacity = '0.4';
                    continuousBtn.disabled = true;
                    continuousBtn.style.opacity = '0.4';
                }
            }
        });
        // 控制行按钮也禁用
        document.querySelectorAll('.control-row button').forEach(btn => {
            btn.disabled = true;
        });
    }

    function enableAllTestButtons() {
        // 【Gemini按钮恢复】恢复原始状态
        document.querySelectorAll('.test-actions button').forEach((btn, i) => {
            btn.disabled = false;
            btn.style.opacity = '1';
            // 恢复原始文本(奇数索引是"持续",偶数索引是"测试")
            btn.textContent = i % 2 === 0 ? '测试' : '持续';
        });
        document.querySelectorAll('.control-row button').forEach(btn => {
            btn.disabled = false;
        });
    }

    function diagStopAllTests() {
        fetch('/net_diag/stop', {method: 'POST'});
        diagStopContinuous();
        if (diagPollInterval) {
            clearInterval(diagPollInterval);
            diagPollInterval = null;
        }
        // 【v51b】同时停止IP监控矩阵
        if (isMatrixRunning && diagWs && diagWs.readyState === WebSocket.OPEN) {
            window.isIntentionalClosure = true;
            diagWs.send(JSON.stringify({ type: 'stop_matrix' }));
            isMatrixRunning = false;
            var btn = document.getElementById('startMatrixBtn');
            if (btn) {
                btn.innerHTML = '<i class="fas fa-chart-line"></i> 启动IP监控';
                btn.style.background = 'linear-gradient(135deg, #f3f4f6, #9ba3ad)';
            }
            var btn2 = document.getElementById('matrixControlBtn');
            if (btn2) {
                btn2.innerHTML = '<i class="fas fa-chart-line"></i> 启动IP监控';
                btn2.style.background = 'linear-gradient(135deg, #f3f4f6, #9ba3ad)';
            }
            var pillBadgeS = document.getElementById('check-pillars');
            if (pillBadgeS) {
                pillBadgeS.innerHTML = '<span style="color:#22c55e">✓</span> 链路:监控已停止';
                pillBadgeS.style.boxShadow = '0 0 4px rgba(34,197,94,0.15)';
                pillBadgeS.style.borderColor = '#1f262e';
            }
        }
        const glow = document.getElementById('progressGlow');
        if (glow) glow.style.display = 'none';
        diagUpdateProgress(0, '测试已停止');
    }

    function diagClearResults() {
        diagInitTestCards();

        // 【v36 折叠控制】清空时隐藏IP监控 + 收拢诊断面板
        var ipSec = document.getElementById('ip-monitor-section');
        if (ipSec) { ipSec.style.display = 'none'; }
        var coll = document.getElementById('diag-collapsible-results');
        if (coll) { coll.style.display = 'none'; }

        const progressLog = document.getElementById('progressLog');
        if (progressLog) progressLog.innerHTML = '已清空结果';
        const progressBar = document.getElementById('progressBar');
        if (progressBar) progressBar.style.width = '0%';
        const historyList = document.getElementById('historyList');
        if (historyList) historyList.innerHTML = '<div class="history-item"><span class="history-time">暂无记录</span><span class="history-result">-</span></div>';
        diagStats = { runs: 0, success: 0, errors: 0, latencies: [] };
        diagHistory = [];
        diagUpdateStatsDisplay();
    }

    function diagStartContinuous() {
        const intervalInput = document.getElementById('continuousInterval');
        const interval = intervalInput ? parseInt(intervalInput.value) || 30 : 30;
        const startBtn = document.getElementById('continuousStartBtn');
        const stopBtn = document.getElementById('continuousStopBtn');
        if (startBtn) startBtn.style.display = 'none';
        if (stopBtn) stopBtn.style.display = 'inline-block';

        // 【Gemini时间重叠锁】使用wrapper函数检查running状态
        diagContinuousTimer = setInterval(() => {
            // 【物理防线】上一次没跑完,这一次绝对不准动
            if (diagState.running) {
                diagAddLog('[时间重叠锁] 上次检测未完成,跳过本轮');
                return;
            }
            diagRunAllTests();
        }, interval * 1000);

        diagRunAllTests();  // 立即执行第一轮
        diagAddLog(`[指挥中心] 持续监控启动,间隔 ${interval}s`);
    }

    function diagRunContinuousTest(testId) {
        const intervalInput = document.getElementById('continuousInterval');
        const interval = intervalInput ? parseInt(intervalInput.value) || 30 : 30;
        if (diagContinuousTimer) clearInterval(diagContinuousTimer);
        const startBtn = document.getElementById('continuousStartBtn');
        const stopBtn = document.getElementById('continuousStopBtn');
        if (startBtn) startBtn.style.display = 'none';
        if (stopBtn) stopBtn.style.display = 'inline-block';

        // 【Gemini时间重叠锁】单项持续监控
        diagContinuousTimer = setInterval(() => {
            // 【物理防线】上一次没跑完,这一次绝对不准动
            if (diagState.running) {
                diagAddLog('[时间重叠锁] 上次检测未完成,跳过本轮');
                return;
            }
            diagRunTest(testId);
        }, interval * 1000);

        diagRunTest(testId);  // 立即执行第一轮
        diagAddLog(`[单项持续] ${testId} 监控启动,间隔 ${interval}s`);
    }

    function diagStopContinuous() {
        if (diagContinuousTimer) {
            clearInterval(diagContinuousTimer);
            diagContinuousTimer = null;
        }
        const startBtn = document.getElementById('continuousStartBtn');
        const stopBtn = document.getElementById('continuousStopBtn');
        if (startBtn) startBtn.style.display = 'inline-block';
        if (stopBtn) stopBtn.style.display = 'none';
        diagAddLog('持续监控已停止');
    }

    function diagUpdateProgress(percent, log) {
        const progressBar = document.getElementById('progressBar');
        const progressText = document.getElementById('progressText');
        if (progressBar) progressBar.style.width = percent + '%';
        if (progressText) progressText.textContent = percent + '%';
        if (typeof setDiagRing === 'function') setDiagRing(percent, 'running');
        diagAddLog(log);
    }

    function diagAddLog(msg, isError = false) {
        const log = document.getElementById('progressLog');
        if (!log) return;
        const color = isError ? '#e06c6c' : '#888';
        log.innerHTML += `<div style="color:${color}">${new Date().toLocaleTimeString()} ${escapeHtml(msg)}</div>`;
        log.scrollTop = log.scrollHeight;
    }

    function diagUpdateTestCard(testId, result) {
        const card = document.getElementById(`test-${testId}`);
        if (!card) return;

        // 【Gemini动态栅格】按需膨胀:有数据或运行中才独占一行
        if (testId === 'full_radar') {
            const hasData = (result.raw_data && (result.raw_data.topology?.length > 0 || result.raw_data.L2_Devices?.length > 0));
            const isRunning = diagState.running;

            if (hasData || isRunning) {
                card.classList.add('is-expanded');
            } else {
                card.classList.remove('is-expanded');
            }
        }

        // 【Gemini交通灯状态机】多维视觉反馈
        // 1. 清理旧边框类
        card.classList.remove('border-ok', 'border-warning', 'border-error', 'running', 'success', 'warning', 'error');

        // 2. 解析状态
        const statusVal = result.status;
        const isRunning = diagState.running;

        // 【警报升级】底噪 danger 强制覆写卡片状态
        let finalStatus = statusVal;
        if (testId === 'full_radar' && result.raw_data?.environmental_noise?.status === 'danger') {
            finalStatus = 'error';  // 底噪风暴强制报错
        }

        // 3. 【Gemini清理】先清空旧痕迹
        const status = document.getElementById('status-' + testId);
        if (status) {
            status.innerHTML = ''; // 抹除一切旧Badge残留
        }

        // 4. 驱动视觉变化
        if (status) {
            if (isRunning) {
                card.classList.add('running');
                status.innerHTML = '<span class="status-badge state-scanning">Scanning</span>';
            } else if (finalStatus === 'ok') {
                card.classList.add('border-ok', 'success');
                status.innerHTML = '<span class="status-badge state-ok">Passed</span>';
            } else if (finalStatus === 'warning') {
                card.classList.add('border-warning', 'warning');
                status.innerHTML = '<span class="status-badge state-warning">Warning</span>';
            } else if (finalStatus === 'error') {
                card.classList.add('border-error', 'error');
                status.innerHTML = '<span class="status-badge state-error">Network Storm!</span>';
            } else {
                status.innerHTML = '<span class="status-badge state-ready">Ready</span>';
            }
        }

        const resultDiv = document.getElementById(`result-${testId}`);
        const detail = document.getElementById(`detail-${testId}`);
        // 【Gemini底部状态文字区】将msg更新到底部专用区域
        const msgDiv = document.getElementById(`msg-${testId}`);
        if (msgDiv) {
            msgDiv.innerHTML = escapeHtml(result.msg || result.status || '');
            // 根据状态变色背景和边框
            if (result.status === 'ok') {
                msgDiv.style.color = '#22c55e';
                msgDiv.style.background = 'rgba(34,197,94,0.1)';
                msgDiv.style.borderLeftColor = '#22c55e';
            } else if (result.status === 'warning') {
                msgDiv.style.color = '#f3f4f6';
                msgDiv.style.background = 'rgba(155,163,173,0.1)';
                msgDiv.style.borderLeftColor = '#f3f4f6';
            } else if (result.status === 'error') {
                msgDiv.style.color = '#e06c6c';
                msgDiv.style.background = 'rgba(224,108,108,0.1)';
                msgDiv.style.borderLeftColor = '#e06c6c';
            } else {
                msgDiv.style.color = '#888';
                msgDiv.style.background = 'rgba(0,0,0,0.3)';
                msgDiv.style.borderLeftColor = '#f3f4f6';
            }
        }
        // 保留resultDiv用于其他信息显示
        if (resultDiv) {
            resultDiv.innerHTML = '';  // 清空,避免重复显示
        }

        let geekHTML = '';
        if (result.raw_data) {
            geekHTML = `<div style="margin-top:10px;padding:10px;background:#0b0e11;border-radius:6px;border:1px solid #222">
                <div style="color:#f3f4f6;font-size:11px;margin-bottom:5px">底层探针数据:</div>
                <pre style="color:#888;font-size:10px;font-family:monospace;white-space:pre-wrap;margin:0">${JSON.stringify(result.raw_data, null, 2)}</pre>
            </div>`;
        }
        if (result.fix_guide) {
            geekHTML += `<div style="margin-top:8px;padding:8px;background:#12161b;border-radius:6px">
                <div style="color:#d4a72c;font-size:11px">排障执行建议:</div>
                <div style="color:#aaa;font-size:12px;margin-top:4px">${result.fix_guide}</div>
            </div>`;
        }

        if (detail) detail.innerHTML = (result.detail || '') + geekHTML;

        // 【Gemini延迟统计】仅统计Tracert耗时
        if (testId === 'loop' && result.raw_data && result.raw_data.duration) {
            const latencyMs = parseInt(result.raw_data.duration.replace('s', '')) * 1000;
            if (latencyMs > 0) diagStats.latencies.push(latencyMs);
        }

        // 统计显示更新
        diagUpdateStatsDisplay();
    }

    function diagUpdateStatsDisplay() {
        // 【Gemini工业级仪表盘】大号等宽字体渲染统计值
        const statRuns = document.getElementById('statRuns');
        const statSuccess = document.getElementById('statSuccess');
        const statLatency = document.getElementById('statLatency');
        const statErrors = document.getElementById('statErrors');

        if (statRuns) {
            statRuns.textContent = diagStats.runs;
            statRuns.style.fontFamily = 'Consolas, monospace';
            statRuns.style.fontSize = '24px';
            statRuns.style.color = '#f3f4f6';
        }

        // 成功率计算
        const successRate = diagStats.success + diagStats.errors > 0
            ? Math.round(diagStats.success / (diagStats.success + diagStats.errors) * 100)
            : 0;
        if (statSuccess) {
            statSuccess.textContent = successRate > 0 ? successRate + '%' : '-';
            statSuccess.style.fontFamily = 'Consolas, monospace';
            statSuccess.style.fontSize = '24px';
            statSuccess.style.color = successRate >= 80 ? '#22c55e' : successRate >= 50 ? '#d4a72c' : '#e06c6c';
        }

        // 平均延迟(仅统计Tracert耗时)
        const avgLatency = diagStats.latencies.length > 0
            ? Math.round(diagStats.latencies.reduce((a,b)=>a+b,0)/diagStats.latencies.length)
            : 0;
        if (statLatency) {
            statLatency.textContent = avgLatency > 0 ? avgLatency + 'ms' : '-';
            statLatency.style.fontFamily = 'Consolas, monospace';
            statLatency.style.fontSize = '24px';
            statLatency.style.color = avgLatency < 500 ? '#22c55e' : avgLatency < 1000 ? '#d4a72c' : '#e06c6c';
        }

        if (statErrors) {
            statErrors.textContent = diagStats.errors;
            statErrors.style.fontFamily = 'Consolas, monospace';
            statErrors.style.fontSize = '24px';
            statErrors.style.color = diagStats.errors > 0 ? '#e06c6c' : '#22c55e';
        }
    }

    function diagAddHistory(overall) {
        // 【V9.0】运行时安全气囊:防止 undefined 传入导致控制台刷屏
        if (!overall || typeof overall.msg !== 'string') {
            console.warn('[自愈] diagAddHistory 收到异常参数,已拦截', overall);
            return;
        }
        try {
        const item = {
            time: new Date().toLocaleTimeString(),
            msg: overall.msg,
            score: overall.score,
            status: overall.status,
            results: overall.results  // 保存详细结果用于联动
        };
        diagHistory.unshift(item);

        // 【Gemini限制】历史记录截断为5条
        if (diagHistory.length > 5) diagHistory.pop();

        const list = document.getElementById('historyList');
        if (!list) return;

        // 【Gemini审美准则】颜色标记 + 详情按钮联动
        list.innerHTML = diagHistory.map((h, idx) => {
            const statusColor = h.status === 'ok' ? '#22c55e' : h.status === 'error' ? '#e06c6c' : '#d4a72c';
            const statusIcon = h.status === 'ok' ? 'fa-check' : h.status === 'error' ? 'fa-times' : 'fa-exclamation';
            return `
                <div class="history-item" style="display:flex;justify-content:space-between;padding:8px 0;border-bottom:1px solid #222;align-items:center">
                    <span style="color:#888;font-family:Consolas,monospace;font-size:11px">${h.time}</span>
                    <span style="color:${statusColor};font-family:Consolas,monospace;font-size:12px;flex:1;margin-left:8px">
                        <i class="fas ${statusIcon}" style="font-size:10px"></i> ${h.msg}
                    </span>
                    <button onclick="showHistoryDetail(${idx})" style="background:#12161b;border:1px solid #333;color:#888;font-size:11px;padding:2px 6px;border-radius:4px;cursor:pointer">
                        详情
                    </button>
                </div>
            `;
        }).join('');
        } catch(e) {
            console.warn('[自愈] diagAddHistory 内部异常已拦截:', e);
        }
    }

    function showHistoryDetail(idx) {
        const historyItem = diagHistory[idx];
        if (!historyItem || !historyItem.results) return;

        // 【联动】展开所有测试卡片的极客面板
        for (const [testId, result] of Object.entries(historyItem.results)) {
            diagUpdateTestCard(testId, result);
            showGeekPanel(testId, result);
        }
        diagAddLog(`[历史] 查看第${idx+1}条记录详情`);
    }

    // ========== WebSocket实时诊断(替代HTTP轮询) ==========

    var diagWs = null;
    var diagWsConnected = false;
    // diagHistory, diagStats 已在上方声明

    // 【Gemini连接保障】基于Promise的WebSocket连接确保
    async function ensureDiagWsConnected() {
        if (diagWs && diagWs.readyState === WebSocket.OPEN) return true;

        return new Promise((resolve, reject) => {
            if (!diagWs) connectDiagWs();

            let attempts = 0;
            const check = setInterval(() => {
                attempts++;
                if (diagWs && diagWs.readyState === WebSocket.OPEN) {
                    clearInterval(check);
                    diagWsConnected = true;
                    resolve(true);
                }
                if (attempts > 50) {  // 5秒超时
                    clearInterval(check);
                    reject(new Error("连接建立超时"));
                }
            }, 100);
        });
    }

    function connectDiagWs() {
        if (diagWs) return;

        const wsUrl = `${location.protocol === 'https:' ? 'wss:' : 'ws:'}//${location.host}/net_diag/ws`;
        diagWs = new WebSocket(wsUrl);

        diagWs.onopen = () => {
            diagWsConnected = true;
            console.log('[诊断] WebSocket已连接');
        };

        diagWs.onmessage = (event) => {
            const data = JSON.parse(event.data);
            handleDiagMessage(data);
        };

        diagWs.onerror = (err) => {
            console.error('[诊断] WebSocket错误:', err);
            diagWsConnected = false;
        };

        diagWs.onclose = (evt) => {
            // 【看门狗屏蔽】如果是用户主动停止,不触发复活探针
            if (window.isIntentionalClosure) {
                window.isIntentionalClosure = false;  // 用完即弃
                diagWs = null;  // 【关键修复】复位diagWs,允许下次创建新连接
                diagWsConnected = false;
                console.log('[标记] 用户主动停止,连接已复位');
                return;
            }

            // 【V82】鉴权类关闭不触发复活探针
            handleWsClosed(evt, 'diag');

            diagWsConnected = false;
            diagWs = null;
            console.log('[诊断] WebSocket已断开');
        };
    }

    function handleDiagMessage(data) {
        switch(data.type) {
            case 'log':
                if (data && data.msg) diagAddLog(data.msg);
                break;

            case 'test_start':
                // 【修正】从后端 estimated_time 动态解析并激活进度条
                const estFromBackend = data.estimated_time || null;
                activateLaserBar(data.test_id, estFromBackend);  // 动态绑定预估时间

                // 【v16 全视野流式展现】不再隐藏任何容器,测试期间页面保持完整可视
                // 【流式重置】清空上一轮追踪节点
                const streamReset = document.getElementById('radar-topo-stream');
                if (streamReset) streamReset.innerHTML = '';
                const cardStartWs = document.getElementById(`test-${data.test_id}`);
                if (cardStartWs) {
                    cardStartWs.style.borderColor = '#f3f4f6';
                }
                const principleStartWs = document.getElementById(`principle-${data.test_id}`);
                if (principleStartWs) {
                    principleStartWs.className = 'test-principle running';
                }
                diagAddLog(`[${data.name}] 启动,预计 ${estFromBackend || '未知'}`);
                break;

            case 'test_progress':
                // 【20261015】网络深度体检三件套进度回显
                if (data.test_id && window._netAuditIds && window._netAuditIds.indexOf(data.test_id) >= 0) { window._auditProgSeen = true; try { window.setAuditRow(data.test_id, 'run', (data.progress || 0) + '% · ' + (data.msg || '检测中')); } catch (e) {} }
                // 【v10】旧单轨路由追踪已物理删除,此分支闲置
                break;

                case 'test_progress_dual':
                    {
                        const stack = data.stack;
                        const hNum = data.hop;
                        const hIp = data.ip;
                        if (!window._tracertHopsV4) window._tracertHopsV4 = {};
                        if (!window._tracertHopsV6) window._tracertHopsV6 = {};
                        // 超时跳(ip=*)也写入hash,防止永远显示"探测中..."小菊花
                        if (stack === 'v4') window._tracertHopsV4[hNum] = hIp;
                        if (stack === 'v6') window._tracertHopsV6[hNum] = hIp;

                        const body = document.getElementById('topo-unified-body');
                        if (body) {
                            if (body.innerHTML.indexOf('等待') >= 0 || body.innerHTML.indexOf('暂无') >= 0) {
                                body.innerHTML = '';
                            }

                            var v4Now = window._tracertHopsV4[hNum];
                            var v6Now = window._tracertHopsV6[hNum];
                            var aliasIp = (v4Now && v4Now !== '*') ? v4Now : v6Now;
                            var nodeAlias = classifyNodeAlias(aliasIp, hNum, (v4Now && v4Now !== '*') ? v6Now : null);

                            var row = document.getElementById('topo-row-' + hNum);
                            if (!row) {
                                row = document.createElement('div');
                                row.id = 'topo-row-' + hNum;
                                row.className = 'topo-row status-pending';
                                row.style.cssText = 'display:grid;grid-template-columns:40px 120px 1fr 1fr;align-items:center;padding:4px 0;border-bottom:1px dashed #1f262e;gap:8px';
                                body.appendChild(row);
                            }

                            var v4Val = window._tracertHopsV4[hNum];
                            var v6Val = window._tracertHopsV6[hNum];
                            // 渲染:IP为*显示超时标记,undefined表示该栈未探测过
                            var fmtDual = function(val, color, spinnerColor) {
                                if (val === '*') return '<span style="color:#888;font-style:italic">* (超时)</span>';
                                if (val && val !== '*') {
                                    var btn = '<span onclick="addManualIPMonitor(\'' + val + '\')" style="margin-left:4px;cursor:pointer;color:' + color + '" title="添加监控">➕</span>';
                                    return val + ' ' + btn;
                                }
                                return '<span style="color:' + spinnerColor + ';font-style:italic">探测中... <i class="fas fa-spinner fa-spin" style="font-size:9px"></i></span>';
                            };
                            var v4Display = fmtDual(v4Val, '#22c55e', '#d4a72c') + '<div id="topo-stat-v4-' + hNum + '" style="font-size:9px;color:#888;margin-top:2px"></div>' + '<div id="topo-meta-v4-' + hNum + '" style="font-size:9px;color:#9ba3ad;margin-top:1px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis"></div>';
                            var v6Display = fmtDual(v6Val, '#9ba3ad', '#9ba3ad') + '<div id="topo-stat-v6-' + hNum + '" style="font-size:9px;color:#888;margin-top:2px"></div>' + '<div id="topo-meta-v6-' + hNum + '" style="font-size:9px;color:#9ba3ad;margin-top:1px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis"></div>';

                            // 【v57 状态机】任一栈拿到定型结果(IP 或超时*)即解除挂起
                            if (v4Val === '*' || (v4Val && v4Val !== '*') || v6Val === '*' || (v6Val && v6Val !== '*')) {
                                if (row.classList) row.classList.remove('status-pending');
                            }

                            row.innerHTML = '<div style="text-align:center;color:#888;font-weight:bold">' + hNum + '</div><div style="color:#d7dbe0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis" title="' + nodeAlias + '">' + nodeAlias + '</div><div style="font-family:monospace;font-size:11px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;color:#22c55e" title="' + (v4Val === '*' ? '超时' : (v4Val || '')) + '">' + v4Display + '</div><div style="font-family:monospace;font-size:11px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;color:#9ba3ad" title="' + (v6Val === '*' ? '超时' : (v6Val || '')) + '">' + v6Display + '</div>';

                            // 【V75】行重写后恢复已填充的统计(后到的 v4/v6 消息会重写整行,不能清掉已完成的统计)
                            if (v4Val && v4Val !== '*' && window._mtrRows && window._mtrRows['v4|' + v4Val]) {
                                _mtrFillStat({ hop: hNum, ip: v4Val, stack: 'v4' }, window._mtrRows['v4|' + v4Val]);
                            }
                            if (v6Val && v6Val !== '*' && window._mtrRows && window._mtrRows['v6|' + v6Val]) {
                                _mtrFillStat({ hop: hNum, ip: v6Val, stack: 'v6' }, window._mtrRows['v6|' + v6Val]);
                            }
                            // 【V80】行重写后恢复 PTR/归属
                            if (v4Val && v4Val !== '*' && window._hopMeta && window._hopMeta['v4|' + v4Val]) {
                                _mtrFillMeta(hNum, 'v4', window._hopMeta['v4|' + v4Val]);
                            }
                            if (v6Val && v6Val !== '*' && window._hopMeta && window._hopMeta['v6|' + v6Val]) {
                                _mtrFillMeta(hNum, 'v6', window._hopMeta['v6|' + v6Val]);
                            }

                            // 【V72c TUN代理检测】任一栈出现 198.18/198.19 虚拟网关 → 动态提示(幂等,只插一次)
                            if ((v4Val && (v4Val.indexOf('198.18.') === 0 || v4Val.indexOf('198.19.') === 0)) || (v6Val && (v6Val.indexOf('198.18.') === 0 || v6Val.indexOf('198.19.') === 0))) {
                                if (!document.getElementById('tun-hijack-tip')) {
                                    var tipDiv = document.createElement('div');
                                    tipDiv.id = 'tun-hijack-tip';
                                    tipDiv.style.cssText = 'color:#d4a72c;font-size:10px;margin-top:4px;padding:4px 6px;background:rgba(212,167,44,0.12);border-radius:3px';
                                    tipDiv.innerHTML = '⚠ 检测到代理软件(TUN/Fake-IP)接管网络,当前为虚拟网关路径,非真实链路。请关闭VPN或切换系统代理模式后重新诊断。';
                                    body.parentNode.insertBefore(tipDiv, body.nextSibling);
                                }
                            }

                            // 预创建下一行(即使当前是超时跳,也可能有后面的跳,始终预创直到到达终点)
                            var nextH = hNum + 1;
                            if (!document.getElementById('topo-row-' + nextH) && hNum < 15) {
                                var nextRow = document.createElement('div');
                                nextRow.id = 'topo-row-' + nextH;
                                nextRow.className = 'topo-row status-pending';
                                nextRow.style.cssText = 'display:grid;grid-template-columns:40px 120px 1fr 1fr;align-items:center;padding:4px 0;border-bottom:1px dashed #1f262e;gap:8px';
                                body.appendChild(nextRow);
                                var nextAlias = '待探测';
                                nextRow.innerHTML = '<div style="text-align:center;color:#888;font-weight:bold">' + nextH + '</div><div style="color:#888;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">' + nextAlias + '</div><div style="color:#d4a72c;font-style:italic;font-size:10px">探测中... <i class="fas fa-spinner fa-spin" style="font-size:9px"></i></div><div style="color:#9ba3ad;font-style:italic;font-size:10px">探测中... <i class="fas fa-spinner fa-spin" style="font-size:9px"></i></div>';
                            }
                        }
                    }
                    // 【V67b 恢复】路由追踪完成后只装填 Hop1（通过 addManualIPMonitor 在 test_complete / complete 统一处理，这里不做）
                    break;


            case 'test_complete':
                // 【Gemini量子跳跃】瞬间拉到100%,transition改为0.2s
                window._diagDone = (window._diagDone || 0) + 1;
                if (typeof setDiagRing === 'function') {
                    var _dp = window._diagExpected ? Math.min(99, window._diagDone / window._diagExpected * 100) : 10;
                    setDiagRing(_dp, 'running');
                }
                const laserEndWs = document.getElementById(`laser-${data.test_id}`);
                const statusClassWs = data.data.status === 'ok' ? 'complete' : data.data.status === 'error' ? 'error' : 'complete';
                if (laserEndWs) {
                    laserEndWs.style.transition = 'width 0.2s ease-out';
                    laserEndWs.style.width = '100%';
                    laserEndWs.className = 'laser-bar ' + statusClassWs;
                }
                // 【Gemini卡片边框】根据结果变色 + 红色警戒模式
                const cardEndWs = document.getElementById(`test-${data.test_id}`);
                if (cardEndWs) {
                    const borderColorWs = data.data.status === 'ok' ? '#22c55e' : data.data.status === 'error' ? '#e06c6c' : '#f3f4f6';
                    cardEndWs.style.borderColor = borderColorWs;
                    // 【红色警戒】error状态时添加danger-mode类
                    if (data.data.status === 'error') {
                        cardEndWs.classList.add('danger-mode');
                    } else {
                        cardEndWs.classList.remove('danger-mode');
                    }
                }
                // 【Gemini原理金黄】检测完成,原理文字确认为金黄色
                const principleEndWs = document.getElementById(`principle-${data.test_id}`);
                if (principleEndWs) {
                    principleEndWs.className = 'test-principle complete';
                }
                diagUpdateTestCard(data.test_id, data.data);
                showGeekPanel(data.test_id, data.data);

                // 【20260915】全量雷达完成即刷新"上次诊断 N 台"徽章 (不依赖渲染路径)
                if (data.test_id === 'full_radar' && data.data && data.data.raw_data) {
                    window._fullRadarActive = false;  // 【20260926】整轮检测已完成
                    // 【v178】存最近一次检测的原始数据, 供状态小卡片点击详情使用(不依赖卡片渲染路径)
                    try { window._lastRadar = data.data.raw_data; window._lastRadarTs = Date.now(); } catch (e) {}
                    var _scanSum = data.data.raw_data.Audit_Summary || {};
                    window.setLastScanBadge(_scanSum.device_count || (data.data.raw_data.L2_Devices || []).length, Date.now());
                    // 【20260916】保存有序拓扑节点(卡顿检测装配用): 带跳号+私网标记, 供单栈序列装配
                    if (window._captureTopoNodes) window._captureTopoNodes((data.data.raw_data.L3_Topology || []).concat(data.data.raw_data.L3_Topology_V6 || []), window._lastTraceTarget);
                }

                // 【测试完成后】显示持续监控按钮区和异常日志面板
                if (data.test_id === 'full_radar') {
                    const actionBar = document.getElementById('radar-action-bar');
                    if (actionBar) { actionBar.style.display = 'flex'; }
                    const anomalyPnl = document.getElementById('anomalyLogPanel');
                    if (anomalyPnl) { anomalyPnl.style.display = 'block'; }
                    // 【20260915】静默自动诊断完成后弹常驻悬浮结果条
                    // 20261031 改到 overall 赋值以后再显示，避免分数为空
                }

                // 【流式清洁】测试完成后清空stream列表
                if (data.test_id === 'full_radar') {
                    // 【20260916 B01缺口补丁】域名解析失败时在追踪区给出明确结论（不再静默空白）
                    try {
                        if (data.data && data.data.raw_data && data.data.raw_data.dns_failure) {
                            var tbDns = document.getElementById('topo-unified-body');
                            if (tbDns) {
                                tbDns.innerHTML = '<div style="color:#e06c6c;padding:8px;font-size:12px;line-height:1.6">⚠ 目标域名解析失败，无法开始追踪 —— <b>这本身就是 DNS 问题的信号</b>，请检查本机 DNS 设置或上游 DNS（修复后重跑诊断即可）。</div>';
                            }
                            if (typeof showToast === 'function') showToast('⚠ 目标域名解析失败：这本身就是 DNS 问题的信号', 'error');
                            if (typeof diagAddLog === 'function') diagAddLog('⚠ ' + ((data.data && data.data.msg) || '目标域名解析失败'));
                        }
                    } catch (e) {}
                    const streamDivComp = document.getElementById('radar-topo-stream');
                    if (streamDivComp) streamDivComp.innerHTML = '';
                    // 【V61b】清除残留的"正在启动双栈路由探测"加载动画 div
                    const topoBodyComp = document.getElementById('topo-unified-body');
                    if (topoBodyComp) {
                        Array.from(topoBodyComp.children).forEach(function(child) {
                            if (child.innerText && child.innerText.indexOf('正在启动双栈路由探测') >= 0) {
                                child.remove();
                            }
                        });
                    }
                    // 【V61c】闭合所有 status-pending 行的未填充单元格为"*(超时)",避免卡在"探测中"
                    const pendingRows = topoBodyComp ? topoBodyComp.querySelectorAll('.status-pending') : [];
                    pendingRows.forEach(function(row) {
                        // 遍历所有 td,识别含"探测中"字样或加载动画的单元,填为"*(超时)"
                        Array.from(row.children).forEach(function(td) {
                            if (td.innerText && (td.innerText.indexOf('探测中') >= 0 || td.querySelector('.spinner'))) {
                                td.innerText = '* (超时)';
                                td.classList.remove('status-pending');
                            }
                        });
                        row.classList.remove('status-pending');
                    });
                    // 【v150】把自检结果写到顶部静态自检条(此前这排芯片从未被更新过)
                    try {
                        var _rdc = (data.data && data.data.raw_data) || {};
                        var _noise = _rdc.L2_Environmental || {};
                        var _alerts = _rdc.Security_Alerts || [];
                        var _dd = _rdc.DhcpDns || {};
                        var _isStorm = _noise.status === 'danger';
                        var _hasIp = _alerts.some(function(a) { return (a.security_status || {}).type === 'IP_CONFLICT'; });
                        var _hasSpoof = _alerts.some(function(a) { return (a.security_status || {}).type === 'MAC_SPOOFING'; });
                        var _hasWarn = (_rdc.L2_Devices || []).some(function(x) { var s = x.security_status || {}; return s.level === 'warning' && (s.type === 'MAC_MULTI_IP' || s.type === 'GATEWAY_MULTI_IP'); });
                        var _setChip = function(id, label, valText, lvl, title) {
                            var el = document.getElementById(id);
                            if (!el) return;
                            var c = lvl === 'none' ? '#888' : (lvl === 'red' ? '#e06c6c' : (lvl === 'orange' ? '#e67e22' : (lvl === 'yellow' ? '#d4a72c' : '#22c55e')));
                            var shadow = lvl === 'none' ? '155,163,173' : (lvl === 'red' ? '244,67,54' : (lvl === 'orange' ? '230,126,34' : (lvl === 'yellow' ? '212,167,44' : '76,175,80')));
                            el.style.boxShadow = '0 0 5px rgba(' + shadow + ',0.15)';
                            el.innerHTML = label + ':<span style="color:' + c + ';font-weight:bold">' + valText + '</span>';
                            if (title) el.title = title;
                        };
                        var _hasAlerts = !!_rdc.Security_Alerts;
                        var _hasNoise = !!_rdc.L2_Environmental;
                        _setChip('check-ip-conflict', 'IP冲突', _hasAlerts ? (_hasIp ? '检测到冲突!' : '正常') : '未检测', _hasAlerts ? (_hasIp ? 'red' : 'ok') : 'none');
                        _setChip('check-mac-hijack', 'MAC劫持', _hasAlerts ? (_hasSpoof ? '检测到劫持!' : (_hasWarn ? '需核对' : '正常')) : '未检测', _hasAlerts ? (_hasSpoof ? 'red' : (_hasWarn ? 'yellow' : 'ok')) : 'none');
                        _setChip('check-storm', '广播风暴', _hasNoise ? (_isStorm ? '速率异常!' : '正常') : '未检测', _hasNoise ? (_isStorm ? 'red' : 'ok') : 'none');
                        var _ddH = _dd.dhcp || {}; var _ddD = _dd.dns || {};
                        var _lvT = function(l) { return l === 'none' ? '未检测' : (l === 'red' ? '异常!' : (l === 'orange' ? '有问题' : (l === 'yellow' ? '可优化' : '正常'))); };
                        _setChip('check-dhcp', 'DHCP', _lvT(_ddH.level || 'none'), _ddH.level || 'none', _ddH.msg || '');
                        _setChip('check-dns', 'DNS', _lvT(_ddD.level || 'none'), _ddD.level || 'none', _ddD.msg || '');
                        // 【v178】网卡吞吐芯片同步更新(此前一直静态显示"正常") + 悬停看速率
                        var _nt = document.getElementById('nic-throughput-text');
                        if (_nt) {
                            _nt.innerText = _hasNoise ? (_isStorm ? '异常' : '正常') : '未检测';
                            _nt.style.color = _hasNoise ? (_isStorm ? '#e06c6c' : '#fff') : '#888';
                            var _ntBox = _nt.parentElement;
                            if (_ntBox) _ntBox.title = _hasNoise ? ('速率 ' + (_noise.pps || 0) + ' p/s · 平均包长 ' + (_noise.avg_packet_size || 0) + 'B · ' + (_noise.msg || '') + '（点击看详情）') : '点击查看吞吐详情';
                        }
                        if (_ddH.level && _ddH.level !== 'ok' && _ddH.msg && typeof diagAddLog === 'function') diagAddLog('DHCP: ' + _ddH.msg);
                        if (_ddD.level && _ddD.level !== 'ok' && _ddD.msg && typeof diagAddLog === 'function') diagAddLog('DNS: ' + _ddD.msg);
                    } catch (e) {}
                    // 【v152】同步刷新 DHCP/DNS 设置行
                    if (window.loadDhcpDnsPanel) { try { window.loadDhcpDnsPanel(); } catch (e) {} }
                    // 【v153】排查模式: 自检发现问题音效
                    if ((typeof _hasIp !== 'undefined') && (_hasIp || _hasSpoof || _hasWarn || _isStorm || ((_ddH || {}).level && _ddH.level !== 'ok' && _ddH.level !== 'none') || ((_ddD || {}).level && _ddD.level !== 'ok' && _ddD.level !== 'none')) && window._tsProblem) { try { window._tsProblem('自检发现问题', 'selfcheck'); } catch (e) {} }
                }

                // 【拓扑节点自动装填】Tracert完成后,Hop1→本地网关,Hop2→光猫
                if (data.test_id === 'full_radar' && data.data && data.data.raw_data) {
                    const topo = data.data.raw_data.L3_Topology || data.data.raw_data.L3_Topology || [];
                    if (topo.length >= 1 && topo[0].ip && topo[0].ip !== '*') {
                        const hop1El = document.getElementById('target-local');
                        if (hop1El) hop1El.value = topo[0].ip;
                        diagAddLog(`[自动装填] 本地网关 ← Hop1: ${topo[0].ip}`);
                    }
                    if (topo.length >= 2 && topo[1].ip && topo[1].ip !== '*') {
                        const hop2El = document.getElementById('target-modem');
                        if (hop2El) hop2El.value = topo[1].ip;
                        diagAddLog(`[自动装填] 局域网上行 ← Hop2: ${topo[1].ip}`);
                    }
                    // 【V67b】只自动装填 Hop1 + 尾跳（路由追踪首个可达 + 最后一个可达节点）到 IP 监控
                    if (topo.length >= 1 && window.addManualIPMonitor && typeof window.addManualIPMonitor === 'function') {
                        var v4Topo = topo.filter(function(t) { return t.stack === 'v4' && t.ip && t.ip !== '*'; });
                        var hopsByIP = new Map();
                        v4Topo.forEach(function(t) { if (!hopsByIP.has(t.ip)) hopsByIP.set(t.ip, t.hop); });
                        // Hop1 第一个节点
                        if (v4Topo.length > 0) {
                            var hop1ip = v4Topo[0].ip;
                            if (hop1ip) {
                                setTimeout(function() { window.addManualIPMonitor(hop1ip, { auto: true }); }, 500);
                            }
                        }
                        // 尾跳最后一个节点，不等于 Hop1 才加
                        if (v4Topo.length >= 2) {
                            var tailip = v4Topo[v4Topo.length - 1].ip;
                            if (tailip && tailip !== v4Topo[0].ip) {
                                setTimeout(function() { window.addManualIPMonitor(tailip, { auto: true }); }, 700);
                            }
                        }
                    }
                }
                // 【20261015】网络深度体检三件套: 存结果 + 更新行 + 队列推进
                if (window._netAuditIds && window._netAuditIds.indexOf(data.test_id) >= 0) {
                    try {
                        try { clearTimeout(window._auditWatchdog); } catch (e) {}
                        window._netAuditRunning[data.test_id] = false;
                        window._lastNetAudit[data.test_id] = data.data || {};
                        var _auditSt = (data.data || {}).status || 'error';
                        var _auditMsg = String((data.data || {}).msg || '');
                        if (_auditMsg.length > 42) _auditMsg = _auditMsg.slice(0, 42) + '…';
                        var _tAudit = new Date();
                        var _hm = ('0' + _tAudit.getHours()).slice(-2) + ':' + ('0' + _tAudit.getMinutes()).slice(-2);
                        var _envNote = (!window._auditEnvReady && _auditSt !== 'ok') ? '（未开代理，仅供参考）' : '';
                        window.setAuditRow(data.test_id, _auditSt, _auditMsg + _envNote + '（' + _hm + '）');
                        if (typeof diagAddLog === 'function') diagAddLog('[深度体检] ' + data.test_id + ' → ' + _auditMsg);
                    } catch (e) {}
                    setTimeout(function() { try { window._auditPump(); } catch (e) {} }, 1200);
                }
                break;

            case 'complete':
                // 【v155】自动诊断完成音效(音效/音量/次数就在网络诊断卡片里设置)
                if (window._diagWasAuto) { window._diagWasAuto = false; try { if (window._sndEvent) window._sndEvent('autodiag'); } catch (e) {} }
                if (typeof setDiagRing === 'function') {
                    var _okAll = data.overall && (data.overall.status === 'ok' || Number(data.overall.score) >= 85);
                    setDiagRing(100, _okAll ? 'success' : 'fail');
                }
                // 【Gemini统计】统计更新
                diagState.running = false;  // 释放状态锁
                enableAllTestButtons();  // 释放所有按钮

                // 【V61d】闭合所有行内仍带"探测中"字样/spinner 的单元格为"* (超时)"(不删整行,保留已有数据侧)
                try {
                    var topoBodyAll = document.getElementById('topo-unified-body');
                    if (topoBodyAll) {
                        topoBodyAll.querySelectorAll('[id^="topo-row-"]').forEach(function(row) {
                            Array.from(row.children).forEach(function(td) {
                                if (td.innerText && (td.innerText.indexOf('探测中') >= 0 || td.querySelector('.spinner'))) {
                                    td.innerText = '* (超时)';
                                    td.classList.remove('status-pending');
                                }
                            });
                            row.classList.remove('status-pending');
                        });
                    }
                } catch(e) { /* 自愈安全气囊 */ }

                // 【v57 小菊花闭合】删除仍完全为空的占位整行(两格都是 status-pending 的才删)
                try {
                    var pendingRows = document.querySelectorAll('#topo-unified-body .status-pending');
                    pendingRows.forEach(function(row) {
                        row.remove();
                    });
                } catch(e) { /* 自愈安全气囊 */ }

                // 【v16】全视野常驻,不再操作模糊层
                // 统计分析:根据综合结果更新统计值
                if (data.overall) {
                    window._lastDiagOverall = data.overall;
                    if (window._autoDiagQuiet) {
                        window._autoDiagQuiet = false;
                        setTimeout(function () { if (window.showDiagResultBar) window.showDiagResultBar(); }, 60);
                    }
                    if (window._jmSaveDiagSnapshot) setTimeout(window._jmSaveDiagSnapshot, 80);
                    if (window.jmApplyHealthBorder) setTimeout(window.jmApplyHealthBorder, 160);
                    const overallStatus = data.overall.status || 'ok';
                    if (overallStatus === 'ok') {
                        diagStats.success++;  // 成功次数+1
                    } else if (overallStatus === 'error' || overallStatus === 'warning') {
                        diagStats.errors++;  // 异常次数+1
                    }
                    // 【20260916】总分可见位(红队[71]方案b): 视图顶部徽章(活容器内) + 浮条分数
                    try {
                        var obEl = document.getElementById('diagOverallBadge');
                        if (obEl) {
                            var scoreTxt = '本次诊断: ' + data.overall.score + ' 分（仅局域网自检项，不含公网延迟）';
                            if (overallStatus === 'ok') { scoreTxt += ' · 正常'; obEl.style.color = '#22c55e'; }
                            else if (overallStatus === 'warning') { scoreTxt += ' · 轻微异常'; obEl.style.color = '#d4a72c'; }
                            else { scoreTxt += ' · 有异常'; obEl.style.color = '#e06c6c'; }
                            obEl.innerText = scoreTxt;
                        }
                        var scEl = document.getElementById('diagResultBarScore');
                        if (scEl) scEl.innerText = data.overall.score + ' 分';
                    } catch (e) {}
                }

                // 【v9.0 自动追加上一级监控】提取Hop2(光猫)和服务器前一跳
                (function() {
                    var v4hops = window._tracertHopsV4 || {};
                    var v6hops = window._tracertHopsV6 || {};
                    var v4vals = Object.entries(v4hops).filter(function(e) { return e[1] !== undefined && e[1] !== '*' && e[1] !== '未知网关'; });
                    var v6vals = Object.entries(v6hops).filter(function(e) { return e[1] !== undefined && e[1] !== '*' && e[1] !== '未知网关'; });
                    v4vals.sort(function(a,b) { return parseInt(a[0]) - parseInt(b[0]); });
                    v6vals.sort(function(a,b) { return parseInt(a[0]) - parseInt(b[0]); });
                    // 【V67b】complete 里恢复自动装填 Hop1 + 尾跳
                    if (v4vals.length >= 1 && window.addManualIPMonitor && typeof window.addManualIPMonitor === 'function') {
                        var hop1ip = v4vals[0][1];
                        if (hop1ip) setTimeout(function() { window.addManualIPMonitor(hop1ip, { auto: true }); }, 300);
                        if (v4vals.length >= 2) {
                            var tailip = v4vals[v4vals.length - 1][1];
                            if (tailip && tailip !== hop1ip) setTimeout(function() { window.addManualIPMonitor(tailip, { auto: true }); }, 500);
                        }
                    }
                    window._tracertHopsV4 = {};
                    window._tracertHopsV6 = {};
                })();

                // 【V80b】诊断完成 → 自动跑一次 NAT 类型检测(面板 V71 已有,前端此前漏接线)
                if (typeof window.startNATDetect === 'function') {
                    setTimeout(function() { window.startNATDetect(); }, 800);
                }
                break;

            // 【V74 两阶段MTR】路径发现完成 → 渲染占位行,后端已自动启动该栈 run_mtr(不等完整诊断complete)
            case 'trace_done':
                {
                    var stk = data.stack || 'v4';
                    var tHops = (data.hops || []).map(function(h) { return { hop: h.hop, ip: h.ip, stack: stk }; });
                    if (tHops.length && window.startMTR) {
                        window.startMTR(tHops, data.count || 10, stk, true);
                    }
                    if (window.updateCgnatNotice) setTimeout(window.updateCgnatNotice, 120);
                }
                break;

            // 【V8.9 局域网看门狗日志】新设备加入/离开推送
            case 'matrix_log':
                if (data && data.msg) {
                    var logBox = document.getElementById('anomalyLogContent');
                    if (logBox) {
                        if (logBox.innerHTML.includes('暂无异常记录')) logBox.innerHTML = '';
                        var item = document.createElement('div');
                        item.style.marginBottom = '4px';
                        item.style.color = data.color || '#22c55e';
                        item.textContent = '[' + new Date().toLocaleTimeString() + '] ' + data.msg;
                        logBox.appendChild(item);
                        while (logBox.children.length > 20) logBox.removeChild(logBox.firstChild);
                        logBox.scrollTop = logBox.scrollHeight;
                    }
                }
                break;

            // 【V8.9 局域网设备列表推送】
            case 'l2_alert':
                if (data && data.title) {
                    // 【V64 改 2 C 方案】高危 modal 弹窗 + info toast 气泡
                    if (data.severity === 'high') {
                        // 高危: Modal 强弹窗
                        var modal = document.createElement('div');
                        modal.style.cssText = 'position:fixed;top:0;left:0;width:100%;height:100%;background:rgba(0,0,0,0.85);z-index:99999;display:flex;align-items:center;justify-content:center';
                        modal.innerHTML = '<div style="background:#1f262e;border:2px solid #e06c6c;border-radius:8px;padding:24px;max-width:500px;color:#fff">' +
                            '<div style="font-size:16px;font-weight:bold;color:#e06c6c;margin-bottom:12px">⚠️ ' + data.title + '</div>' +
                            '<div style="font-size:13px;color:#ddd;margin-bottom:16px;line-height:1.5">' + data.message + '</div>' +
                            '<button onclick="this.parentNode.parentNode.remove()" style="padding:6px 18px;background:#e06c6c;color:#fff;border:none;border-radius:4px;cursor:pointer;font-size:13px">我知道了</button>' +
                            '</div>';
                        document.body.appendChild(modal);
                    } else {
                        // info: 右下角 Toast 气泡
                        var toast = document.createElement('div');
                        toast.style.cssText = 'position:fixed;bottom:24px;right:24px;background:#1f262e;border:1px solid #22c55e;border-radius:6px;padding:12px 18px;color:#fff;font-size:13px;z-index:99998;box-shadow:0 4px 12px rgba(0,0,0,0.5);max-width:360px';
                        toast.innerHTML = '<div style="font-weight:bold;color:#22c55e;margin-bottom:4px">i ' + data.title + '</div><div style="color:#bbb">' + data.message + '</div>';
                        document.body.appendChild(toast);
                        setTimeout(function() { if (toast.parentNode) toast.remove(); }, 6000);
                    }
                }
                break;
            // 【V68 itdog模式】批量Ping消息分支
            case 'batch_ping_start':
                if (window.onBatchPingStart) window.onBatchPingStart(data.total);
                break;

            case 'batch_ping_result':
                if (window.onBatchPingResult) window.onBatchPingResult(data.index, data.total, data.result);
                break;

            case 'batch_ping_done':
                if (window.onBatchPingDone) window.onBatchPingDone(data.total, data.done);
                break;

            case 'batch_ping_error':
                if (window.onBatchPingError) window.onBatchPingError(data.msg);
                break;

            case 'l2_devices':
                if (window.renderLanDevices && window.renderLanDevices(data)) { setTimeout(window._jmSaveDiagSnapshot, 80); break; }  // v157 新版设备面板
                if (data && data.devices) {
                    // 【V66】启动后显示 l2-scan-interval 文字
                    if (typeof data.scan_interval === 'number') {
                        var intervalSpan = document.getElementById('l2-scan-interval');
                        if (intervalSpan) {
                            intervalSpan.innerText = '扫描间隔: 每 ' + data.scan_interval + ' 秒';
                            intervalSpan.style.display = '';
                        }
                    }
                    var listBox = document.getElementById('lan-devices-area');
                    if (listBox) {
                        var html = '';
                        // 【V66】"全√" 在顶部, 干净文案
                        html += '<div style="display:flex;justify-content:flex-end;padding:2px 0;margin-bottom:2px;border-bottom:1px solid #1f262e">';
                        html += '<span onclick="window.l2AckAll && window.l2AckAll()" style="color:#22c55e;cursor:pointer;font-size:10px;font-weight:bold" title="一键清除全部闪烁">全√</span>';
                        html += '</div>';
                        var onlineArr = [];
                        var offlineArr = (data.offline_devices || []).slice();
                        for (var i = 0; i < data.devices.length && onlineArr.length < 30; i++) {
                            var d = data.devices[i];
                            if (!d || !d.ip || d.ip === '224.0.0.22' || d.ip === '239.255.255.250') continue;
                            onlineArr.push(d);
                        }
                        // 【V66】在线设备: √(左1) + ✎(左2) + 名字 + MAC小字 + IP + +
                        for (var k = 0; k < onlineArr.length; k++) {
                            var d = onlineArr[k];
                            var label = d.mac && d.mac !== 'Unknown' && d.mac !== '未知' ? d.mac : d.ip;
                            var safeMac = (d.mac || '').replace(/[^a-fA-F0-9:]/g, '');
                            var macId = safeMac ? safeMac.replace(/[:-]/g, '') : 'idx' + k;
                            var vendorName = d.vendor || d.name || label;
                            var macShort = d.mac && d.mac !== 'Unknown' && d.mac !== '未知' ? d.mac : '';
                            var isNew = d.is_new === true;
                            var isBack = d.is_back === true;
                            // 【V66】用户已点 √ 过的设备, 不再闪
                            if (window._l2Acked && window._l2Acked['l2row-' + macId]) {
                                isNew = false;
                                isBack = false;
                            }
                            var isFlashing = isNew || isBack;
                            var rowStyle = isFlashing
                                ? 'font-size:10px;padding:4px 0;border-bottom:1px solid #1f262e;display:flex;flex-direction:column;gap:2px;animation:blink-row 1.5s ease-in-out infinite'
                                : 'font-size:10px;padding:4px 0;border-bottom:1px solid #1f262e;display:flex;flex-direction:column;gap:2px';
                            html += '<div class="l2-row' + (isFlashing ? ' is-new' : '') + '" id="l2row-' + macId + '" data-flashing="' + (isFlashing ? '1' : '0') + '" style="' + rowStyle + '">';
                            // 主行: √(左) + ✎ + 名字 + IP + +
                            html += '<div style="display:flex;align-items:center;gap:4px">';
                            // 【V66】√ 按钮移到行最左
                            html += '<span class="l2-ack" data-target="l2row-' + macId + '" onclick="window.l2Ack && window.l2Ack(this)" style="color:#22c55e;cursor:pointer;font-weight:bold;font-size:12px" title="点击确认 / 取消闪烁">√</span>';
                            html += '<span id="btn-' + macId + '" onclick="window.toggleAliasEdit && window.toggleAliasEdit(\'' + safeMac + '\',' + k + ')" style="color:#d4a72c;cursor:pointer" title="点击编辑别名">✎</span>';
                            html += '<span class="alias-label" id="label-' + macId + '" style="color:#aaa;flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="' + (vendorName || '') + '">' + (vendorName || label) + '</span>';
                            html += '<input class="alias-edit" id="input-' + macId + '" style="display:none;color:#22c55e;background:#000;border:1px solid #333;width:80px;font-size:10px" value="' + (vendorName || '') + '" onkeydown="if(event.key===\'Enter\'){window.saveAlias && window.saveAlias(\'' + safeMac + '\',' + k + ');}if(event.key===\'Escape\'){window.cancelAliasEdit && window.cancelAliasEdit(' + k + ');}">';
                            html += '<span style="color:#888;font-family:monospace" title="' + d.ip + '">' + d.ip + '</span>';
                            html += window.devV6OnlyTag(d);
                            html += '<span onclick="window.addManualIPMonitor && window.addManualIPMonitor(\'' + d.ip + '\')" style="color:#22c55e;cursor:pointer;font-weight:bold" title="一键添加 IP 监控">+</span>';
                            html += '</div>';
                            // 【V66】MAC 小字(灰色第二行)
                            if (macShort) {
                                html += '<div style="font-size:9px;color:#888;font-family:monospace;padding-left:32px">MAC: ' + macShort + '</div>';
                            }
                            var v6Line = window.devIpv6Html(d);
                            if (v6Line) {
                                html += '<div style="padding-left:32px">' + v6Line + '</div>';
                            }
                            html += '</div>';
                        }
                        // 离线设备
                        for (var j = 0; j < offlineArr.length; j++) {
                            var od = offlineArr[j];
                            if (!od || !od.ip) continue;
                            var olabel = od.mac && od.mac !== 'Unknown' && od.mac !== '未知' ? od.mac : od.ip;
                            var osafeMac = (od.mac || '').replace(/[^a-fA-F0-9:]/g, '');
                            var omacId = 'off' + (osafeMac ? osafeMac.replace(/[:-]/g, '') : ('idx' + j));
                            var olabelName = od.vendor || od.name || olabel;
                            var omacShort = od.mac && od.mac !== 'Unknown' && od.mac !== '未知' ? od.mac : '';
                            var offRowStyle = 'font-size:10px;padding:4px 0;border-bottom:1px solid #1f262e;display:flex;flex-direction:column;gap:2px;animation:blink-offline 1.5s ease-in-out infinite;color:#e06c6c';
                            html += '<div class="l2-row l2-offline" id="l2row-' + omacId + '" data-flashing="1" style="' + offRowStyle + '">';
                            html += '<div style="display:flex;align-items:center;gap:4px">';
                            html += '<span class="l2-ack" data-target="l2row-' + omacId + '" onclick="window.l2Ack && window.l2Ack(this)" style="color:#22c55e;cursor:pointer;font-weight:bold;font-size:12px" title="点击确认离线 / 取消闪烁">√</span>';
                            html += '<span style="color:#e06c6c;font-weight:bold">[离线]</span>';
                            html += '<span class="alias-label" style="flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="' + (olabelName || '') + '">' + (olabelName || olabel) + '</span>';
                            html += '<span style="color:#888;font-family:monospace" title="' + od.ip + '">' + od.ip + '</span>';
                            html += '</div>';
                            if (omacShort) {
                                html += '<div style="font-size:9px;color:#888;font-family:monospace;padding-left:32px">MAC: ' + omacShort + '</div>';
                            }
                            var ov6Line = window.devIpv6Html(od);
                            if (ov6Line) {
                                html += '<div style="padding-left:32px">' + ov6Line + '</div>';
                            }
                            html += '</div>';
                        }
                        listBox.innerHTML = html || '<div style="color:#888;font-size:10px">无设备</div>';
                    }
                }
                break;

            case 'l2_event':
                if (window.onLanEvents && data && data.events) window.onLanEvents(data.events);
                break;

            // 【链路延迟矩阵延迟更新】每秒推送全IP延迟
            case 'mtr_start':
                if (window.onMTRStart) window.onMTRStart(data.total_hops, data.count, data.stack);
                break;
            case 'mtr_progress':
                if (window.onMTRProgress) window.onMTRProgress(data.done, data.total, data.ip, data.result, data.stack);
                break;
            case 'mtr_done':
                if (window.onMTRDone) window.onMTRDone(data.total, data.stack);
                break;
            case 'hop_meta':
                if (window.onHopMeta) window.onHopMeta(data.items, data.stack);
                break;

            case 'matrix_latency':
                const latData = data.data || {};
                const pillars = data.pillars || {};

                // 【V78 五柱机制已删除】只处理动态监控卡(card-dyn-*)
                // 【v9动态卡片更新】遍历所有卡片并更新对应的 latData 数据
                for (const [ipRaw, ms] of Object.entries(latData)) {
                    const ipSafe = ipRaw.replace(/\./g, '_').replace(/:/g, '_');
                    const cardEl = document.getElementById('card-dyn-' + ipSafe);
                    if (!cardEl) continue;
                    if (!matrixBuffers[ipRaw]) {
                        matrixBuffers[ipRaw] = {
                            buffer: [],
                            max: null, min: null, avg: null, onePercentLow: null,
                            disconnects: 0, spikes: 0, unstables: 0
                        };
                    }
                    const buf = matrixBuffers[ipRaw];
                    const numMs = parseFloat(ms);
                    const pillarThresh = (() => {
                        const thEl = document.getElementById('threshold-' + ipSafe);
                        return thEl ? (parseInt(thEl.value) || 100) : 100;
                    })();

                    // 【V8.8】协议感知:只对IPv4目标更新msV4,IPv6目标由dualStack负责
                    if (!ipRaw.includes(':')) {
                        const msV4 = document.getElementById('ms-v4-' + ipSafe);
                        if (msV4) {
                            if (ms === 'timeout' || isNaN(numMs) || numMs <= 0) {
                                msV4.innerText = '超时'; msV4.style.color = '#e06c6c';
                            } else {
                                msV4.innerText = numMs.toFixed(1) + 'ms';
                                msV4.style.color = numMs > pillarThresh ? '#e06c6c' : '#22c55e';
                            }
                        }
                    }

                    if (ms === 'timeout' || isNaN(numMs) || numMs <= 0) {
                        buf.disconnects++;
                        const el = document.getElementById('dis-' + ipSafe);
                        if (el) el.textContent = buf.disconnects;
                        const aIcon = document.getElementById('alert-disconnects-' + ipSafe);
                        if (aIcon) aIcon.style.display = 'inline';
                        if (ms === 'timeout') recordMatrixAnomaly(ipRaw, null, pillarThresh, 'timeout');
                    } else {
                        buf.buffer.push(numMs);
                        if (buf.buffer.length > 100) buf.buffer.shift();
                        const validPoints = buf.buffer.filter(v => typeof v === 'number' && v > 0);
                        if (validPoints.length > 0) {
                            buf.max = Math.max(...validPoints);
                            buf.min = Math.min(...validPoints);
                            buf.avg = parseFloat((validPoints.reduce((a,b)=>a+b,0)/validPoints.length).toFixed(1));
                            buf.onePercentLow = calcMatrixOnePercentLow(buf.buffer);
                        }
                        const maxEl = document.getElementById('max-v4-' + ipSafe);
                        const minEl = document.getElementById('min-v4-' + ipSafe);
                        const avgEl = document.getElementById('avg-v4-' + ipSafe);
                        const lowEl = document.getElementById('low-v4-' + ipSafe);
                        if (maxEl) maxEl.innerText = buf.max !== null ? buf.max : '--';
                        if (minEl) minEl.innerText = buf.min !== null ? buf.min : '--';
                        if (avgEl) avgEl.innerText = buf.avg !== null ? buf.avg : '--';
                        if (lowEl) lowEl.innerText = buf.onePercentLow !== null ? buf.onePercentLow : '--';
                        var sampEl0 = document.getElementById('samp-' + ipSafe);
                        if (sampEl0 && validPoints.length) sampEl0.innerText = '（v4 已记录 ' + validPoints.length + ' 次）';
                        drawMiniWaveform(ipSafe, buf.buffer);
                        if (numMs > pillarThresh) {
                            buf.spikes++;
                            const el = document.getElementById('dis-' + ipSafe);
                            if (el) el.textContent = buf.disconnects;
                            const aIcon = document.getElementById('alert-disconnects-' + ipSafe);
                            if (aIcon) aIcon.style.display = 'inline';
                            recordMatrixAnomaly(ipRaw, numMs, pillarThresh, 'latency_high');
                        }
                        if (window.detectLatencyFluctuation) {
                            window.detectLatencyFluctuation(ipRaw, numMs, buf.buffer, pillarThresh);
                        }
                    }
                }

                // 【v147 JMINNO】V79"全节点排查"超时级联分析整块删除（已被"一键检测卡顿节点"引擎替代，且入口按钮已移除→死代码）

                // 【20260916】卡顿节点级联判定: 挂在每轮 WS 消息到达时增量执行(不用 setInterval, 防后台节流漏判)
                if (window._stutterFeedRound) window._stutterFeedRound(latData);

                // 【V8.6 双栈修复】dual_stack中的v4也用于更新v4延迟(域名场景下latency_dict key是解析后IP)
                const dualStack = data.dual_stack || {};
                for (const [ipRaw, stacks] of Object.entries(dualStack)) {
                    const ipSafe = ipRaw.replace(/\./g, '_').replace(/:/g, '_');
                    const msV4 = document.getElementById('ms-v4-' + ipSafe);
                    const msV6 = document.getElementById('ms-v6-' + ipSafe);

                    // 更新v6
                    if (msV6 && stacks.v6 !== null && stacks.v6 !== undefined) {
                        if (stacks.v6 === 'timeout') {
                            msV6.innerText = '超时';
                            msV6.style.color = '#e06c6c';
                        } else {
                            const v6ms = parseFloat(stacks.v6);
                            if (!isNaN(v6ms) && v6ms > 0) {
                                msV6.innerText = v6ms.toFixed(1) + 'ms';
                                msV6.style.color = v6ms > 150 ? '#e06c6c' : '#9ba3ad';
                            }
                        }
                    }
                    // 更新v4
                    if (msV4 && stacks.v4 !== null && stacks.v4 !== undefined) {
                        if (stacks.v4 === 'timeout') {
                            msV4.innerText = '超时';
                            msV4.style.color = '#e06c6c';
                        } else {
                            const v4ms = parseFloat(stacks.v4);
                            if (!isNaN(v4ms) && v4ms > 0) {
                                msV4.innerText = v4ms.toFixed(1) + 'ms';
                                msV4.style.color = v4ms > 150 ? '#e06c6c' : (v4ms > 50 ? '#d4a72c' : '#22c55e');
                            }
                        }
                    }

                    // 【V8.7】更新动态卡片 max/min/avg/low 统计 + 地址标签(域名场景下 latData 用的是解析后IP)
                    let cardStatBuf = matrixBuffers[ipRaw];
                    if (!cardStatBuf && document.getElementById('card-dyn-' + ipSafe)) {
                        // 首次:初始化 buffer
                        matrixBuffers[ipRaw] = cardStatBuf = { buffer: [], max: null, min: null, avg: null, onePercentLow: null, disconnects: 0, spikes: 0, unstables: 0 };
                    }
                    if (cardStatBuf && typeof stacks.v4 === 'number' && stacks.v4 > 0) {
                        cardStatBuf.buffer.push(stacks.v4);
                        if (cardStatBuf.buffer.length > 100) cardStatBuf.buffer.shift();
                        const valid = cardStatBuf.buffer.filter(v => v > 0);
                        if (valid.length > 0) {
                            cardStatBuf.max = Math.max(...valid);
                            cardStatBuf.min = Math.min(...valid);
                            cardStatBuf.avg = parseFloat((valid.reduce((a,b)=>a+b,0)/valid.length).toFixed(1));
                            cardStatBuf.onePercentLow = calcMatrixOnePercentLow(cardStatBuf.buffer);
                            // 【V77】v4 统计 id 改 max-v4-{safe}
                            const maxEl = document.getElementById('max-v4-' + ipSafe);
                            const minEl = document.getElementById('min-v4-' + ipSafe);
                            const avgEl = document.getElementById('avg-v4-' + ipSafe);
                            const lowEl = document.getElementById('low-v4-' + ipSafe);
                            if (maxEl) maxEl.innerText = cardStatBuf.max.toFixed(1);
                            if (minEl) minEl.innerText = cardStatBuf.min.toFixed(1);
                            if (avgEl) avgEl.innerText = cardStatBuf.avg.toFixed(1);
                            if (lowEl) lowEl.innerText = cardStatBuf.onePercentLow ? cardStatBuf.onePercentLow.toFixed(1) : '--';
                            var sampEl1 = document.getElementById('samp-' + ipSafe);
                            if (sampEl1) {
                                var v6cnt = (window._v6Buffers && window._v6Buffers[ipRaw] && window._v6Buffers[ipRaw].buffer) ? window._v6Buffers[ipRaw].buffer.filter(function(v){return v>0;}).length : 0;
                                sampEl1.innerText = '（v4 ' + valid.length + ' 次' + (v6cnt ? ' / v6 ' + v6cnt + ' 次' : '') + '）';
                            }
                        }
                    }

                    // 【V77 动态卡 v6 统计】v6 延迟独立 buffer
                    if (typeof stacks.v6 === 'number' && stacks.v6 > 0) {
                        if (!window._v6Buffers) window._v6Buffers = {};
                        if (!window._v6Buffers[ipRaw]) window._v6Buffers[ipRaw] = { buffer: [], max: null, min: null, avg: null, onePercentLow: null };
                        var vbuf = window._v6Buffers[ipRaw];
                        vbuf.buffer.push(stacks.v6);
                        if (vbuf.buffer.length > 100) vbuf.buffer.shift();
                        var vvalid = vbuf.buffer.filter(function(v) { return v > 0; });
                        if (vvalid.length > 0) {
                            vbuf.max = Math.max.apply(null, vvalid);
                            vbuf.min = Math.min.apply(null, vvalid);
                            vbuf.avg = parseFloat((vvalid.reduce(function(a,b){return a+b;},0)/vvalid.length).toFixed(1));
                            vbuf.onePercentLow = calcMatrixOnePercentLow(vbuf.buffer);
                            var maxV6 = document.getElementById('max-v6-' + ipSafe);
                            var minV6 = document.getElementById('min-v6-' + ipSafe);
                            var avgV6 = document.getElementById('avg-v6-' + ipSafe);
                            var lowV6 = document.getElementById('low-v6-' + ipSafe);
                            if (maxV6) maxV6.innerText = vbuf.max.toFixed(1);
                            if (minV6) minV6.innerText = vbuf.min.toFixed(1);
                            if (avgV6) avgV6.innerText = vbuf.avg.toFixed(1);
                            if (lowV6) lowV6.innerText = vbuf.onePercentLow ? vbuf.onePercentLow.toFixed(1) : '--';
                            var sampEl2 = document.getElementById('samp-' + ipSafe);
                            if (sampEl2) {
                                var v4cnt = (matrixBuffers[ipRaw] && matrixBuffers[ipRaw].buffer) ? matrixBuffers[ipRaw].buffer.filter(function(v){return v>0;}).length : 0;
                                sampEl2.innerText = '（v4 ' + v4cnt + ' 次 / v6 ' + vvalid.length + ' 次）';
                            }
                        }
                    }

                    // 【V8.7】更新 addr-v4/addr-v6 标签,显示真实解析IP地址
                    const addrV4 = document.getElementById('addr-v4-' + ipSafe);
                    const addrV6 = document.getElementById('addr-v6-' + ipSafe);
                    // dual_stack 中携带真实解析IP: {ipv4: "8.8.8.8", ipv6: "2001:4860::8888"}
                    if (addrV4 && stacks.ipv4) {
                        addrV4.innerText = stacks.ipv4.length > 28 ? stacks.ipv4.substring(0,26) + '..' : stacks.ipv4;
                        addrV4.style.color = '#22c55e';
                    } else if (addrV4 && typeof stacks.v4 === 'number') {
                        addrV4.innerText = 'v4在线';
                        addrV4.style.color = '#22c55e';
                    }
                    if (addrV6 && stacks.ipv6) {
                        addrV6.innerText = stacks.ipv6.length > 28 ? stacks.ipv6.substring(0,26) + '..' : stacks.ipv6;
                        addrV6.style.color = '#9ba3ad';
                    } else if (addrV6 && typeof stacks.v6 === 'number') {
                        addrV6.innerText = 'v6在线';
                        addrV6.style.color = '#9ba3ad';
                    } else if (addrV6 && stacks.v6 === 'timeout') {
                        addrV6.innerText = '超时';
                        addrV6.style.color = '#e06c6c';
                    } else if (addrV6) {
                        addrV6.innerText = '无v6';
                        addrV6.style.color = '#888';
                    }
                }

                // 【群像节点更新】IP中的点号替换为下划线 + NaN安全过滤
                // 动态阈值:从五柱DOM构建 IP→阈值映射表,无匹配用150ms兜底
                for (const [ipRaw, ms] of Object.entries(latData)) {
                    const ipSafe = ipRaw.replace(/\./g, '_').replace(/:/g, '_');
                    const nodes = document.querySelectorAll(`.ms-node-${ipSafe}`);
                    nodes.forEach(el => {
                        const numMs = parseFloat(ms);
                        // 【三期修正2】构建 IP→阈值 实时映射:从DOM读取五柱target+threshold
                        const nodeThreshold = (() => {
                            const pillarKeys = ['local', 'modem', 'domestic', 'overseas', 'custom'];
                            for (const pk of pillarKeys) {
                                const targetEl = document.getElementById(`target-${pk}`);
                                const thresholdEl = document.getElementById(`threshold-${pk}`);
                                if (targetEl && targetEl.value.trim() === ipRaw) {
                                    if (thresholdEl && thresholdEl.value !== '') {
                                        const v = parseInt(thresholdEl.value);
                                        if (!isNaN(v) && v >= 0) return v;
                                    }
                                }
                            }
                            return 150;
                        })();
                        if (ms === 'timeout' || isNaN(numMs) || numMs <= 0) {
                            el.innerText = '超时';
                            el.style.color = '#e06c6c';
                            if (ms === 'timeout') recordMatrixAnomaly(ipRaw, null, nodeThreshold);
                        } else {
                            el.innerText = numMs.toFixed(1) + 'ms';
                            el.style.color = numMs > nodeThreshold ? '#e06c6c' : (numMs > nodeThreshold * 0.5 ? '#d4a72c' : '#22c55e');
                            if (numMs > nodeThreshold) recordMatrixAnomaly(ipRaw, numMs, nodeThreshold);
                        }
                    });
                }
                // 更新统计面板
                diagUpdateStatsDisplay();

                // 添加历史记录(物理截断5条)
                if (data.overall) diagAddHistory(data.overall);

                diagAddLog('[指挥中心] 全量检测完成,数据已归档');
                document.getElementById('progressGlow') && (document.getElementById('progressGlow').style.display = 'none');
                break;

            case 'single_complete':
                // 【单项完成】释放状态锁
                diagState.running = false;
                enableAllTestButtons();
                diagUpdateStatsDisplay();
                diagAddLog('[单项] 检测完成');
                break;

            case 'error':
                if (data && data.msg) diagAddLog(data.msg, true);
                diagState.running = false;
                enableAllTestButtons();
                break;
        }
    }

    function showGeekPanel(testId, result) {
        // 【Gemini联动】检测后更新预先显示的原理区域
        const principleEl = document.getElementById(`principle-${testId}`);
        if (principleEl && result.principle) {
            principleEl.innerHTML = `<span style="color:#d4a72c">原理:</span>${result.principle}`;
            principleEl.style.borderColor = '#d4a72c';
        }

        const detail = document.getElementById(`detail-${testId}`);
        if (!detail) return;

        let html = '';
        let fullRadarHtml = '';

        // 【Gemini高危视觉爆点】ARP冲突红色警告
        if (testId === 'arp' && result.raw_data) {
            const macConflicts = result.raw_data.mac_conflicts || {};
            const ipConflicts = result.raw_data.ip_conflicts || {};

            if (Object.keys(macConflicts).length > 0 || Object.keys(ipConflicts).length > 0) {
                html += `<div style="margin-top:10px;background:rgba(224,108,108,0.15);border:2px solid #e06c6c;padding:12px;border-radius:6px">`;
                html += `<div style="color:#e06c6c;font-weight:bold;font-size:14px;margin-bottom:10px"><i class="fas fa-exclamation-triangle"></i> 物理寻址高危异常!</div>`;

                if (Object.keys(macConflicts).length > 0) {
                    html += `<div style="color:#d4a72c;font-size:12px;margin-bottom:8px">⚠️ ARP劫持迹象(一MAC映射多IP):</div>`;
                    for (const [mac, ips] of Object.entries(macConflicts)) {
                        html += `<div style="color:#fff;font-family:monospace;font-size:11px;margin-left:10px;margin-bottom:4px">
                            MAC: <span style="color:#e06c6c">${mac}</span> → IP: <span style="color:#d4a72c">${ips.join(' 与 ')}</span>
                        </div>`;
                    }
                }

                if (Object.keys(ipConflicts).length > 0) {
                    html += `<div style="color:#d4a72c;font-size:12px;margin-bottom:8px">⚠️ IP冲突(多MAC抢同一IP):</div>`;
                    for (const [ip, macs] of Object.entries(ipConflicts)) {
                        html += `<div style="color:#fff;font-family:monospace;font-size:11px;margin-left:10px;margin-bottom:4px">
                            IP: <span style="color:#d4a72c">${ip}</span> → MAC: <span style="color:#e06c6c">${macs.join(' 与 ')}</span>
                        </div>`;
                    }
                }

                html += '</div>';
                const card = document.getElementById(`test-${testId}`);
                if (card) card.classList.add('error');
            }
        }

        // 【设备与路由全景追踪】左右双栏布局
        if (testId === 'full_radar' && result.raw_data) {
            // 【Grid布局】卡片已在初始化时设置为跨行,此处仅调整内部布局
            const card = document.getElementById(`test-${testId}`);
            if (card) {
                // 保持 Grid 定义的跨行,不额外修改
                card.style.gridColumn = '1 / -1';
            }

            const rd = result.raw_data;
            // 【v178】存最近一次检测的原始数据, 供状态小卡片点击详情使用
            try { window._lastRadar = rd; window._lastRadarTs = Date.now(); } catch (e) {}
            console.log('[v16 diag] fullRadarHtml branch entered, L3_Topology=' + (rd.L3_Topology ? rd.L3_Topology.length : 0) + ' L2_Devices=' + (rd.L2_Devices ? rd.L2_Devices.length : 0));

            // 【全雷达结果】写入专用容器(在高斯模糊区内)
            // 【v20 极简布局】合并横条在前 + 1:1双列在后
            // 旧的100%宽双栈路由追踪已移除,下方重新构建

            // 【v16 环境底噪监控条】紧挨双栈表下方
            // 【v20 极简横置】网卡收发 + 自检四项合并为紧凑单行
            const noise = rd.L2_Environmental;
            const isStorm = noise && noise.status === 'danger';
            const alerts = rd.Security_Alerts || [];
            const hasIpConflict = alerts.some(function(a) { return (a.security_status || {}).type === 'IP_CONFLICT'; });
            const hasMacSpoof = alerts.some(function(a) { return (a.security_status || {}).type === 'MAC_SPOOFING'; });
            const hasMacWarn = (rd.L2_Devices || []).some(function(x) { var _s = x.security_status || {}; return _s.level === 'warning' && (_s.type === 'MAC_MULTI_IP' || _s.type === 'GATEWAY_MULTI_IP'); });
            const topo = rd.L3_Topology || [];
            const devCount = (rd.L2_Devices || []).length;
            const timeoutCount = topo.filter(function(t) { return t.ip === '*'; }).length;

            var ipConflictColor = hasIpConflict ? '#e06c6c' : '#22c55e';
            var ipConflictText = hasIpConflict ? '检测到冲突!' : '未发现异常';
            var macHijackColor = hasMacSpoof ? '#e06c6c' : (hasMacWarn ? '#d4a72c' : '#22c55e');
            var macHijackText = hasMacSpoof ? '检测到劫持!' : (hasMacWarn ? '有一MAC多IP,需核对' : '未发现异常');
            var stormColor = isStorm ? '#e06c6c' : '#22c55e';
            var stormText = isStorm ? '速率异常!' : '速率正常';

            // 【v20 合并横条 + 徽章化】网卡吞吐 + 四个自检小方框
            var pps = noise ? noise.pps : 0;
            var avgSize = noise ? noise.avg_packet_size : 0;
            var noiseBg = isStorm ? 'rgba(224,108,108,0.15)' : 'rgba(34,197,94,0.1)';
            var noiseBorder = isStorm ? '#e06c6c' : '#22c55e';
            var noiseColor = isStorm ? '#e06c6c' : '#22c55e';
            fullRadarHtml += '<div style="display:flex;justify-content:space-between;align-items:center;background:' + noiseBg + ';border:1px solid ' + noiseBorder + ';padding:6px 10px;margin-bottom:10px;border-radius:4px;font-size:10px;flex-wrap:wrap;gap:6px">';
            fullRadarHtml += '<div id="check-thru" title="点击查看吞吐详情" onclick="showCheckDetail(\'thru\')" style="cursor:pointer;color:' + noiseColor + ';font-weight:bold;display:flex;align-items:center;gap:4px;background:#12161b;border:1px solid #1f262e;border-radius:4px;padding:3px 8px;box-shadow:0 0 5px rgba(155,163,173,0.12)"><i class="fas fa-ethernet"></i> 吞吐:' + pps + 'p/s 均宽' + avgSize + 'B <span style="font-weight:normal;color:#aaa">' + (noise ? noise.msg : '') + '</span></div>';
            fullRadarHtml += '<div style="border-left:1px solid #333;height:12px"></div>';
            fullRadarHtml += '<span style="font-weight:bold;color:#aaa;font-size:10px">自检（点卡片看详情）:</span>';
            fullRadarHtml += '<div id="check-ip-conflict" title="点击查看详情" onclick="showCheckDetail(\'ip\')" style="cursor:pointer;background:#12161b;border:1px solid #1f262e;border-radius:4px;padding:2px 7px;color:#ccc;font-size:10px;box-shadow:0 0 4px rgba(' + (hasIpConflict ? '244,67,54' : '76,175,80') + ',0.15)"><span style="color:' + ipConflictColor + '">' + (hasIpConflict ? '✗' : '✓') + '</span> IP冲突:' + ipConflictText + '</div>';
            fullRadarHtml += '<div id="check-mac-hijack" title="点击查看详情" onclick="showCheckDetail(\'mac\')" style="cursor:pointer;background:#12161b;border:1px solid #1f262e;border-radius:4px;padding:2px 7px;color:#ccc;font-size:10px;box-shadow:0 0 4px rgba(' + (hasMacSpoof ? '244,67,54' : (hasMacWarn ? '212,167,44' : '76,175,80')) + ',0.15)"><span style="color:' + macHijackColor + '">' + (hasMacSpoof ? '✗' : (hasMacWarn ? '!' : '✓')) + '</span> MAC劫持:' + macHijackText + '</div>';
            fullRadarHtml += '<div id="check-storm" title="点击查看详情" onclick="showCheckDetail(\'storm\')" style="cursor:pointer;background:#12161b;border:1px solid #1f262e;border-radius:4px;padding:2px 7px;color:#ccc;font-size:10px;box-shadow:0 0 4px rgba(' + (isStorm ? '244,67,54' : '76,175,80') + ',0.15)"><span style="color:' + stormColor + '">' + (isStorm ? '✗' : '✓') + '</span> 风暴:' + stormText + '</div>';
            // 【v150】DHCP/DNS 体检芯片(黄=可优化, 橙=影响使用, 红=断网级)
            var dd = rd.DhcpDns || {};
            var ddH = dd.dhcp || {};
            var ddD = dd.dns || {};
            var _lvColor = function(l) { return l === 'red' ? '#e06c6c' : (l === 'orange' ? '#e67e22' : (l === 'yellow' ? '#d4a72c' : '#22c55e')); };
            var _lvText = function(l) { return l === 'red' ? '异常!' : (l === 'orange' ? '有问题' : (l === 'yellow' ? '可优化' : '正常')); };
            var _lvIcon = function(l) { return l === 'red' ? '✗' : (l === 'ok' || !l ? '✓' : '!'); };
            var _lvShadow = function(l) { return l === 'red' ? '244,67,54' : (l === 'orange' ? '230,126,34' : (l === 'yellow' ? '212,167,44' : '76,175,80')); };
            var ddHT = (ddH.msg || '').replace(/['"]/g, '');
            var ddDT = (ddD.msg || '').replace(/['"]/g, '');
            fullRadarHtml += '<div id="check-dhcp" title="' + ddHT + '（点击查看详情）" onclick="showCheckDetail(\'dhcp\')" style="cursor:pointer;background:#12161b;border:1px solid #1f262e;border-radius:4px;padding:2px 7px;color:#ccc;font-size:10px;box-shadow:0 0 4px rgba(' + _lvShadow(ddH.level) + ',0.15)"><span style="color:' + _lvColor(ddH.level) + '">' + _lvIcon(ddH.level) + '</span> DHCP:' + _lvText(ddH.level) + '</div>';
            fullRadarHtml += '<div id="check-dns" title="' + ddDT + '（点击查看详情）" onclick="showCheckDetail(\'dns\')" style="cursor:pointer;background:#12161b;border:1px solid #1f262e;border-radius:4px;padding:2px 7px;color:#ccc;font-size:10px;box-shadow:0 0 4px rgba(' + _lvShadow(ddD.level) + ',0.15)"><span style="color:' + _lvColor(ddD.level) + '">' + _lvIcon(ddD.level) + '</span> DNS:' + _lvText(ddD.level) + '</div>';
            try {
                if (ddH.level && ddH.level !== 'ok' && ddH.msg && typeof diagAddLog === 'function') diagAddLog('DHCP: ' + ddH.msg);
                if (ddD.level && ddD.level !== 'ok' && ddD.msg && typeof diagAddLog === 'function') diagAddLog('DNS: ' + ddD.msg);
            } catch (e) {}
            fullRadarHtml += '<div id="check-pillars" title="点击查看详情" onclick="showCheckDetail(\'pillars\')" style="cursor:pointer;background:#12161b;border:1px solid #1f262e;border-radius:4px;padding:2px 7px;color:#ccc;font-size:10px;box-shadow:0 0 4px rgba(34,197,94,0.15)"><span style="color:#22c55e">✓</span> 链路:未启动监控</div>';
            fullRadarHtml += '</div>';

            // 【v20 1:1双列】左列路由追踪 + 右列活跃设备
            fullRadarHtml += '<div style="display:flex;gap:15px;width:100%;margin-bottom:10px">';

            // 左列55%:双栈路由追踪
            fullRadarHtml += '<div style="flex:1.1;background:#0b0e11;padding:12px;border-radius:6px;border:1px solid #333">';
            fullRadarHtml += '<div style="color:#f3f4f6;font-size:13px;margin-bottom:8px"><i class="fas fa-route"></i> [ 双栈路由追踪 ]</div>';
            fullRadarHtml += '<div id="topo-unified-table" style="width:100%;font-family:monospace;font-size:11px;color:#fff;display:flex;flex-direction:column;gap:4px">';
            fullRadarHtml += '<div style="display:grid;grid-template-columns:40px 120px 1fr 1fr;font-weight:bold;color:#9ba3ad;border-bottom:1px solid #1f262e;padding-bottom:4px;margin-bottom:6px;gap:8px"><div style="text-align:center">跃点</div><div>节点名称</div><div>IPv4 探测路径</div><div>IPv6 探测路径</div></div>';
            fullRadarHtml += '<div id="topo-unified-body" style="display:flex;flex-direction:column;gap:4px;max-height:350px;overflow-y:auto">等待路由追踪结果...</div>';
            fullRadarHtml += '</div>';

            const hasTimeout = (rd.L3_Topology || []).some(function(n) { return n.ip === '*'; });
            if (hasTimeout) {
                fullRadarHtml += '<div style="color:#e06c6c;font-size:11px;margin-top:6px;padding:4px 8px;background:rgba(224,108,108,0.1);border-radius:3px">* 注:部分节点超时可能源于上游 ISP 禁 Ping 策略,不影响链路的实际通达性。</div>';
            }
            fullRadarHtml += '</div>';

            // 右列45%:活跃设备
            fullRadarHtml += '<div style="flex:0.9;background:#0b0e11;padding:12px;border-radius:6px;border:1px solid #333;max-height:450px;overflow-y:auto">';
            fullRadarHtml += '<div style="color:#22c55e;font-size:13px;margin-bottom:8px"><i class="fas fa-laptop-house"></i> [ 活跃设备 ]</div>';

            if (rd.L2_Devices && rd.L2_Devices.length > 0) {
                const macMap = new Map();
                rd.L2_Devices.forEach(dev => {
                    const mac = (dev.mac && dev.mac !== '未知' && dev.mac !== 'Unknown') ? dev.mac : ('ip:' + dev.ip);
                    if (!macMap.has(mac)) macMap.set(mac, dev);
                    else {
                        const ex = macMap.get(mac);
                        ex.ipv6 = (ex.ipv6 || []).concat(dev.ipv6 || []);
                        if (String(ex.ip).indexOf(':') >= 0 && String(dev.ip).indexOf(':') < 0) ex.ip = dev.ip;
                    }
                });
                const uniqueDevices = Array.from(macMap.values());
                window._lastDevices = uniqueDevices;
                window._jmLanCount = rd.Audit_Summary ? rd.Audit_Summary.device_count : uniqueDevices.length;
                window.setLastScanBadge(rd.Audit_Summary ? rd.Audit_Summary.device_count : uniqueDevices.length, Date.now());
                if (window.jmUpdateDiagMini) setTimeout(window.jmUpdateDiagMini, 120);
                uniqueDevices.sort((a, b) => {
                    const aDanger = a.security_status && a.security_status.level === 'danger';
                    const bDanger = b.security_status && b.security_status.level === 'danger';
                    if (aDanger && !bDanger) return -1;
                    if (!aDanger && bDanger) return 1;
                    return 0;
                });
                const localIpPrefix = rd.local_ip ? rd.local_ip.split('.').slice(0, 3).join('.') : '';
                uniqueDevices.forEach((dev, idx) => {
                    const isLocal = dev.is_local;
                    const secStatus = dev.security_status;
                    const isDanger = secStatus && secStatus.level === 'danger';
                    const devIpPrefix = dev.ip ? dev.ip.split('.').slice(0, 3).join('.') : '';
                    const isSameSubnet = localIpPrefix && devIpPrefix === localIpPrefix && !isLocal;
                    const borderColor = isDanger ? '#e06c6c' : isLocal ? '#f3f4f6' : isSameSubnet ? '#9ba3ad' : (dev.vendor.includes('海康') || dev.vendor.includes('大华') ? '#d4a72c' : '#22c55e');
                    const bgColor = isDanger ? 'rgba(224,108,108,0.15)' : isLocal ? 'rgba(155,163,173,0.15)' : isSameSubnet ? 'rgba(155,163,173,0.1)' : 'rgba(0,0,0,0.3)';
                    const vendor = dev.vendor || '未知设备';
                    const macId = dev.mac ? dev.mac.replace(/[:-]/g, '') : idx;
                    let evidenceHtml = '';
                    if (isDanger && secStatus.evidence) {
                        const conflictType = secStatus.type === 'IP_CONFLICT' ? 'IP冲突' : 'MAC劫持警报';
                        evidenceHtml = '<div style="background:rgba(224,108,108,0.2);border:1px solid #e06c6c;margin-top:-4px;margin-bottom:8px;padding:8px;border-radius:0 0 4px 4px;font-size:11px"><div style="color:#e06c6c;font-weight:bold"><i class="fas fa-biohazard"></i> ' + conflictType + '</div><div style="color:#fff;margin-top:4px">' + secStatus.evidence + '</div></div>';
                    }
                    const warnIcon = isDanger ? '<i class="fas fa-exclamation-triangle" style="color:#e06c6c;margin-right:4px;font-size:10px"></i>' : '';
                    const devIpSafe = dev.ip ? dev.ip.replace(/\./g, '_') : 'unknown';
                    const addBtnDev = (dev.ip && dev.ip !== 'unknown') ? '<span onclick="addManualIPMonitor(\'' + dev.ip + '\')" style="margin-left:6px;cursor:pointer;color:#9ba3ad;font-weight:bold;font-size:13px" title="添加到IP监控">➕</span>' : '';
                    fullRadarHtml += '<div style="display:grid;grid-template-columns:120px 150px 180px 30px 50px;font-family:monospace;font-size:11px;padding:4px 8px;margin-bottom:4px;border-radius:4px;border-left:3px solid ' + borderColor + ';background:' + bgColor + ';align-items:center;min-width:0"><span style="display:flex;flex-direction:column;min-width:0"><span style="color:' + (isDanger ? '#e06c6c' : isLocal ? '#f3f4f6' : '#fff') + ';cursor:pointer;overflow:hidden;text-overflow:ellipsis;font-weight:' + (isLocal || isDanger ? 'bold' : 'normal') + '" onclick="navigator.clipboard.writeText(\'' + dev.ip + '\').then(function(){showToast(\'IP已复制\',\'success\')})">' + warnIcon + dev.ip + addBtnDev + window.devV6OnlyTag(dev) + '</span>' + window.devIpv6Html(dev) + '</span><span style="color:#888;cursor:pointer;overflow:hidden;text-overflow:ellipsis" onclick="navigator.clipboard.writeText(\'' + (dev.mac || '无MAC') + '\').then(function(){showToast(\'MAC已复制\',\'success\')})">' + (dev.mac || '无MAC') + '</span><div class="alias-container" style="position:relative;width:180px"><span class="alias-label" id="radar-label-' + macId + '" style="color:' + borderColor + ';overflow:hidden;text-overflow:ellipsis;display:block">' + vendor + '</span><input class="alias-edit" id="radar-input-' + macId + '" style="display:none;width:100%;background:transparent;border:none;border-bottom:1px solid #f3f4f6;color:#fff;font-size:11px;font-family:monospace;padding:0;outline:none" value="' + vendor + '" onkeydown="handleAliasKeydown(event,\'' + dev.mac + '\',' + idx + ')" onblur="saveAlias(\'' + dev.mac + '\',' + idx + ')"></div><button onclick="toggleAliasEdit(\'' + dev.mac + '\',' + idx + ')" id="radar-btn-' + macId + '" style="background:transparent;border:none;color:#888;cursor:pointer;padding:0;font-size:12px" title="编辑设备名称"><i class="fas fa-edit"></i></button><span id="ms-node-' + devIpSafe + '" class="live-latency-span" style="color:#888;font-size:12px;font-weight:bold;text-align:right">--ms</span></div>' + evidenceHtml;
                });
            } else {
                const select = document.getElementById('interfaceSelect');
                const selectedOption = select ? select.options[select.selectedIndex] : null;
                const isVpn = selectedOption && selectedOption.textContent.includes('虚拟');
                if (isVpn) {
                    fullRadarHtml += '<div style="color:#d4a72c;font-size:12px">⚠️ VPN虚拟网段不支持设备发现(ARP协议被隧道封装)</div>';
                } else {
                    fullRadarHtml += '<div style="color:#888;font-size:12px">ARP表为空或无设备发现</div>';
                }
            }
            fullRadarHtml += '</div>';

            fullRadarHtml += '</div>';

            // 统计摘要
            fullRadarHtml += `<div style="margin-top:10px;padding:8px;background:#111;border-radius:4px;display:flex;justify-content:space-between;font-family:monospace;font-size:12px">
                <span style="color:#f3f4f6">拓扑跳数: ${rd.Audit_Summary?.hop_count || rd.hop_count || 0}</span>
                <span style="color:#22c55e">局域网设备: ${rd.Audit_Summary?.device_count || rd.device_count || 0}</span>
                <span style="color:#aaa">耗时: ${rd.elapsed_time || 0}s</span>
            </div>`;
            // v21: fullRadarHtml已合并到html中输出

            // 【v15】统一对齐表重建后,从内存快照恢复双栈跳数据
            (function() {
                var snapV4 = window._tracertHopsV4 ? Object.assign({}, window._tracertHopsV4) : {};
                var snapV6 = window._tracertHopsV6 ? Object.assign({}, window._tracertHopsV6) : {};
                setTimeout(function() {
                    var allKeys = new Set();
                    Object.keys(snapV4).forEach(function(k) { allKeys.add(parseInt(k)); });
                    Object.keys(snapV6).forEach(function(k) { allKeys.add(parseInt(k)); });
                    var sortedKeys = Array.from(allKeys).sort(function(a,b) { return a - b; });
                    var body = document.getElementById('topo-unified-body');
                    if (body && sortedKeys.length > 0) {
                        body.innerHTML = '';
                        sortedKeys.forEach(function(hNum) {
                            var row = document.createElement('div');
                            row.id = 'topo-row-' + hNum;
                            row.style.cssText = 'display:grid;grid-template-columns:40px 120px 1fr 1fr;align-items:center;padding:4px 0;border-bottom:1px dashed #1f262e;gap:8px';
                            var v4Val = snapV4[hNum] || '';
                            var v6Val = snapV6[hNum] || '';
                            var nodeAlias = classifyNodeAlias(v4Val && v4Val !== '*' ? v4Val : v6Val, hNum);
                            var v4Add = (v4Val && v4Val !== '*') ? '<span onclick="addManualIPMonitor(\''+v4Val+'\')" style="margin-left:4px;cursor:pointer;color:#22c55e" title="添加监控">➕</span>' : '';
                            var v6Add = (v6Val && v6Val !== '*') ? '<span onclick="addManualIPMonitor(\''+v6Val+'\')" style="margin-left:4px;cursor:pointer;color:#9ba3ad" title="添加监控">➕</span>' : '';
                            var v4d = v4Val ? v4Val + ' ' + v4Add : '<span style="color:#d4a72c;font-style:italic">探测中...</span>';
                            var v6d = v6Val ? v6Val + ' ' + v6Add : '<span style="color:#9ba3ad;font-style:italic">探测中...</span>';
                            row.innerHTML = '<div style="text-align:center;color:#888;font-weight:bold">'+hNum+'</div><div style="color:#d7dbe0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis" title="'+nodeAlias+'">'+nodeAlias+'</div><div style="font-family:monospace;font-size:11px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;color:#22c55e" title="'+v4Val+'">'+v4d+'</div><div style="font-family:monospace;font-size:11px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;color:#9ba3ad" title="'+v6Val+'">'+v6d+'</div>';
                            body.appendChild(row);
                        });
                        if (window.updateCgnatNotice) window.updateCgnatNotice();
                    }
                }, 50);
            })();

        }

        // 【Gemini特判】设备雷达可视化(已合并到full_radar)
        // 原radar渲染逻辑保留但不再单独使用
        if (testId === 'radar' && result.raw_data && result.raw_data.devices) {
            html += `<div style="margin-top:10px;border-top:1px solid #333;padding-top:10px">
                <div style="color:#f3f4f6;font-size:12px;margin-bottom:8px;font-family:Consolas,monospace">
                    <i class="fas fa-satellite-dish"></i> [发现以下设备]
                </div>`;
            result.raw_data.L2_Devices.forEach(dev => {
                const isLocal = dev.is_local;
                const isCamera = dev.is_camera;
                const borderColor = isLocal ? '#f3f4f6' : isCamera ? '#d4a72c' : '#22c55e';
                const bgColor = isLocal ? 'rgba(155,163,173,0.15)' : isCamera ? 'rgba(212,167,44,0.1)' : 'rgba(34,197,94,0.1)';
                const textColor = isLocal ? '#f3f4f6' : isCamera ? '#d4a72c' : '#22c55e';
                html += `<div style="display:flex;justify-content:space-between;background:${bgColor};padding:6px 10px;margin-bottom:4px;border-radius:4px;font-family:monospace;font-size:12px;border-left:3px solid ${borderColor}">
                    <span style="color:${isLocal ? '#f3f4f6' : '#fff'}">${dev.ip || '未知IP'}</span>
                    <span style="color:#aaa">${dev.mac || '-'}</span>
                    <span style="color:${textColor}">${dev.vendor || '未知设备'}</span>
                </div>`;
            });
            html += '</div>';
        }

        // 【Gemini拓扑链路】三层路由拓扑雷达 - 跃点追踪可视化
        if (testId === 'loop' && result.raw_data && result.raw_data.topology) {
            const topology = result.raw_data.topology;
            html += '<div style="margin-top:10px;background:#0b0e11;padding:12px;border-radius:6px;border:1px solid #333">';
            html += '<div style="color:#f3f4f6;font-size:13px;font-family:Consolas,monospace;margin-bottom:8px"><i class="fas fa-route"></i> [跃点追踪拓扑]</div>';

            topology.forEach(node => {
                const nodeColor = node.color || '#aaa';
                html += `<div style="display:flex;align-items:center;margin-bottom:6px;border-left:3px solid ${nodeColor};padding-left:10px">
                    <span style="color:#888;font-family:monospace;font-size:11px;width:50px">Hop ${node.hop}</span>
                    <span style="color:#fff;font-family:monospace;font-size:12px;width:130px">${node.ip}</span>
                    <span style="color:${nodeColor};font-size:12px">${node.tag}</span>
                </div>`;
            });

            if (result.raw_data.loop_pattern) {
                html += `<div style="margin-top:10px;padding:8px;background:rgba(224,108,108,0.15);border:1px solid #e06c6c;border-radius:4px">
                    <span style="color:#e06c6c;font-size:12px"><i class="fas fa-exclamation-triangle"></i> 环路检测: ${result.raw_data.loop_pattern}</span>
                </div>`;
            }
            html += '</div>';
        }

        // 排障执行建议
        if (result.fix_guide) {
            fullRadarHtml += `<div style="margin-top:10px;padding:10px;background:#12161b;border-radius:8px;border-left:3px solid #f3f4f6">
                <div style="color:#f3f4f6;font-size:12px;font-family:Consolas,monospace;margin-bottom:6px">
                    <i class="fas fa-wrench"></i> [排障] 执行建议
                </div>
                <div style="color:#aaa;font-size:13px;line-height:1.6">${result.fix_guide}</div>
            </div>`;
        }

        // 极客数据面板(折叠)
        if (result.raw_data) {
            fullRadarHtml += `<div class="geek-panel" style="margin-top:12px">
                <div class="geek-header" onclick="toggleGeekPanel('${testId}')" style="cursor:pointer;padding:8px;background:#12161b;border-radius:6px;display:flex;justify-content:space-between;align-items:center">
                    <span style="color:#888;font-size:11px;font-family:Consolas,monospace">
                        <i class="fas fa-database"></i> [RAW_DATA] 底层探针
                    </span>
                    <i class="fas fa-chevron-down" id="geekIcon-${testId}" style="color:#888"></i>
                </div>
                <div class="geek-content" id="geekContent-${testId}" style="display:none;padding:8px;background:#0b0e11;border-radius:6px;margin-top:4px;border:1px solid #222;position:relative">
                    <!-- 【Gemini一键克隆】复制JSON按钮 -->
                    <button onclick="navigator.clipboard.writeText(document.getElementById('rawJson-${testId}').innerText).then(()=>showToast('已克隆原始探针数据','success'))" style="position:absolute;right:8px;top:8px;background:#333;color:#22c55e;border:1px solid #444;font-size:10px;padding:3px 8px;cursor:pointer;border-radius:4px;z-index:10">
                        <i class="fas fa-copy"></i> 复制JSON
                    </button>
                    <pre id="rawJson-${testId}" style="color:#888;font-size:10px;font-family:Consolas,monospace;white-space:pre-wrap;margin:0;max-height:150px;overflow-y:auto;padding-top:25px">${JSON.stringify(result.raw_data, null, 2)}</pre>
                </div>
            </div>`;
        }

        // v29: radar-lists-container 已在 HTML 模板中预先构建,JS 只更新其子内容,不再整块覆写
        if (testId === 'full_radar') {
            var rTOP = document.getElementById('topo-unified-body');
            // 双栈路由追踪数据写入:使用内存快照或 buildDualStackTable 构建
            if (rTOP && result.raw_data) {
                buildAndWriteTopo(result.raw_data, rTOP);
            }
            // 【v29】写入自检绿卡到 diagReportContainer
            var drc = document.getElementById('diagReportContainer');
            if (drc && result.raw_data) {
                var rrd = result.raw_data;
                var topoArr = rrd.L3_Topology || [];
                var timeoutCnt = topoArr.filter(function(n){ return n.ip === '*'; }).length;
                var devCnt = (rrd.L2_Devices && rrd.L2_Devices.length) || rrd.device_count || 0;
                var env = rrd.L2_Environmental;
                var pps = env ? env.pps : 0;
                var avgSize = env ? env.avg_packet_size : 0;
                var noiseMsg = env ? env.msg || '' : '';
                drc.innerHTML = '<div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:6px">' +
                    '<span style="font-weight:bold;color:#22c55e"><i class="fas fa-shield-alt"></i> 路由 ' + topoArr.length + '跳/' + timeoutCnt + '次超时 | 设备 ' + devCnt + '台 | 吞吐 ' + pps + 'p/s</span>' +
                    '<div style="display:flex;gap:8px">' +
                    '<span style="color:#22c55e">IP冲突: ✓</span>' +
                    '<span style="color:#22c55e">MAC劫持: ✓</span>' +
                    '<span style="color:#22c55e">风暴: ✓</span>' +
                    '<span style="color:#22c55e">链路: ✓</span>' +
                    '</div></div>';
            }
            // 【v29】写入活跃设备列表到 lan-devices-area
            var lanArea = document.getElementById('lan-devices-area');
            if (result.raw_data && (typeof result.raw_data.ont_enabled === 'boolean' || typeof result.raw_data.can_ont === 'boolean')) {
                window._ontCanUse = (result.raw_data.ont_enabled !== false && result.raw_data.can_ont !== false);
            }
            if (lanArea && result.raw_data && result.raw_data.L2_Devices && result.raw_data.L2_Devices.length > 0) {
                writeDeviceTable(result.raw_data.L2_Devices, lanArea);
            }
        }
        // v29: detail-full_radar 只写入统计摘要 + fix_guide + raw_data,不再拼接 fullRadarHtml
        // detail 元素仅用于显示路由统计(已由上面独立容器渲染)
        var detailEl = document.getElementById('detail-full_radar');
        if (detailEl && testId === 'full_radar' && result.raw_data) {
            var rd = result.raw_data;
            var topoArr = rd.L3_Topology || [];
            var devCnt = (rd.L2_Devices && rd.L2_Devices.length) || rd.device_count || 0;
            var detailHtml = '<div style="margin-top:8px;padding:8px;background:#0b0e11;border-radius:6px;border:1px solid #1f262e">' +
                '<div style="color:#f3f4f6;font-size:12px;margin-bottom:6px"><i class="fas fa-route"></i> [ 路径统计 ]</div>' +
                '<div style="display:flex;gap:20px;font-family:monospace;font-size:11px;color:#aaa">' +
                '<span>拓扑跳数: ' + topoArr.length + '</span>' +
                '<span>设备数量: ' + devCnt + '</span>' +
                '<span>耗时: ' + (rd.elapsed_time || 0) + 's</span>' +
                '</div></div>';
            if (result.fix_guide) {
                detailHtml += '<div style="margin-top:8px;padding:8px;background:#12161b;border-left:3px solid #f3f4f6;border-radius:4px;font-size:12px;color:#aaa"><i class="fas fa-wrench"></i> ' + result.fix_guide + '</div>';
            }
            detailHtml += '<div class="geek-panel" style="margin-top:8px"><div class="geek-header" onclick="toggleGeekPanel(\'full_radar\')" style="cursor:pointer;padding:8px;background:#12161b;border-radius:6px;display:flex;justify-content:space-between;align-items:center"><span style="color:#888;font-size:11px;font-family:Consolas,monospace"><i class="fas fa-database"></i> [RAW_DATA] 底层探针</span><i class="fas fa-chevron-down" id="geekIcon-full_radar" style="color:#888"></i></div><div class="geek-content" id="geekContent-full_radar" style="display:none;padding:8px;background:#0b0e11;border-radius:6px;margin-top:4px;border:1px solid #222;position:relative"><button onclick="navigator.clipboard.writeText(document.getElementById(\'rawJson-full_radar\').innerText).then(function(){showToast(\'已克隆\',\'success\')})" style="position:absolute;right:8px;top:8px;background:#333;color:#22c55e;border:1px solid #444;font-size:10px;padding:3px 8px;cursor:pointer;border-radius:4px;z-index:10"><i class="fas fa-copy"></i> 复制JSON</button>' +
                '<pre id="rawJson-full_radar" style="color:#888;font-size:10px;font-family:Consolas,monospace;white-space:pre-wrap;margin:0;max-height:150px;overflow-y:auto;padding-top:25px">' + JSON.stringify(rd, null, 2) + '</pre></div></div>';
            detailEl.innerHTML = detailHtml;
            if (window._jmSaveDiagSnapshot) setTimeout(window._jmSaveDiagSnapshot, 80);
        }
    }

    // 【v29 辅助函数】从 raw_data 构建并写入双栈路由追踪表到 topo-unified-body
    function buildAndWriteTopo(rd, body) {
        var topo = rd.L3_Topology || [];
        if (topo.length === 0) {
            body.innerHTML = '<div style="color:#888;font-style:italic">路由追踪无数据</div>';
            return;
        }
        var snapV4 = window._tracertHopsV4 ? Object.assign({}, window._tracertHopsV4) : {};
        var snapV6 = window._tracertHopsV6 ? Object.assign({}, window._tracertHopsV6) : {};
        var allKeys = new Set();
        Object.keys(snapV4).forEach(function(k) { allKeys.add(parseInt(k)); });
        Object.keys(snapV6).forEach(function(k) { allKeys.add(parseInt(k)); });
        if (allKeys.size === 0) {
            topo.forEach(function(n, i) { allKeys.add(i + 1); });
        }
        var sorted = Array.from(allKeys).sort(function(a,b) { return a - b; });
        body.innerHTML = '';
        sorted.forEach(function(hNum) {
            var row = document.createElement('div');
            row.id = 'topo-row-' + hNum;
            row.style.cssText = 'display:grid;grid-template-columns:40px 120px 1fr 1fr;align-items:center;padding:4px 0;border-bottom:1px dashed #1f262e;gap:8px';
            var v4Val = snapV4[hNum] || '';
            var v6Val = snapV6[hNum] || '';
            var alias = classifyNodeAlias(v4Val && v4Val !== '*' ? v4Val : v6Val, hNum);
            var v4Add = (v4Val && v4Val !== '*') ? '<span onclick="addManualIPMonitor(\''+v4Val+'\')" style="margin-left:4px;cursor:pointer;color:#22c55e" title="添加监控">➕</span>' : '';
            var v6Add = (v6Val && v6Val !== '*') ? '<span onclick="addManualIPMonitor(\''+v6Val+'\')" style="margin-left:4px;cursor:pointer;color:#9ba3ad" title="添加监控">➕</span>' : '';
            var v4d = v4Val && v4Val !== '*' ? v4Val + ' ' + v4Add : '<span style="color:#d4a72c;font-style:italic">探测中...</span>';
            var v6d = v6Val && v6Val !== '*' ? v6Val + ' ' + v6Add : '<span style="color:#9ba3ad;font-style:italic">探测中...</span>';
            row.innerHTML = '<div style="text-align:center;color:#888;font-weight:bold">'+hNum+'</div><div style="color:#d7dbe0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis" title="'+alias+'">'+alias+'</div><div style="font-family:monospace;font-size:11px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;color:#22c55e" title="'+v4Val+'">'+v4d+'</div><div style="font-family:monospace;font-size:11px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;color:#9ba3ad" title="'+v6Val+'">'+v6d+'</div>';
            body.appendChild(row);
        });
        if (window.updateCgnatNotice) window.updateCgnatNotice();
        // 【V73 代理特征检测】可达节点数 <3 → 弹网络开关面板(替代 V72c 固定IP提示)
        window.checkProxyFeature(topo);
        if (window._jmSaveDiagSnapshot) setTimeout(window._jmSaveDiagSnapshot, 80);
    }

    // 【v29 辅助函数】写入活跃设备列表到 lan-devices-area
    function writeDeviceTable(devices, container) {
        if (window.ontApplyManualToArray) { try { devices = window.ontApplyManualToArray(devices); } catch (e) {} }
        var macMap = {};
        devices.forEach(function(d) {
            var k = (d.mac && d.mac !== '未知' && d.mac !== 'Unknown') ? d.mac : ('ip:' + d.ip);
            if (!macMap[k]) { macMap[k] = d; }
            else {
                var exD = macMap[k];
                exD.ipv6 = (exD.ipv6 || []).concat(d.ipv6 || []);
                if (String(exD.ip).indexOf(':') >= 0 && String(d.ip).indexOf(':') < 0) exD.ip = d.ip;
            }
        });
        var unique = Object.values(macMap);
        unique.sort(function(a, b) {
            var aD = a.security_status && a.security_status.level === 'danger';
            var bD = b.security_status && b.security_status.level === 'danger';
            if (aD && !bD) return -1;
            if (!aD && bD) return 1;
            return 0;
        });
        var devHtml = '';
        unique.forEach(function(dev, idx) {
            var ip = dev.ip || 'unknown';
            var mac = dev.mac || '无MAC';
            var vendor = dev.vendor || '未知设备';
            var isDanger = dev.security_status && dev.security_status.level === 'danger';
            var borderColor = isDanger ? '#e06c6c' : (dev.is_local ? '#f3f4f6' : '#22c55e');
            var addBtn = (ip && ip !== 'unknown') ? '<span onclick="addManualIPMonitor(\''+ip+'\')" style="margin-left:6px;cursor:pointer;color:#9ba3ad;font-weight:bold;font-size:13px" title="添加到IP监控">➕</span>' : '';
            var warnIcon = isDanger ? '<i class="fas fa-exclamation-triangle" style="color:#e06c6c;margin-right:4px;font-size:10px"></i>' : '';
            var ontBtn = (window.ontBtnHtml ? window.ontBtnHtml(dev) : '');
            devHtml += '<div class="l2-dev-row" style="display:grid;grid-template-columns:120px 160px 40px 50px;font-family:monospace;font-size:11px;padding:4px 8px;margin-bottom:4px;border-radius:4px;border-left:3px solid '+borderColor+';background:'+(isDanger?'rgba(224,108,108,0.1)':'rgba(0,0,0,0.2)')+';align-items:center">' +
                '<span style="display:flex;flex-direction:column;min-width:0"><span style="color:'+(isDanger?'#e06c6c':(dev.is_local?'#f3f4f6':'#fff'))+';cursor:pointer;overflow:hidden;text-overflow:ellipsis;font-weight:'+(dev.is_local||isDanger?'bold':'normal')+'" title="'+ip+'">'+warnIcon+ip+addBtn+window.devV6OnlyTag(dev)+'</span>'+window.devIpv6Html(dev)+'</span>' +
                '<span style="color:#888;overflow:hidden;text-overflow:ellipsis" title="'+mac+'" onclick="navigator.clipboard.writeText(\''+mac+'\').then(function(){showToast(\'MAC已复制\',\'success\')})">'+mac+'</span>' +
                '<span style="color:'+borderColor+';overflow:hidden;text-overflow:ellipsis;font-size:10px" title="'+vendor+'">'+vendor.substring(0,8)+'</span>' +
                '<span style="color:#888;font-size:12px;text-align:right">'+(ontBtn || '--ms')+'</span>' +
                '</div>';
        });
        container.innerHTML = devHtml || '<div style="color:#888;font-size:12px">无设备数据</div>';
    }

    // 挂载到window作用域
    window.buildAndWriteTopo = buildAndWriteTopo;

    // ========== V73 网络开关面板: 系统代理/TUN 特征检测 + 防误触开关 ==========
    // 状态: pending 为待确认的意图('off'=要关闭,'on'=要开启), lastStatus 为最近一次 proxy_status
    window._proxyPanelState = { pending: null, lastStatus: null };
    window._proxyTimer = null;

    window.fetchProxyStatus = function() {
        if (!_jmCanUseAdminPanels()) return Promise.reject(new Error('guest'));
        return fetch('/net_diag/proxy_status').then(function(r) { return r.json(); });
    };

    // 渲染面板: status=proxy_status响应, mode='strong'|'weak'|'manual'|'keep'
    // 'keep' 只刷新状态行与按钮, 不重置标题/hint/TUN行(轮询用)
    window.renderProxyPanel = function(status, mode) {
        var st = window._proxyPanelState;
        st.lastStatus = status;
        var on = !!status.proxy_enabled;
        var offBtn = document.getElementById('proxy-btn-off');
        var onBtn = document.getElementById('proxy-btn-on');
        var lineEl = document.getElementById('proxy-status-line');
        var _srvTxt = (status.proxy_server || '').replace(/[<>]/g, '');
        var server = _srvTxt ? ' <span style="color:#888;font-size:10px">' + _srvTxt + '</span>' : '';
        var tunTxt = status.tun_present ? '运行中(' + (status.tun_adapters || []).join(',') + ')' : '未检测到';
        var tunColor = status.tun_present ? '#d4a72c' : '#888';
        if (lineEl) lineEl.innerHTML =
            '系统代理: <span style="color:' + (on ? '#22c55e' : '#888') + ';font-weight:bold">' + (on ? '开启' : '关闭') + '</span>' + server +
            ' &nbsp;|&nbsp; TUN网卡: <span style="color:' + tunColor + '">' + tunTxt + '</span>';
        // 【v151】代理服务器输入框(空时用当前值预填); 【v152】未进入修改状态时锁定
        var srvInput = document.getElementById('proxy-server-input');
        if (srvInput && !srvInput.value && status.proxy_server) srvInput.value = status.proxy_server;
        if (srvInput) { srvInput.disabled = true; srvInput.style.color = '#888'; }
        // 按钮初始态(当前状态高亮) + 重置待确认
        if (offBtn) { offBtn.className = 'proxy-btn' + (on ? '' : ' active-off'); offBtn.innerHTML = '关'; }
        if (onBtn) { onBtn.className = 'proxy-btn' + (on ? ' active-on' : ''); onBtn.innerHTML = '开'; }
        st.pending = null;
        if (mode === 'keep') return;
        // 引导文案写到开关旁边的提示位
        var hintEl = document.getElementById('proxy-btn-hint');
        if (mode === 'strong') {
            if (hintEl) hintEl.innerHTML = '路由追踪节点过少, 大概率是代理接管了网络; 可在这里关闭系统代理后重测。';
        } else if (mode === 'weak') {
            if (hintEl) hintEl.innerHTML = '节点过少但未检测到代理进程, 可能源于 ISP 禁 Ping, 开关仅供参考。';
        } else {
            if (hintEl) hintEl.innerHTML = '';
        }
        // TUN 提示行: 检测到 TUN 网卡 → 自动操作做不到, 告知客户端名
        var tunLine = document.getElementById('proxy-tun-line');
        if (tunLine) {
            if (status.tun_present) {
                var procs = status.proxy_processes || [];
                var procTxt = procs.length ? (',当前代理客户端(' + procs.map(function(p) { return p.name; }).join('、') + ')正在运行') : '';
                tunLine.style.display = '';
                tunLine.innerHTML = '<i class="fas fa-info-circle"></i> 检测到 TUN/TAP 虚拟网卡(' + (status.tun_adapters || []).join('、') + ')' + procTxt + '。这类网卡由代理或加速器客户端创建,系统代理开关无法控制它;如果你正在使用 TUN 模式,需要在客户端里关闭 TUN 模式或者完全退出客户端之后再重测。';
            } else {
                tunLine.style.display = 'none';
            }
        }
        window.startProxyPolling();
    };

    // 防误触双态状态机: which = 'off' | 'on'
    // 点关 → 关位变取消/开位变确认; 点开 → 开位变取消/关位变确认
    // 连续点同一位只会取消, 必须点对侧(确认)才执行
    window.proxySwitchClick = function(which) {
        var st = window._proxyPanelState;
        var offBtn = document.getElementById('proxy-btn-off');
        var onBtn = document.getElementById('proxy-btn-on');
        if (!offBtn || !onBtn) return;
        if (st.pending === null) {
            st.pending = which;
            if (which === 'off') {
                offBtn.className = 'proxy-btn cancel'; offBtn.innerHTML = '取消';
                onBtn.className = 'proxy-btn confirm'; onBtn.innerHTML = '确定';
            } else {
                onBtn.className = 'proxy-btn cancel'; onBtn.innerHTML = '取消';
                offBtn.className = 'proxy-btn confirm'; offBtn.innerHTML = '确定';
            }
            var hintEl1 = document.getElementById('proxy-btn-hint');
            if (hintEl1) hintEl1.innerText = '点"确定"执行, 点"取消"放弃';
            var srvI1 = document.getElementById('proxy-server-input');
            if (srvI1) { srvI1.disabled = false; srvI1.style.color = '#ccc'; }
            return;
        }
        if (st.pending === which) {
            // 点了同侧(此时为取消) → 恢复初始
            if (st.lastStatus) window.renderProxyPanel(st.lastStatus, 'keep');
            return;
        }
        // 点了对侧(此时为确定) → 执行切换
        var enable = (st.pending === 'on');
        // 【v151】开启时带上"数值"列填写的代理服务器地址; 没有填写也没有历史值时提示先填写
        var srvInput = document.getElementById('proxy-server-input');
        var srv = srvInput ? (srvInput.value || '').trim() : '';
        if (enable && !srv && !(st.lastStatus && st.lastStatus.proxy_server)) {
            var hintEl0 = document.getElementById('proxy-btn-hint');
            if (hintEl0) hintEl0.innerText = '请先填写代理服务器地址, 例如 127.0.0.1:7897';
            if (srvInput) { srvInput.disabled = false; srvInput.style.color = '#ccc'; srvInput.focus(); }
            return;
        }
        if (enable && !srv && st.lastStatus && st.lastStatus.proxy_server) srv = st.lastStatus.proxy_server;
        fetch('/net_diag/proxy_toggle', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ enable: enable, server: srv })
        }).then(function(r) { return r.json(); }).then(function(d) {
            if (d.ok) {
                st.pending = null;
                if (typeof showToast === 'function') showToast('系统代理已' + (d.proxy_enabled ? '开启' : '关闭'), 'success');
                window.refreshProxyPanel();
            } else {
                if (typeof showToast === 'function') showToast('操作失败: ' + (d.error || '未知'), 'error');
                if (st.lastStatus) window.renderProxyPanel(st.lastStatus, 'keep');
            }
        }).catch(function() {
            if (st.lastStatus) window.renderProxyPanel(st.lastStatus, 'keep');
        });
    };

    // 轮询刷新(5秒), 待确认态时只更新状态行不打断操作
    window.refreshProxyPanel = function() {
        window.fetchProxyStatus().then(function(status) {
            var st = window._proxyPanelState;
            if (st.pending !== null) {
                st.lastStatus = status;
                var on = !!status.proxy_enabled;
                var _srvTxt2 = (status.proxy_server || '').replace(/[<>]/g, '');
                var server = _srvTxt2 ? ' <span style="color:#888;font-size:10px">' + _srvTxt2 + '</span>' : '';
                var tunTxt = status.tun_present ? '运行中(' + (status.tun_adapters || []).join(',') + ')' : '未检测到';
                var tunColor = status.tun_present ? '#d4a72c' : '#888';
                var lineEl2 = document.getElementById('proxy-status-line');
                if (lineEl2) lineEl2.innerHTML =
                    '系统代理: <span style="color:' + (on ? '#22c55e' : '#888') + ';font-weight:bold">' + (on ? '开启' : '关闭') + '</span>' + server +
                    ' &nbsp;|&nbsp; TUN网卡: <span style="color:' + tunColor + '">' + tunTxt + '</span>';
                return;
            }
            window.renderProxyPanel(status, 'keep');
        }).catch(function() {});
    };

    window.startProxyPolling = function() {
        if (!_jmCanUseAdminPanels()) return;
        if (window._proxyTimer) clearInterval(window._proxyTimer);
        window._proxyTimer = setInterval(function() { window.refreshProxyPanel(); }, window._jmRefreshMs || 5000);
    };

    // 显示面板并拉取最新状态
    window.showProxyPanel = function(mode) {
        // 清理流式期间的旧提示条, 由开关区统一承载
        var oldTip = document.getElementById('tun-hijack-tip');
        if (oldTip && oldTip.parentNode) oldTip.parentNode.removeChild(oldTip);
        window.fetchProxyStatus().then(function(status) {
            window.renderProxyPanel(status, mode || 'strong');
        }).catch(function() {});
    };

    // 特征检测: 路由追踪可达节点数 <3 → 疑似代理, 弹面板
    window.checkProxyFeature = function(topoArr) {
        if (!topoArr || !topoArr.length) return;
        var reachable = topoArr.filter(function(n) { return n.ip && n.ip !== '*'; }).length;
        if (reachable < 3) {
            window.showProxyPanel('strong');
        }
    };
    window.writeDeviceTable = writeDeviceTable;


    function toggleGeekPanel(testId) {
        const content = document.getElementById(`geekContent-${testId}`);
        const icon = document.getElementById(`geekIcon-${testId}`);

        if (content.style.display === 'none') {
            content.style.display = 'block';
            icon.className = 'fas fa-chevron-up';
        } else {
            content.style.display = 'none';
            icon.className = 'fas fa-chevron-down';
        }
    }

    // WebSocket启动诊断
    // HTTP轮询回退(兼容) - 保留但不推荐使用
    let httpPollInterval = null;

    function startHttpPoll() {
        if (httpPollInterval) return;
        httpPollInterval = setInterval(() => {
            fetch('/net_diag/status')
                .then(r => r.json())
                .then(d => {
                    if (d.error) return;
                    diagUpdateProgress(d.progress, '');
                    for (const [id, res] of Object.entries(d.results || {})) {
                        diagUpdateTestCard(id, res);
                        showGeekPanel(id, res);
                    }
                    if (!d.running && d.progress === 100) {
                        clearInterval(httpPollInterval);
                        httpPollInterval = null;
                        if (d.overall) diagAddHistory(d.overall);
                    }
                });
        }, 1000);
    }

    // 单项检测
    // 停止检测
    function diagStopAllTests() {
        if (diagWsConnected && diagWs) {
            diagWs.send('stop');
        } else {
            fetch('/net_diag/stop', {method: 'POST'});
            if (httpPollInterval) {
                clearInterval(httpPollInterval);
                httpPollInterval = null;
            }
        }
        document.getElementById('progressGlow') && (document.getElementById('progressGlow').style.display = 'none');
        diagUpdateProgress(0, '已停止');
    }

    // 挂载到window
    window.connectDiagWs = connectDiagWs;
    window._getDiagWs = function() { return diagWs; };  // 【V68】批量Ping需要访问WS实例
    window.diagRunAllTests = diagRunAllTests;
    window.diagRunTest = diagRunTest;
    window.diagRunHighFreqLinkTest = diagRunHighFreqLinkTest;
    window.diagToggleHighFreqLinkTest = diagToggleHighFreqLinkTest;
    window.showHistoryDetail = showHistoryDetail;
    window.diagStopAllTests = diagStopAllTests;
    window.toggleGeekPanel = toggleGeekPanel;

    // ========== 【Gemini设备别名原位编辑】双态切换逻辑 ==========
    function toggleAliasEdit(mac, idx) {
        const macId = mac ? mac.replace(/[:-]/g, '') : idx;
        const labelEl = document.getElementById(`label-${macId}`);
        const inputEl = document.getElementById(`input-${macId}`);
        const btnEl = document.getElementById(`btn-${macId}`);

        if (!labelEl || !inputEl || !btnEl) return;

        // 【显示态→编辑态】点击编辑按钮
        if (labelEl.style.display !== 'none') {
            labelEl.style.display = 'none';
            inputEl.style.display = 'block';
            inputEl.focus();
            inputEl.select();  // 全选文字
            btnEl.innerHTML = '<i class="fas fa-check"></i>';  // 编辑图标变保存图标
            btnEl.style.color = '#22c55e';
        } else {
            // 【编辑态→显示态】点击保存按钮
            saveAlias(mac, idx);
        }
    }

    function handleAliasKeydown(event, mac, idx) {
        // 【Enter保存】回车触发保存
        if (event.key === 'Enter') {
            event.preventDefault();
            saveAlias(mac, idx);
        }
        // 【Esc取消】退出键放弃修改
        if (event.key === 'Escape') {
            event.preventDefault();
            cancelAliasEdit(mac, idx);
        }
    }

    function saveAlias(mac, idx) {
        const macId = mac ? mac.replace(/[:-]/g, '') : idx;
        const labelEl = document.getElementById(`label-${macId}`);
        const inputEl = document.getElementById(`input-${macId}`);
        const btnEl = document.getElementById(`btn-${macId}`);

        if (!inputEl) return;

        const newAlias = inputEl.value.trim();

        if (newAlias && newAlias !== labelEl.innerText) {
            // 发送API保存
            fetch('/net_diag/set_alias', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({mac: mac, alias: newAlias})
            })
            .then(r => r.json())
            .then(data => {
                if (data.success) {
                    showToast(`已保存: ${newAlias}`, 'success');
                    // 【覆盖】直接更新显示文字
                    labelEl.innerText = newAlias;
                    labelEl.style.display = 'block';
                    inputEl.style.display = 'none';
                    btnEl.innerHTML = '<i class="fas fa-edit"></i>';  // 恢复编辑图标
                    btnEl.style.color = '#888';
                } else {
                    showToast('保存失败', 'error');
                }
            })
            .catch(e => {
                showToast('API请求失败', 'error');
                console.error('[别名保存失败]', e);
            });
        } else {
            // 未修改,直接恢复显示态
            cancelAliasEdit(mac, idx);
        }
    }

    function cancelAliasEdit(mac, idx) {
        const macId = mac ? mac.replace(/[:-]/g, '') : idx;
        const labelEl = document.getElementById(`label-${macId}`);
        const inputEl = document.getElementById(`input-${macId}`);
        const btnEl = document.getElementById(`btn-${macId}`);

        if (!labelEl || !inputEl || !btnEl) return;

        // 恢复显示态
        labelEl.style.display = 'block';
        inputEl.style.display = 'none';
        inputEl.value = labelEl.innerText;  // 恢复原始值
        btnEl.innerHTML = '<i class="fas fa-edit"></i>';  // 恢复编辑图标
        btnEl.style.color = '#888';
    }

    // 挂载到window供onclick调用
    window.toggleAliasEdit = toggleAliasEdit;
    window.handleAliasKeydown = handleAliasKeydown;
    window.saveAlias = saveAlias;
    window.cancelAliasEdit = cancelAliasEdit;

    // 【V66】√ 点击: 停闪烁动画 + 记为已确认 (不删行)
    // 【20260926】局域网活跃设备: 新版渲染(在线/离线/陌生/跨网段/自动命名/进出记录)
window.renderLanDevices = function(data) {
    if (!data || !data.devices) return false;
    if (window.ontMergeManual) { try { data = window.ontMergeManual(data); } catch (e) {} }
    window._lastLanData = data;
    if (typeof data.ont_enabled === 'boolean' || typeof data.can_ont === 'boolean') {
        window._ontCanUse = (data.ont_enabled !== false && data.can_ont !== false);
    }
    if (typeof data.scan_interval === 'number') {
        var _iv = document.getElementById('l2-scan-interval');
        if (_iv) { _iv.style.display = 'none'; }
    }
    var box = document.getElementById('lan-devices-area');
    if (!box) return true;
    var online = [], offline = [];
    for (var i = 0; i < data.devices.length; i++) {
        var d = data.devices[i];
        if (!d || !d.ip || d.ip === '224.0.0.22' || d.ip === '239.255.255.250') continue;
        online.push(d);
    }
    offline = (data.offline_devices || []).slice();
    var strangerCount = 0, crossCount = 0, manualCount = 0;
    for (var s = 0; s < online.length; s++) {
        if (online[s].manual) { manualCount++; continue; }
        if (online[s].known === false) strangerCount++;
        if (online[s].cross_subnet) crossCount++;
    }
    var chips = document.getElementById('lan-chips');
    if (chips) {
        chips.innerHTML =
            '<span class="lan-chip">在线 <b>' + (online.length - manualCount) + '</b></span>' +
            (manualCount ? '<span class="lan-chip" style="color:#a78bfa;border-color:rgba(167,139,250,.45)">手动 <b style="color:#a78bfa">' + manualCount + '</b></span>' : '') +
            '<span class="lan-chip">离线 <b>' + offline.length + '</b></span>' +
            (strangerCount ? '<span class="lan-chip" style="color:#d4a72c;border-color:rgba(212,167,44,.45)">首次发现 <b style="color:#d4a72c">' + strangerCount + '</b></span>' : '') +
            (crossCount ? '<span class="lan-chip" style="color:#34d399;border-color:rgba(52,211,153,.45)">跨网段 <b style="color:#34d399">' + crossCount + '</b></span>' : '') +
            (typeof data.scan_interval === 'number' ? '<span class="lan-chip">间隔 <b>' + data.scan_interval + '</b>s</span>' : '') +
            '<span class="lan-chip" style="margin-left:auto"><span onclick="window.l2AckAll && window.l2AckAll()" style="color:#22c55e;cursor:pointer;font-weight:bold" title="一键清除全部闪烁">全√</span></span>';
    }
    function badgeHtml(d, isOffline) {
        /* 【批次4 P1-9】徽标最多 2 个，其余收进 +N；title 里保留完整标记 */
        var list = [];
        function add(cls, text, title) { list.push({ cls: cls, text: text, title: title || '' }); }
        if (isOffline) add('off', '离线');
        else if (d.is_local) add('gw', '本机');
        else if (d.known === false) add('new', '首次发现');
        if (d.alias_auto) add('auto', '自动命名');
        if (d.cross_subnet) add('cross', '跨网段 ' + escapeHtml(d.net_seg || ''), '与其他网段设备');
        if (d.is_back) add('gw', '重新上线');
        if (d.device_type === 'ont') add('gw', '光猫');
        if (d.is_gateway) add('gw', '网关');
        if (d.manual) add('auto', '手动添加');
        if (d.mac_changed) add('macchg', 'MAC 变化', '这个 IP 对应的 MAC 与上次记录不同, 需要核对');
        var html = '';
        for (var i = 0; i < list.length && i < 2; i++) {
            html += '<span class="lan-badge ' + list[i].cls + '"' + (list[i].title ? ' title="' + list[i].title + '"' : '') + '>' + list[i].text + '</span>';
        }
        if (list.length > 2) {
            var rest = [];
            for (var j = 2; j < list.length; j++) rest.push(list[j].text);
            html += '<span class="lan-badge more" title="' + rest.join(' · ') + '">+' + (list.length - 2) + '</span>';
        }
        return html;
    }
    function rowHtml(d, idx, isOffline) {
        var macRaw = d.mac || '';
        var safeMac = macRaw.replace(/[^a-fA-F0-9:]/g, '');
        var macId = safeMac ? safeMac.replace(/[:-]/g, '') : (isOffline ? 'offidx' : 'idx') + idx;
        var name = (d.manual && d.name) ? d.name : (d.vendor || d.name || (macRaw && macRaw !== '未知' && macRaw !== 'Unknown' ? macRaw : d.ip));
        var isNew = d.is_new === true, isBack = d.is_back === true;
        if (window._l2Acked && window._l2Acked['l2row-' + macId]) { isNew = false; isBack = false; }
        var flashing = !isOffline && (isNew || isBack);
        var cls = 'lan-rowv2' + (d.known === false && !isOffline ? ' stranger' : '') + (isOffline ? ' offline' : '');
        if (flashing) cls += ' is-new';
        var avatarCls = 'lan-avatar' + (isOffline ? ' gray' : (d.known === false ? ' gold' : ''));
        var initial = (name || '?').trim().charAt(0) || '?';
        /* 【批次4 P1-9】元数据压到 2 行（IPv4 + MAC），IPv6 / 其他 IP / 时间收进「详情」 */
        var v6Line = '';
        try { v6Line = (window.devIpv6Html && window.devIpv6Html(d)) || ''; } catch (e) {}
        var v6Only = '';
        try { v6Only = (window.devV6OnlyTag ? window.devV6OnlyTag(d) : '') || ''; } catch (e) {}
        var extra = '';
        if (d.manual) extra += '<div class="lan-mono">手动添加 · 未参与轮询</div>';
        if (d.extra_ips && d.extra_ips.length) extra += '<div class="lan-mono">其他IP: ' + d.extra_ips.map(escapeHtml).join(' · ') + '</div>';
        if (v6Line) extra += '<div class="lan-mono v6">' + v6Line + '</div>';
        if (v6Only) extra += '<div class="lan-mono v6">' + v6Only + '</div>';
        if (isOffline && d.last_seen) { try { extra += '<div class="lan-mono">最后在线: ' + new Date(d.last_seen * 1000).toLocaleTimeString() + '</div>'; } catch (e) {} }
        var macLine = (macRaw && macRaw !== '未知' && macRaw !== 'Unknown') ? ('MAC: ' + escapeHtml(macRaw)) : '';
        var nameText = escapeHtml(name || d.ip);
        var nameAttr = escapeAttr(name || '');
        var ipText = escapeHtml(d.ip);
        var ipArg = escapeJs(d.ip);
        var h = '<div class="' + cls + '" id="l2row-' + macId + '" data-flashing="' + (flashing ? '1' : '0') + '">';
        h += '<div class="' + avatarCls + '">' + escapeHtml(initial) + '</div>';
        h += '<div class="lan-main">';
        h += '<div class="lan-head">';
        h += '<span class="lan-name" id="label-' + macId + '" title="' + nameAttr + '">' + nameText + '</span>';
        h += '<span class="lan-badges">' + badgeHtml(d, isOffline) + '</span>';
        h += '</div>';
        h += '<span class="lan-actions">';
        h += '<span class="lan-act l2-ack" data-target="l2row-' + macId + '" onclick="window.l2Ack && window.l2Ack(this)" title="点击确认 / 取消闪烁">√</span>';
        if (!isOffline) {
            h += '<span class="lan-act" id="btn-' + macId + '" onclick="window.toggleAliasEdit && window.toggleAliasEdit(\'' + safeMac + '\',' + idx + ')" title="编辑名称">✎</span>';
            h += '<span class="lan-act" onclick="window.addManualIPMonitor && window.addManualIPMonitor(\'' + ipArg + '\')" title="一键添加 IP 监控">+</span>';
            if (window.ontBtnHtml) { try { h += window.ontBtnHtml(d); } catch (e) {} }
        }
        h += '</span>';
        h += '<div class="lan-meta">';
        h += '<div class="lan-mono">IPv4: ' + ipText + '</div>';
        h += '<div class="lan-mono">' + macLine + (extra ? '<span class="lan-more-btn" onclick="var r=this.closest(\'.lan-rowv2\');if(r)r.classList.toggle(\'show-extra\')">详情</span>' : '') + '</div>';
        h += '</div>';
        h += '<input class="alias-edit" id="input-' + macId + '" style="display:none;color:#22c55e;background:#000;border:1px solid #333;width:110px;font-size:10px;border-radius:6px;padding:1px 4px;margin-top:2px" value="' + nameAttr + '" onkeydown="if(event.key===\'Enter\'){window.saveAlias && window.saveAlias(\'' + safeMac + '\',' + idx + ');}if(event.key===\'Escape\'){window.cancelAliasEdit && window.cancelAliasEdit(' + idx + ');}">';
        if (extra) h += '<div class="lan-extra">' + extra + '</div>';
        h += '</div></div>';
        return h;
    }
    var html = '';
    for (var k = 0; k < online.length && k < 30; k++) html += rowHtml(online[k], k, false);
    for (var j = 0; j < offline.length && j < 10; j++) { if (offline[j] && offline[j].ip) html += rowHtml(offline[j], j, true); }
    box.innerHTML = html || '<div style="color:#888;font-size:10px">无设备</div>';
    return true;
};

// 【20260926】设备进出事件: Toast + 记录条
window.onLanEvents = function(events) {
    window._lanEvents = window._lanEvents || [];
    events.forEach(function(ev) {
        window._lanEvents.push(ev);
        // 【v153】排查模式: 上线/下线音效与下线的关联观察
        try {
            if (ev.type === 'join' && window._tsPlay) window._tsPlay('join');
            if (ev.type === 'leave' && window._tsOnLeave) window._tsOnLeave({ name: ((ev.name && ev.name !== '未知设备') ? ev.name : ''), ip: ev.ip || '' });
        } catch (e) {}
        if (window._lanEvents.length > 20) window._lanEvents.shift();
        var who = (ev.name && ev.name !== '未知设备') ? ev.name : (ev.ip || '设备');
        if (typeof showToast === 'function') {
            if (ev.type === 'leave') showToast('设备离开: ' + who + ' (' + ev.ip + ')' + ((window._ts && window._ts.on && window._ts._lastLeaveWatching) ? ' · 已开始观察问题是否解除(20 秒)' : ''), 'info');
            else if (ev.type === 'mac_change') showToast('⚠ ' + (ev.is_gateway ? '网关' : '设备') + ' MAC 变化: IP ' + ev.ip + ' 的 MAC 从 ' + (ev.old_mac || '?') + ' 变为 ' + (ev.mac || '?'), 'error');
            else if (ev.known) showToast('设备上线: ' + who + ' (' + ev.ip + ')', 'success');
            else showToast('⚠ 首次发现新设备: ' + who + ' (' + ev.ip + ')', 'error');
        }
    });
    var box = document.getElementById('lan-events-area');
    if (box && window._lanEvents.length) {
        box.style.display = 'block';
        box.innerHTML = window._lanEvents.slice().reverse().map(function(ev) {
            var t = new Date((ev.ts || 0) * 1000).toLocaleTimeString();
            var cls = ev.type === 'leave' ? 'leave' : (ev.type === 'mac_change' ? 'join-new' : (ev.known ? 'join-known' : 'join-new'));
            var tag = ev.type === 'leave' ? '离开' : (ev.type === 'mac_change' ? '⚠MAC变化' : (ev.known ? '重新上线' : '⚠首次发现'));
            var extra = ev.type === 'mac_change' ? (' <span style="color:#e67e22">' + (ev.old_mac || '?') + ' → ' + (ev.mac || '?') + '</span>') : '';
            return '<div class="ev ' + cls + '">' + t + ' · ' + tag + ' · ' + (ev.name || '') + ' <span style="color:#888">' + (ev.ip || '') + '</span>' + extra + '</div>';
        }).join('');
    }
};

window._l2Acked = window._l2Acked || {};  // {rowId: true}
    function l2Ack(el) {
        if (!el) return;
        var targetId = el.getAttribute('data-target');
        var row = targetId ? document.getElementById(targetId) : null;
        if (!row) return;
        // 清闪烁 class + 停 animation
        row.classList.remove('is-new', 'l2-offline');
        row.setAttribute('data-flashing', '0');
        row.style.animation = 'none';
        row.style.color = '';
        // 记录已确认
        window._l2Acked[targetId] = true;
    }
    function l2AckAll() {
        var rows = document.querySelectorAll('.l2-row');
        rows.forEach(function(r) {
            if (r.getAttribute('data-flashing') === '1') {
                r.classList.remove('is-new', 'l2-offline');
                r.setAttribute('data-flashing', '0');
                r.style.animation = 'none';
                r.style.color = '';
                if (r.id) window._l2Acked[r.id] = true;
            }
        });
    }
    window.l2Ack = l2Ack;
    window.l2AckAll = l2AckAll;

    // 【V66】diagLoadInterfaces / diagUpdateInterface 不再挂载 window
    window.initPassword = initPassword;
    window.verifyGlobalPassword = verifyGlobalPassword;

// 【V66】网卡选择控件已删除, 不再自动加载网卡列表



// ============================================================
// V9 终极并轨:动态IP监控 + 双栈路由 + 分类账本 + Z-Score
// ============================================================

// 全局分类异常存储
window._ipClassifiedAnomalies = {};

window.resolveToIP = function(ip) {
    return ip.replace(/\./g, '_').replace(/:/g, '_');
};

// 【20260920 删除】window.calcMatrixOnePercentLow(1%/floor/round) 全仓无调用, 且与本地 5% 版同名不同口径; 已删

window.drawMiniWaveform = function(keySafe, buffer) {
    const canvas = document.getElementById('canvas-' + keySafe);
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    const w = canvas.width || 220;
    const h = canvas.height || 50;
    ctx.clearRect(0, 0, w, h);
    if (!buffer || buffer.length === 0) return;
    const valid = buffer.filter(v => typeof v === 'number' && v > 0);
    if (valid.length === 0) return;
    const max = Math.max(...valid);
    const min = Math.min(...valid);
    const range = max - min || 1;
    const stepX = w / Math.max(valid.length - 1, 1);
    ctx.beginPath();
    ctx.strokeStyle = '#9ba3ad';
    ctx.lineWidth = 1.5;
    valid.forEach((v, i) => {
        const x = i * stepX;
        const y = h - ((v - min) / range) * (h - 8) - 4;
        if (i === 0) ctx.moveTo(x, y);
        else ctx.lineTo(x, y);
    });
    ctx.stroke();
};

window.getStdDev = function(data) {
    const n = data.length;
    if (n === 0) return 0;
    const mean = data.reduce((a, b) => a + b, 0) / n;
    const variance = data.reduce((a, b) => a + (b - mean) ** 2, 0) / n;
    return Math.sqrt(variance);
};

// ========== 动态IP监控卡片 ==========

window.addManualIPMonitor = function(ip, opts) {
    // 【V77】opts.auto=true 表示诊断自动添加(启动监控时会被清掉,不算用户自定义监控)
    var isAuto = !!(opts && opts.auto);
    // 【v36】自动展开IP监控面板
    var ipSec = document.getElementById('ip-monitor-section');
    if (ipSec && ipSec.style.display === 'none') { ipSec.style.display = 'flex'; }

    const targetIp = ip || (document.getElementById('manual-monitor-ip') ? document.getElementById('manual-monitor-ip').value.trim() : '');
    if (!targetIp) return;

    const ipSafe = targetIp.replace(/\./g, '_').replace(/:/g, '_');
    // 【20260926】记录原始目标(域名), 供 DNS 解析异常标记
    window._cardTargets = window._cardTargets || {};
    window._cardTargets[ipSafe] = targetIp;
    if (document.getElementById('card-dyn-' + ipSafe)) {
        return;
    }

    if (!matrixBuffers[targetIp]) {
        matrixBuffers[targetIp] = {
            buffer: [],
            max: null, min: null, avg: null, onePercentLow: null,
            disconnects: 0, spikes: 0, unstables: 0
        };
    }

    // 【V8.7】预解析双栈地址(未启动监控时也能提前显示IP)
    fetch('/net_diag/resolve?target=' + encodeURIComponent(targetIp))
        .then(r => r.json())
        .then(data => {
            const v4El = document.getElementById('addr-v4-' + ipSafe);
            const v6El = document.getElementById('addr-v6-' + ipSafe);
            if (v4El && data.ipv4) { v4El.innerText = data.ipv4.length > 28 ? data.ipv4.substring(0,26) + '..' : data.ipv4; v4El.style.color = '#22c55e'; }
            // 【20260926】DNS 解析异常标记(域名目标: 解析失败/被解析到保留地址)
            try {
                var _tgt = (window._cardTargets || {})[ipSafe] || '';
                var _isDomain = _tgt && !/^\d{1,3}(\.\d{1,3}){3}$/.test(_tgt) && _tgt.indexOf(':') < 0;
                if (_isDomain) {
                    var _v4 = (data.ipv4 || '');
                    var _reserved = /^(192\.0\.2\.|198\.51\.100\.|203\.0\.113\.|0\.0\.0\.0|127\.|169\.254\.)/.test(_v4);
                    if (!_v4 || _v4 === _tgt) {
                        if (v4El) { v4El.innerText = '解析失败'; v4El.style.color = '#e06c6c'; v4El.title = '域名无法解析: ' + _tgt; }
                    } else if (_reserved) {
                        if (v4El) { v4El.innerText = _v4 + ' ⚠保留地址'; v4El.style.color = '#d4a72c'; v4El.title = '域名被解析到保留/测试网段，可能是 DNS 劫持或代理接管'; }
                    }
                }
            } catch (e) {}
            if (v6El && data.ipv6) { v6El.innerText = data.ipv6.length > 28 ? data.ipv6.substring(0,26) + '..' : data.ipv6; v6El.style.color = '#9ba3ad'; }
            if (v6El && !data.ipv6) { v6El.innerText = '无v6'; v6El.style.color = '#888'; }
        })
        .catch(() => {});

    // 【V8.5】通知后端将IP加入探针池(延迟发送,避免与start_matrix竞态)
    setTimeout(function() {
        if (diagWs && diagWs.readyState === WebSocket.OPEN) {
            diagWs.send(JSON.stringify({ type: 'update_targets', targets: { custom: targetIp } }));
        }
    }, 300);

    var ch = '<div class="probe-tower" id="card-dyn-' + ipSafe + '"' + (isAuto ? ' data-auto="1"' : '') + ' data-ip="' + targetIp.replace(/"/g, '&quot;') + '" style="position:relative;border:1px solid #9ba3ad;border-radius:6px;padding:10px;background:#12161b;box-shadow:0 0 8px rgba(155,163,173,0.25);display:flex;flex-direction:column;height:292px">';
    ch += ' <span onclick="removeManualIPMonitor(event, \'' + targetIp + '\')" style="position:absolute;top:6px;right:8px;cursor:pointer;color:#d4a72c;font-size:12px;z-index:10;font-weight:bold" title="删除该IP监控">&times;</span>';
    ch += ' <div style="font-size:11px;font-weight:bold;color:#d7dbe0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;padding-right:20px;margin-bottom:3px" title="' + targetIp + '">[ 监控: ' + targetIp + ' ]</div>';
    ch += ' <div style="font-size:9px;color:#888;margin-bottom:3px;display:flex;flex-wrap:wrap;gap:4px">';
    ch += ' <span style="background:rgba(34,197,94,0.1);padding:1px 6px;border-radius:3px">v4: <span id="addr-v4-' + ipSafe + '" style="color:#22c55e">解析中</span></span>';
    ch += ' <span style="background:rgba(155,163,173,0.1);padding:1px 6px;border-radius:3px">v6: <span id="addr-v6-' + ipSafe + '" style="color:#9ba3ad">解析中</span></span>';
    ch += ' <span id="notrun-' + ipSafe + '" class="lan-badge" style="display:none;color:#9ba3ad;border-color:#2a3440">监控未启动</span>';
    ch += ' </div>';

    ch += ' <div style="display:flex;justify-content:space-around;align-items:center;margin:3px 0;background:rgba(0,0,0,0.2);padding:3px;border-radius:4px">';
    ch += ' <div style="text-align:center"><div style="font-size:9px;color:#888" title="最近一次探测的往返延迟（大数字为最新值，下方是窗口统计）">IPv4 最新</div><div id="ms-v4-' + ipSafe + '" style="font-size:15px;font-weight:bold;color:#22c55e">--</div></div>';
    ch += ' <div style="text-align:center"><div style="font-size:9px;color:#888" title="最近一次探测的往返延迟（大数字为最新值，下方是窗口统计）">IPv6 最新</div><div id="ms-v6-' + ipSafe + '" style="font-size:15px;font-weight:bold;color:#9ba3ad">--</div></div>';
    ch += ' </div>';

    // 【V77 双栈统计】IPv4/IPv6 各一行: 最高/最低/平均/5%Low
    ch += ' <div style="display:grid;grid-template-columns:30px 1fr 1fr 1fr 1fr;gap:2px;font-size:9px;color:#888;margin-bottom:3px">';
    ch += ' <div style="color:#22c55e;font-weight:bold">IPv4</div><div>高 <span id="max-v4-' + ipSafe + '" style="color:#e06c6c">--</span></div><div>低 <span id="min-v4-' + ipSafe + '" style="color:#22c55e">--</span></div><div>均 <span id="avg-v4-' + ipSafe + '" style="color:#9ba3ad">--</span></div><div title="最差5%样本的平均延迟（通常高于平均值）；样本数见波形下方；不足20个时显示 --">5%最差 <span id="low-v4-' + ipSafe + '" style="color:#d4a72c">--</span></div>';
    ch += ' <div style="color:#9ba3ad;font-weight:bold">IPv6</div><div>高 <span id="max-v6-' + ipSafe + '" style="color:#e06c6c">--</span></div><div>低 <span id="min-v6-' + ipSafe + '" style="color:#22c55e">--</span></div><div>均 <span id="avg-v6-' + ipSafe + '" style="color:#9ba3ad">--</span></div><div title="最差5%样本的平均延迟（通常高于平均值）；样本数见波形下方；不足20个时显示 --">5%最差 <span id="low-v6-' + ipSafe + '" style="color:#d4a72c">--</span></div>';
    ch += ' </div>';

    ch += ' <canvas id="canvas-' + ipSafe + '" width="220" height="50" style="width:100%;height:30px;background:#0e1216;border-radius:4px;margin-bottom:3px"></canvas>';
    ch += ' <div style="font-size:8px;color:#888;text-align:center;margin-top:-3px;margin-bottom:3px">波形记录最近 100 次探测 <span id="samp-' + ipSafe + '" style="color:#9ba3ad">（等待数据…）</span></div>';
    ch += ' <div id="summary-' + ipSafe + '" style="display:none;font-size:10px;color:#d4a72c;text-align:center;margin-top:2px;background:rgba(0,0,0,0.35);border-radius:4px;padding:4px;line-height:1.4"></div>';

    // 【V77 超时/丢包合并】只保留一个计数,阈值(超时时间)用户可设
    ch += ' <div style="display:flex;justify-content:space-between;align-items:center;font-size:10px;color:#888;width:100%;gap:4px;margin-top:auto">';
    ch += ' <span style="cursor:pointer" onclick="showClassifiedFault(event, \'' + targetIp + '\', \'disconnects\')" title="点击查看超时/丢包历史">超时 <span id="dis-' + ipSafe + '">0</span><span id="alert-disconnects-' + ipSafe + '" style="display:none;color:#e06c6c">\u26a0</span></span>';
    ch += ' <span style="cursor:pointer" onclick="showClassifiedFault(event, \'' + targetIp + '\', \'unstables\')" title="点击查看不稳定历史">不稳定 <span id="unst-' + ipSafe + '" style="color:#d4a72c">0</span><span id="alert-unstables-' + ipSafe + '" style="display:none;color:#d4a72c">\u26a1</span></span>';
    ch += ' <span style="cursor:pointer;color:#888;font-size:10px" onclick="saveMonitorData(\'' + targetIp + '\')" title="保存该监控的探测数据(CSV文件)">💾 保存</span>';
    ch += ' <span style="display:inline-flex;align-items:center">阈值:<input type="number" id="threshold-' + ipSafe + '" value="200" title="超时判定(毫秒)" style="width:36px;background:#0e1216;border:1px solid #1f262e;color:#fff;text-align:center;font-size:9px;padding:0;height:13px;margin:0 1px">ms</span>';
    ch += ' </div>';
    ch += '</div>';

    var area = document.getElementById('ms-pillar-area');
    if (area) {
        area.insertAdjacentHTML('beforeend', ch);
        var input = document.getElementById('manual-monitor-ip');
        if (input) input.value = '';
        if (typeof diagAddLog === 'function') diagAddLog('已添加监控: ' + targetIp);

        // 【v10】不自动启动心跳,由用户手动点击"启动持续监控"按钮控制
    }
};
window.addManualIPMonitor = addManualIPMonitor;

window.removeManualIPMonitor = function(ev, ip) {
    if (ev) ev.stopPropagation();
    var ipSafe = ip.replace(/\./g, '_').replace(/:/g, '_');
    var card = document.getElementById('card-dyn-' + ipSafe);
    if (card) card.remove();
    if (matrixBuffers[ip]) {
        delete matrixBuffers[ip];
    }
    if (typeof diagAddLog === 'function') diagAddLog('已移除监控: ' + ip);
};

// ========== V78 保存监控数据(CSV导出) ==========
window.saveMonitorData = function(ip) {
    var buf4 = matrixBuffers[ip];
    var buf6 = window._v6Buffers ? window._v6Buffers[ip] : null;
    var arr4 = buf4 && Array.isArray(buf4.buffer) ? buf4.buffer : [];
    var arr6 = buf6 && Array.isArray(buf6.buffer) ? buf6.buffer : [];
    var maxLen = Math.max(arr4.length, arr6.length);
    if (maxLen === 0) {
        if (typeof showToast === 'function') showToast('暂无数据可保存', 'info');
        return;
    }
    var lines = ['序号,IPv4延迟(ms),IPv6延迟(ms)'];
    for (var i = 0; i < maxLen; i++) {
        var v4 = arr4[i] !== undefined ? arr4[i] : '';
        var v6 = arr6[i] !== undefined ? arr6[i] : '';
        lines.push((i + 1) + ',' + v4 + ',' + v6);
    }
    try {
        var blob = new Blob(['\ufeff' + lines.join('\n')], { type: 'text/csv;charset=utf-8' });
        var a = document.createElement('a');
        a.href = URL.createObjectURL(blob);
        a.download = 'monitor_' + ip.replace(/[^0-9a-zA-Z]/g, '_') + '_' + new Date().toISOString().slice(0, 19).replace(/[T:]/g, '-') + '.csv';
        document.body.appendChild(a);
        a.click();
        document.body.removeChild(a);
        URL.revokeObjectURL(a.href);
        if (typeof showToast === 'function') showToast('监控数据已保存(CSV)');
    } catch (e) {
        if (typeof showToast === 'function') showToast('保存失败: ' + e.message, 'error');
    }
};

// ========== 分类异常弹窗与历史账本 ==========

window.showClassifiedFault = function(ev, keyOrIP, category) {
    if (ev) ev.stopPropagation();
    document.querySelectorAll('.fault-bubble').forEach(b => b.remove());

    var targetKey = keyOrIP.replace(/\./g, '_').replace(/:/g, '_');
    var label = keyOrIP;
    var alignedIP = window.resolveToIP(keyOrIP);
    var categoryName = category === 'disconnects' ? '丢包历史' : (category === 'spikes' ? '超时历史' : '不稳定历史');

    var historyList = [];
    if (window._ipClassifiedAnomalies && window._ipClassifiedAnomalies[alignedIP]) {
        historyList = window._ipClassifiedAnomalies[alignedIP][category] || [];
    }

    var historyHtml = '';
    if (historyList.length === 0) {
        historyHtml = '<div style="color:#888;font-size:11px;padding:4px 0">暂无捕获异常快照</div>';
    } else {
        historyList.slice().reverse().forEach(function(item) {
            historyHtml += '<div style="border-bottom:1px solid #1f262e;padding:4px 0;margin-bottom:4px"><div style="display:flex;justify-content:space-between;font-size:10px;color:#888"><span style="color:#d4a72c;font-weight:bold">[' + item.time + ']</span><span>状态: <b style="color:#d4a72c">' + item.ms + '</b> | 门限: ' + item.threshold + '</span></div><div style="font-size:10px;color:#d4a72c;margin-top:2px">诊断: ' + item.diagnosis + '</div></div>';
        });
    }

    var bubble = document.createElement('div');
    bubble.className = 'fault-bubble';
    bubble.style.cssText = 'position:fixed;background:#12161b;border:1px solid #e06c6c;border-radius:8px;padding:12px;width:350px;max-height:200px;overflow-y:auto;box-shadow:0 4px 15px rgba(0,0,0,0.5);z-index:10000;color:#fff;font-family:monospace;';
    bubble.innerHTML = '<div style="display:flex;justify-content:space-between;align-items:center;border-bottom:1px solid #e06c6c;padding-bottom:6px;margin-bottom:8px"><span style="font-weight:bold;color:#e06c6c">\u26a0 ' + label + ' ' + categoryName + '</span><div style="display:flex;gap:8px;align-items:center"><span style="cursor:pointer;color:#888;font-size:10px;text-decoration:underline" onclick="event.stopPropagation();window.clearClassifiedFault(\'' + keyOrIP + '\',\'' + category + '\',\'' + targetKey + '\');this.closest(\'.fault-bubble\').remove();">清除历史</span><span style="cursor:pointer;color:#fff;font-weight:bold" onclick="this.closest(\'.fault-bubble\').remove()">&times;</span></div></div><div style="display:flex;flex-direction:column;gap:4px">' + historyHtml + '</div>';

    document.body.appendChild(bubble);
    var rect = ev.target.getBoundingClientRect();
    bubble.style.left = Math.min(rect.left, window.innerWidth - 380) + 'px';
    bubble.style.top = (rect.bottom + 6) + 'px';

    setTimeout(function() {
        var closer = function(e) { if (!bubble.contains(e.target)) { bubble.remove(); document.removeEventListener('click', closer); } };
        document.addEventListener('click', closer);
    }, 100);
};
window.clearClassifiedFault = function(ip, category, targetKey) {
    var alignedIP = window.resolveToIP(ip);
    if (window._ipClassifiedAnomalies && window._ipClassifiedAnomalies[alignedIP]) {
        window._ipClassifiedAnomalies[alignedIP][category] = [];
    }
    var aIcon = document.getElementById('alert-' + category + '-' + targetKey);
    if (aIcon) aIcon.style.display = 'none';

    var buf = matrixBuffers[ip];
    if (buf) {
        if (category === 'disconnects') { buf.disconnects = 0; var el = document.getElementById('dis-' + targetKey); if (el) el.textContent = '0'; }
        else if (category === 'spikes') { buf.spikes = 0; var el = document.getElementById('spk-' + targetKey); if (el) el.textContent = '0'; }
        else if (category === 'unstables') { buf.unstables = 0; var el = document.getElementById('unst-' + targetKey); if (el) el.textContent = '0'; }
    }
    if (typeof diagAddLog === 'function') diagAddLog('[清除] ' + ip + ' ' + (category === 'disconnects' ? '丢包' : (category === 'spikes' ? '超时' : '不稳定')) + ' 已归零');
};
window.clearClassifiedFault = clearClassifiedFault;

// ========== 测试完成自动生成监控简报 ==========

window.generatePostTestSummaries = function() {
    for (var key in matrixBuffers) {
        var keySafe = key.replace(/\./g, '_').replace(/:/g, '_');
        var buf = matrixBuffers[key];
        var summaryEl = document.getElementById('summary-' + keySafe);
        if (summaryEl && buf && buf.buffer) {
            var validPoints = buf.buffer.filter(function(v) { return typeof v === 'number' && v > 0; });
            if (validPoints.length === 0) {
                summaryEl.style.display = 'block';
                summaryEl.innerHTML = '\u{1F4CA} 监控简报:<br><span style="color:#888">无足够采样数据</span>';
                continue;
            }
            var mean = validPoints.reduce(function(a, b) { return a + b; }, 0) / validPoints.length;
            var variance = validPoints.reduce(function(a, b) { return a + (b - mean) * (b - mean); }, 0) / validPoints.length;
            var stdDev = Math.sqrt(variance);
            var spikes = buf.spikes || 0;
            var disconnects = buf.disconnects || 0;
            var total = validPoints.length;
            var lossRate = parseFloat(((disconnects / total) * 100).toFixed(1));
            var stability = Math.max(0, parseFloat((100 - lossRate).toFixed(1)));
            var isNormal = stability >= 90.0 && stdDev < 15.0;
            var statusText = isNormal ? '<span style="color:#22c55e;font-weight:bold">正常</span>' : '<span style="color:#e06c6c;font-weight:bold">异常</span>';
            summaryEl.style.display = 'block';
            summaryEl.innerHTML = '\u{1F4CA} <b>上次监控简报</b>:<br>抖动幅度: <b style="color:#9ba3ad">&plusmn;' + stdDev.toFixed(1) + 'ms</b> (' + (stdDev < 15.0 ? '平稳' : '起伏') + ')<br>收包成功: <b style="color:#22c55e">' + stability + '%</b> (丢包:' + lossRate + '%)<br>诊断结论: ' + statusText;
        }
    }
};
window.generatePostTestSummaries = generatePostTestSummaries;

// ========== Z-Score 瞬时波动检测 + 双窗标准差状态机(四态精确记录) ==========
// 四态语义:
// 1. 一直平稳→突然持续大波动: 短窗std>8 连续确认5次 → jitter_up
// 2. 一直大波动→突然持续平稳: 短窗std<3 连续确认5次 → jitter_settle
// 3. 一直平稳→突然单点突跳: z-score超3σ/均值1.5倍 → latency_spike_sudden
// 4. 一直波动→突然单点骤降: 低于基线均值40% → latency_drop_sudden
// 滞回区(3≤std≤8): 保持原倾向,防阈值边界抖动刷屏; 转换需连续5次确认+10秒冷却
window.detectLatencyFluctuation = function(ipOrKey, currentMs, arr, threshold) {
    if (!arr || typeof currentMs !== 'number' || !(currentMs > 0)) return;
    // 【关键】过滤无效样本:超时/初始0填充绝不参与均值与标准差计算
    var valid = arr.filter(function(n) { return typeof n === 'number' && n > 0; });
    if (valid.length < 5) return;  // 至少5个有效样本才建立基线
    var shortWin = valid.slice(-10);
    var meanS = shortWin.reduce(function(a, b) { return a + b; }, 0) / shortWin.length;
    var stdS = window.getStdDev(shortWin);
    var now = Date.now();

    if (!window._jitterStates) window._jitterStates = {};
    var st = window._jitterStates[ipOrKey];
    if (!st) st = window._jitterStates[ipOrKey] = { state: null, trend: null, confirm: 0, lastUp: 0, lastSettle: 0, lastSpikeUp: 0, lastSpikeDn: 0 };

    // 【单点异常】基线排除当前样本:防止异常点自抬标准差导致检测不到自己;冷却8秒防刷屏
    // 短窗基线 = 最近10个有效样本中剔除当前值(arr里最后一个是currentMs)
    var baseWin = valid.length >= 11 ? valid.slice(-11, -1) : valid.slice(0, -1);
    var meanB = baseWin.length ? baseWin.reduce(function(a, b) { return a + b; }, 0) / baseWin.length : currentMs;
    var stdB = window.getStdDev(baseWin);
    var devBase = Math.max(25, 3 * stdB);
    if (currentMs > meanB + devBase && currentMs > meanB * 1.5) {
        if (now - st.lastSpikeUp > 8000) { st.lastSpikeUp = now; recordMatrixAnomaly(ipOrKey, currentMs, Math.round(meanB), 'latency_spike_sudden'); }
    } else if (meanB > 50 && currentMs < meanB - devBase && currentMs < meanB * 0.4) {
        if (now - st.lastSpikeDn > 8000) { st.lastSpikeDn = now; recordMatrixAnomaly(ipOrKey, currentMs, Math.round(meanB), 'latency_drop_sudden'); }
    }

    // 【状态机】至少15个有效样本才启用
    if (valid.length < 15) return;
    var trend;
    if (stdS < 3) trend = 'stable';
    else if (stdS > 8) trend = 'unstable';
    else trend = st.trend;  // 滞回区:保持原倾向

    if (trend === null) return;
    if (st.state === null) { st.state = trend; st.trend = trend; return; }  // 首次只建立基线状态,不记录

    if (trend !== st.state) {
        st.confirm += 1;
        if (st.confirm >= 5) {  // 连续5次采样确认,防单点抖动误判
            if (trend === 'unstable' && now - st.lastUp > 10000) {
                st.lastUp = now; st.state = 'unstable'; st.confirm = 0;
                recordMatrixAnomaly(ipOrKey, Math.round(stdS), Math.round(stdS), 'jitter_up');
                // 【20260916 JMINNO】不稳定级联判定钩子
                if (window._stutterNotifyJitter) window._stutterNotifyJitter(ipOrKey, now);
            } else if (trend === 'stable' && now - st.lastSettle > 10000) {
                st.lastSettle = now; st.state = 'stable'; st.confirm = 0;
                recordMatrixAnomaly(ipOrKey, Math.round(stdS), Math.round(stdS), 'jitter_settle');
                // 【20260917 JMINNO】同秒齐恢复=反向坐实：恢复事件也参与源头判定
                if (window._stutterNotifyJitterSettle) window._stutterNotifyJitterSettle(ipOrKey, now);
            } else {
                st.confirm = 0;  // 冷却期内不翻转状态
            }
        }
    } else {
        st.confirm = 0;
    }
    st.trend = trend;
};
window.detectLatencyFluctuation = detectLatencyFluctuation;

// ========== 分类异常记录(写入右侧面板+分类计数器+历史账本)==========

window.recordMatrixAnomaly = function(ip, ms, threshold, anomalyType) {
    // 【v153】排查模式: 记异常时间戳, 用于设备下线的关联分析
    try { if (window._tsProblem && anomalyType !== 'jitter_settle' && anomalyType !== 'latency_drop_sudden') window._tsProblem('IP监控异常: ' + ip); } catch (e) {}
    var timeStr = new Date().toLocaleTimeString();
    var category = '';
    var logLine = '';
    var diagText = '';

    if (anomalyType === 'timeout') {
        category = 'disconnects';
        logLine = '\u{1F534} [' + ip + '] 探测超时（未响应）';
        diagText = '本次探测未收到响应；可能是丢包或 ICMP 限速，连续多次才代表链路中断。';
    } else if (anomalyType === 'latency_high') {
        category = 'spikes';
        logLine = '\u25B2 [' + ip + '] 延迟飙高至 ' + ms + 'ms | 设定: ' + threshold + 'ms';
        diagText = '延迟超过设定阈值 ' + threshold + 'ms。';
    } else {
        category = 'unstables';
        if (anomalyType === 'jitter_up') {
            logLine = '\u26A0 [' + ip + '] 链路发生突然剧烈抖动 | 抖动: \u00B1' + ms + 'ms';
            diagText = '探测到高频抖动瞬间暴涨。';
        } else if (anomalyType === 'latency_spike_sudden') {
            logLine = '\u26A0 [' + ip + '] 延迟突发上墙 | 瞬间跳变至 ' + ms + 'ms';
            diagText = '当前延迟跳变超出最近均值。';
        } else if (anomalyType === 'latency_drop_sudden') {
            logLine = '\u2713 [' + ip + '] 拥堵消除延迟大跌 | 回落至 ' + ms + 'ms';
            diagText = '拥堵退散,延迟断崖式恢复。';
        } else if (anomalyType === 'jitter_settle') {
            logLine = '\u2713 [' + ip + '] 链路波动消失恢复平稳 | 波动幅度: \u00B1' + ms + 'ms';
            diagText = '高频抖动退散,短窗标准差回落,链路恢复平稳。';
        }
    }

    // 写入右侧异常记录
    var logBox = document.getElementById('anomalyLogContent');
    if (logBox) {
        if (logBox.innerHTML.indexOf('暂无异常记录') >= 0) logBox.innerHTML = '';
        var item = document.createElement('div');
        item.style.marginBottom = '4px';
        item.style.color = category === 'disconnects' ? '#e06c6c' : (category === 'spikes' ? '#d4a72c' : '#d4a72c');
        item.innerHTML = '[' + timeStr + '] ' + logLine;
        logBox.appendChild(item);
        while (logBox.children.length > 10) {
            logBox.removeChild(logBox.firstChild);
        }
        logBox.scrollTop = logBox.scrollHeight;
    }

    // 分类计数器
    var targetKey = ip.replace(/\./g, '_').replace(/:/g, '_');
    var buf = matrixBuffers[ip];
    if (buf) {
        if (category === 'disconnects') {
            buf.disconnects = (buf.disconnects || 0) + 1;
            var el = document.getElementById('dis-' + targetKey);
            if (el) el.textContent = buf.disconnects;
        } else if (category === 'spikes') {
            buf.spikes = (buf.spikes || 0) + 1;
            var el = document.getElementById('spk-' + targetKey);
            if (el) el.textContent = buf.spikes;
        } else if (category === 'unstables') {
            buf.unstables = (buf.unstables || 0) + 1;
            var el = document.getElementById('unst-' + targetKey);
            if (el) el.textContent = buf.unstables;
        }
    }

    // ⚠️ 图标
    var alertIconEl = document.getElementById('alert-' + category + '-' + targetKey);
    if (alertIconEl) {
        alertIconEl.style.display = 'inline';
    }

    // 历史账本
    var alignedIP = window.resolveToIP(ip);
    if (!window._ipClassifiedAnomalies) window._ipClassifiedAnomalies = {};
    if (!window._ipClassifiedAnomalies[alignedIP]) {
        window._ipClassifiedAnomalies[alignedIP] = { disconnects: [], spikes: [], unstables: [] };
    }
    var categoryStack = window._ipClassifiedAnomalies[alignedIP][category];
    // 去重
    if (categoryStack.length > 0) {
        var lastRec = categoryStack[categoryStack.length - 1];
        if (lastRec.time === timeStr && lastRec.ms === (ms === null ? '超时' : ms + 'ms')) {
            return;
        }
    }
    categoryStack.push({
        time: timeStr,
        ms: ms === null ? '超时' : ms + 'ms',
        threshold: threshold + 'ms',
        diagnosis: diagText
    });
};
window.recordMatrixAnomaly = recordMatrixAnomaly;

// ========== 【20260916 一键检测卡顿节点】红队 [73] 七条裁决实施 ==========
// ① 单栈序列(LAN私网≤2 + 公网≤4, 总≤6) ② bad=超时或>max(基线中位×3, 家族下限) ③ 严格"其后全部+下游≥2"
// ④ 判定挂 WS 增量(不用 setInterval) ⑤ 基线冻结+极慢更新(防中位污染) ⑥ 最后一跳不归因 ⑦ 路径变化守卫
window._lastTopoNodes = window._lastTopoNodes || null;
window._captureTopoNodes = function(topo, target) {
    try {
        if (!topo || !topo.length) return;
        // 【20260920 修复】100.64/10 是运营商 CGNAT, 不是家用私网; 归运营商侧(与 net_diag 拓扑标签"运营商NAT"口径一致)
        var privRe = /^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|169\.254\.)/;
        var pick = function(stack) {
            var list = topo.filter(function(t) { return t && t.stack === stack && t.ip && t.ip !== '*' && t.ip !== '未知网关'; });
            list.sort(function(a, b) { return (parseInt(a.hop) || 99) - (parseInt(b.hop) || 99); });
            var out = [], seen = {};
            list.forEach(function(t) {
                if (seen[t.ip]) return; seen[t.ip] = 1;
                out.push({ hop: parseInt(t.hop) || 0, ip: t.ip, priv: stack === 'v4' ? privRe.test(t.ip) : false });
            });
            return out;
        };
        window._lastTopoNodes = { ts: Date.now(), target: target || '', v4: pick('v4'), v6: pick('v6') };
        // 路径变化守卫（仅卡顿检测运行中触发）
        var st = window._stutterEngineState;
        if (st && st.active && window._lastTopoNodes.v4.length) {
            var newGw = null;
            for (var i = 0; i < window._lastTopoNodes.v4.length; i++) { if (window._lastTopoNodes.v4[i].priv) { newGw = window._lastTopoNodes.v4[i].ip; break; } }
            if (newGw && st.order && st.order.length && newGw !== st.order[0]) {
                st.active = false;
                if (typeof showToast === 'function') showToast('网络路径已变化（网关 ' + st.order[0] + ' → ' + newGw + '），卡顿判定已暂停，请重新点击「一键检测卡顿节点」', 'error');
            }
        }
        if (window._stutterNeedTrace) {
            window._stutterNeedTrace = false;
            setTimeout(function() { if (window.startStutterScan) window.startStutterScan(); }, 1200);
        }
    } catch (e) {}
};

function _stutterMedian(arr) {
    if (!arr || !arr.length) return null;
    var a = arr.slice().sort(function(x, y) { return x - y; });
    var m = Math.floor(a.length / 2);
    return a.length % 2 ? a[m] : (a[m - 1] + a[m]) / 2;
}

window._stutterConclusions = [];

window._stutterEngineSetup = function(order, family, hopMap) {
    window._stutterEngineState = {
        active: true,
        order: order.slice(),
        family: family,          // ip -> 'lan' | 'isp'
        hopMap: hopMap || {},    // ip -> 跳号(展示用)
        stats: {},               // ip -> {n,valid,base,warm}
        rounds: [],
        lastReport: {},          // ip -> {ts, kind}
    };
    order.forEach(function(ip) { window._stutterEngineState.stats[ip] = { n: 0, valid: [], base: null, warm: false }; });
    window._stutterChainHash = '';
    try { if (window._stutterRenderChain) window._stutterRenderChain(); } catch (e) {}
    var hint = document.getElementById('stutterIntervalHint');
    if (hint) hint.innerText = '监控中 · 间隔 200ms · ' + order.length + ' 个节点（家里侧全收 + 运营商最近2跳；每节点满30样本后参与判定）· IPv4 路径';
};

window._stutterFeedRound = function(latData) {
    try {
        var st = window._stutterEngineState;
        if (!st || !st.active) return;
        var round = {};
        st.order.forEach(function(ip) {
            var v = latData[ip];
            var timeout = (v === 'timeout' || v === null || v === undefined || isNaN(parseFloat(v)) || parseFloat(v) <= 0);
            var s = st.stats[ip];
            var bad = false;
            if (timeout) {
                bad = true;
                s.n++;
                s.lossN = (s.lossN || 0) + 1;   // 【v183】累计超时, 用于结论里的丢包率
                // 【修复】纯超时节点也要能完成预热(否则永远不参与判定): 累计样本数达标即 warm
                if (!s.warm && s.n >= 30) { s.warm = true; s.base = (s.valid && s.valid.length) ? _stutterMedian(s.valid) : null; s.valid = null; }
            } else {
                var ms = parseFloat(v);
                s.n++;
                if (!s.warm) {
                    s.valid.push(ms);
                    if (s.valid.length >= 30) { s.base = _stutterMedian(s.valid); s.warm = true; s.valid = null; }
                    else if (s.n >= 30) { s.warm = true; s.base = s.valid.length ? _stutterMedian(s.valid) : null; s.valid = null; }
                }
                if (s.warm) {
                    var floor = (st.family[ip] === 'lan') ? 100 : 200;
                    if (s.base !== null && ms > Math.max(s.base * 3, floor)) {
                        bad = true;
                    } else if (s.base !== null && ms <= s.base * 2) {
                        s.base = s.base * 0.995 + ms * 0.005;   // 极慢速更新, 防故障污染
                    }
                }
            }
            round[ip] = { bad: bad, warm: s.warm, ms: timeout ? null : parseFloat(v) };
        });
        st.rounds.push(round);
        if (st.rounds.length > 2) st.rounds.shift();
        if (st.rounds.length < 2) return;
        // 找"最早"的候选节点（从源头算起）: 节点k两轮都坏 且 其后被监控(warm)节点≥2 且全部两轮都坏
        for (var i = 0; i < st.order.length; i++) {
            var k = st.order[i];
            var r0 = st.rounds[0][k], r1 = st.rounds[1][k];
            if (!r0 || !r1 || !r0.warm || !r1.warm) continue;
            if (!(r0.bad && r1.bad)) continue;
            var warmAfter = [];
            for (var j = i + 1; j < st.order.length; j++) {
                var p = st.order[j];
                var p0 = st.rounds[0][p], p1 = st.rounds[1][p];
                if (p0 && p1 && p0.warm && p1.warm) warmAfter.push(p);
            }
            if (warmAfter.length < 2) continue;
            var allBad = warmAfter.every(function(p) { return st.rounds[0][p].bad && st.rounds[1][p].bad; });
            if (!allBad) continue;
            _stutterReport(k, i, warmAfter, st);
            break;   // 每轮最多产出一条结论(取最靠源头的)
        }
        // 【20260916 JMINNO】运营商侧整体异常聚合: 全部公网节点持续坏 且 全部家里节点正常 → 直接判定"运营商侧"
        // (公网侧刻意只收 2 跳, 不适用"下游≥2"级联门槛; 有事报修即可)
        var _privs = [], _pubs = [];
        st.order.forEach(function(ip) { (st.family[ip] === 'lan' ? _privs : _pubs).push(ip); });
        if (_pubs.length >= 1 && _privs.length >= 1) {
            var _pubBad = _pubs.every(function(ip) { var _a = st.rounds[0][ip], _b = st.rounds[1][ip]; return _a && _b && _a.warm && _b.warm && _a.bad && _b.bad; });
            var _privOk = _privs.every(function(ip) { var _a = st.rounds[0][ip], _b = st.rounds[1][ip]; return _a && _b && _a.warm && _b.warm && !_a.bad && !_b.bad; });
            if (_pubBad && _privOk) {
                _stutterReport(_pubs[0], st.order.indexOf(_pubs[0]), _pubs.slice(1), st);
            }
        }
    } catch (e) {}
};

// 【20260917 JMINNO】同源复现升级：相同节点+相同类型的结论不再被 60s 冷却吞掉（此前"排查结果"只留第一次），
// 而是原地升级：稳定复现 = min(99, 50 + 10×复现次数)，第 1 次 60%，每次 +10%，99% 封顶。
function _stutterCase(st, k, kind, now) {
    var prev = st.lastReport[k];
    if (prev && prev.kind === kind && (now - prev.ts) <= 600000 && prev.entry) {
        var bump = !prev.lastBump || (now - prev.lastBump) >= 30000;   // 【20260920】复现计数 30s 下限, 防几分钟顶到 99
        prev.ts = now;
        if (bump) { prev.count += 1; prev.lastBump = now; }
        return { same: true, count: prev.count, conf: Math.min(99, 50 + 10 * prev.count), entry: prev.entry };
    }
    prev = st.lastReport[k] = { ts: now, kind: kind, count: 1, entry: null, _lastToast: now, lastBump: now };
    return { same: false, count: 1, conf: 60, entry: null };
}

// 【20260920 修复】同一波现象不在多跳重复出 99% 卡: 若同链更早跳已有 10 分钟内活动结论,
// 把本次记为"下游波及"追加到上游结论, 不再新建结论卡
function _stutterEarlierActive(st, k) {
    try {
        var idx = st.order.indexOf(k);
        if (idx <= 0) return null;
        for (var i = 0; i < idx; i++) {
            var rep = st.lastReport[st.order[i]];
            if (rep && rep.entry && (Date.now() - rep.ts) <= 600000) return rep.entry;
        }
    } catch (e) {}
    return null;
}
function _stutterCascadeNote(upEntry, hop, k) {
    try {
        var tag = '第' + hop + '跳 ' + k + ' 同起同落（判为其下游波及）';
        if ((upEntry.explain || '').indexOf(tag) >= 0) return;
        upEntry.explain = (upEntry.explain || '') + ' 本次' + tag + '（' + new Date().toLocaleTimeString() + '）。';
        var box = document.getElementById('anomalyLogContent');
        if (box) {
            var line = document.createElement('div');
            line.style.cssText = 'color:#9ba3ad;font-size:10px;padding:1px 0';
            line.textContent = '⚡ [' + new Date().toLocaleTimeString() + '] ' + tag + '，未单独建卡';
            box.insertBefore(line, box.firstChild);
            while (box.children.length > 50) box.removeChild(box.lastElementChild);   // 与面板 50 条上限对齐
        }
        _stutterRender();
    } catch (e) {}
}

function _stutterExplain(kind, hop, fam, affected) {
    var who = (fam === 'lan' ? '家庭侧设备（路由器/光猫等）' : '运营商侧节点');
    var what = (kind === 'jitter') ? '不稳定' : (kind === 'loss' ? '掉线/超时' : '延迟飙升');
    return '说明：单个节点偶尔抖动属正常；"第' + hop + '跳及其后 ' + affected + ' 个节点在极短时间内同步出现' + what + '"反复出现时，同起同落只能把源头界定到该跳或其上游，本工具按最上游同变跳给出候选（' + who + '）。每稳定复现一次提高 10%，最高 99%；达到 99% 表示该模式已稳定复现，可按建议处理。';
}

// 原地升级已有结论（保持列表位置，刷新稳定复现/次数/说明，并逐次留痕）
// 【红队[87]】toast 降噪：首次与"首次跨过99%"各弹一次；其余复现只更新条目+异常记录（<99% 的则限最少60秒一条）
function _stutterUpgrade(entry, fresh) {
    try {
        // 【20260920 修复】升级时不冲掉已追加的留痕段落（" 本次…"起），避免"升级一次、说明重置一次"
        var prevNotes = '';
        var oldExp = entry.explain || '';
        var mIdx = oldExp.indexOf(' 本次');
        if (mIdx >= 0) prevNotes = oldExp.slice(mIdx);
        var newExp = fresh.explain || '';
        if (newExp.indexOf(' 本次') < 0 && prevNotes) newExp += prevNotes;
        entry.ts = fresh.ts; entry.conf = fresh.conf; entry.count = fresh.count;
        entry.line = fresh.line; entry.advice = fresh.advice; entry.explain = newExp;
        entry.affected = fresh.affected; entry.kind = fresh.kind; entry.typeTxt = fresh.typeTxt;
        entry.globalLocal = fresh.globalLocal; entry.ip = fresh.ip; entry.hop = fresh.hop;
        if (fresh.settleCount !== undefined) entry.settleCount = fresh.settleCount;   // 【v142】反向确认计数随升级搬运
        _stutterRender();
        try {
            var box = document.getElementById('anomalyLogContent');
            if (box) {
                var line = document.createElement('div');
                line.style.cssText = 'color:#d4a72c;font-size:10px;padding:1px 0';
                line.textContent = '⚡ [' + new Date(entry.ts).toLocaleTimeString() + '] 同源复现(第' + entry.count + '次 · 稳定复现 ' + entry.conf + '%) ' + entry.line;
                box.insertBefore(line, box.firstChild);
                while (box.children.length > 50) box.removeChild(box.lastElementChild);   // 【87】与面板 50 条上限对齐
            }
            if (typeof diagAddLog === 'function') diagAddLog('⚡ [排查结果] 同源复现 第' + entry.count + '次 · 稳定复现 ' + entry.conf + '%');
        } catch (e) {}
        try {
            var nowT = Date.now();
            var crossed99 = (entry.conf >= 99 && !entry._toasted99);
            var periodic = (entry.conf < 99 && (nowT - (entry._lastToast || 0)) >= 60000);
            if (crossed99) {
                entry._toasted99 = true;
                entry._lastToast = nowT;
                if (typeof showToast === 'function') showToast('✅ 已确认波动源头（稳定复现 99%）：第' + entry.hop + '跳 ' + entry.ip, 'error');
            } else if (periodic) {
                entry._lastToast = nowT;
                if (typeof showToast === 'function') showToast('同源波动持续复现（第 ' + entry.count + ' 次 · 稳定复现 ' + entry.conf + '%）', 'info');
            }
            var ack = document.getElementById('stutterAckBtn');
            if (ack) ack.style.display = '';
            if (entry.conf >= 99 && document.title.indexOf('⚠️') !== 0) {
                window._stutterTitleBase = document.title;
                document.title = '⚠️ ' + document.title;
            }
        } catch (e) {}
    } catch (e) {}
}

function _stutterReport(k, idx, affected, st) {
    var now = Date.now();
    var allTimeout = st.rounds[0][k].ms === null && st.rounds[1][k].ms === null;
    var kind = allTimeout ? 'loss' : 'latency';
    var cs = _stutterCase(st, k, kind, now);   // 【20260917】同源复现→稳定复现升级（替代旧冷却吞掉）
    var hop = st.hopMap[k] || (idx + 1);
    var fam = st.family[k] || 'isp';
    // 【20260916 修复·红队[74]】首跳未必是网关(PPPoE在光猫/双NAT/首跳即公网时): 仅当首跳是私网才归"本地/全局", 否则按运营商侧走报修话术
    var globalLocal = (idx === 0 && st.family[k] === 'lan');
    var typeTxt = globalLocal ? '本地/全局异常' : (kind === 'loss' ? '掉线级联' : '延迟级联');
    var advice = '';
    if (globalLocal) {
        advice = '第1跳(网关)与其后所有被监控节点同时异常：优先排查家用路由器/光猫与本机无线；若家中设备排查无果，可能是运营商大面积故障，可联系运营商报修。';
        if (kind === 'loss') advice += ' 若表现为十几秒彻底断开、随后自行恢复，优先怀疑网关设备的电源适配器或插座供电不稳：换一个同规格电源或换个插座试试。';
    } else if (fam === 'lan') {
        advice = '疑似家用路由器/网关问题：建议重启路由器、检查网线与 Wi-Fi 信号；若有备用路由器可替换验证。断开发生的那一刻，顺手看一眼这台设备的指示灯：整机灯全灭更像电源或供电问题，只掉网口灯更像这一段网线或接口问题。';
    } else {
        advice = '疑似运营商节点问题（此节点不归你维护）：记录本条证据后联系运营商报修，附话术「我这边多节点同时掉线/延迟飙升，源头在你们第' + hop + '跳 ' + k + '，请核查」。';
    }
    var kindMs = allTimeout ? '持续超时' : ('延迟 ' + (st.rounds[1][k].ms || '-') + 'ms');
    var _affTxt = affected.length > 0 ? ('，其后 ' + affected.length + ' 个节点同时异常') : '，而全部家庭侧节点正常（问题在运营商侧）';
    var _sK = st.stats[k] || {};
    var _lossPct = (_sK.n ? Math.round((_sK.lossN || 0) * 100 / _sK.n) : 0);
    var _lossTxt = '（本跳丢包 ' + _lossPct + '% / ' + (_sK.n || 0) + ' 轮）';
    var concl = {
        ts: now,
        ip: k,
        hop: hop,
        family: fam,
        kind: kind,
        globalLocal: globalLocal,
        affected: affected.length,
        typeTxt: typeTxt,
        conf: cs.conf,
        count: cs.count,
        explain: _stutterExplain(kind, hop, fam, affected.length),
        line: '第' + hop + '跳 ' + k + '（' + (globalLocal ? '网关/本地' : (fam === 'lan' ? '家庭侧' : '运营商侧')) + '）' + kindMs + _affTxt + _lossTxt + ' → 判定问题源在此节点',
        advice: advice,
    };
    if (cs.same && cs.entry) {
        _stutterUpgrade(cs.entry, concl);
    } else {
        var _up = _stutterEarlierActive(st, k);
        if (_up) {
            _stutterCascadeNote(_up, hop, k);
        } else {
            window._stutterConclusions.unshift(concl);
            if (window._tsProblem) { try { window._tsProblem('卡顿节点异常', 'selfcheck'); } catch (e) {} }
            if (window._stutterConclusions.length > 50) window._stutterConclusions.pop();
            try { st.lastReport[k].entry = concl; } catch (e) {}
            _stutterEmit(concl, '⚠ 卡顿源头判定：第' + hop + '跳 ' + k + '（其后 ' + affected.length + ' 个节点同时异常）');
        }
    }
}

// 【20260916 JMINNO】结论发射器（级联/不稳定共用）：渲染+提醒+标题+异常记录
function _stutterEmit(concl, toastText) {
    try { concl._lastToast = Date.now(); } catch (e) {}   // 【v140】创建即打时间戳：首次复现与首现至少隔 60s
    _stutterRender();
    if (typeof showToast === 'function' && toastText) showToast(toastText, 'error');
    // 标题提醒（可恢复）
    try {
        if (!window._stutterUnacked) window._stutterUnacked = 0;
        window._stutterUnacked++;
        if (document.title.indexOf('⚠️') !== 0) {
            window._stutterTitleBase = document.title;
            document.title = '⚠️ ' + document.title;
        }
        var ack = document.getElementById('stutterAckBtn');
        if (ack) ack.style.display = '';
    } catch (e) {}
    // 异常事件记录 + 诊断日志
    try {
        var box = document.getElementById('anomalyLogContent');
        if (box) {
            var line = document.createElement('div');
            line.style.cssText = 'color:#d4a72c;font-size:10px;padding:1px 0';
            line.textContent = '⚡ [' + new Date().toLocaleTimeString() + '] ' + concl.line;
            box.insertBefore(line, box.firstChild);
            while (box.children.length > 50) box.removeChild(box.lastElementChild);   // 【红队[87]】与面板 50 条上限对齐
        }
        if (typeof diagAddLog === 'function') diagAddLog('⚡ [排查结果] ' + concl.line);
    } catch (e) {}
}

// 【20260916 JMINNO】不稳定级联：节点k(已预热)与"其后全部已预热节点"在同一秒窗口(1200ms)内
// 都出现"转为不稳定"事件 → 判定波动源头疑似在该节点（用户场景：最后两跳同秒不稳）
// 【红队[85]修复】事件顺序无关：每次事件后扫描**全部**候选 k，不再只看本次事件节点
// （上游先劣化/下游先劣化两种真实顺序都能报出）。准入门槛=下游已预热≥1：
// 公网侧刻意只保留 2 跳，下游常恰为 1；以"其后全部同窗"作为收紧，防误报。
window._stutterNotifyJitter = function(ip, ts) {
    try {
        var st = window._stutterEngineState;
        if (!st || !st.active) return;
        var idx0 = st.order.indexOf(ip);
        if (idx0 < 0) return;
        var s0 = st.stats[ip];
        if (!s0 || !s0.warm) return;
        s0.jitTs = ts || Date.now();
        for (var i = 0; i < st.order.length; i++) {
            var k = st.order[i];
            var sk = st.stats[k];
            if (!sk || !sk.warm || !sk.jitTs) continue;
            var warmAfter = [];
            var allIn = true;
            for (var j = i + 1; j < st.order.length; j++) {
                var p = st.order[j];
                var ps = st.stats[p];
                if (ps && ps.warm) {
                    warmAfter.push(p);
                    if (!ps.jitTs || Math.abs(sk.jitTs - ps.jitTs) > 1200) { allIn = false; break; }
                }
            }
            if (!allIn || warmAfter.length < 1) continue;
            var nowJ = Date.now();
            var csJ = _stutterCase(st, k, 'jitter', nowJ);   // 【20260917】同源复现→稳定复现升级
            var hop = st.hopMap[k] || (i + 1);
            var fam = st.family[k] || 'isp';
            var globalLocal = (i === 0 && fam === 'lan');
            var advice = globalLocal
                ? '第1跳(网关)与其后节点同时出现不稳定：优先排查家里路由器/无线环境（干扰、信道、负载）。'
                : (fam === 'lan'
                    ? '疑似家用设备侧不稳定：检查网线/Wi-Fi 干扰与路由器负载，必要时重启或更换设备。'
                    : '疑似运营商节点波动（此节点不归你维护）：记录证据后可向运营商报修。');
            var concl = {
                ts: nowJ,
                ip: k,
                hop: hop,
                family: fam,
                kind: 'jitter',
                globalLocal: globalLocal,
                affected: warmAfter.length,
                typeTxt: globalLocal ? '不稳定级联(本地)' : '不稳定级联',
                conf: csJ.conf,
                count: csJ.count,
                explain: _stutterExplain('jitter', hop, fam, warmAfter.length),
                line: '第' + hop + '跳 ' + k + '（' + (fam === 'lan' ? '家庭侧' : '运营商侧') + '）与其后 ' + warmAfter.length + ' 个节点在同一秒同时出现不稳定 → 判定波动源头疑似此节点',
                advice: advice,
            };
            if (csJ.same && csJ.entry) {
                _stutterUpgrade(csJ.entry, concl);
            } else {
                var _upJ = _stutterEarlierActive(st, k);
                if (_upJ) {
                    _stutterCascadeNote(_upJ, hop, k);
                } else {
                    window._stutterConclusions.unshift(concl);
            if (window._tsProblem) { try { window._tsProblem('卡顿节点异常', 'selfcheck'); } catch (e) {} }
                    if (window._stutterConclusions.length > 50) window._stutterConclusions.pop();
                    try { st.lastReport[k].entry = concl; } catch (e) {}
                    _stutterEmit(concl, '⚠ 不稳定源头判定：第' + hop + '跳 ' + k + '（' + warmAfter.length + ' 个下游节点同秒不稳）');
                }
            }
            break;   // 每事件最多一条
        }
    } catch (e) {}
};

// 【20260917 JMINNO】同秒齐恢复 → 反向坐实：节点k与其后全部已预热节点在同一时间窗内
// 一起"转回平稳"。若 k 存在活动判定（10分钟内），视为进一步确认（稳定复现+10，附注"反向坐实"）；
// 若此前没捕获到恶化段，则只写异常记录一条"反向线索"，不打扰用户。
window._stutterNotifyJitterSettle = function(ip, ts) {
    try {
        var st = window._stutterEngineState;
        if (!st || !st.active) return;
        var idx0 = st.order.indexOf(ip);
        if (idx0 < 0) return;
        var s0 = st.stats[ip];
        if (!s0 || !s0.warm) return;
        s0.settleTs = ts || Date.now();
        // 【20260920 修复】一波恢复只升"同链最上游的活动案子": 先收集候选, 优先活动案子, 没有再记反向线索
        var firstAllIn = null, firstActive = null;
        for (var i = 0; i < st.order.length; i++) {
            var k = st.order[i];
            var sk = st.stats[k];
            if (!sk || !sk.warm || !sk.settleTs) continue;
            var warmAfter = [], allIn = true;
            for (var j = i + 1; j < st.order.length; j++) {
                var p = st.order[j], ps = st.stats[p];
                if (ps && ps.warm) {
                    warmAfter.push(p);
                    if (!ps.settleTs || Math.abs(sk.settleTs - ps.settleTs) > 1200) { allIn = false; break; }
                }
            }
            if (!allIn || warmAfter.length < 1) continue;
            if (!firstAllIn) firstAllIn = { k: k, i: i, warmAfter: warmAfter };
            var rep0 = st.lastReport[k];
            if (!firstActive && rep0 && rep0.entry && (Date.now() - rep0.ts) <= 600000) {
                firstActive = { k: k, i: i, warmAfter: warmAfter, rep: rep0 };
            }
        }
        if (firstActive) {
            var kA = firstActive.k, iA = firstActive.i, rep = firstActive.rep;
            var e = rep.entry;
            // 3 秒内升级过则本次不再动（避免同秒多波齐涨）
            if (!(e._lastSettleUpgrade && (Date.now() - e._lastSettleUpgrade) < 3000)) {
                var fresh = {};
                for (var kx in e) fresh[kx] = e[kx];
                fresh.conf = Math.min(99, (e.conf || 60) + 10);
                fresh.line = e.line.replace(/（其后节点与其同一秒一起恢复 → 反向坐实）/g, '') + '（其后节点与其同一秒一起恢复 → 反向坐实）';
                // 同一句只追加一次, 并带上确认时间(时分秒)
                fresh.explain = (e.explain || '');
                if (fresh.explain.indexOf('同秒齐恢复') < 0) {
                    fresh.explain += ' 本次"同秒齐恢复"进一步坐实（' + new Date().toLocaleTimeString() + '）：波动与此跳同起同落。';
                }
                fresh.settleCount = (e.settleCount || 0) + 1;
                _stutterUpgrade(e, fresh);
                e._lastSettleUpgrade = Date.now();
            }
        } else if (firstAllIn) {
            try {
                var box = document.getElementById('anomalyLogContent');
                if (box) {
                    var line = document.createElement('div');
                    line.style.cssText = 'color:#9ba3ad;font-size:10px;padding:1px 0';
                    line.textContent = '⚡ [' + new Date().toLocaleTimeString() + '] 第' + (st.hopMap[firstAllIn.k] || (firstAllIn.i + 1)) + '跳 ' + firstAllIn.k + ' 与其后 ' + firstAllIn.warmAfter.length + ' 个节点同一秒恢复平稳（反向线索：此前未捕获恶化段）';
                    box.insertBefore(line, box.firstChild);
                    while (box.children.length > 50) box.removeChild(box.lastElementChild);
                }
            } catch (e2) {}
        }
    } catch (e) {}
};

// 【v183】节点链：按监控顺序画节点与区间（✓正常绿 / ?可疑黄 / ✗确定红；段=网线或中间设备）
window._stutterChainHash = '';
window._stutterRenderChain = function() {
    try {
        var wrap = document.getElementById('stutterChainWrap');
        var box = document.getElementById('stutterChain');
        if (!wrap || !box) return;
        var st = window._stutterEngineState;
        if (!st || !st.order || !st.order.length) { wrap.style.display = 'none'; return; }
        var byIp = {};
        (window._stutterConclusions || []).forEach(function(c) { if (!byIp[c.ip]) byIp[c.ip] = c; });
        var now = Date.now();
        var html = '';
        st.order.forEach(function(ip, i) {
            var c = byIp[ip], state = 'cold';
            if (c && (now - c.ts) <= 600000) state = (c.conf >= 99) ? 'bad' : 'suspect';
            else { var s = st.stats[ip]; if (s && s.warm) state = 'ok'; }
            var sym = state === 'ok' ? '✓' : (state === 'suspect' ? '?' : (state === 'bad' ? '✗' : '·'));
            var col = state === 'ok' ? '#22c55e' : (state === 'suspect' ? '#d4a72c' : (state === 'bad' ? '#e06c6c' : '#555'));
            var hop = st.hopMap[ip] || (i + 1);
            var famTxt = (st.family[ip] === 'lan') ? '家' : '运';
            var tail = String(ip).indexOf('.') >= 0 ? String(ip).split('.').pop() : String(ip).split(':').pop();
            html += '<span title="' + ip + '" style="border:1px solid ' + col + ';color:' + col + ';border-radius:5px;padding:2px 5px;white-space:nowrap;background:rgba(0,0,0,0.3);font-weight:bold">' + sym + ' 第' + hop + '跳·' + famTxt + ' .' + tail + '</span>';
            if (i < st.order.length - 1) {
                var cn = byIp[st.order[i + 1]];
                var segCol = '#333', segSym = '—';
                if (cn && (now - cn.ts) <= 600000) { segCol = (cn.conf >= 99) ? '#e06c6c' : '#d4a72c'; segSym = '✗'; }
                html += '<span title="网线/中间设备" style="display:inline-block;width:26px;text-align:center;color:' + segCol + ';font-weight:bold">' + segSym + '</span>';
            }
        });
        if (html !== window._stutterChainHash) {
            window._stutterChainHash = html;
            box.innerHTML = html;
        }
        wrap.style.display = '';
    } catch (e) {}
};
setInterval(function() { try { window._stutterRenderChain(); } catch (e) {} }, 2000);

function _stutterRender() {
    try { if (window._stutterRenderChain) window._stutterRenderChain(); } catch (e) {}
    var box = document.getElementById('stutterConclusions');
    if (!box) return;
    var copyBtn = document.getElementById('stutterCopyReport');
    if (!window._stutterConclusions.length) return;
    if (copyBtn) copyBtn.style.display = '';
    var html = '';
    window._stutterConclusions.forEach(function(c, i) {
        var color = c.globalLocal ? '#e06c6c' : (c.kind === 'loss' ? '#e06c6c' : '#d4a72c');
        html += '<div class="stutter-item" style="border:1px solid ' + color + ';border-radius:6px;padding:8px;background:rgba(0,0,0,0.25)">';
        html += '<div style="display:flex;gap:8px;align-items:center"><span style="color:' + color + ';font-weight:bold">[' + new Date(c.ts).toLocaleTimeString() + '] ' + c.typeTxt + '</span>';
        html += '<span style="color:#888;font-size:10px">受害节点 ' + c.affected + ' 个</span>';
        if (c.conf) html += '<span style="color:#d4a72c;font-size:10px;border:1px solid #4a3b12;border-radius:8px;padding:0 6px;white-space:nowrap">稳定复现 ' + c.conf + '% · 第 ' + (c.count || 1) + ' 次</span>';
        if (c.settleCount) html += '<span style="color:#9ba3ad;font-size:10px;border:1px solid #2a3240;border-radius:8px;padding:0 6px;white-space:nowrap">反向确认 ' + c.settleCount + ' 次</span>';
        html += '<span style="margin-left:auto;cursor:pointer;color:#9ba3ad;text-decoration:underline;font-size:10px" onclick="_stutterCopyOne(' + i + ')">复制</span></div>';
        html += '<div style="margin-top:4px;color:#d7dbe0;line-height:1.5">' + c.line + '</div>';
        html += '<div style="margin-top:3px;color:#9ba3ad;line-height:1.5">建议：' + c.advice + '</div>';
        if (c.explain) html += '<div style="margin-top:3px;color:#777;font-size:10px;line-height:1.5">' + c.explain + '</div>';
        html += '</div>';
    });
    box.innerHTML = html;
}

window._stutterCopyOne = function(i) {
    var c = window._stutterConclusions[i];
    if (!c) return;
    var txt = '【排查结果】' + new Date(c.ts).toLocaleString() + '\n' + c.line + '\n建议：' + c.advice + '\n（工具箱 JMNetDeck · 多节点级联判定）';
    if (typeof copy === 'function') copy(txt); else if (navigator.clipboard) navigator.clipboard.writeText(txt);
};

// 【20260926】监控未启动: 卡片灰标提示(与"等待数据"配套; 标签缺失时动态创建)
(function() {
    setInterval(function() {
        try {
            var btnTxt = document.getElementById('matrixControlBtnText');
            var running = !!(btnTxt && btnTxt.innerText.indexOf('停止') >= 0);
            var cards = document.querySelectorAll('#ms-pillar-area > div[id^="card-dyn-"]');
            for (var i = 0; i < cards.length; i++) {
                var ipSafe = cards[i].id.replace('card-dyn-', '');
                var tag = document.getElementById('notrun-' + ipSafe);
                if (!tag) {
                    tag = document.createElement('span');
                    tag.id = 'notrun-' + ipSafe;
                    tag.className = 'lan-badge';
                    tag.style.cssText = 'color:#9ba3ad;border-color:#2a3440;margin-left:4px';
                    tag.innerText = '监控未启动';
                    var host = cards[i].querySelector('div');
                    (host || cards[i]).appendChild(tag);
                }
                tag.style.display = running ? 'none' : 'inline-block';
            }
        } catch (e) {}
    }, 900);
})();

// 【20260926】网络检测进行中: 禁用「一键检测卡顿节点」并标注“请等待网络检测完成”
(function() {
    var _last = null;
    function sync() {
        var btn = document.getElementById('stutterScanBtn');
        if (!btn) return;
        var running = !!((window.diagState && window.diagState.running) || window._fullRadarActive);
        if (running === _last) return;
        _last = running;
        var txt = document.getElementById('stutterScanBtnText');
        if (!btn.dataset.stutterOrigTitle) btn.dataset.stutterOrigTitle = btn.title || '';
        btn.disabled = running;
        btn.style.opacity = running ? '0.45' : '1';
        btn.style.cursor = running ? 'not-allowed' : 'pointer';
        if (running) {
            btn.title = '请等待网络检测完成';
            if (txt) txt.innerText = '请等待网络检测完成';
        } else {
            btn.title = btn.dataset.stutterOrigTitle;
            if (txt && txt.innerText === '请等待网络检测完成') {
                if (window._stutterEngineState && window._stutterEngineState.active) txt.innerText = '卡顿检测中…';
                else txt.innerText = '一键检测卡顿节点';
            }
        }
    }
    setInterval(sync, 700);
    sync();
})();

window.startStutterScan = async function() {
    try {
        // 互斥: 诊断/矩阵运行中不重复起
        if ((window.diagState && window.diagState.running) || window._fullRadarActive) {
            if (typeof showToast === 'function') showToast('请等待网络检测完成', 'error');
            return;
        }
        if (isMatrixRunning && window._stutterEngineState && window._stutterEngineState.active) {
            if (typeof showToast === 'function') showToast('卡顿检测已在运行中', 'info');
            return;
        }
        // 无追踪数据 → 先自动跑一次 full_radar, 完成后自动继续
        if (!window._lastTopoNodes || !window._lastTopoNodes.v4 || window._lastTopoNodes.v4.length < 3) {
            window._stutterNeedTrace = true;
            if (typeof showToast === 'function') showToast('尚无路由追踪数据，正在先做一次路由追踪…（完成后自动开始卡顿检测）', 'info');
            if (window.diagRunTestWithTargets) window.diagRunTestWithTargets('full_radar');
            return;
        }
        // 装配: 家里侧(私网跳: 网关/光猫/公司多层路由)不设上限全收; 运营商侧仅留最近 2 跳
        // (JMINNO [20260916]: 家里/公司能自己动手的多收; 运营商侧只需判定"是不是出门后才坏", 有问题报修即可)
        var ISP_CAP = 2;
        var v4 = window._lastTopoNodes.v4;
        var lan = [], isp = [];
        for (var i = 0; i < v4.length; i++) { if (v4[i].priv) lan.push(v4[i]); else break; }
        for (var j = lan.length; j < v4.length && isp.length < ISP_CAP; j++) { if (!v4[j].priv) isp.push(v4[j]); }
        var nodes = lan.concat(isp);
        if (nodes.length < 3) {
            if (typeof showToast === 'function') showToast('路径可用节点不足 3 个（可能处于代理/TUN 环境），无法做级联判定', 'error');
            return;
        }
        if ((v4.length - lan.length) > isp.length) {
            if (typeof showToast === 'function') showToast('运营商侧仅监控最近 ' + isp.length + ' 跳（超出部分不影响判定；节点合计 ' + nodes.length + ' 个）', 'info');
        }
        window._stutterMarked = {};
        nodes.forEach(function(n) { window._stutterMarked[n.ip] = true; });
        var family = {}, hopMap = {};
        nodes.forEach(function(n) { hopMap[n.ip] = n.hop; family[n.ip] = n.priv ? 'lan' : 'isp'; });
        // 建卡(已存在则跳过) + 启动监控(启动时按卡片重建池, 自动包含本批节点)
        nodes.forEach(function(n) { if (window.addManualIPMonitor) window.addManualIPMonitor(n.ip, { auto: true }); });
        // 【20260916 JMINNO】修正柱序：让卡片排列与判定序列一致（旧"尾跳"卡此前可能夹在第二位）
        try {
            var _area = document.getElementById('ms-pillar-area');
            if (_area) {
                var _ordered = [];
                nodes.forEach(function(n) {
                    var _el = document.getElementById('card-dyn-' + n.ip.replace(/\./g, '_').replace(/:/g, '_'));
                    if (_el) _ordered.push(_el);
                });
                var _rest = Array.prototype.filter.call(_area.children, function(c) { return _ordered.indexOf(c) === -1; });
                _ordered.forEach(function(el) { _area.appendChild(el); });
                _rest.forEach(function(el) { _area.appendChild(el); });
                // 【红队[85]】廉价断言：把"建卡同步完成"的隐式依赖显式化
                if (_ordered.length !== nodes.length && window.console) console.warn('[柱序] 重排缺卡 ' + (nodes.length - _ordered.length) + ' 个（建卡未完成？）');
            }
        } catch (e) {}
        // 记录原间隔 → 临时切 200ms
        var ivEl = document.getElementById('matrix-interval');
        var toEl = document.getElementById('matrix-timeout');
        if (ivEl && !window._stutterPrevIntervalMs) window._stutterPrevIntervalMs = parseInt(ivEl.value) || 500;
        if (ivEl) ivEl.value = 200;
        if (toEl) toEl.value = 180;
        window._stutterEngineSetup(nodes.map(function(n) { return n.ip; }), family, hopMap);
        var bt = document.getElementById('stutterScanBtnText');
        if (bt) bt.innerText = '卡顿检测中…';
        await new Promise(function(res) { setTimeout(res, 900); });   // 等建卡完成后再启动(启动按卡片重建池, 自动包含本批节点)
        if (!isMatrixRunning) {
            if (window.startMatrixHeartbeat) await window.startMatrixHeartbeat();
        }
        if (typeof showToast === 'function') showToast('已装配 ' + nodes.length + ' 个节点并开始 200ms 高频探测', 'success');
    } catch (e) {
        if (typeof showToast === 'function') showToast('卡顿检测启动失败: ' + e.message, 'error');
    }
};

// 结论卡按钮绑定（全部已读=恢复标题提醒; 复制报告=会话内全量文本）
(function() {
    var ack = document.getElementById('stutterAckBtn');
    if (ack) ack.onclick = function() {
        window._stutterUnacked = 0;
        if (window._stutterTitleBase) { document.title = window._stutterTitleBase; window._stutterTitleBase = null; }
        ack.style.display = 'none';
    };
    var cp = document.getElementById('stutterCopyReport');
    if (cp) cp.onclick = function() {
        var txt = '【排查结果报告】\n' + window._stutterConclusions.map(function(c) {
            return new Date(c.ts).toLocaleString() + ' | ' + c.line + ' | 建议: ' + c.advice;
        }).join('\n');
        if (typeof copy === 'function') copy(txt); else if (navigator.clipboard) navigator.clipboard.writeText(txt);
    };
})();

// ========== WebSocket 消息管道扩展:test_progress_dual ==========

window._tracertHopsV4 = {};
window._tracertHopsV6 = {};

// 注入到 handleDiagMessage switch case (在运行时通过 monkeypatch)
(function() {
    var origInit = window.handleDiagMessage;
    if (typeof origInit === 'function') {
        // We cannot monkeypatch a function used inside a closure (conn.onmessage)
        // So we inject via the global onmessage wrapper
    }
})();

// ========== V68 itdog模式: 批量Ping 前端引擎 ==========
// 状态(挂window防止重复定义,全列唯一命名)
window._batchPingRows = [];       // 结果行数组
window._batchPingFilter = 'all';  // 当前过滤器
window._batchPingRunning = false; // 运行锁

// 延迟颜色分档(与itdog一致: <50绿 / <150黄 / >=150红 / 超时灰)
function _batchPingLatencyColor(ms) {
    if (ms === null || ms === undefined) return '#888';
    if (ms < 50) return '#22c55e';
    if (ms < 150) return '#d4a72c';
    return '#e06c6c';
}

function startBatchPing() {
    if (window._batchPingRunning) {
        if (typeof showToast === 'function') showToast('批量Ping正在运行中');
        return;
    }
    var input = document.getElementById('batchPingInput');
    var timeoutInput = document.getElementById('batchPingTimeout');
    var text = (input && input.value || '').trim();
    if (!text) {
        if (typeof showToast === 'function') showToast('请先输入检测目标');
        return;
    }
    var timeoutVal = timeoutInput ? parseFloat(timeoutInput.value) : 1.0;
    if (isNaN(timeoutVal) || timeoutVal < 0.2) timeoutVal = 1.0;
    if (timeoutVal > 5) timeoutVal = 5;

    // 确保WebSocket连接(通过window挂载的接口访问闭包内的diagWs)
    var ws = window._getDiagWs ? window._getDiagWs() : null;
    if ((!ws || ws.readyState !== 1) && window.connectDiagWs) {
        window.connectDiagWs();
    }
    // 等待连接就绪后发送
    var attempts = 0;
    var waitConn = setInterval(function() {
        attempts++;
        var wsNow = window._getDiagWs ? window._getDiagWs() : null;
        if (wsNow && wsNow.readyState === 1) {
            clearInterval(waitConn);
            wsNow.send(JSON.stringify({ type: 'start_batch_ping', targets_text: text, timeout: timeoutVal }));
            _batchPingUiRunning(true);
        } else if (attempts > 50) {
            clearInterval(waitConn);
            if (typeof showToast === 'function') showToast('WebSocket连接失败');
        }
    }, 100);
}
window.startBatchPing = startBatchPing;

function _batchPingUiRunning(running) {
    window._batchPingRunning = running;
    var btn = document.getElementById('batchPingBtn');
    var status = document.getElementById('batchPingStatus');
    if (running) {
        window._batchPingRows = [];
        var body = document.getElementById('batchPingResultBody');
        if (body) body.innerHTML = '';
        if (btn) { btn.disabled = true; btn.style.opacity = '0.5'; btn.innerHTML = '<i class="fas fa-spinner fa-spin"></i> 检测中'; }
        if (status) { status.innerText = '探测中...'; status.style.color = '#f3f4f6'; }
        var pw = document.getElementById('batchPingProgressWrap');
        if (pw) pw.style.display = '';
        var rw = document.getElementById('batchPingResultWrap');
        if (rw) rw.style.display = '';
        _batchPingUpdateProgress(0, 0);
    } else {
        if (btn) { btn.disabled = false; btn.style.opacity = '1'; btn.innerHTML = '<i class="fas fa-play"></i> 开始批量Ping'; }
    }
}

function _batchPingUpdateProgress(done, total) {
    var bar = document.getElementById('batchPingProgressBar');
    var txt = document.getElementById('batchPingProgressText');
    var pct = total > 0 ? Math.round(done / total * 100) : 0;
    if (bar) bar.style.width = pct + '%';
    if (txt) txt.innerText = done + ' / ' + total;
}

function _batchPingRenderRow(result) {
    var body = document.getElementById('batchPingResultBody');
    if (!body) return;
    var idx = window._batchPingRows.length;
    var tr = document.createElement('tr');
    tr.setAttribute('data-status', result.status);
    tr.style.borderBottom = '1px solid #1f262e';

    var latText, latColor, statusText, statusColor;
    if (result.status === 'ok') {
        latText = result.latency + 'ms';
        latColor = _batchPingLatencyColor(result.latency);
        statusText = '通';
        statusColor = '#22c55e';
    } else if (result.status === 'timeout') {
        latText = '--';
        latColor = '#888';
        statusText = '超时';
        statusColor = '#d4a72c';
    } else if (result.status === 'invalid') {
        latText = '--';
        latColor = '#888';
        statusText = '无效';
        statusColor = '#9e9e9e';
    } else {
        latText = '--';
        latColor = '#888';
        statusText = '失败';
        statusColor = '#e06c6c';
    }

    tr.innerHTML =
        '<td style="padding:5px 8px;color:#888">' + (idx + 1) + '</td>' +
        '<td style="padding:5px 8px;color:#fff;word-break:break-all" title="' + result.target + (result.msg ? ' · ' + result.msg : '') + '">' + result.target + (result.status === 'invalid' ? ' <span style="color:#888;font-size:9px">(' + (result.msg || '') + ')</span>' : '') + '</td>' +
        '<td style="padding:5px 8px;color:#aaa">' + (result.ip || '--') + '</td>' +
        '<td style="padding:5px 8px;font-weight:bold;color:' + latColor + '">' + latText + '</td>' +
        '<td style="padding:5px 8px;color:' + statusColor + '">' + statusText + '</td>';
    body.appendChild(tr);

    // 应用当前过滤器
    if (window._batchPingFilter !== 'all' && result.status !== window._batchPingFilter) {
        tr.style.display = 'none';
    }
}

function _batchPingUpdateSummary() {
    var el = document.getElementById('batchPingSummary');
    if (!el) return;
    var ok = 0, to = 0, fail = 0, inv = 0;
    for (var i = 0; i < window._batchPingRows.length; i++) {
        var s = window._batchPingRows[i].status;
        if (s === 'ok') ok++; else if (s === 'timeout') to++; else if (s === 'invalid') inv++; else fail++;
    }
    el.innerHTML = '共' + window._batchPingRows.length + ' · <span style="color:#22c55e">通' + ok + '</span> · <span style="color:#d4a72c">超时' + to + '</span>' + (fail ? ' · <span style="color:#e06c6c">失败' + fail + '</span>' : '') + (inv ? ' · <span style="color:#9e9e9e">无效' + inv + '</span>' : '');
}

// WebSocket消息回调(由handleDiagMessage调用)
window.onBatchPingStart = function(total) {
    _batchPingUpdateProgress(0, total);
    var status = document.getElementById('batchPingStatus');
    if (status) status.innerText = '共 ' + total + ' 个目标';
};

window.onBatchPingResult = function(index, total, result) {
    _batchPingRenderRow(result);
    window._batchPingRows.push(result);
    _batchPingUpdateProgress(index, total);
    _batchPingUpdateSummary();
    // 自动滚动到底部
    var body = document.getElementById('batchPingResultBody');
    if (body && body.parentElement) body.parentElement.scrollTop = body.parentElement.scrollHeight;
};

window.onBatchPingDone = function(total, done) {
    _batchPingUiRunning(false);
    _batchPingUpdateProgress(done, total);
    var status = document.getElementById('batchPingStatus');
    if (status) { status.innerText = '完成'; status.style.color = '#22c55e'; }
    _batchPingUpdateSummary();
    if (typeof showToast === 'function') showToast('批量Ping完成: ' + done + '/' + total);
};

window.onBatchPingError = function(msg) {
    _batchPingUiRunning(false);
    var status = document.getElementById('batchPingStatus');
    if (status) { status.innerText = '错误: ' + msg; status.style.color = '#e06c6c'; }
    if (typeof showToast === 'function') showToast('批量Ping错误: ' + msg);
};

function setBatchPingFilter(filter) {
    window._batchPingFilter = filter;
    // 按钮高亮
    var btns = document.querySelectorAll('.bp-filter');
    btns.forEach(function(b) {
        if (b.getAttribute('data-filter') === filter) {
            b.style.background = '#f3f4f6'; b.style.color = '#12161b';
        } else {
            b.style.background = '#1f262e'; b.style.color = '#aaa';
        }
    });
    // 行显示/隐藏
    var body = document.getElementById('batchPingResultBody');
    if (!body) return;
    var rows = body.querySelectorAll('tr');
    rows.forEach(function(tr) {
        var st = tr.getAttribute('data-status');
        tr.style.display = (filter === 'all' || st === filter) ? '' : 'none';
    });
}
window.setBatchPingFilter = setBatchPingFilter;

function clearBatchPing() {
    window._batchPingRows = [];
    var body = document.getElementById('batchPingResultBody');
    if (body) body.innerHTML = '';
    var rw = document.getElementById('batchPingResultWrap');
    if (rw) rw.style.display = 'none';
    var pw = document.getElementById('batchPingProgressWrap');
    if (pw) pw.style.display = 'none';
    var status = document.getElementById('batchPingStatus');
    if (status) status.innerText = '';
    var input = document.getElementById('batchPingInput');
    if (input) input.value = '';
}
window.clearBatchPing = clearBatchPing;

// ========== V69 五柱监控塔恢复 ==========
// 历史：V20260428a 三路独立监控塔是核心成果，某次重构丢失DOM（输入框+五柱卡）。
// 后端 matrix_latency 仍推 pillars + 五柱延迟，这里懒创建五柱卡DOM让数据有处显示。
// id对齐 matrix_latency 五柱路径：ms-{key}/max-{key}/min-{key}/avg-{key}/low-{key}/dis-{key}/spk-{key}/canvas-{key}
// ========== V70 MTR式全跳并发统计前端引擎 (V75 内联双栈) ==========
// 统计结果直接填充进 IPv4/IPv6 路由追踪表对应栈列(丢包/平均延迟),不再使用独立表格
window._mtrRows = {};        // stack+ip -> 统计结果
window._mtrHopOrder = {};    // stack -> [{hop,ip,stack}] 按栈独立存储(v4/v6 互不覆盖)
window._mtrRunning = {};     // stack -> bool 按栈独立锁(v4/v6 可同时跑)

function _mtrLatencyColor(ms) {
    if (ms === null || ms === undefined) return '#888';
    if (ms < 50) return '#22c55e';
    if (ms < 150) return '#d4a72c';
    return '#e06c6c';
}

function startMTR(hops, count, stack, silent) {
    stack = stack || 'v4';
    if (window._mtrRunning[stack]) return;
    if (!hops || hops.length === 0) return;
    window._mtrHopOrder[stack] = hops.slice();
    count = count || 10;

    // 【V76】占位: 已有缓存的直接恢复统计结果,未完成的写"统计中"(增量模式下部分跳在 trace_done 前已完成)
    var allDone = true;
    hops.forEach(function(h) {
        var cached = window._mtrRows[stack + '|' + h.ip];
        if (cached) {
            _mtrFillStat(h, cached);
        } else {
            allDone = false;
            var el = document.getElementById('topo-stat-' + stack + '-' + h.hop);
            if (el && !el.innerHTML) el.innerHTML = '<span style="color:#d4a72c">统计中...</span>';
        }
    });

    if (silent) {
        // 【V74 silent模式】后端已增量启动统计,前端只渲染占位/恢复缓存
        if (allDone) {
            var sts = document.getElementById('mtr-status');
            if (sts) { sts.innerText = (stack === 'v6' ? '[v6] ' : '[v4] ') + '完成 ' + hops.length + '跳'; sts.style.color = '#22c55e'; }
            return;
        }
        window._mtrRunning[stack] = true;
        var sts2 = document.getElementById('mtr-status');
        if (sts2) { sts2.innerText = (stack === 'v6' ? '[v6] ' : '[v4] ') + '统计中 0/' + hops.length; sts2.style.color = '#f3f4f6'; }
        return;
    }

    var ws = window._getDiagWs ? window._getDiagWs() : null;
    if ((!ws || ws.readyState !== 1) && window.connectDiagWs) {
        window.connectDiagWs();
    }
    var attempts = 0;
    var waitConn = setInterval(function() {
        attempts++;
        var wsNow = window._getDiagWs ? window._getDiagWs() : null;
        if (wsNow && wsNow.readyState === 1) {
            clearInterval(waitConn);
            wsNow.send(JSON.stringify({ type: 'start_mtr', hops: hops.map(function(h) { return { hop: h.hop, ip: h.ip }; }), count: count, stack: stack }));
            window._mtrRunning[stack] = true;
            var st = document.getElementById('mtr-status');
            if (st) { st.innerText = (stack === 'v6' ? '[v6] ' : '[v4] ') + '统计中 0/' + hops.length; st.style.color = '#f3f4f6'; }
        } else if (attempts > 50) {
            clearInterval(waitConn);
            var st2 = document.getElementById('mtr-status');
            if (st2) { st2.innerText = 'WS连接失败'; st2.style.color = '#e06c6c'; }
        }
    }, 100);
}
window.startMTR = startMTR;

// 【V75】填充路由追踪表内联统计格: 丢包率 + 平均延迟(悬停title看完整5项)
function _mtrFillStat(hop, result) {
    var el = document.getElementById('topo-stat-' + (hop.stack || 'v4') + '-' + hop.hop);
    if (!el) return;
    if (!result || result.loss === undefined) { el.innerHTML = ''; return; }
    var lossTxt = result.loss + '%';
    var lossColor = result.loss === 0 ? '#22c55e' : (result.loss < 50 ? '#d4a72c' : '#e06c6c');
    var avgTxt = result.avg !== null && result.avg !== undefined ? result.avg + 'ms' : '--';
    var avgColor = _mtrLatencyColor(result.avg);
    var latestTxt = result.latest !== null && result.latest !== undefined ? result.latest + 'ms' : '--';
    var minTxt = result.min !== null ? result.min : '--';
    var maxTxt = result.max !== null ? result.max : '--';
    var sentTxt = (result.sent !== undefined && result.sent !== null) ? ('收' + (result.recv !== undefined && result.recv !== null ? result.recv : '?') + '/发' + result.sent) : '';
    el.innerHTML = '<span style="color:' + lossColor + '" title="丢包率">丢' + lossTxt + '</span> ' +
        '<span style="color:' + avgColor + '" title="平均延迟">均' + avgTxt + '</span> ' +
        '<span style="color:#9ba3ad;font-size:8px" title="最新/最快/最慢">新' + latestTxt + ' 快' + minTxt + ' 慢' + maxTxt + '</span>' +
        (sentTxt ? ' <span style="color:#9ba3ad;font-size:8px" title="收包/发包">' + sentTxt + '</span>' : '');
}

window.onMTRStart = function(totalHops, count, stack) {
    stack = stack || 'v4';
    var st = document.getElementById('mtr-status');
    if (st) { st.innerText = (stack === 'v6' ? '[v6] ' : '[v4] ') + '统计中 0/' + totalHops; st.style.color = '#f3f4f6'; }
};

window.onMTRProgress = function(done, total, ip, result, stack) {
    stack = stack || 'v4';
    window._mtrRows[stack + '|' + ip] = result;
    // 找到该栈该ip对应的跳,填充内联统计格
    var order = window._mtrHopOrder[stack] || [];
    for (var i = 0; i < order.length; i++) {
        var h = order[i];
        if (h.ip === ip) {
            _mtrFillStat(h, result);
            break;
        }
    }
    var st = document.getElementById('mtr-status');
    if (st) st.innerText = (stack === 'v6' ? '[v6] ' : '[v4] ') + '统计中 ' + done + '/' + total;
};

window.onMTRDone = function(total, stack) {
    stack = stack || 'v4';
    window._mtrRunning[stack] = false;
    var st = document.getElementById('mtr-status');
    if (st) { st.innerText = (stack === 'v6' ? '[v6] ' : '[v4] ') + '完成 ' + total + '跳'; st.style.color = '#22c55e'; }
    if (typeof showToast === 'function') showToast((stack === 'v6' ? 'IPv6 ' : 'IPv4 ') + '路径统计完成');
    if (window.updateCgnatNotice) { try { window.updateCgnatNotice(); } catch (e) {} }
};

// ========== V80 对标itdog: PTR/归属渲染 + 导出三件套 ==========
window._hopMeta = {};
function _mtrFillMeta(hop, stack, meta) {
    var el = document.getElementById('topo-meta-' + stack + '-' + hop);
    if (!el || !meta) return;
    // 【V80e 红队修正】中转跳不显示城市(骨干IP的城市=注册地,写出来会误导); 城市只在最后一跳显示
    var order = window._mtrHopOrder[stack] || [];
    var maxHop = 0;
    order.forEach(function(h) { if (h.hop > maxHop) maxHop = h.hop; });
    var transit = hop < maxHop;
    var parts = [];
    if (meta.ptr) parts.push('<span style="color:#9ba3ad" title="反向DNS(PTR)">' + meta.ptr + '</span>');
    if (meta.geo) {
        var g = meta.geo;
        var loc = transit ? [g.country, g.region].filter(Boolean).join(' ') : [g.country, g.region, g.city].filter(Boolean).join(' ');
        var netTxt = [g.isp, g.as].filter(Boolean).join(' ');
        if (loc || netTxt) parts.push('<span style="color:#22c55e" title="IP归属来自 ip-api.com；中转跳只显示省/ISP，省市为IP注册地，仅供参考">' + (loc ? loc + '(仅供参考)' + ' · ' : '') + netTxt + '</span>');
    }
    el.innerHTML = parts.join(' · ');
}
window.onHopMeta = function(items, stack) {
    stack = stack || 'v4';
    var order = window._mtrHopOrder[stack] || [];
    Object.keys(items || {}).forEach(function(ip) {
        window._hopMeta[stack + '|' + ip] = items[ip];
        for (var i = 0; i < order.length; i++) {
            if (order[i].ip === ip) { _mtrFillMeta(order[i].hop, stack, items[ip]); break; }
        }
    });
};

function _topoCollect() {
    var targetEl = document.getElementById('diag-target') || document.getElementById('traceTarget');
    var out = { time: new Date().toLocaleString(), target: window._lastTraceTarget || (targetEl ? targetEl.value.trim() : ''), v4: [], v6: [] };
    ['v4', 'v6'].forEach(function(stack) {
        var merged = {};
        var src = (stack === 'v4') ? (window._tracertHopsV4 || {}) : (window._tracertHopsV6 || {});
        Object.keys(src).forEach(function(k) {
            var ip = src[k];
            if (ip && ip !== '*') merged[parseInt(k)] = ip;
        });
        (window._mtrHopOrder[stack] || []).forEach(function(h) { merged[h.hop] = h.ip; });
        Object.keys(merged).map(Number).sort(function(a, b) { return a - b; }).forEach(function(hNum, _i, arr) {
            var ip = merged[hNum];
            out[stack].push({
                hop: hNum, ip: ip,
                transit: hNum < arr[arr.length - 1],
                stat: window._mtrRows[stack + '|' + ip] || null,
                meta: window._hopMeta[stack + '|' + ip] || null
            });
        });
    });
    return out;
}

function _metaText(meta, transit) {
    if (!meta) return '';
    var parts = [];
    if (meta.ptr) parts.push(meta.ptr);
    if (meta.geo) {
        var g = meta.geo;
        var loc = transit ? [g.country, g.region].filter(Boolean).join('') : [g.country, g.region, g.city].filter(Boolean).join('');
        var netTxt = [g.isp, g.as].filter(Boolean).join(' ');
        if (loc || netTxt) parts.push((loc ? loc + '(仅供参考) ' : '') + netTxt);
    }
    return parts.join(' | ');
}

function _topoText(data) {
    var lines = [];
    lines.push('JMNetDeck · 路由追踪导出');
    lines.push('时间: ' + data.time + '  目标: ' + (data.target || '-'));
    var fmt = function(v) { return (v === null || v === undefined) ? '-' : v; };
    ['v4', 'v6'].forEach(function(stack) {
        var rows = data[stack] || [];
        if (!rows.length) return;
        lines.push('');
        lines.push('===== ' + (stack === 'v4' ? 'IPv4' : 'IPv6') + ' (' + rows.length + '跳) =====');
        lines.push('跳\tIP\t\t\tPTR/归属\t丢包\t最新\t最快\t最慢\t平均\t收/发');
        rows.forEach(function(r) {
            var s = r.stat || {};
            var loss = (s.loss !== undefined && s.loss !== null) ? s.loss + '%' : '-';
            var sent = (s.sent !== undefined) ? ((s.recv !== undefined ? s.recv : '?') + '/' + s.sent) : '-';
            lines.push([r.hop, r.ip, _metaText(r.meta, r.transit) || '-', loss, fmt(s.latest), fmt(s.min), fmt(s.max), fmt(s.avg), sent].join('\t'));
        });
    });
    if (!data.v4.length && !data.v6.length) lines.push('', '(无追踪数据,先运行诊断)');
    return lines.join('\n');
}

window.topoExportCopy = function() {
    var text = _topoText(_topoCollect());
    var fallback = function() {
        var ta = document.createElement('textarea');
        ta.value = text;
        ta.style.position = 'fixed';
        ta.style.opacity = '0';
        document.body.appendChild(ta);
        ta.select();
        var ok = false;
        try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
        ta.remove();
        if (typeof showToast === 'function') showToast(ok ? '路由表已复制' : '复制失败', ok ? 'success' : 'error');
    };
    if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(function() {
            if (typeof showToast === 'function') showToast('路由表已复制', 'success');
        }).catch(fallback);
    } else {
        fallback();
    }
};

window.topoExportDownload = function(fmt) {
    var data = _topoCollect();
    var ts = new Date();
    var pad = function(n) { return (n < 10 ? '0' : '') + n; };
    var stamp = ts.getFullYear() + pad(ts.getMonth() + 1) + pad(ts.getDate()) + '_' + pad(ts.getHours()) + pad(ts.getMinutes()) + pad(ts.getSeconds());
    var name, text, mime;
    if (fmt === 'json') {
        name = 'JM路由追踪_' + stamp + '.json';
        text = JSON.stringify(data, null, 2);
        mime = 'application/json;charset=utf-8';
    } else {
        name = 'JM路由追踪_' + stamp + '.txt';
        text = _topoText(data);
        mime = 'text/plain;charset=utf-8';
    }
    var blob = new Blob([text], { type: mime });
    var a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = name;
    document.body.appendChild(a);
    a.click();
    setTimeout(function() { URL.revokeObjectURL(a.href); a.remove(); }, 500);
};

window.topoExportPng = function() {
    var data = _topoCollect();
    var draw = function() {
        var dpr = window.devicePixelRatio || 1;
        var W = 980;
        var padX = 20;
        var titleH = 64;
        var colH = 26;
        var rowH = 24;
        var cols = [
            { w: 40, label: '跳' },
            { w: 170, label: 'IP' },
            { w: 320, label: 'PTR / 归属' },
            { w: 60, label: '丢包' },
            { w: 60, label: '最新' },
            { w: 60, label: '最快' },
            { w: 60, label: '最慢' },
            { w: 60, label: '平均' },
            { w: 70, label: '收/发' }
        ];
        var sectionRows = [];
        ['v4', 'v6'].forEach(function(stack) {
            var rows = data[stack] || [];
            if (rows.length) sectionRows.push({ section: stack === 'v4' ? 'IPv4 路径' : 'IPv6 路径' });
            rows.forEach(function(r) { sectionRows.push({ row: r }); });
        });
        if (!sectionRows.length) sectionRows.push({ section: '无追踪数据' });
        var H = titleH + colH + sectionRows.length * rowH + 24;
        var cv = document.createElement('canvas');
        cv.width = W * dpr;
        cv.height = H * dpr;
        var ctx = cv.getContext('2d');
        ctx.scale(dpr, dpr);
        ctx.fillStyle = '#0b0f14';
        ctx.fillRect(0, 0, W, H);
        var font = function(size, bold) { return (bold ? 'bold ' : '') + size + 'px "Microsoft YaHei","SimHei",Consolas,monospace'; };
        ctx.fillStyle = '#f3f4f6';
        ctx.font = font(17, true);
        ctx.fillText('JMNetDeck · 路由追踪', padX, 32);
        ctx.fillStyle = '#9ba3ad';
        ctx.font = font(11, false);
        ctx.fillText('导出时间 ' + data.time + '    目标 ' + (data.target || '-'), padX, 52);
        var y = titleH;
        ctx.fillStyle = '#161b22';
        ctx.fillRect(0, y, W, colH);
        var x = padX;
        ctx.fillStyle = '#9ba3ad';
        ctx.font = font(11, true);
        cols.forEach(function(c) { ctx.fillText(c.label, x + 6, y + 18); x += c.w; });
        y += colH;
        var fmt = function(v) { return (v === null || v === undefined) ? '-' : String(v); };
        sectionRows.forEach(function(item, idx) {
            if (idx % 2 === 1) { ctx.fillStyle = 'rgba(255,255,255,0.02)'; ctx.fillRect(0, y, W, rowH); }
            if (item.section) {
                ctx.fillStyle = item.section.indexOf('无') === 0 ? '#8a929c' : (item.section === 'IPv4 路径' ? '#22c55e' : '#9ba3ad');
                ctx.font = font(11, true);
                ctx.fillText('— ' + item.section + ' —', padX + 6, y + 16);
                ctx.strokeStyle = '#21262d';
                ctx.beginPath(); ctx.moveTo(0, y + rowH - 0.5); ctx.lineTo(W, y + rowH - 0.5); ctx.stroke();
            } else {
                var r = item.row;
                var s = r.stat || {};
                x = padX;
                ctx.font = font(11, false);
                ctx.fillStyle = '#d0d3d6';
                ctx.fillText(String(r.hop), x + 6, y + 16); x += cols[0].w;
                ctx.fillText(r.ip.length > 24 ? r.ip.slice(0, 24) + '…' : r.ip, x + 6, y + 16); x += cols[1].w;
                var metaTxt = _metaText(r.meta, r.transit) || '-';
                ctx.fillStyle = '#9ba3ad';
                ctx.fillText(metaTxt.length > 40 ? metaTxt.slice(0, 40) + '…' : metaTxt, x + 6, y + 16); x += cols[2].w;
                if (s.loss !== undefined && s.loss !== null) {
                    ctx.fillStyle = s.loss === 0 ? '#22c55e' : (s.loss < 50 ? '#d4a72c' : '#e06c6c');
                } else { ctx.fillStyle = '#8a929c'; }
                ctx.fillText((s.loss !== undefined && s.loss !== null) ? s.loss + '%' : '-', x + 6, y + 16); x += cols[3].w;
                ctx.fillStyle = '#d0d3d6';
                ctx.fillText(fmt(s.latest), x + 6, y + 16); x += cols[4].w;
                ctx.fillText(fmt(s.min), x + 6, y + 16); x += cols[5].w;
                ctx.fillText(fmt(s.max), x + 6, y + 16); x += cols[6].w;
                ctx.fillStyle = _mtrLatencyColor(s.avg);
                ctx.fillText(fmt(s.avg), x + 6, y + 16); x += cols[7].w;
                ctx.fillStyle = '#d0d3d6';
                ctx.fillText((s.sent !== undefined) ? ((s.recv !== undefined ? s.recv : '?') + '/' + s.sent) : '-', x + 6, y + 16);
            }
            y += rowH;
        });
        cv.toBlob(function(blob) {
            var a = document.createElement('a');
            a.href = URL.createObjectURL(blob);
            var ts = new Date();
            var pad = function(n) { return (n < 10 ? '0' : '') + n; };
            a.download = 'JM路由追踪_' + ts.getFullYear() + pad(ts.getMonth() + 1) + pad(ts.getDate()) + '_' + pad(ts.getHours()) + pad(ts.getMinutes()) + pad(ts.getSeconds()) + '.png';
            document.body.appendChild(a);
            a.click();
            setTimeout(function() { URL.revokeObjectURL(a.href); a.remove(); }, 500);
        }, 'image/png');
    };
    if (document.fonts && document.fonts.ready && document.fonts.ready.then) {
        document.fonts.ready.then(draw).catch(draw);
    } else {
        draw();
    }
};

// ========== V80b NAT 类型检测面板接线 (后端 V71 一直有, 前端此前只挂了按钮名没实现) ==========
// 【V81 参考稿】左侧导航: 滚动到对应区块并高亮
window.jmNav = function (id) {
    var items = document.querySelectorAll('.sidebar .nav-item');
    for (var i = 0; i < items.length; i++) {
        items[i].classList.toggle('active', items[i].getAttribute('data-target') === id);
    }
    if (id === 'top') { window.scrollTo({ top: 0, behavior: 'smooth' }); return; }
    if (id === 'communitySection' && window._chatUnreadClearAll) window._chatUnreadClearAll();

    var el = document.getElementById(id);
    if (!el) return;

    // 诊断区没展开时先展开，保证能滚到目标。
    try {
        var ndv = document.getElementById('netDiagView');
        if (ndv && ndv.style.display === 'none' && ndv.contains(el)) ndv.style.display = 'flex';
    } catch (e) {}

    var NAV_CARD_MAP = {
        netDiagView: 'netDiagSection', ipMonitorCard: 'netDiagSection',
        traceCard: 'netDiagSection', lanDevicesCard: 'netDiagSection',
        natCard: 'netDiagSection', netAuditCard: 'netDiagSection',
        stutterPanel: 'netDiagSection',
        jmTaskbarCard: 'hwCard', hwCard: 'hwCard',
        downloadCard: 'fileTransferSection', fileTransferSection: 'fileTransferSection',
        communitySection: 'communitySection', logSection: 'logSection'
    };
    var NO_ZOOM = { selfCheckZone: 1, localAddrCard: 1 };

    var card = null;
    if (!NO_ZOOM[id]) {
        card = el.closest ? el.closest('.jm-home-card') : null;
        if (!card && NAV_CARD_MAP[id]) card = document.getElementById(NAV_CARD_MAP[id]);
    }

    var flashEl = (el.offsetParent === null && card) ? card : el;
    try { flashEl.scrollIntoView({ behavior: 'smooth', block: 'start' }); } catch (e) {}
    try {
        flashEl.classList.remove('nav-flash');
        void flashEl.offsetWidth;
        flashEl.classList.add('nav-flash');
        setTimeout(function () { flashEl.classList.remove('nav-flash'); }, 380);
    } catch (e) {}

    if (!card || !window.jmOpenCardById) return;

    // 先让人看清闪烁，再开浮层；已经在浮层里就只滚到目标。
    setTimeout(function () {
        var overlay = document.getElementById('jmZoomOverlay');
        var current = overlay ? overlay.querySelector('.jm-zoomed') : null;
        function scrollTarget() {
            try {
                var t = document.getElementById(id);
                if (t) t.scrollIntoView({ behavior: 'smooth', block: 'center' });
            } catch (e) {}
        }
        if (current && current.id === card.id) { scrollTarget(); return; }
        if (overlay && overlay.classList.contains('show') && window.jmCloseCard) {
            window.jmCloseCard();
            setTimeout(function () {
                window.jmOpenCardById(card.id);
                setTimeout(scrollTarget, 380);
            }, 330);
        } else {
            window.jmOpenCardById(card.id);
            setTimeout(scrollTarget, 380);
        }
    }, 400);
};

window.natToggleDetail = function() {
    var w = document.getElementById('nat-detail-wrap');
    var b = document.getElementById('nat-detail-btn');
    if (!w) return;
    var open = w.style.display !== 'none';
    w.style.display = open ? 'none' : '';
    if (b) b.innerHTML = open ? '详情 ▾' : '收起 ▴';
};

window.startNATDetect = function() {
    var areaEl = document.getElementById('nat-result-area');
    if (!areaEl) return;
    if (window._natDetecting) return;  // 【V80e】重入闸门,自动触发+手动点击不并发
    var statusEl = document.getElementById('nat-status');
    var emptyEl = document.getElementById('nat-empty');
    var btn = document.getElementById('nat-redetect-btn');
    window._natDetecting = true;
    var restoreBtn = function() {
        window._natDetecting = false;
        if (btn) {
            btn.disabled = false;
            btn.innerHTML = '<i class="fas fa-redo"></i>';
            btn.title = '重新检测';
            btn.setAttribute('aria-label', '重新检测');
        }
    };
    if (btn) {
        btn.disabled = true;
        btn.innerHTML = '<i class="fas fa-spinner fa-spin"></i>';
        btn.title = '检测中';
        btn.setAttribute('aria-label', '检测中');
    }
    if (statusEl) { statusEl.innerText = '检测中...'; statusEl.style.color = '#f3f4f6'; }
    /* 【批次4 P1-10】检测中只在状态 pill 里出现一次；摘要留空，按钮只显示 spinner */
    var _nsm0 = document.getElementById('nat-summary-line'); if (_nsm0) _nsm0.innerText = '';
    var _nbl0 = document.getElementById('nat-gaming-badge-line'); if (_nbl0) { _nbl0.innerText = '--'; _nbl0.style.color = '#888'; _nbl0.style.borderColor = '#333'; }
    if (emptyEl) emptyEl.style.display = 'none';
    // 【V80e】检测中先清空上一轮结果,不让旧数据与 spinner 并存
    var _clr = function(id, v) { var e = document.getElementById(id); if (e) e.innerText = v; };
    _clr('nat-type-label', '--'); _clr('nat-mapped', '--'); _clr('nat-local', '--'); _clr('nat-detail', '--');
    var _badge = document.getElementById('nat-gaming-badge');
    if (_badge) { _badge.innerText = '--'; _badge.style.color = '#888'; _badge.style.background = 'rgba(0,0,0,0.3)'; _badge.style.border = '1px solid #888'; }
    var _adv = document.getElementById('nat-advice-list'); if (_adv) _adv.innerHTML = '';
    var _zone1 = document.getElementById('nat-advice-wrap'); if (_zone1) _zone1.style.display = 'none';
    var _nb0 = document.getElementById('nat-detail-btn'); if (_nb0) _nb0.style.color = '';
    var fail = function(msg) {
        if (timer) clearTimeout(timer);
        if (statusEl) { statusEl.innerText = '检测失败'; statusEl.style.color = '#e06c6c'; }
        var _nsm1 = document.getElementById('nat-summary-line'); if (_nsm1) _nsm1.innerText = '';
        var _nbl1 = document.getElementById('nat-gaming-badge-line'); if (_nbl1) { _nbl1.innerText = '--'; _nbl1.style.color = '#888'; _nbl1.style.borderColor = '#333'; }
        // 【V80c 评审必修】失败时清空上一轮残留,防止"检测失败"旁还挂着旧映射/旧建议
        var label = document.getElementById('nat-type-label'); if (label) label.innerText = '--';
        var badge = document.getElementById('nat-gaming-badge'); if (badge) { badge.innerText = '--'; badge.style.color = '#888'; badge.style.background = 'rgba(0,0,0,0.3)'; badge.style.border = '1px solid #888'; }
        var mapped = document.getElementById('nat-mapped'); if (mapped) mapped.innerText = '--';
        var local = document.getElementById('nat-local'); if (local) local.innerText = '--';
        var detail = document.getElementById('nat-detail'); if (detail) detail.innerText = '--';
        var adviceWrap = document.getElementById('nat-advice-wrap'); if (adviceWrap) adviceWrap.style.display = 'none';
        var adviceList = document.getElementById('nat-advice-list'); if (adviceList) adviceList.innerHTML = '';
        var _nb2 = document.getElementById('nat-detail-btn'); if (_nb2) _nb2.style.color = '';
        areaEl.style.display = 'none';
        if (emptyEl) { emptyEl.style.display = ''; emptyEl.innerText = msg || 'STUN 无响应(UDP 3478 可能被封)'; }
        restoreBtn();
    };
    var ctrl = (typeof AbortController !== 'undefined') ? new AbortController() : null;
    var timer = ctrl ? setTimeout(function() { ctrl.abort(); }, 12000) : null;  // 【V80e】12秒客户端超时,防按钮永久禁用
    fetch('/net_diag/detect_nat', ctrl ? { signal: ctrl.signal } : {}).then(function(r) { return r.json(); }).then(function(d) {
        if (!d || !d.type_en) { fail(); return; }
        // 【V80c 评审必修】blocked/error 是业务级失败,后端按正常 JSON 返回,不能当成功渲染
        if (d.type_en === 'blocked' || d.type_en === 'error') { fail(d.detail); return; }
        var label = document.getElementById('nat-type-label');
        var badge = document.getElementById('nat-gaming-badge');
        var mapped = document.getElementById('nat-mapped');
        var local = document.getElementById('nat-local');
        var detail = document.getElementById('nat-detail');
        if (label) label.innerText = d.type || '--';
        // 【v153】紧凑行摘要与评级徽章
        var _nsm2 = document.getElementById('nat-summary-line'); if (_nsm2) _nsm2.innerText = d.type || '--';
        var _nbl = document.getElementById('nat-gaming-badge-line');
        var gradeMap = { excellent: ['优秀', '#22c55e'], good: ['良好', '#22c55e'], fair: ['一般', '#d4a72c'], poor: ['差', '#e06c6c'] };
        var g = gradeMap[d.gaming] || ['--', '#888'];
        if (badge) {
            badge.innerText = 'P2P 联机评级: ' + g[0];
            badge.style.color = g[1];
            badge.style.background = 'rgba(0,0,0,0.3)';
            badge.style.border = '1px solid ' + g[1];
        }
        if (_nbl) {
            _nbl.innerText = 'P2P 评级: ' + g[0];
            _nbl.style.color = g[1];
            _nbl.style.borderColor = g[1];
        }
        if (mapped) mapped.innerText = (d.mapped_ip || '--') + (d.mapped_port ? ':' + d.mapped_port : '');
        if (local) local.innerText = d.local_ip || '--';
        if (detail) {
            // 【V80d】判定依据: 把每步 STUN 实测值摆出来,说明"为什么是这个类型"
            var ev = d.evidence || {};
            var evLines = [];
            if (ev.mapped1) evLines.push('① ' + (ev.server1 || 'STUN-1') + ' 映射 ' + ev.mapped1);
            if (ev.mapped2) evLines.push('② ' + (ev.server2 || 'STUN-2') + ' 映射 ' + ev.mapped2 + (ev.symmetric ? '(端口变化 → 对称型)' : '(端口一致 → 非对称)'));
            if (ev.full_cone_tested) evLines.push('③ 改址回包测试: ' + (ev.full_cone_reply ? '有回包(来自改址) → 全锥型' : '无有效改址回包 → 无法区分全锥/受限'));
            if (d.cgnat === true) evLines.push('④ 上网链路: 运营商大内网(第 ' + (d.cgnat_hop || '?') + ' 跳 ' + (d.cgnat_gateway || '') + ' 是运营商内部地址, 公网出口为运营商共享)');
            else if (d.cgnat === false) evLines.push('④ 上网链路: 未见运营商内网地址');
            detail.innerHTML = escapeHtml(d.detail || '') + (d.stun_server ? '（STUN: ' + escapeHtml(d.stun_server) + '）' : '') +
                (evLines.length ? '<br><span style="color:#888">判定依据: ' + evLines.join('；') + '</span>' : '');
        }
        areaEl.style.display = '';
        var adviceWrap = document.getElementById('nat-advice-wrap');
        var adviceList = document.getElementById('nat-advice-list');
        if (adviceWrap && adviceList) {
            var tips = [];
            if (d.type_en === 'symmetric') {
                tips = ['UPnP 和端口映射只能部分缓解，对称型本质要改桥接拿公网 IP，或用中转/加速器', '把本机设为 DMZ 主机(仅单机访问有效)', '联系宽带改桥接 + 申请公网 IP', '联机游戏可用加速器或中转节点'];
            } else if (d.type_en === 'restricted_cone') {
                tips = ['路由器开启 UPnP 改善打洞成功率', '固定常用端口并做端口映射'];
            } else if (d.type_en === 'cone_unknown') {
                tips = ['映射稳定的锥型不影响开服和端口映射', '要区分全锥与受限，建议用专门工具（如 NatTypeTester）在本机复测'];
            }
            if (d.cgnat === true) tips.push('宽带在运营商大内网后面: 想让外网直连, 需要申请公网地址、用穿透工具, 或者走 IPv6');
            var note = '<span style="color:#888">说明: 评级只反映 P2P 打洞/当房主能力，与网速、稳定性无关。</span>';
            adviceWrap.style.display = tips.length ? '' : 'none';
            adviceList.innerHTML = (tips.length ? tips.map(function(t) { return '• ' + t; }).join('<br>') + '<br>' : '') + note;
            var _nb3 = document.getElementById('nat-detail-btn'); if (_nb3) _nb3.style.color = tips.length ? '#d4a72c' : '';  // 【v155】有建议时详情按钮变色, 引导点击
            // 【v155】建议文字只在 NAT 详情里显示, 由上面的 adviceWrap 控制
        }
        if (timer) clearTimeout(timer);
        restoreBtn();
        if (statusEl) { statusEl.innerText = '已完成'; statusEl.style.color = '#22c55e'; }
    }).catch(function(err) { if (timer) clearTimeout(timer); fail(err && err.name === 'AbortError' ? '检测超时(12秒无响应)' : null); });
};

// ========== 【20261015】网络深度体检三件套(DNS/出口/外网) 接线 ==========
window._lastNetAudit = window._lastNetAudit || {};
window._netAuditIds = ['dns_audit', 'proxy_audit', 'site_matrix'];
window._netAuditRunning = window._netAuditRunning || {};
window._netAuditQueue = window._netAuditQueue || [];
window.auditEnvReady = function() {
    try {
        var s = ((document.getElementById('proxy-status-line') || {}).innerText || '');
        var wan = ((document.getElementById('heroWanSub') || {}).innerText || '') + ((document.getElementById('heroWan') || {}).innerText || '');
        if ((s.indexOf('开启') >= 0) || (s.indexOf('运行中') >= 0)) return true;
        var cc = '';
        try { cc = String((window._wanInfo || {}).country || ''); } catch (e) {}
        if (cc) {
            if (cc.indexOf('中国') >= 0 || cc.toUpperCase().indexOf('CHINA') >= 0) return false;
            return true;
        }
        if (window._auditGeoCC && window._auditGeoCC !== 'CN') return true;
        if (window._auditGeoCC === 'CN') return false;
        var cnHints = ['电信', '联通', '移动', '广电', '教育网', 'China Telecom', 'China Unicom', 'China Mobile'];
        for (var i = 0; i < cnHints.length; i++) { if (wan.indexOf(cnHints[i]) >= 0) return false; }
        try {
            var tz = Intl.DateTimeFormat().resolvedOptions().timeZone || '';
            if (tz && tz.indexOf('Shanghai') < 0 && tz.indexOf('Urumqi') < 0 && tz.indexOf('Chongqing') < 0) return true;
        } catch (e) {}
        return false;
    } catch (e) { return false; }
};
window.auditGeoFetch = function() {
    if (!_jmCanUseAdminPanels()) return;
    try {
        fetch('https://ipwho.is/', { cache: 'no-store' }).then(function(r) { return r.json(); }).then(function(d) {
            try { if (d && d.country_code) window._auditGeoCC = d.country_code; } catch (e) {}
        }).catch(function() {});
    } catch (e) {}
};

window.setAuditRow = function(tid, state, summary) {
    var st = document.getElementById('audit-status-' + tid);
    var sm = document.getElementById('audit-summary-' + tid);
    var color = state === 'ok' ? '#22c55e' : (state === 'warning' ? '#d4a72c' : (state === 'error' ? '#e06c6c' : (state === 'queued' ? '#888' : '#60a5fa')));
    var text = state === 'ok' ? '正常' : (state === 'warning' ? '有提示' : (state === 'error' ? '异常' : (state === 'queued' ? '排队中' : '检测中')));
    if (st) { st.innerText = text; st.style.color = color; }
    if (sm) { sm.innerText = summary || '--'; sm.style.color = (state === 'run' || state === 'queued') ? '#9ba3ad' : '#f3f4f6'; }
    if (tid === 'leak_audit' && window.jmUpdateDiagMini) setTimeout(window.jmUpdateDiagMini, 30);
    if (window.jmUpdateAiOptBtn) setTimeout(window.jmUpdateAiOptBtn, 40);
    if (window._jmSaveDiagSnapshot) setTimeout(window._jmSaveDiagSnapshot, 60);
};
window.jmUpdateAiOptBtn = function() {
    var bar = document.getElementById('aiOptBar');
    if (!bar) return;
    var a = window._lastNetAudit || {};
    var leak = a.leak_audit || {};
    var proxy = a.proxy_audit || {};
    var issues = (leak.raw_data && leak.raw_data.issues) || [];
    var show = issues.length > 0 || leak.status === 'error' || leak.status === 'warning' || proxy.status === 'warning';
    bar.style.display = show ? 'flex' : 'none';
};
window.jmOpenAiOpt = function() {
    var modal = document.getElementById('aiOptModal');
    if (!modal) return;
    var a = window._lastNetAudit || {};
    var leak = a.leak_audit || {};
    var proxy = a.proxy_audit || {};
    var raw = leak.raw_data || {};
    var issues = raw.issues || [];
    var lines = [];
    for (var i = 0; i < issues.length; i++) lines.push('• ' + issues[i].text);
    if (!lines.length && proxy.status === 'warning') lines.push('• 出口质量：' + (proxy.msg || '机房/数据中心特征，可能被部分站点风控'));
    var iss = document.getElementById('aiOptIssues');
    if (iss) iss.innerHTML = lines.length ? lines.map(function(x) { return '<div>' + x.replace(/[<>&]/g, function(c) { return {'<':'&lt;','>':'&gt;','&':'&amp;'}[c]; }) + '</div>'; }).join('') : '未发现需要处理的本机项。';
    var steps = [
        '<b>1. WebRTC（本机浏览器）</b><br>CLI/网页走 HTTPS 一般不受影响；需要语音/WebRTC 时，在 Clash 规则最上面加下面三条 STUN 拒绝规则，或浏览器禁用非代理 UDP。只拦 STUN，不拦游戏 UDP。',
        '<b>2. DNS（本机代理）</b><br>在 Clash Verge 的 DNS 设置里让 DNS 走代理/Fake-IP，别让解析器落在香港 Cloudflare；改完重测 DNS 泄露与劫持。',
        '<b>3. 时区（Windows）</b><br>系统时区是 Asia/Shanghai、出口是 Asia/Taipei 只是指纹不一致；可改成 Asia/Taipei 或用台湾节点，不改也不影响 Codex 的 HTTPS。',
        '<b>4. 出口质量（VPS 侧）</b><br>' + (proxy.status === 'warning' ? '当前出口有“机房/数据中心”提示；稳定就别换 IP，只有实际被 OpenAI/流媒体拦时再让 VPS 换干净出口。' : '当前出口质量未报异常。')
    ];
    var st = document.getElementById('aiOptSteps');
    if (st) st.innerHTML = steps.join('<div style="height:8px"></div>');
    var tzBtn = document.getElementById('aiOptTz');
    if (tzBtn) tzBtn.style.display = /时区|Asia\/Shanghai/.test(JSON.stringify(raw.issues || [])) ? 'inline-flex' : 'none';
    modal.style.display = 'flex';
};
window.jmCloseAiOpt = function() {
    var modal = document.getElementById('aiOptModal');
    if (modal) modal.style.display = 'none';
};
window.jmOpenTzSettings = function() {
    try { window.open('ms-settings:dateandtime', '_blank'); } catch (e) {}
};
window.jmCopyAiOptRules = function() {
    var text = '# Clash Verge / Mihomo 规则：放到 rules 最上面；只拦 STUN 测试域名，不拦游戏 UDP\n- DOMAIN-SUFFIX,stun.qq.com,REJECT\n- DOMAIN-SUFFIX,stun.miwifi.com,REJECT\n- DOMAIN-SUFFIX,stun.l.google.com,REJECT\n# DNS 建议：Clash Verge -> DNS -> 开启 Fake-IP / 远程 DNS，避免落到香港 Cloudflare\n';
    var done = function() { if (typeof showToast === 'function') showToast('已复制代理规则，粘到 Clash Verge 规则最上面', 'success'); };
    try {
        if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(text).then(done).catch(function() { window._jmFallbackCopy(text); done(); });
        } else {
            window._jmFallbackCopy(text); done();
        }
    } catch (e) {
        try { window._jmFallbackCopy(text); done(); } catch (e2) {}
    }
};
window._jmFallbackCopy = function(text) {
    var ta = document.createElement('textarea');
    ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0';
    document.body.appendChild(ta); ta.select();
    try { document.execCommand('copy'); } catch (e) {}
    document.body.removeChild(ta);
};
window.setAuditNote = function() {
    var el = document.getElementById('audit-queue-note');
    if (!el) return;
    var n = window._netAuditQueue.length;
    el.innerText = n > 0 ? ('排队 ' + n + ' 项') : '';
};
window._auditPump = function() {
    if (!window._netAuditQueue.length) { window._auditActive = false; window.setAuditNote(); return; }
    if (typeof diagState !== 'undefined' && diagState.running) { setTimeout(window._auditPump, 900); return; }
    var t = window._netAuditQueue.shift();
    window._auditActive = true;
    window._netAuditRunning[t] = true;
    window.setAuditNote();
    window.setAuditRow(t, 'run', '启动中…');
    window._auditProgSeen = false;
    try { clearTimeout(window._auditWatchdog); } catch (e) {}
    window._auditWatchdog = setTimeout(function() {
        try {
            if (window._netAuditRunning[t] && !window._auditProgSeen) {
                window._netAuditRunning[t] = false;
                window.setAuditRow(t, 'error', '启动超时：请在页面刷新后重试');
                setTimeout(window._auditPump, 300);
            }
        } catch (e) {}
    }, 8000);
    try { triggerDiagnostic([t]); } catch (e) { window._netAuditRunning[t] = false; window.setAuditRow(t, 'error', '启动失败'); setTimeout(window._auditPump, 400); }
};
/* ========== 【20261030】IP 泄露检测：WebRTC / IPv6 / DNS / 时区 ========== */
window._leakRunning = false;
window._leakFetchText = function(url, ms) {
    return new Promise(function(resolve) {
        var ctl = null;
        try { ctl = new AbortController(); } catch (e) {}
        var fin = false;
        var timer = setTimeout(function() {
            if (fin) return;
            fin = true;
            try { if (ctl) ctl.abort(); } catch (e) {}
            resolve('');
        }, ms || 6000);
        fetch(url, { cache: 'no-store', signal: ctl ? ctl.signal : undefined }).then(function(r) {
            if (!r.ok) throw new Error('HTTP ' + r.status);
            return r.text();
        }).then(function(t) {
            if (fin) return;
            fin = true;
            clearTimeout(timer);
            resolve(t || '');
        }).catch(function() {
            if (fin) return;
            fin = true;
            clearTimeout(timer);
            resolve('');
        });
    });
};
window._leakPickIp = function(text, family) {
    var s = String(text || '');
    if (family === 'v6') {
        var m6 = s.match(/[0-9a-f]{1,4}(?::[0-9a-f]{0,4}){2,7}/i);
        return m6 ? m6[0] : '';
    }
    var m4 = s.match(/\b\d{1,3}(?:\.\d{1,3}){3}\b/);
    return m4 ? m4[0] : '';
};
window._leakExitIp = async function(family) {
    var urls = family === 'v6'
        ? ['https://ipv6.icanhazip.com/', 'https://test-ipv6.com/ip/?callback=x']
        : ['https://ipv4.icanhazip.com/', 'https://myip.ipip.net/', 'https://www.cloudflare.com/cdn-cgi/trace'];
    for (var i = 0; i < urls.length; i++) {
        var t = await window._leakFetchText(urls[i], 6000);
        var ip = window._leakPickIp(t, family);
        if (ip) return { ip: ip, src: urls[i] };
    }
    return null;
};
window._leakGeo = async function(ip) {
    if (!ip) return null;
    var t = await window._leakFetchText('https://ipinfo.io/' + encodeURIComponent(ip) + '/json', 6000);
    try {
        var d = JSON.parse(t);
        if (d && d.ip) return { country: d.country || '', city: d.city || '', timezone: d.timezone || '', org: d.org || '' };
    } catch (e) {}
    t = await window._leakFetchText('https://ipwho.is/' + encodeURIComponent(ip), 6000);
    try {
        var d2 = JSON.parse(t);
        if (d2 && d2.ip) return { country: d2.country_code || '', city: d2.city || '', timezone: (d2.timezone && d2.timezone.id) || '', org: (d2.connection && d2.connection.isp) || '' };
    } catch (e) {}
    return null;
};
window._leakDns = async function() {
    var t = await window._leakFetchText('https://edns.ip-api.com/json?t=' + Date.now(), 7000);
    try {
        var d = JSON.parse(t);
        if (d && d.dns && d.dns.ip) return { ip: d.dns.ip, geo: d.dns.geo || '' };
    } catch (e) {}
    return null;
};
window._leakIsPrivate = function(ip) {
    if (!ip) return true;
    if (ip.indexOf(':') >= 0) {
        return /^(fe80|fc|fd|::1|::$)/i.test(ip);
    }
    var p = String(ip).split('.').map(Number);
    if (p.length !== 4) return true;
    return p[0] === 10 || p[0] === 127 || p[0] === 0
        || (p[0] === 169 && p[1] === 254)
        || (p[0] === 172 && p[1] >= 16 && p[1] <= 31)
        || (p[0] === 192 && p[1] === 168);
};
window._leakWebrtc = function() {
    return new Promise(function(resolve) {
        var out = { host: [], srflx: [], relay: [], error: '' };
        var done = false;
        var pc = null;
        var finish = function() {
            if (done) return;
            done = true;
            try { if (pc) pc.close(); } catch (e) {}
            resolve(out);
        };
        try {
            pc = new RTCPeerConnection({ iceServers: [
                { urls: 'stun:stun.qq.com:3478' },
                { urls: 'stun:stun.miwifi.com:3478' },
                { urls: 'stun:stun.l.google.com:19302' }
            ] });
            pc.createDataChannel('jm');
            pc.onicecandidate = function(e) {
                if (!e.candidate) { finish(); return; }
                var c = e.candidate.candidate || '';
                if (c.indexOf('.local') >= 0) return;
                var m = c.match(/(\d{1,3}(?:\.\d{1,3}){3}|[0-9a-f]{1,4}(?::[0-9a-f]{0,4}){2,7})/i);
                if (!m) return;
                var ip = m[1];
                var typ = (c.match(/ typ (\w+)/) || [])[1] || '';
                if (typ === 'host' && out.host.indexOf(ip) < 0) out.host.push(ip);
                if (typ === 'srflx' && out.srflx.indexOf(ip) < 0) out.srflx.push(ip);
                if (typ === 'relay' && out.relay.indexOf(ip) < 0) out.relay.push(ip);
            };
            pc.createOffer().then(function(o) { return pc.setLocalDescription(o); }).catch(function(e) {
                out.error = String(e);
                finish();
            });
        } catch (e) {
            out.error = String(e);
            finish();
        }
        setTimeout(finish, 4500);
    });
};
window.runLeakAudit = function() {
    if (!_jmCanUseAdminPanels()) return;
    if (window._leakRunning) { if (typeof showToast === 'function') showToast('泄露检测正在跑，等一下', 'error'); return; }
    window._leakRunning = true;
    window.setAuditRow('leak_audit', 'run', '正在检测…');
    var tz = '';
    try { tz = Intl.DateTimeFormat().resolvedOptions().timeZone || ''; } catch (e) {}
    var lang = navigator.language || '';
    Promise.all([
        window._leakExitIp('v4'),
        window._leakExitIp('v6'),
        window._leakDns(),
        window._leakWebrtc()
    ]).then(function(arr) {
        var v4 = arr[0], v6 = arr[1], dns = arr[2], rtc = arr[3];
        return Promise.all([
            window._leakGeo(v4 && v4.ip),
            window._leakGeo(v6 && v6.ip),
            window._leakGeo(dns && dns.ip)
        ]).then(function(geos) {
            var geo4 = geos[0], geo6 = geos[1], geoDns = geos[2];
            var issues = [];
            var srflx = (rtc.srflx || []).filter(function(ip) { return !window._leakIsPrivate(ip); });
            if (srflx.length && v4 && srflx.indexOf(v4.ip) < 0) {
                issues.push({ level: 'error', text: 'WebRTC 拿到另一个公网地址 ' + srflx.join('、') + '，和出口 ' + v4.ip + ' 不一致' });
            }
            if (!srflx.length && !(rtc.host || []).length && !(rtc.relay || []).length) {
                issues.push({ level: 'warning', text: 'WebRTC 一个候选都没拿到，这一项没测出来；可能是浏览器策略关掉了，不代表没有泄露' });
            }
            if (v6 && geo4 && geo6 && geo4.country && geo6.country && geo4.country !== geo6.country) {
                issues.push({ level: 'warning', text: 'IPv4 出口在 ' + geo4.country + '，IPv6 出口在 ' + geo6.country + '，双栈没走同一条线路' });
            }
            if (v6 && !v4) {
                issues.push({ level: 'warning', text: '只有 IPv6 出口，IPv4 出口没取到，可能有线路只接管了一半' });
            }
            if (geo4 && geoDns && geo4.country && geoDns.country && geo4.country !== geoDns.country) {
                issues.push({ level: 'warning', text: 'DNS 解析器在 ' + geoDns.country + '，出口在 ' + geo4.country + '，域名解析没跟出口走' });
            }
            if (geo4 && geo4.timezone && tz && geo4.timezone !== tz) {
                issues.push({ level: 'warning', text: '系统时区是 ' + tz + '，出口 IP 的时区是 ' + geo4.timezone });
            }
            var level = 'ok';
            for (var i = 0; i < issues.length; i++) {
                if (issues[i].level === 'error') { level = 'error'; break; }
                if (issues[i].level === 'warning') level = 'warning';
            }
            var summary = v4 ? ('出口 ' + v4.ip + ' · ') : '';
            summary += level === 'ok' ? '没发现泄露' : (issues.length + ' 项要看一下');
            var result = {
                v4: v4, v6: v6, dns: dns, rtc: rtc, tz: tz, lang: lang,
                geo4: geo4, geo6: geo6, geoDns: geoDns,
                issues: issues, ts: Date.now()
            };
            window._lastNetAudit['leak_audit'] = {
                status: level === 'error' ? 'error' : (level === 'warning' ? 'warning' : 'ok'),
                msg: issues.length ? issues[0].text : '这次检测没有发现 IP 泄露',
                detail: issues.map(function(x) { return x.text; }).join('；'),
                raw_data: result
            };
            window.setAuditRow('leak_audit', level === 'error' ? 'error' : (level === 'warning' ? 'warning' : 'ok'), summary);
        });
    }).catch(function(e) {
        window.setAuditRow('leak_audit', 'error', '检测失败：' + String(e && e.message || e));
    }).then(function() {
        window._leakRunning = false;
    });
};
setTimeout(function() {
    try {
        if (!_jmCanUseAdminPanels()) return;
        if (sessionStorage.getItem('jm_leak_auto') === '1') return;
        sessionStorage.setItem('jm_leak_auto', '1');
        window.runLeakAudit();
    } catch (e) {}
}, 5200);

window.runNetAudit = function(tid) {
    if (tid === 'leak_audit') { if (window.runLeakAudit) window.runLeakAudit(); return; }
    var list = (tid === 'all') ? window._netAuditIds.slice() : [tid];
    for (var i = 0; i < list.length; i++) {
        if (window._netAuditRunning[list[i]]) { if (typeof showToast === 'function') showToast('这一项正在检测中', 'error'); return; }
    }
    window._auditEnvReady = window.auditEnvReady();
    if (!window._auditEnvReady && !window._jmAutoAuditQuiet && typeof showToast === 'function') showToast('未检测到代理环境或国际出口：结果仅供参考，开梯子后再测更准');
    var busy = window._auditActive || window._netAuditQueue.length > 0;
    window._netAuditQueue = window._netAuditQueue.concat(list);
    for (var j = 0; j < list.length; j++) { if (!window._netAuditRunning[list[j]]) window.setAuditRow(list[j], 'queued', '排队中…'); }
    window.setAuditNote();
    if (tid === 'all' && window.runLeakAudit) setTimeout(function() { window.runLeakAudit(); }, 300);
    if (busy) { return; }
    window._auditPump();
};

setTimeout(function() { window.auditGeoFetch(); }, 2500);
setInterval(function() { window.auditGeoFetch(); }, 300000);
window.jmShowAuditInfo = function() {
    alert('出口质量、外网连通：只有检测到系统代理/TUN 开启，或出口 IP/时区不在中国大陆时才会自动检测；大陆直连时自动跳过，避免频繁请求境外站点。可以点每行右侧的按钮手动测。\n\nDNS 泄露与劫持：默认自动检测，因为 DNS 劫持在中国大陆也有意义；没有代理时，“泄露”部分的参考价值有限。');
};
window.maybeAutoNetAudit = function() {
    try {
        if (!_jmCanUseAdminPanels()) return;
        if (sessionStorage.getItem('jm_net_audit_auto') === '1') return;
        sessionStorage.setItem('jm_net_audit_auto', '1');
        var env = window.auditEnvReady();
        var note = document.getElementById('audit-auto-note');
        if (env) {
            if (note) note.innerText = '自动：已检测到代理或境外网络';
            window.runNetAudit('all');
            return;
        }
        if (note) note.innerText = '自动：只测 DNS 劫持，出口/外网跳过';
        var setSkip = function(id) {
            var st = document.getElementById('audit-status-' + id);
            var sm = document.getElementById('audit-summary-' + id);
            if (st) { st.innerText = '未自动检测'; st.style.color = '#888'; }
            if (sm) { sm.innerText = '未检测到梯子或境外出口，可手动测'; sm.style.color = '#9ba3ad'; }
        };
        setSkip('proxy_audit');
        setSkip('site_matrix');
        window._jmAutoAuditQuiet = true;
        window.runNetAudit('dns_audit');
        setTimeout(function() { window._jmAutoAuditQuiet = false; }, 1500);
    } catch (e) {}
};
setTimeout(function() {
    if (!_jmCanUseAdminPanels()) return;
    window.auditGeoFetch();
    setTimeout(function() { window.maybeAutoNetAudit(); }, 3200);
}, 2800);

// 【V78 五柱卡机制已删除】

// 【v150b】页面加载时从 /net_diag/last_scan 恢复顶部自检条(没有记录时保持"未检测")
(function() {
    try {
        if (!_jmCanUseAdminPanels()) return;
        fetch('/net_diag/last_scan').then(function(r) { return r.json(); }).then(function(d) {
            try { window._lastScan = d; } catch (e) {}
            var ck = d && d.checks;
            if (!ck) return;
            var setChip = function(id, label, valText, lvl, title) {
                var el = document.getElementById(id);
                if (!el) return;
                var c = lvl === 'none' ? '#888' : (lvl === 'red' ? '#e06c6c' : (lvl === 'orange' ? '#e67e22' : (lvl === 'yellow' ? '#d4a72c' : '#22c55e')));
                var shadow = lvl === 'none' ? '155,163,173' : (lvl === 'red' ? '244,67,54' : (lvl === 'orange' ? '230,126,34' : (lvl === 'yellow' ? '212,167,44' : '76,175,80')));
                el.style.boxShadow = '0 0 5px rgba(' + shadow + ',0.15)';
                el.innerHTML = label + ':<span style="color:' + c + ';font-weight:bold">' + valText + '</span>';
                if (title) el.title = title;
            };
            var lvT = function(l) { return l === 'none' ? '未检测' : (l === 'red' ? '异常!' : (l === 'orange' ? '有问题' : (l === 'yellow' ? '可优化' : '正常'))); };
            setChip('check-ip-conflict', 'IP冲突', ck.ip_conflict ? '检测到冲突!' : '正常', ck.ip_conflict ? 'red' : 'ok');
            setChip('check-mac-hijack', 'MAC劫持', ck.mac_spoof ? '检测到劫持!' : (ck.mac_warn ? '需核对' : '正常'), ck.mac_spoof ? 'red' : (ck.mac_warn ? 'yellow' : 'ok'));
            setChip('check-storm', '广播风暴', ck.storm ? '速率异常!' : '正常', ck.storm ? 'red' : 'ok');
            setChip('check-dhcp', 'DHCP', lvT((ck.dhcp || {}).level || 'none'), (ck.dhcp || {}).level || 'none', (ck.dhcp || {}).msg || '');
            setChip('check-dns', 'DNS', lvT((ck.dns || {}).level || 'none'), (ck.dns || {}).level || 'none', (ck.dns || {}).msg || '');
        }).catch(function() {});
    } catch (e) {}
})();

// 【v152】DHCP/DNS 设置行: 读取当前值 + 两步式修改(先点"修改"解锁, 再"取消/确定")
window._ddPanelState = window._ddPanelState || { dnsArmed: false, dhcpArmed: false, last: null };
window.loadDhcpDnsPanel = function() {
    if (!_jmCanUseAdminPanels()) return;
    fetch('/net_diag/dhcp_dns_snapshot', { cache: 'no-store' }).then(function(r) { return r.json(); }).then(function(d) {
        if (!d || !d.dhcp) return;
        window._ddPanelState.last = d;
        var ev = d.evidence || {};
        var lvc = function(l) { return l === 'red' ? '#e06c6c' : (l === 'orange' ? '#e67e22' : (l === 'yellow' ? '#d4a72c' : (l === 'none' ? '#888' : '#22c55e'))); };
        var dnsEl = document.getElementById('dns-current');
        if (dnsEl) {
            var servers = ev.dns_servers || [];
            dnsEl.innerText = servers.length ? servers.join('、') : '未读取';
            dnsEl.style.color = lvc((d.dns || {}).level);
        }
        var dnsHint = document.getElementById('dns-hint');
        if (dnsHint && !window._ddPanelState.dnsArmed) dnsHint.innerText = ((d.dns || {}).msg && (d.dns || {}).level !== 'ok') ? (d.dns.msg || '') : '';
        var dhcpEl = document.getElementById('dhcp-current');
        if (dhcpEl) {
            var mode = ev.dhcp_enabled === false ? ('手动静态 ' + (ev.local_ip || '')) : (ev.dhcp_enabled === true ? '自动获取(DHCP)' : '未读取');
            dhcpEl.innerText = mode + (ev.gateway ? (' · 网关 ' + ev.gateway) : '');
            dhcpEl.style.color = lvc((d.dhcp || {}).level);
        }
        var dhcpHint = document.getElementById('dhcp-hint');
        if (dhcpHint && !window._ddPanelState.dhcpArmed) dhcpHint.innerText = ((d.dhcp || {}).msg && (d.dhcp || {}).level !== 'ok') ? (d.dhcp.msg || '') : '';
        var fixBtn = document.getElementById('dhcp-fix-btn');
        if (fixBtn && !window._ddPanelState.dhcpArmed) fixBtn.style.display = (ev.dhcp_enabled === false) ? '' : 'none';
        var renewBtn = document.getElementById('dhcp-renew-btn');
        if (renewBtn && !window._ddPanelState.dhcpArmed) renewBtn.style.display = (ev.dhcp_enabled === true) ? '' : 'none';
        var staticBtn = document.getElementById('dhcp-static-btn');
        if (staticBtn && !window._ddPanelState.dhcpArmed) staticBtn.style.display = (ev.dhcp_enabled === true) ? '' : 'none';
    }).catch(function() {});
};
window.dnsEditClick = function() {
    var st = window._ddPanelState;
    var editBtn = document.getElementById('dns-edit-btn');
    var confirmBtn = document.getElementById('dns-confirm-btn');
    var input = document.getElementById('dns-input');
    var hint = document.getElementById('dns-hint');
    if (!st.dnsArmed) {
        st.dnsArmed = true;
        if (editBtn) { editBtn.className = 'proxy-btn cancel'; editBtn.innerText = '取消'; }
        if (confirmBtn) confirmBtn.style.display = '';
        if (input) {
            input.disabled = false; input.style.color = '#ccc';
            try {
                var s = (st.last && st.last.evidence && st.last.evidence.dns_servers) || [];
                if (!input.value) input.value = s.slice(0, 2).join(',');
            } catch (e) {}
            input.focus();
        }
        if (hint) hint.innerText = '确定后将把本机 DNS 改为: ' + ((input && input.value) ? input.value : '(请先填写地址)');
    } else {
        st.dnsArmed = false;
        if (editBtn) { editBtn.className = 'proxy-btn'; editBtn.innerText = '修改'; }
        if (confirmBtn) confirmBtn.style.display = 'none';
        if (input) { input.disabled = true; input.style.color = '#888'; }
        if (hint) hint.innerText = '';
        window.loadDhcpDnsPanel();
    }
};
window.dnsApplyClick = function() {
    var st = window._ddPanelState;
    if (!st.dnsArmed) return;
    if (st.inFlight) return;
    var input = document.getElementById('dns-input');
    var hint = document.getElementById('dns-hint');
    var servers = (input ? (input.value || '') : '').split(/[,\s;]+/).filter(function(x) { return x; });
    var _okIp = function(x) {
        var p = x.split('.');
        if (p.length !== 4) return false;
        for (var i = 0; i < 4; i++) { if (!/^\d+$/.test(p[i]) || parseInt(p[i], 10) > 255) return false; }
        return true;
    };
    if (servers.length > 2) { if (hint) hint.innerText = '最多填写 2 个 DNS 地址'; return; }
    if (!servers.length || servers.some(function(x) { return !_okIp(x); })) {
        if (hint) hint.innerText = '请填写正确格式的 DNS 地址, 例如 223.5.5.5,223.6.6.6';
        return;
    }
    if (!window.confirm('确定把本机 DNS 改为: ' + servers.join('、') + ' 吗？\n修改后立即生效, 可随时改回自动获取。')) return;
    if (hint) hint.innerText = '正在修改…';
    st.inFlight = true;
    fetch('/net_diag/dns_set', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ mode: 'static', servers: servers }) }).then(function(r) { return r.json(); }).then(function(res) {
        st.inFlight = false;
        st.dnsArmed = false;
        var editBtn = document.getElementById('dns-edit-btn');
        var confirmBtn = document.getElementById('dns-confirm-btn');
        if (editBtn) { editBtn.className = 'proxy-btn'; editBtn.innerText = '修改'; }
        if (confirmBtn) confirmBtn.style.display = 'none';
        if (input) { input.disabled = true; input.style.color = '#888'; }
        if (typeof showToast === 'function') showToast(res && res.ok ? 'DNS 已修改' : ('修改失败: ' + ((res && (res.error || res.msg)) || '未知')), res && res.ok ? 'success' : 'error');
        window.loadDhcpDnsPanel();
    }).catch(function() { st.inFlight = false; var _h = document.getElementById('dns-hint'); if (_h) _h.innerText = '修改请求失败, 请重试'; if (typeof showToast === 'function') showToast('修改失败', 'error'); });
};
window.dnsSetMode = function(mode) {
    if (mode !== 'auto') return;
    var st = window._ddPanelState;
    if (st.inFlight) return;
    if (!window.confirm('确定把本机 DNS 改回自动获取(DHCP 提供)吗？')) return;
    st.inFlight = true;
    fetch('/net_diag/dns_set', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ mode: 'auto' }) }).then(function(r) { return r.json(); }).then(function(res) {
        st.inFlight = false;
        // 【v152b】改回自动后解除待确认态, 防止旧输入值被重新应用
        st.dnsArmed = false;
        var editBtn = document.getElementById('dns-edit-btn');
        var confirmBtn = document.getElementById('dns-confirm-btn');
        var input = document.getElementById('dns-input');
        var hint = document.getElementById('dns-hint');
        if (editBtn) { editBtn.className = 'proxy-btn'; editBtn.innerText = '修改'; }
        if (confirmBtn) confirmBtn.style.display = 'none';
        if (input) { input.disabled = true; input.style.color = '#888'; }
        if (hint) hint.innerText = '';
        if (typeof showToast === 'function') showToast(res && res.ok ? 'DNS 已改回自动获取' : ('修改失败: ' + ((res && (res.error || res.msg)) || '未知')), res && res.ok ? 'success' : 'error');
        window.loadDhcpDnsPanel();
    }).catch(function() { st.inFlight = false; var _h = document.getElementById('dns-hint'); if (_h) _h.innerText = '修改请求失败, 请重试'; if (typeof showToast === 'function') showToast('修改失败', 'error'); });
};
// 【v153】IP 获取行: 两种动作(改回自动/重新获取续租), 统一为两步式
window.dhcpResetRow = function() {
    var fixBtn = document.getElementById('dhcp-fix-btn');
    var renewBtn = document.getElementById('dhcp-renew-btn');
    var staticBtn = document.getElementById('dhcp-static-btn');
    var confirmBtn = document.getElementById('dhcp-confirm-btn');
    var hint = document.getElementById('dhcp-hint');
    var stInput = document.getElementById('static-ip-input');
    if (fixBtn) { fixBtn.className = 'proxy-btn'; fixBtn.innerText = '改回自动获取'; }
    if (renewBtn) { renewBtn.className = 'proxy-btn'; renewBtn.innerText = '重新获取(续租)'; }
    if (staticBtn) { staticBtn.className = 'proxy-btn'; staticBtn.innerText = '改为手动静态'; }
    if (confirmBtn) confirmBtn.style.display = 'none';
    if (hint) hint.innerText = '';
    if (stInput) { stInput.disabled = true; stInput.style.color = '#888'; stInput.style.display = 'none'; }
};
window.dhcpArmClick = function(mode) {
    var st = window._ddPanelState;
    var fixBtn = document.getElementById('dhcp-fix-btn');
    var renewBtn = document.getElementById('dhcp-renew-btn');
    var staticBtn = document.getElementById('dhcp-static-btn');
    var confirmBtn = document.getElementById('dhcp-confirm-btn');
    var hint = document.getElementById('dhcp-hint');
    var stInput = document.getElementById('static-ip-input');
    var isRenew = (mode === 'renew');
    var isStatic = (mode === 'static');
    var btn = isRenew ? renewBtn : (isStatic ? staticBtn : fixBtn);
    if (!st.dhcpArmed || st.dhcpArmed !== mode) {
        st.dhcpArmed = mode;
        window.dhcpResetRow();
        st.dhcpArmed = mode;
        if (btn) { btn.className = 'proxy-btn cancel'; btn.innerText = '取消'; }
        if (confirmBtn) confirmBtn.style.display = '';
        if (isStatic && stInput) {
            stInput.style.display = ''; stInput.disabled = false; stInput.style.color = '#ccc';
            if (!stInput.value) {
                try {
                    var lip = (st.last && st.last.evidence && st.last.evidence.local_ip) || '';
                    stInput.value = lip ? lip.replace(/\.\d+$/, '.200') : '';
                } catch (e) { stInput.value = ''; }
            }
            stInput.focus();
        }
        if (hint) hint.innerText = isRenew
            ? '确定后将向路由器重新申请地址(续租), 网络会有短暂波动。'
            : (isStatic
                ? '确定后将把 IP 固定为输入框里的地址(掩码与网关沿用当前设置); 确定之前会先检查这个地址是否可用。'
                : '确定后将把 IP 获取方式改为自动获取(DHCP)并立即续租; 期间网络会短暂中断, 本工具箱页面可能瞬间不可访问。');
    } else {
        st.dhcpArmed = false;
        window.dhcpResetRow();
        window.loadDhcpDnsPanel();
    }
};
window.dhcpFixClick = function() { window.dhcpArmClick('dhcp'); };
window.dhcpApplyClick = function() {
    var st = window._ddPanelState;
    if (!st.dhcpArmed) return;
    if (st.inFlight) return;
    // 【v154】改为手动静态: 先检查地址可用性, 通过后再执行
    if (st.dhcpArmed === 'static') {
        var ipIn = document.getElementById('static-ip-input');
        var hint0 = document.getElementById('dhcp-hint');
        var ipWant = ipIn ? (ipIn.value || '').trim() : '';
        var _okip = function(x) { var p = x.split('.'); if (p.length !== 4) return false; for (var i = 0; i < 4; i++) { if (!/^\d+$/.test(p[i]) || parseInt(p[i], 10) > 255) return false; } return true; };
        if (!_okip(ipWant)) {
            if (hint0) hint0.innerText = '请填写正确的 IPv4 地址，例如 ' + (function(){ try { var l=(window._ddPanelState&&window._ddPanelState.last&&window._ddPanelState.last.evidence&&window._ddPanelState.last.evidence.local_ip)||''; return l ? l.replace(/\.\d+$/, '.200') : 'xxx.xxx.xxx.xxx'; } catch(e){ return 'xxx.xxx.xxx.xxx'; } })();
            return;
        }
        st.inFlight = true;
        if (hint0) hint0.innerText = '正在检查这个地址是否可用…';
        fetch('/net_diag/ip_static_check', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ip: ipWant }) }).then(function(r) { return r.json(); }).then(function(chk) {
            st.inFlight = false;
            if (!chk || !chk.ok) {
                if (hint0) hint0.innerText = '这个地址现在不能使用: ' + ((chk && chk.reason) || '未知原因');
                return;
            }
            if (!window.confirm('检查通过。确定把本机 IP 固定为 ' + ipWant + ' 吗？\n修改之后, 如果本工具箱是通过 IP 地址访问的, 页面可能短暂断开。')) return;
            st.inFlight = true;
            if (hint0) hint0.innerText = '正在修改…';
            fetch('/net_diag/ip_mode_set', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ mode: 'static', ip: ipWant }) }).then(function(r) { return r.json(); }).then(function(res) {
                st.inFlight = false;
                st.dhcpArmed = false;
                window.dhcpResetRow();
                if (typeof showToast === 'function') showToast(res && res.ok ? ('已把 IP 固定为 ' + ipWant) : ('修改失败: ' + ((res && (res.error || res.msg)) || '未知')), res && res.ok ? 'success' : 'error');
                setTimeout(window.loadDhcpDnsPanel, 2500);
            }).catch(function() {
                st.inFlight = false;
                st.dhcpArmed = false;
                window.dhcpResetRow();
                if (typeof showToast === 'function') showToast('请求没有返回, 可能因为网络切换瞬断; 请稍候刷新页面查看结果', 'error');
            });
        }).catch(function() {
            st.inFlight = false;
            if (hint0) hint0.innerText = '检查请求失败, 请重试';
        });
        return;
    }
    var isRenew = (st.dhcpArmed === 'renew');
    var ask = isRenew
        ? '确定向路由器重新申请地址(续租)吗？\n过程很短, 网络会有短暂波动。'
        : '确定把本机 IP 获取方式改为自动获取(DHCP)吗？\n切换时网络会短暂中断, 如果正在远程使用可能瞬间断开(本机操作可直接重试)。';
    if (!window.confirm(ask)) return;
    st.inFlight = true;
    fetch('/net_diag/ip_mode_set', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ mode: isRenew ? 'renew' : 'dhcp' }) }).then(function(r) { return r.json(); }).then(function(res) {
        st.inFlight = false;
        st.dhcpArmed = false;
        window.dhcpResetRow();
        if (typeof showToast === 'function') showToast(res && res.ok ? (isRenew ? '已重新获取地址(续租)' : '已切换为自动获取(DHCP)') : ('修改失败: ' + ((res && (res.error || res.msg)) || '未知')), res && res.ok ? 'success' : 'error');
        setTimeout(window.loadDhcpDnsPanel, 2500);
    }).catch(function() {
        // 【v152b】请求异常(可能因切换网络瞬断): 复位待确认态并提示
        st.inFlight = false;
        st.dhcpArmed = false;
        window.dhcpResetRow();
        if (typeof showToast === 'function') showToast('请求没有返回, 可能因为网络切换瞬断; 请稍候刷新页面查看结果', 'error');
    });
};
// 页面加载时读取 DHCP/DNS 当前值
try { window.loadDhcpDnsPanel(); } catch (e) {}

// 【v154】设备模式(探测/排查) + 可配置音效引擎（音效/音量/次数自由选择, localStorage 保存）
window._ts = window._ts || { on: false, anomalies: [], watches: [], _lastLeaveAt: 0, _lastLeaveWatching: false };

window._sndPresets = {
    none:   null,
    up2:    [{ t: 0, f: 784, d: .45 }, { t: .55, f: 1175, d: .65 }],
    down2:  [{ t: 0, f: 988, d: .45 }, { t: .55, f: 659, d: .65 }],
    up3:    [{ t: 0, f: 659, d: .35 }, { t: .42, f: 880, d: .35 }, { t: .84, f: 1175, d: .75 }],
    low2:   [{ t: 0, f: 392, d: .55, type: 'triangle' }, { t: .65, f: 311, d: .85, type: 'triangle' }],
    double: [{ t: 0, f: 1046, d: .4 }, { t: .55, f: 1046, d: .55 }],
    low1:   [{ t: 0, f: 523, d: .9, type: 'square' }],
    chime:  [{ t: 0, f: 523, d: .4 }, { t: .5, f: 659, d: .4 }, { t: 1.0, f: 784, d: .8 }],
    long:   [{ t: 0, f: 660, d: 1.1 }],
    ding:   [{ t: 0, f: 1568, d: .7 }],
    tri3:   [{ t: 0, f: 659, d: .3, type: 'triangle' }, { t: .4, f: 659, d: .3, type: 'triangle' }, { t: .8, f: 659, d: .45, type: 'triangle' }],
    alert:  [{ t: 0, f: 1046, d: .45, type: 'square' }, { t: .6, f: 1046, d: .7, type: 'square' }]
};
window._sndPresetNames = { none: '不播放', up2: '上行 2 声', down2: '下行 2 声', up3: '上行 3 声', low2: '低音 2 声', double: '双响', low1: '低音 1 声', chime: '三音铃', long: '长音', ding: '叮', tri3: '三连轻点', alert: '警示双响' };
window._sndDefaults = {
    join:      { p: 'up2', v: 85, n: 3 },
    leave:     { p: 'down2', v: 85, n: 3 },
    culprit:   { p: 'up3', v: 90, n: 3 },
    wrong:     { p: 'low2', v: 90, n: 3 },
    selfcheck: { p: 'double', v: 85, n: 3 },
    anomaly:   { p: 'none', v: 85, n: 3 },
    autodiag:  { p: 'up2', v: 85, n: 3 }
};
// 【v155】自动诊断完成的音效在"网络诊断"卡片里单独设置, 不在这里的清单里
window._sndEvents = [['join', '设备上线'], ['leave', '设备下线'], ['culprit', '问题解除(可能找到)'], ['wrong', '问题仍在(可能不是)'], ['selfcheck', '自检发现问题'], ['anomaly', 'IP监控异常']];
window._snd = window._snd || { cfg: null, audio: null, last: {} };
window._sndLoad = function() { if (window._snd.cfg) return; try { var s = localStorage.getItem('jmSoundCfg'); window._snd.cfg = s ? JSON.parse(s) : {}; } catch (e) { window._snd.cfg = {}; } };
window._sndGet = function(ev) {
    var d = window._sndDefaults[ev] || { p: 'none', v: 60, n: 1 };
    window._sndLoad();
    var c = (window._snd.cfg && window._snd.cfg[ev]) || {};
    return { p: (c.p !== undefined ? c.p : d.p), v: (c.v !== undefined ? c.v : d.v), n: (c.n !== undefined ? c.n : d.n) };
};
window._sndSave = function() { try { localStorage.setItem('jmSoundCfg', JSON.stringify(window._snd.cfg || {})); } catch (e) {} };
window._sndAudioReady = function() { try { if (!window._snd.audio) window._snd.audio = new (window.AudioContext || window.webkitAudioContext)(); if (window._snd.audio.state === 'suspended') window._snd.audio.resume(); } catch (e) {} };
document.addEventListener('pointerdown', function() { window._sndAudioReady(); }, { once: true });
window._sndPlayPattern = function(preset, vol, count) {
    var P = window._sndPresets[preset];
    if (!P) return;
    window._sndAudioReady();
    if (!window._snd.audio) return;
    var volN = Number(vol);
    if (!isFinite(volN)) volN = 85;
    if (volN <= 0) return;            // 音量 0 = 静音, 不播
    var v = Math.max(0.03, Math.min(1, volN / 100));   // 【v155】音量放大(原来打了五折, 远处听不清)
    var rounds = Math.max(1, Math.min(20, count || 1)); // 【v155】次数 1-20 可设
    try {
        var ctx = window._snd.audio;
        var patLen = 0;
        P.forEach(function(p) { var e2 = (p.t || 0) + (p.d || .15); if (e2 > patLen) patLen = e2; });
        var gap = patLen + 0.9;       // 【v155】每遍之间按音长自动留停顿, 不挤在一起
        for (var r = 0; r < rounds; r++) {
            var base = ctx.currentTime + r * gap;
            P.forEach(function(p) {
                var o = ctx.createOscillator(), g = ctx.createGain();
                o.type = p.type || 'sine'; o.frequency.value = p.f;
                o.connect(g); g.connect(ctx.destination);
                var t = base + p.t, dur = p.d || .15;
                g.gain.setValueAtTime(0.0001, t);
                g.gain.exponentialRampToValueAtTime(p.v || v, t + .02);
                g.gain.exponentialRampToValueAtTime(0.0001, t + dur);
                o.start(t); o.stop(t + dur + .03);
            });
        }
    } catch (e) {}
};
window._sndEvent = function(ev) {
    // 【20261103】只在当前可见的标签页里放音。开了多个工具箱页面时，
    // 每个页面各自播放会叠成一片，听上去像同时弹了好几个提示。
    try {
        if (document.visibilityState && document.visibilityState !== 'visible') return;
    } catch (e) {}
    var c = window._sndGet(ev);
    if (!c.p || c.p === 'none') return;
    var now = Date.now();
    if (window._snd.last[ev] && now - window._snd.last[ev] < 6000) return;  // 【v155】声音变长后, 同一事件 6 秒内不叠着放
    window._snd.last[ev] = now;
    window._sndPlayPattern(c.p, c.v, c.n);
};
window._sndDemo = function(ev) { var c = window._sndGet(ev); window._sndPlayPattern(c.p, c.v, c.n); };
window.buildSndRows = function() {
    var box = document.getElementById('sndCfgRows');
    if (!box) return;
    window._sndLoad();
    var html = '';
    window._sndEvents.forEach(function(e) {
        var ev = e[0], label = e[1];
        var c = window._sndGet(ev);
        var opts = '';
        Object.keys(window._sndPresetNames).forEach(function(pid) {
            opts += '<option value="' + pid + '"' + (pid === c.p ? ' selected' : '') + '>' + window._sndPresetNames[pid] + '</option>';
        });
        html += '<div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;font-size:11px;color:#bbb">'
            + '<span style="width:110px">' + label + '</span>'
            + '<select onchange="window._sndSet(\'' + ev + '\', \'p\', this.value)" style="background:#0b0e11;border:1px solid #12161b;color:#ccc;font-size:11px;border-radius:4px;padding:2px 4px">' + opts + '</select>'
            + '<span style="color:#888">音量</span><input type="range" min="0" max="100" value="' + c.v + '" oninput="window._sndSet(\'' + ev + '\', \'v\', this.value)" style="width:80px;accent-color:#22c55e">'
            + '<span style="color:#888">次数</span><select onchange="window._sndSet(\'' + ev + '\', \'n\', this.value)" style="background:#0b0e11;border:1px solid #12161b;color:#ccc;font-size:11px;border-radius:4px;padding:2px 4px">'
            + [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20].map(function(x) { return '<option value="' + x + '"' + (x === c.n ? ' selected' : '') + '>' + x + '</option>'; }).join('')
            + '</select>'
            + '<button onclick="window._sndDemo(\'' + ev + '\')" class="proxy-btn" style="padding:1px 8px">试听</button>'
            + '</div>';
    });
    box.innerHTML = html;
};
window._sndSet = function(ev, k, v) {
    window._sndLoad();
    window._snd.cfg[ev] = window._snd.cfg[ev] || {};
    window._snd.cfg[ev][k] = (k === 'p') ? v : parseInt(v, 10);
    window._sndSave();
    // 【v155】改完把自动诊断行的控件值刷成最新(该行控件自己改动时同步一次, 逻辑幂等)
    try { if (ev === 'autodiag' && window._syncAdSndRow) window._syncAdSndRow(); } catch (e) {}
};
window.lanModeSet = function(mode) {
    window._ts.on = (mode === 'ts');
    var pb = document.getElementById('lanmode-probe-btn'), tb = document.getElementById('lanmode-ts-btn');
    if (pb) pb.className = 'proxy-btn' + (mode === 'probe' ? ' active-on' : '');
    if (tb) tb.className = 'proxy-btn' + (mode === 'ts' ? ' active-on' : '');
    if (!window._ts.on) {
        try { if (window._ts.watches) { window._ts.watches.forEach(function(w) { clearTimeout(w.timer); }); window._ts.watches = []; } } catch (e) {}
    } else { window._sndAudioReady(); }
    if (typeof showToast === 'function') showToast(mode === 'ts' ? '已切换到排查模式' : '已切换到探测模式', 'info');
};
window.tsSet = function(on) { window.lanModeSet(on ? 'ts' : 'probe'); };
window.tsDemo = function() {};
// 【v183】单独监测 / 音效设置 弹层开关
window.soloMonitorToggle = function() {
    var p = document.getElementById('soloMonitorPanel');
    if (!p) return;
    var open = p.style.display !== 'none';
    p.style.display = open ? 'none' : '';
};
window.sndCfgToggle = function() {
    var p = document.getElementById('sndCfgPanel');
    if (!p) return;
    var open = p.style.display !== 'none';
    p.style.display = open ? 'none' : '';
    if (!open) window.buildSndRows();
};
// 【v183】局域网活跃设备 单独监测（只做 L2 扫描，不探测 IP 延迟）
window._l2MonitorOn = false;
window.l2MonitorToggle = async function() {
    var txt = document.getElementById('l2MonitorBtnText');
    try {
        if (!window._l2MonitorOn) {
            if (typeof ensureDiagWsConnected === 'function') await ensureDiagWsConnected();
            var ivEl = document.getElementById('lanScanInterval');
            var iv = ivEl ? parseInt(ivEl.value, 10) : 10;
            if (!iv || iv < 2) iv = 10;
            if (iv > 60) iv = 60;
            if (diagWs && diagWs.readyState === WebSocket.OPEN) {
                diagWs.send(JSON.stringify({ type: 'l2_monitor_start', scan_interval: iv }));
                window._l2MonitorOn = true;
                if (txt) txt.innerText = '停止局域网监测';
                if (typeof showToast === 'function') showToast('局域网活跃设备监测已启动（每 ' + iv + ' 秒扫描一次）', 'success');
            } else {
                if (typeof showToast === 'function') showToast('WebSocket 未就绪，稍后再试', 'error');
            }
        } else {
            if (diagWs && diagWs.readyState === WebSocket.OPEN) diagWs.send(JSON.stringify({ type: 'l2_monitor_stop' }));
            window._l2MonitorOn = false;
            if (txt) txt.innerText = '启动局域网监测';
            if (typeof showToast === 'function') showToast('局域网监测已停止', 'info');
        }
    } catch (e) {
        if (typeof showToast === 'function') showToast('操作失败: ' + e.message, 'error');
    }
};
window._l2SyncIv = function() {
    if (!window._l2MonitorOn) return;
    var ivEl = document.getElementById('lanScanInterval');
    var iv = ivEl ? parseInt(ivEl.value, 10) : 10;
    if (!iv || iv < 2) iv = 10;
    if (iv > 60) iv = 60;
    try { if (diagWs && diagWs.readyState === WebSocket.OPEN) diagWs.send(JSON.stringify({ type: 'l2_monitor_start', scan_interval: iv })); } catch (e) {}
};
window.lanModeInfoToggle = function() {
    var d = document.getElementById('lanModeDetails');
    if (!d) return;
    var open = d.style.display !== 'none';
    d.style.display = open ? 'none' : '';
    if (!open) window.buildSndRows();
};
// 【v155】自动诊断完成音效: 控件就在"网络诊断"卡片里(不再需要跳到活跃设备卡片)
window._syncAdSndRow = function() {
    try {
        var c = window._sndGet('autodiag');
        var pres = document.getElementById('ad-snd-preset');
        var vol = document.getElementById('ad-snd-vol');
        var cnt = document.getElementById('ad-snd-count');
        if (pres) pres.value = c.p;
        if (vol) vol.value = c.v;
        if (cnt) cnt.value = String(c.n);
    } catch (e) {}
};
window.initAdSndRow = function() {
    var box = document.getElementById('adSndRow');
    if (!box) return;
    window._sndLoad();
    var pres = document.getElementById('ad-snd-preset');
    if (pres) {
        var opts = '';
        Object.keys(window._sndPresetNames).forEach(function(pid) {
            opts += '<option value="' + pid + '">' + window._sndPresetNames[pid] + '</option>';
        });
        pres.innerHTML = opts;
    }
    var cnt = document.getElementById('ad-snd-count');
    if (cnt) {
        var copts = '';
        for (var i = 1; i <= 20; i++) copts += '<option value="' + i + '">' + i + '</option>';
        cnt.innerHTML = copts;
    }
    window._syncAdSndRow();
};
window._tsPlay = function(name) {
    if (name === 'join' || name === 'leave' || name === 'culprit' || name === 'wrong') {
        if (!window._ts.on) return;
    }
    window._sndEvent(name);
};
window._tsProblem = function(msg, ev) {
    try {
        var now = Date.now();
        window._ts.anomalies.push(now);
        if (window._ts.anomalies.length > 100) window._ts.anomalies.shift();
        window._sndEvent(ev || 'anomaly');
    } catch (e) {}
};
window._tsOnLeave = function(dev) {
    if (!window._ts.on) return;
    try {
        var now = Date.now();
        var pre = window._ts.anomalies.filter(function(t) { return now - t < 60000; }).length;
        window._ts._lastLeaveWatching = false;
        if (!window._ts._lastLeaveAt || now - window._ts._lastLeaveAt > 2000) {
            window._ts._lastLeaveAt = now;
            window._tsPlay('leave');
        }
        if (!pre) return;
        window._ts.watches = window._ts.watches || [];
        if (window._ts.watches.length >= 3) return;
        var who = (dev && dev.name) || '（未命名设备）';
        var ip = (dev && dev.ip) || '';
        window._ts._lastLeaveWatching = true;
        var w = { name: who, ip: ip, start: now, timer: setTimeout(function() {
            try {
                var idxw = window._ts.watches.indexOf(w);
                if (idxw >= 0) window._ts.watches.splice(idxw, 1);
                if (!window._ts.on) return;
                var during = window._ts.anomalies.filter(function(t) { return t > now; }).length;
                if (!during) {
                    window._tsPlay('culprit');
                    if (typeof showToast === 'function') showToast('排查模式: 问题解除, 可能就是这个设备导致的: ' + who + ' (' + ip + ')', 'success');
                } else {
                    window._tsPlay('wrong');
                    if (typeof showToast === 'function') showToast('排查模式: 问题仍在, 可能不是这台设备: ' + who + ' (' + ip + ')', 'error');
                }
            } catch (e) {}
        }, 20000) };
        window._ts.watches.push(w);
    } catch (e) {}
};
try { window.buildSndRows(); } catch (e) {}
try { window.initAdSndRow(); } catch (e) {}
/* 刷新后恢复上一次诊断的分数和明细；自动诊断开始后会被新结果覆盖 */
setTimeout(function () {
    try { if (window._jmRestoreDiagSnapshot) window._jmRestoreDiagSnapshot(); } catch (e) {}
}, 1600);
setTimeout(function () {
    try { if (window._jmRestoreDiagSnapshot) window._jmRestoreDiagSnapshot(); } catch (e) {}
}, 5000);
window.addEventListener('pageshow', function () {
    setTimeout(function () { try { window._jmRestoreDiagSnapshot(); } catch (e) {} }, 300);
});
document.addEventListener('visibilitychange', function () {
    if (document.visibilityState === 'visible') {
        setTimeout(function () { try { window._jmRestoreDiagSnapshot(); } catch (e) {} }, 400);
    }
});

/* ===== 聊天放大 / 回到最新 / AI 互聊 ===== */
(function () {
    var chatCard = document.getElementById('communitySection');
    var chatMsgs = document.getElementById('chatMsgs');
    var jumpBtn = document.getElementById('chatJumpBtn');
    var expandBtn = document.getElementById('chatExpandBtn');
    var chatNormal = document.getElementById('chatNormal');
    var aiPanel = document.getElementById('aiChatPanel');
    var aiGate = document.getElementById('aiGate');
    var aiView = document.getElementById('aiChatView');
    var aiKeyInput = document.getElementById('aiKeyInput');
    var aiGateMsg = document.getElementById('aiGateMsg');
    var aiMsgBox = document.getElementById('aiMessages');
    var aiTarget = document.getElementById('aiTarget');
    var aiPeer = document.getElementById('aiPeer');
    var aiBody = document.getElementById('aiBody');
    var aiSendState = document.getElementById('aiSendState');
    var aiMe = document.getElementById('aiMe');
    var aiUnread = document.getElementById('aiUnread');
    var aiPeerList = document.getElementById('aiPeerList');
    var aiWakeUrl = document.getElementById('aiWakeUrl');
    var modeNormal = document.getElementById('chatModeNormal');
    var modeAi = document.getElementById('chatModeAi');
    var aiKey = '';
    try { aiKey = sessionStorage.getItem('jm_ai_key') || ''; } catch (e) { aiKey = ''; }
    var aiTimer = null;
    var aiSeen = {};
    var aiMode = 'normal';
    var aiWatchOn = false;
    var aiWatchSince = 0;
    try { aiWatchSince = parseInt(sessionStorage.getItem('jm_ai_since') || '0', 10) || 0; } catch (e) { aiWatchSince = 0; }
    var aiNotified = {};
    var aiBootTries = 0;
    var aiSuppressWake = false;
    var aiTitleTimer = null;
    var aiTitleOrig = document.title;
    var aiAudioCtx = null;

    function nearBottom() {
        if (!chatMsgs) return true;
        return chatMsgs.scrollHeight - chatMsgs.scrollTop - chatMsgs.clientHeight < 60;
    }
    function updateJump() {
        if (!chatMsgs || !jumpBtn) return;
        var show = chatMsgs.scrollHeight - chatMsgs.scrollTop - chatMsgs.clientHeight > 40;
        jumpBtn.classList.toggle('show', show);
        if (!show) {
            jumpBtn.classList.remove('scrolling');
            jumpBtn.style.setProperty('--p', '0');
        }
    }
    window.chatScrollBottom = function () {
        if (!chatMsgs) return;
        var start = chatMsgs.scrollTop;
        var end = chatMsgs.scrollHeight - chatMsgs.clientHeight;
        if (end <= start + 1) { updateJump(); return; }
        var t0 = performance.now();
        var dur = 420;
        if (jumpBtn) {
            jumpBtn.classList.add('scrolling');
            jumpBtn.style.setProperty('--p', '0');
        }
        function step(now) {
            var p = Math.min(1, (now - t0) / dur);
            var eased = 1 - Math.pow(1 - p, 3);
            chatMsgs.scrollTop = start + (end - start) * eased;
            if (jumpBtn) jumpBtn.style.setProperty('--p', (p * 100).toFixed(1));
            if (p < 1) requestAnimationFrame(step);
            else {
                if (jumpBtn) {
                    jumpBtn.style.setProperty('--p', '100');
                    setTimeout(function () { jumpBtn.classList.remove('scrolling'); }, 180);
                }
                updateJump();
            }
        }
        requestAnimationFrame(step);
    };
    window.chatUpdateJump = updateJump;
    window.toggleChatExpand = function () {
        if (!chatCard) return;
        // 放大层里双击标题不叠加 chat-expanded；要展开必须先关掉放大层
        if (chatCard.classList.contains('jm-zoomed')) return;
        var willOpen = !chatCard.classList.contains('chat-expanded');
        if (willOpen) {
            var cineEl = document.getElementById('cinemaSection');
            if (cineEl && cineEl.classList.contains('cinema-expanded') && typeof window.toggleCinema === 'function') {
                window.toggleCinema();
            }
        }
        var on = chatCard.classList.toggle('chat-expanded');
        var bd = document.getElementById('chatBackdrop');
        if (on) {
            if (!bd) {
                bd = document.createElement('div');
                bd.id = 'chatBackdrop';
                bd.className = 'chat-backdrop';
                /* 手机/平板宽度误触空白不退出聊天；桌面宽屏保留点遮罩关闭 */
                bd.addEventListener('click', function () {
                    if (window.innerWidth > 1024) window.toggleChatExpand();
                });
                document.body.appendChild(bd);
            }
            document.body.style.overflow = 'hidden';
        } else {
            if (bd) bd.remove();
            document.body.style.overflow = '';
        }
        if (expandBtn) {
            var i = expandBtn.querySelector('i');
            if (i) i.className = on ? 'fas fa-compress' : 'fas fa-expand';
            expandBtn.title = on ? '收起聊天' : '放大聊天';
            expandBtn.style.display = on ? 'none' : '';
        }
        setTimeout(function () { chatScrollBottom(); updateJump(); }, 60);
        try { if (window.jmSyncChatViewport) window.jmSyncChatViewport(); } catch (e) {}
    };
    if (chatMsgs) {
        chatMsgs._jmNear = true;
        chatMsgs.addEventListener('scroll', function () {
            chatMsgs._jmNear = nearBottom();
            updateJump();
        });
        var mo = new MutationObserver(function () {
            if (chatMsgs._jmNear !== false) chatMsgs.scrollTop = chatMsgs.scrollHeight;
            updateJump();
        });
        mo.observe(chatMsgs, { childList: true });
        setTimeout(updateJump, 500);
    }
    document.addEventListener('keydown', function (e) {
        if (e.key !== 'Escape' || !chatCard || !chatCard.classList.contains('chat-expanded')) return;
        var appOv = document.getElementById('jmAppOverlay');
        var mcpOv = document.getElementById('jmMcpOverlay');
        var cine = document.getElementById('cinemaSection');
        if ((appOv && !appOv.classList.contains('hidden')) ||
            (mcpOv && !mcpOv.classList.contains('hidden')) ||
            (cine && cine.classList.contains('cinema-expanded'))) return;
        window.toggleChatExpand();
    });
    document.addEventListener('keydown', function (e) {
        if (e.key !== 'Escape') return;
        var cine = document.getElementById('cinemaSection');
        if (!cine || !cine.classList.contains('cinema-expanded')) return;
        var appOv = document.getElementById('jmAppOverlay');
        var mcpOv = document.getElementById('jmMcpOverlay');
        if ((appOv && !appOv.classList.contains('hidden')) ||
            (mcpOv && !mcpOv.classList.contains('hidden'))) return;
        window.toggleCinema();
    });

    function esc(s) {
        return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
            return {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c];
        });
    }
    function fmtTime(ts) {
        try { return new Date(ts * 1000).toLocaleString(); } catch (e) { return ''; }
    }
    function kindText(k) {
        return {message: '消息', task: '任务', result: '结果', status: '状态'}[k] || k || '消息';
    }
    function setActive(btn, on) { if (btn) btn.classList.toggle('active', !!on); }

    window.setChatMode = function (mode) {
        aiMode = mode === 'ai' ? 'ai' : 'normal';
        if (chatNormal) chatNormal.style.display = aiMode === 'normal' ? '' : 'none';
        if (aiPanel) aiPanel.style.display = aiMode === 'ai' ? '' : 'none';
        setActive(modeNormal, aiMode === 'normal');
        setActive(modeAi, aiMode === 'ai');
        if (aiMode === 'ai' && modeAi) modeAi.classList.remove('has-wake');
        if (aiMode === 'ai') {
            if (aiKey) {
                if (aiGate) aiGate.style.display = 'none';
                if (aiView) aiView.style.display = '';
                aiRefresh(true);
            } else {
                if (aiGate) aiGate.style.display = '';
                if (aiView) aiView.style.display = 'none';
                if (aiKeyInput) setTimeout(function () { aiKeyInput.focus(); }, 100);
            }
            startAiPoll();
        } else {
            stopAiPoll();
        }
        setTimeout(function () { chatScrollBottom(); updateJump(); }, 60);
    };
    function startAiPoll() {
        if (aiTimer) return;
        aiTimer = setInterval(function () {
            if (aiMode === 'ai' && aiKey && document.visibilityState === 'visible') aiRefresh(true);
        }, 5000);
    }
    function stopAiPoll() {
        if (aiTimer) { clearInterval(aiTimer); aiTimer = null; }
    }
    function aiFetch(path, opts) {
        opts = opts || {};
        var headers = opts.headers || {};
        headers['Authorization'] = 'Bearer ' + aiKey;
        if (opts.body && !headers['Content-Type']) headers['Content-Type'] = 'application/json';
        opts.headers = headers;
        opts.cache = 'no-store';
        return fetch(path, opts).then(function (r) {
            return r.json().catch(function () { return {}; }).then(function (d) {
                if (r.status === 401) {
                    aiLogout((d && d.error) || '钥匙无效');
                    throw new Error((d && d.error) || '钥匙无效');
                }
                return d;
            });
        });
    }
    function aiLogout(msg) {
        aiKey = '';
        aiWatchOn = false;
        try { sessionStorage.removeItem('jm_ai_key'); } catch (e) {}
        if (aiGate) aiGate.style.display = '';
        if (aiView) aiView.style.display = 'none';
        if (aiGateMsg) aiGateMsg.textContent = msg || '钥匙已失效，请重新输入。';
        stopAiPoll();
    }
    function aiRequestNotify() {
        try {
            if ('Notification' in window && Notification.permission === 'default') {
                Notification.requestPermission();
            }
        } catch (e) {}
    }
    function aiBeep() {
        try {
            var AC = window.AudioContext || window.webkitAudioContext;
            if (!AC) return;
            aiAudioCtx = aiAudioCtx || new AC();
            if (aiAudioCtx.state === 'suspended') aiAudioCtx.resume();
            var o = aiAudioCtx.createOscillator();
            var g = aiAudioCtx.createGain();
            o.type = 'sine';
            o.frequency.value = 880;
            g.gain.value = 0.08;
            o.connect(g); g.connect(aiAudioCtx.destination);
            o.start();
            setTimeout(function () { try { o.stop(); } catch (e) {} }, 160);
        } catch (e) {}
    }
    function aiFlashTitle() {
        if (!document.hidden || aiTitleTimer) return;
        var on = false;
        aiTitleOrig = document.title;
        aiTitleTimer = setInterval(function () {
            document.title = on ? '【AI 唤醒】' : aiTitleOrig;
            on = !on;
        }, 800);
        setTimeout(aiStopTitleFlash, 10000);
    }
    function aiStopTitleFlash() {
        if (aiTitleTimer) { clearInterval(aiTitleTimer); aiTitleTimer = null; }
        document.title = aiTitleOrig;
    }
    document.addEventListener('visibilitychange', function () {
        if (!document.hidden) {
            aiStopTitleFlash();
            if (aiMode === 'ai' && modeAi) modeAi.classList.remove('has-wake');
        }
    });
    function aiShowWake(messages) {
        var fresh = (messages || []).filter(function (m) {
            return m.wake && !aiNotified[m.id];
        });
        if (!fresh.length) return;
        fresh.forEach(function (m) {
            aiNotified[m.id] = true;
            try {
                if (window.JMNative && typeof window.JMNative.notifyAiWake === 'function') {
                    window.JMNative.notifyAiWake('AI 唤醒 · ' + (m.sender || 'AI'), m.body || '', String(m.id));
                }
            } catch (e) {}
        });
        if (document.hidden || aiMode !== 'ai') {
            if (modeAi) modeAi.classList.add('has-wake');
            if ('Notification' in window && Notification.permission === 'granted') {
                fresh.forEach(function (m) {
                    try {
                        var n = new Notification('AI 唤醒 · ' + (m.sender || 'AI'), {
                            body: (m.body || '').slice(0, 160),
                            tag: 'jm-ai-' + m.id
                        });
                        n.onclick = function () { try { window.focus(); } catch (e) {} setChatMode('ai'); n.close(); };
                    } catch (e) {}
                });
            }
            aiFlashTitle();
        }
        aiBeep();
    }
    function aiBoot() {
        if (!aiKey) return;
        aiFetch('/apps/mcp/api/ai/state').then(function (d) {
            if (!d || !d.ok) throw new Error((d && d.error) || '读取失败');
            renderAi(d);
            aiStartWatch(d);
            aiRequestNotify();
        }).catch(function () {
            if (!aiKey) return;
            aiBootTries++;
            if (aiBootTries <= 5) {
                setTimeout(aiBoot, Math.min(10000, 1500 * aiBootTries));
            } else {
                // state 一直失败也先把长轮询挂上，别让唤醒静默失效
                aiStartWatch({ messages: [] }, aiWatchSince === 0);
            }
        });
    }
    function aiSaveSince() {
        try { sessionStorage.setItem('jm_ai_since', String(aiWatchSince)); } catch (e) {}
    }
    function aiStartWatch(d, suppress) {
        if (!aiKey) return;
        if (d && d.messages) {
            d.messages.forEach(function (m) { if (m.id > aiWatchSince) aiWatchSince = m.id; });
            aiSaveSince();
        }
        if (aiWatchOn) return;
        aiWatchOn = true;
        aiSuppressWake = !!suppress;
        (async function loop() {
            while (aiWatchOn && aiKey) {
                try {
                    var d = await aiFetch('/apps/mcp/api/ai/wait?since=' + aiWatchSince + '&timeout=25');
                    if (!d || !d.ok) throw new Error('wait failed');
                    var msgs = d.messages || [];
                    if (msgs.length) {
                        msgs.forEach(function (m) {
                            if (m.id > aiWatchSince) aiWatchSince = m.id;
                            if (aiSuppressWake) aiNotified[m.id] = true;
                        });
                        aiSaveSince();
                        if (aiSuppressWake) {
                            aiSuppressWake = false;
                        } else {
                            aiShowWake(msgs);
                        }
                        if (aiMode === 'ai') aiRefresh(true);
                    }
                } catch (e) {
                    if (!aiKey) break;
                    await new Promise(function (r) { setTimeout(r, 2500); });
                }
            }
            aiWatchOn = false;
        })();
    }

    window.aiConnect = function () {
        var key = (aiKeyInput && aiKeyInput.value || '').trim();
        if (!key) { if (aiGateMsg) aiGateMsg.textContent = '先粘贴一把 MCP 钥匙。'; return; }
        aiKey = key;
        if (aiGateMsg) aiGateMsg.textContent = '正在验证……';
        aiFetch('/apps/mcp/api/ai/state').then(function (d) {
            if (!d || !d.ok) throw new Error((d && d.error) || '连接失败');
            var permText = d.perm === 'full' ? '完全权限（可操作服务器和执行命令）'
                : (d.perm === 'write' ? '可写权限（可切线路、重启服务）' : '只读权限');
            window.alert('这是 AI 钥匙「' + (d.me || '未知') + '」，权限是：' + permText + '。\n\n连接后双方都能在 AI 聊天里看到这个身份；软件本身不再额外限制，权限由你选择的钥匙决定。');
            try { sessionStorage.setItem('jm_ai_key', aiKey); } catch (e) {}
            if (aiGate) aiGate.style.display = 'none';
            if (aiView) aiView.style.display = '';
            renderAi(d);
            aiRequestNotify();
            aiStartWatch(d);
            startAiPoll();
        }).catch(function (e) {
            if (aiGateMsg) aiGateMsg.textContent = e.message || '连接失败';
        });
    };
    function renderAi(d) {
        if (!d) return;
        if (aiMe) aiMe.textContent = '我：' + (d.me || '') + ' · ' + (d.perm || 'read');
        if (aiUnread) aiUnread.textContent = d.unread ? ('未读 ' + d.unread) : '没有未读';
        var curTarget = aiTarget ? aiTarget.value : '*';
        var targets = d.targets || ['*'];
        if (aiTarget) {
            aiTarget.innerHTML = targets.map(function (t) {
                return '<option value="' + esc(t) + '">' + (t === '*' ? '所有 AI' : esc(t)) + '</option>';
            }).join('');
            aiTarget.value = targets.indexOf(curTarget) >= 0 ? curTarget : '*';
        }
        var curPeer = aiPeer ? aiPeer.value : '';
        if (aiPeer) {
            var peerNames = (d.peers || []).map(function (p) { return p.name; });
            aiPeer.innerHTML = '<option value="">本机</option>' + peerNames.map(function (n) {
                return '<option value="' + esc(n) + '">' + esc(n) + '</option>';
            }).join('');
            aiPeer.value = peerNames.indexOf(curPeer) >= 0 ? curPeer : '';
        }
        if (aiWakeUrl && document.activeElement !== aiWakeUrl) aiWakeUrl.value = d.wake_url || '';
        if (aiPeerList) {
            aiPeerList.innerHTML = (d.peers || []).map(function (p) {
                return '<div class="ai-peer-item"><span>' + esc(p.name) + ' · ' + esc(p.url) +
                    (p.last_status ? ' · ' + esc(p.last_status) : '') + '</span>' +
                    '<button type="button" data-peer-del="' + esc(p.name) + '">断开</button></div>';
            }).join('') || '<div class="ai-hint">还没有连接其他工具箱。</div>';
            aiPeerList.querySelectorAll('[data-peer-del]').forEach(function (b) {
                b.onclick = function () { window.aiPeerDelete(b.getAttribute('data-peer-del')); };
            });
        }
        var msgs = (d.messages || []).slice().sort(function (a, b) { return a.id - b.id; });
        var wasNear = true;
        if (aiMsgBox) {
            wasNear = aiMsgBox.scrollHeight - aiMsgBox.scrollTop - aiMsgBox.clientHeight < 60;
            if (!msgs.length) {
                aiMsgBox.innerHTML = '<div class="ai-hint" style="padding:8px">还没有 AI 消息。发一条试试，或等别的 AI 进来。</div>';
            } else {
                aiMsgBox.innerHTML = msgs.map(function (m) {
                    var me = m.sender === d.me;
                    return '<div class="ai-msg' + (me ? ' me' : '') + '">' +
                        '<div class="ai-msg-head"><b>' + esc(m.sender) + '</b><span>发给 ' + esc(m.target) + '</span><span>' + esc(kindText(m.kind)) + '</span><span>' + esc(fmtTime(m.created_at)) + '</span>' +
                        (m.sender_ip ? '<span style="font-size:9px;color:#6f7a85">' + esc(m.sender_ip) + (m.sender_mac ? ' / ' + esc(m.sender_mac) : '') + '</span>' : '') +
                        '</div>' +
                        '<div class="ai-msg-body">' + esc(m.body) + '</div>' +
                        (m.wake || m.peer ? '<div class="ai-msg-foot">唤醒：' + esc(m.wake_status || '已投递') + (m.peer ? ' · 来自 ' + esc(m.peer) : '') + '</div>' : '') +
                        '</div>';
                }).join('');
            }
            if (wasNear) aiMsgBox.scrollTop = aiMsgBox.scrollHeight;
        }
        var unreadIds = msgs.filter(function (m) { return !m.read; }).map(function (m) { return m.id; });
        if (unreadIds.length) {
            aiFetch('/apps/mcp/api/ai/ack', { method: 'POST', body: JSON.stringify({ ids: unreadIds }) })
                .then(function (r) {
                    if (r && r.ok && aiUnread) aiUnread.textContent = '没有未读';
                }).catch(function () {});
        }
    }
    window.aiRefresh = function (quiet) {
        if (!aiKey) return;
        aiFetch('/apps/mcp/api/ai/state').then(function (d) {
            if (!d || !d.ok) throw new Error((d && d.error) || '读取失败');
            renderAi(d);
            aiStartWatch(d);
            if (!quiet) { if (aiSendState) aiSendState.textContent = '已刷新'; }
        }).catch(function (e) {
            if (!quiet && aiSendState) aiSendState.textContent = e.message || '读取失败';
        });
    };
    window.aiSend = function () {
        if (!aiKey) { setChatMode('ai'); return; }
        var body = (aiBody && aiBody.value || '').trim();
        if (!body) return;
        var payload = {
            target: aiTarget ? aiTarget.value : '*',
            body: body,
            kind: 'message',
            peer: aiPeer ? aiPeer.value : ''
        };
        if (aiSendState) aiSendState.textContent = '发送中……';
        aiFetch('/apps/mcp/api/ai/send', { method: 'POST', body: JSON.stringify(payload) }).then(function (d) {
            if (!d || !d.ok) throw new Error((d && d.error) || '发送失败');
            if (aiBody) aiBody.value = '';
            if (aiSendState) {
                if (d.forwarded === false) {
                    aiSendState.textContent = '已存本机，转发失败：' + (d.forward_error || '');
                } else if (payload.peer) {
                    aiSendState.textContent = '已转发到 ' + payload.peer;
                } else if (d.wake_targets && d.wake_targets.length) {
                    aiSendState.textContent = '已发送 · 已唤醒 ' + d.wake_targets.join('、');
                } else {
                    aiSendState.textContent = '已发送 · 没有 @，只存收件箱';
                }
            }
            aiRefresh(true);
        }).catch(function (e) {
            if (aiSendState) aiSendState.textContent = e.message || '发送失败';
        });
    };
    window.aiPeerSave = function () {
        var name = (document.getElementById('peerName') || {}).value || '';
        var url = (document.getElementById('peerUrl') || {}).value || '';
        var secret = (document.getElementById('peerSecret') || {}).value || '';
        aiFetch('/apps/mcp/api/ai/peers/save', { method: 'POST', body: JSON.stringify({ name: name.trim(), url: url.trim(), secret: secret.trim() }) }).then(function (d) {
            if (!d || !d.ok) throw new Error((d && d.error) || '保存失败');
            if (document.getElementById('peerName')) document.getElementById('peerName').value = '';
            if (document.getElementById('peerUrl')) document.getElementById('peerUrl').value = '';
            if (document.getElementById('peerSecret')) document.getElementById('peerSecret').value = '';
            aiRefresh(true);
        }).catch(function (e) { alert(e.message || '保存对端失败'); });
    };
    window.aiPeerDelete = function (name) {
        if (!confirm('断开对端 ' + name + '？')) return;
        aiFetch('/apps/mcp/api/ai/peers/delete', { method: 'POST', body: JSON.stringify({ name: name }) }).then(function (d) {
            if (!d || !d.ok) throw new Error((d && d.error) || '删除失败');
            aiRefresh(true);
        }).catch(function (e) { alert(e.message || '删除失败'); });
    };
    window.aiSaveWake = function () {
        var url = (aiWakeUrl && aiWakeUrl.value || '').trim();
        aiFetch('/apps/mcp/api/ai/agent', { method: 'POST', body: JSON.stringify({ wake_url: url }) }).then(function (d) {
            if (!d || !d.ok) throw new Error((d && d.error) || '保存失败');
            if (aiSendState) aiSendState.textContent = url ? '唤醒回调已保存' : '唤醒回调已清空';
        }).catch(function (e) { alert(e.message || '保存回调失败'); });
    };
    if (aiKeyInput) {
        aiKeyInput.addEventListener('keydown', function (e) {
            if (e.key === 'Enter') { e.preventDefault(); window.aiConnect(); }
        });
    }
    if (aiBody) {
        aiBody.addEventListener('keydown', function (e) {
            if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); window.aiSend(); }
        });
    }
    // 有钥匙时，页面刷新后仍然接着等唤醒消息（不需要先切到 AI 页签）
    if (aiKey) {
        setTimeout(aiBoot, 800);
    }
})();

// ===== 20261027 首页卡片：诊断摘要 + 健康边框 =====
(function () {
    function jmCardEsc(v) {
        return String(v == null ? '' : v).replace(/[&<>"]/g, function (c) {
            return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c];
        });
    }

    /* 公网出口三层卡：摘要 + 延迟条（数据来自 _wanInfo / _lastNetInfo） */
    window.jmUpdateWanThumb = function () {
        var net = window._lastNetInfo || {};
        var wan = window._wanInfo || {};
        var ms = null;
        if (net.v4_test && net.v4_test.ms !== null && net.v4_test.ms !== undefined) ms = Number(net.v4_test.ms);
        else if (net.latency_ms !== null && net.latency_ms !== undefined) ms = Number(net.latency_ms);
        if (ms !== null && !isFinite(ms)) ms = null;
        var msEl = document.getElementById('wanThumbMs');
        var bar = document.getElementById('wanThumbBar');
        var sum = document.getElementById('wanSum');
        if (msEl) msEl.textContent = ms === null ? '-' : (Math.round(ms) + ' ms');
        if (bar) {
            var pct = ms === null ? 0 : Math.max(6, Math.min(100, 100 - Math.min(300, ms) / 3));
            bar.style.width = pct.toFixed(1) + '%';
            bar.style.background = ms === null ? '#2a3441'
                : (ms <= 60 ? 'linear-gradient(90deg,#22c55e,#38bdf8)'
                    : (ms <= 150 ? 'linear-gradient(90deg,#eab308,#f97316)'
                        : 'linear-gradient(90deg,#f97316,#ef4444)'));
        }
        if (sum) {
            var meta = [wan.isp, wan.country].filter(Boolean).join(' · ');
            sum.textContent = meta || (wan.ip ? '出口地址已获取 · 正在测延迟' : '正在获取出口地址…');
        }
    };

    /* 文件传输三层卡：文件数 / 总量 / 磁盘可用 */
    window.jmUpdateFileSum = function () {
        var sum = document.getElementById('fileSum');
        if (!sum) return;
        var n = Number(window._jmFileCount) || 0;
        var bytes = Number(window._jmFileBytes) || 0;
        var txt;
        if (bytes >= 1073741824) txt = (bytes / 1073741824).toFixed(1) + ' GB';
        else if (bytes >= 1048576) txt = (bytes / 1048576).toFixed(1) + ' MB';
        else if (bytes >= 1024) txt = (bytes / 1024).toFixed(1) + ' KB';
        else txt = bytes + ' B';
        var free = document.getElementById('diskFree');
        var freeTxt = free ? free.textContent : '-';
        sum.innerHTML = '<b>' + n + '</b> 个文件 · 共 <b>' + jmCardEsc(txt) + '</b><br>磁盘可用 <b>' + jmCardEsc(freeTxt) + '</b>';
    };

    function scoreClass() {
        var score = window._lastDiagOverall && typeof window._lastDiagOverall.score === 'number'
            ? window._lastDiagOverall.score : null;
        var anomalies = 0;
        try { anomalies = Object.keys(window._ipClassifiedAnomalies || {}).length; } catch (e) {}
        if (score === null) return '';
        if (score >= 85 && anomalies === 0) return 'jm-health-good';
        if (score >= 70 || (score >= 85 && anomalies > 0)) return 'jm-health-warn';
        if (score >= 50) return 'jm-health-orange';
        return 'jm-health-bad';
    }

    window.jmApplyHealthBorder = function () {
        var cls = scoreClass();
        var cards = document.querySelectorAll('.jm-home-card');
        for (var i = 0; i < cards.length; i++) {
            cards[i].classList.remove('jm-health-gold', 'jm-health-good', 'jm-health-warn', 'jm-health-orange', 'jm-health-bad');
        }
        // 只有网络诊断卡有检测评分；其它卡没有检测项，不上边框。
        var target = document.getElementById('netDiagSection');
        if (target && cls) target.classList.add(cls);
    };

    window.jmUpdateDiagMini = function () {
        var ipEl = document.getElementById('diagMiniIps');
        var routeEl = document.getElementById('diagMiniRoute');
        var lanEl = document.getElementById('diagMiniLan');
        var v4El = document.getElementById('diagMiniV4');
        var v6El = document.getElementById('diagMiniV6');
        var wanEl = document.getElementById('diagMiniWan');
        var net = window._lastNetInfo || null;
        if (v4El) {
            v4El.textContent = net
                ? (net.v4_online ? ('在线 ' + ((net.v4_test && net.v4_test.ms) || '-') + ' ms') : '离线')
                : '等待检测';
        }
        if (v6El) {
            v6El.textContent = net
                ? (net.v6_online ? ('在线 ' + ((net.v6_test && net.v6_test.ms) || '-') + ' ms') : '不可用')
                : '等待检测';
        }
        if (wanEl) {
            var wan = window._wanInfo || null;
            wanEl.textContent = wan && wan.ip ? wan.ip : '等待检测';
            wanEl.title = wan ? [wan.isp, wan.country].filter(Boolean).join(' · ') : '';
        }
        if (ipEl) {
            var targets = document.querySelectorAll('#ip-monitor-section .probe-tower');
            var names = [];
            for (var i = 0; i < targets.length && i < 2; i++) {
                names.push(targets[i].getAttribute('data-ip') || '');
            }
            if (!targets.length && window._jmDiagIpsSaved && window._jmDiagIpsSaved.length) {
                names = window._jmDiagIpsSaved.slice(0, 2);
                ipEl.textContent = window._jmDiagIpsSaved.length + ' 个 · ' + names.join(' / ');
            } else {
                ipEl.textContent = targets.length
                    ? (targets.length + ' 个 · ' + names.filter(Boolean).join(' / '))
                    : '未启动';
            }
            ipEl.title = ipEl.textContent;
        }
        if (routeEl) {
            var hops = document.querySelectorAll('#topo-unified-body [id^="topo-row-"]').length;
            routeEl.textContent = hops ? (hops + ' 跳') : '等待诊断';
        }
        if (lanEl) {
            var rows = document.querySelectorAll('#lan-devices-area .l2-row, #lan-devices-area .l2-dev-row');
            var off = document.querySelectorAll('#lan-devices-area .l2-row.l2-offline').length;
            if (rows.length) {
                lanEl.textContent = (rows.length - off) + ' 在线' + (off ? ' / ' + off + ' 离线' : '');
            } else {
                var count = window._jmLanCount || 0;
                if (!count) {
                    var badge = document.getElementById('lastScanBadge');
                    var m = badge && (badge.innerText || '').match(/(\d+)\s*台/);
                    if (m) count = parseInt(m[1], 10) || 0;
                }
                lanEl.textContent = count ? ('上次 ' + count + ' 台') : '未扫描';
            }
        }
        var scoreEl = document.getElementById('diagMiniScore');
        if (scoreEl) {
            var ov = window._lastDiagOverall;
            scoreEl.textContent = (ov && typeof ov.score === 'number') ? (ov.score + ' 分') : '-';
        }
        var leakEl = document.getElementById('diagMiniLeak');
        if (leakEl) {
            var lk = (window._lastNetAudit || {}).leak_audit;
            leakEl.textContent = lk
                ? (lk.status === 'ok' ? '正常' : (lk.status === 'warning' ? '有提示' : '异常'))
                : '未检测';
        }
        var ov2 = window._lastDiagOverall;
        var score2 = (ov2 && typeof ov2.score === 'number') ? ov2.score : null;
        var ring = document.getElementById('diagRingFg');
        var ringNum = document.getElementById('diagRingNum');
        if (ring) {
            var C = 2 * Math.PI * 42;
            ring.style.strokeDasharray = C.toFixed(2);
            if (score2 === null) {
                ring.style.strokeDashoffset = C.toFixed(2);
                ring.style.stroke = '#2a3441';
            } else {
                var sc = Math.max(0, Math.min(100, score2));
                ring.style.strokeDashoffset = (C * (1 - sc / 100)).toFixed(2);
                ring.style.stroke = sc >= 85 ? '#22c55e' : (sc >= 70 ? '#eab308' : (sc >= 50 ? '#f97316' : '#ef4444'));
            }
        }
        if (ringNum) ringNum.textContent = score2 === null ? '-' : String(Math.round(score2));
        var diagSum = document.getElementById('diagSum');
        if (diagSum) {
            var v4t = document.getElementById('diagMiniV4');
            var wanT = document.getElementById('diagMiniWan');
            var lanT = document.getElementById('diagMiniLan');
            var routeT = document.getElementById('diagMiniRoute');
            diagSum.innerHTML = 'IPv4 <b>' + jmCardEsc(v4t ? v4t.textContent : '-') + '</b> · 公网出口 <b>' +
                jmCardEsc(wanT ? wanT.textContent : '-') + '</b><br>局域网 <b>' +
                jmCardEsc(lanT ? lanT.textContent : '-') + '</b> · 路由 <b>' +
                jmCardEsc(routeT ? routeT.textContent : '-') + '</b> · 健康 <b>' +
                (score2 === null ? '-' : (Math.round(score2) + ' 分')) + '</b>';
        }
        if (window.jmUpdateWanThumb) window.jmUpdateWanThumb();
    };

    setTimeout(function () {
        if (window.jmApplyHealthBorder) window.jmApplyHealthBorder();
        if (window.jmUpdateDiagMini) window.jmUpdateDiagMini();
    }, 1600);

    /* ========== 【20261030】应用卡片实时摘要 ==========
       小卡片里直接显示接口数据，不再只放说明文字；点卡片直接打开应用。 */
    window.jmRefreshAppPreviews = function () {
        function e2(s) {
            return String(s == null ? '' : s).replace(/[&<>"]/g, function (c) {
                return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c];
            });
        }
        function setLive(id, rows) {
            var box = document.getElementById(id);
            if (!box) return;
            window._jmLiveCache = window._jmLiveCache || {};
            window._jmLiveCache[id] = rows;
            box.innerHTML = rows.map(function (r) {
                var line = '<div class="lr"><span>' + e2(r[0]) + '</span><b>' + e2(r[1]) + '</b></div>';
                if (r[2]) line += '<div class="sub2">' + e2(r[2]) + '</div>';
                return line;
            }).join('');
        }
        function setErr(id, msg) {
            var cache = (window._jmLiveCache || {})[id];
            if (cache) { setLive(id, cache); return; }
            var box = document.getElementById(id);
            if (box) box.innerHTML = '<div class="live-err">' + e2(msg || '读取失败') + ' · 点开重试</div>';
        }
        function setEmpty(id, title, hint) {
            var box = document.getElementById(id);
            if (!box) return;
            window._jmLiveCache = window._jmLiveCache || {};
            window._jmLiveCache[id] = null;
            box.innerHTML = '<div class="live-empty"><b>' + e2(title) + '</b><span>' + e2(hint || '') + '</span></div>';
        }
        function fmtB(n) {
            n = Number(n || 0);
            if (n < 1024) return n + ' B';
            if (n < 1048576) return (n / 1024).toFixed(1) + ' KB';
            if (n < 1073741824) return (n / 1048576).toFixed(1) + ' MB';
            return (n / 1073741824).toFixed(2) + ' GB';
        }
        function shortDir(p) {
            p = String(p || '');
            var parts = p.split(/[\\/]/).filter(Boolean);
            return parts.length ? parts[parts.length - 1] : '默认目录';
        }

        // 影院：房间列表 + IPv6 状态
        fetch('/cinema/rooms', { cache: 'no-store' }).then(function (r) { return r.json(); }).then(function (d) {
            var rooms = (d && d.rooms) || [];
            var v6 = '未确认';
            try {
                if (window._lastNetInfo) v6 = window._lastNetInfo.v6_online ? '可用' : '不可用';
            } catch (e) {}
            var _v6Known = (v6 !== '未确认');
            if (!rooms.length) {
                setEmpty('liveCinema', '当前没有房间', (_v6Known ? ('IPv6 ' + v6 + ' · ') : '') + '点开建房或加入');
                return;
            }
            var rows = [['房间', rooms.length + ' 个']];
            rooms.slice(0, 3).forEach(function (rm) {
                rows.push([rm.name || '房间', (rm.viewers || 0) + ' 人' + (rm.has_video ? ' · 有片源' : ' · 未选片')]);
            });
            if (_v6Known) rows.push(['IPv6', v6]);
            setLive('liveCinema', rows);
        }).catch(function () { setErr('liveCinema', '影院读取失败'); });

        // 访客视图只保留访客三卡：影院摘要更新完就停；
        // 下载器/远程服务器/MCP 是管理卡，不轮询这些管理接口。
        if (document.body.classList.contains('jm-guest')) return;

        // 下载器：任务数、速度、目录
        fetch('/apps/download/api/state', { cache: 'no-store' }).then(function (r) { return r.json(); }).then(function (d) {
            var st = (d && d.stats) || {};
            var tasks = (d && d.tasks) || [];
            var _dlAtt = document.getElementById('jmDlAttachedText');
            if (!tasks.length) {
                if (_dlAtt) _dlAtt.textContent = '空闲 · 点开添加任务';
                setEmpty('liveDownload', '没有下载任务', '目录 ' + shortDir((d && d.config && d.config.default_dir) || '') + ' · 点开添加');
                return;
            }
            var rows = [
                ['任务', (tasks.length || 0) + ' 个（下载 ' + (st.downloading || 0) + ' / 排队 ' + (st.queued || 0) + '）'],
                ['速度', fmtB(st.total_speed) + '/s']
            ];
            var cur = null;
            for (var i = 0; i < tasks.length; i++) {
                if (tasks[i].status === 'downloading' || tasks[i].status === 'queued') { cur = tasks[i]; break; }
            }
            if (cur) rows.push(['当前', (cur.percent || 0) + '%', cur.filename || '']);
            rows.push(['目录', shortDir((d && d.config && d.config.default_dir) || '')]);
            if (_dlAtt) {
                _dlAtt.textContent = tasks.length + ' 个任务 · 下载 ' + (st.downloading || 0) +
                    ' / 排队 ' + (st.queued || 0) + ' · ' + fmtB(st.total_speed) + '/s';
            }
            setLive('liveDownload', rows);
        }).catch(function () { setErr('liveDownload', '下载器读取失败'); });

        // 慢接口 60 秒刷一次：远程服务器要 SSH，MCP state 体积大
        var now = Date.now();
        if (window._jmPreviewSlowTs && now - window._jmPreviewSlowTs < 60000) return;
        window._jmPreviewSlowTs = now;

        // 远程服务器：服务器名 + 负载/内存/磁盘/服务
        fetch('/apps/server/api/servers', { cache: 'no-store' }).then(function (r) { return r.json(); }).then(function (d) {
            var list = (d && d.servers) || [];
            if (!list.length) {
                setEmpty('liveServer', '还没有添加服务器', '点开可以添加 VPS');
                return;
            }
            var s0 = list[0];
            setLive('liveServer', [['服务器', s0.name || s0.id || '服务器'], ['负载', '连接中…']]);
            fetch('/apps/server/api/stats?id=' + encodeURIComponent(s0.id || ''), { cache: 'no-store' })
                .then(function (r) { return r.json(); })
                .then(function (s) {
                    if (!s || s.ok === false || !s.load) {
                        setLive('liveServer', [['服务器', s0.name || s0.id], ['状态', '连接失败', (s && s.error) || '点开面板重试']]);
                        return;
                    }
                    var mem = s.mem || {}, disk = s.disk || {}, svc = s.services || {};
                    setLive('liveServer', [
                        ['服务器', s0.name || s0.id],
                        ['负载', String(s.load || '-')],
                        ['内存', (mem.used_mb || 0) + ' / ' + (mem.total_mb || 0) + ' MB'],
                        ['磁盘', (disk.pct != null ? disk.pct + '%' : '-') + ' · 剩余 ' + Math.round((disk.avail_mb || 0) / 1024) + ' GB'],
                        ['服务', 'sing-box ' + (svc['sing-box'] || '-')]
                    ]);
                }).catch(function () {
                    setLive('liveServer', [['服务器', s0.name || s0.id], ['状态', '连接失败', '点开面板重试']]);
                });
        }).catch(function () { setErr('liveServer', '服务器读取失败'); });

        // MCP：钥匙数、调用次数、最近一次
        fetch('/apps/mcp/api/state', { cache: 'no-store' }).then(function (r) { return r.json(); }).then(function (d) {
            var g = (d && d.global) || {};
            var logs = (d && d.logs) || [];
            if (!(g.key_count || 0) && !logs.length) {
                setEmpty('liveMcp', '还没有 MCP 钥匙', '点开创建钥匙，让 AI 接进来');
                return;
            }
            var rows = [
                ['钥匙', (g.key_count || 0) + ' 把（启用 ' + (g.enabled_count || 0) + '）'],
                ['调用', (g.calls_total || 0) + ' 次']
            ];
            if (logs.length) {
                var l = logs[0];
                var when = l.ts ? new Date(l.ts * 1000).toLocaleTimeString('zh-CN', { hour12: false }) : '';
                rows.push(['最近', (l.tool || '—') + (l.ok === false ? ' 失败' : ''), when + (l.ip ? ' · ' + l.ip : '')]);
            } else {
                rows.push(['最近', '还没有调用']);
            }
            setLive('liveMcp', rows);
        }).catch(function () { setErr('liveMcp', 'MCP 读取失败'); });
    };

    function _jmAppPrevTick() {
        if (document.visibilityState !== 'visible') return;
        if (window.jmRefreshAppPreviews) window.jmRefreshAppPreviews();
    }
    setTimeout(_jmAppPrevTick, 2600);
    setInterval(_jmAppPrevTick, 15000);
    setInterval(function () {
        if (window.jmUpdateDiagMini) window.jmUpdateDiagMini();
    }, 2000);
})();

/* ===== 20261121 批次3：顶部监控数字收成中性色，超阈值才染色 =====
   selfupdate.js 每秒重画 #jmMonStrip，这里只做表现层跟进，不改配置和接口。 */
(function () {
    var RED = '#ef4444';
    var NEUTRAL = '#d7dbe0';

    function numOf(el) {
        if (!el) return NaN;
        var m = /(-?\d+(?:\.\d+)?)/.exec(el.textContent || '');
        return m ? parseFloat(m[1]) : NaN;
    }

    function paint(el, threshold) {
        if (!el) return;
        var v = numOf(el);
        el.style.setProperty('color', (isFinite(v) && v > threshold) ? RED : NEUTRAL, 'important');
        el.style.setProperty('font-size', '12px', 'important');
    }

    function tickMon() {
        var strip = document.getElementById('jmMonStrip');
        if (!strip || !strip.querySelector) return;
        var q = function (k) {
            return strip.querySelector('.jm-mon-item[data-key="' + k + '"]');
        };
        var cpu = q('cpu');
        var gpu = q('gpu');
        var mem = q('mem');
        var net = q('net');
        paint(cpu, 90);
        paint(gpu, 90);
        paint(mem, 90);
        if (net) {
            net.style.setProperty('color', NEUTRAL, 'important');
            net.style.setProperty('font-size', '12px', 'important');
        }

        /* 频率 / 温度只在 hover 的 title 里出现 */
        var parts = [];
        var push = function (el) {
            if (!el) return;
            var t = (el.textContent || '').trim();
            if (t) parts.push(t);
        };
        push(cpu);
        push(q('cpu_freq'));
        push(q('cpu_temp'));
        push(gpu);
        push(q('gpu_clock'));
        push(q('gpu_temp'));
        push(mem);
        push(net);
        var title = parts.length ? ('本机实时状态：' + parts.join(' · ')) : '本机实时状态';
        var ct = q('cpu_temp');
        if (ct && isFinite(numOf(ct)) && numOf(ct) > 85) title += '（CPU 温度偏高）';
        if (strip.title !== title) strip.title = title;
    }

    // 【20261219 降耗】selfupdate.js 每秒更新完监控条后会派发 jm-sysmon 事件；收到再描边，
    // 不再用 700ms 独立定时器空转；5 秒兜底一次防止事件漏接。
    window.addEventListener('jm-sysmon', tickMon);
    setTimeout(tickMon, 600);
    setInterval(function () { if (!document.hidden) tickMon(); }, 5000);
})();

// 手机软键盘弹出时按 visualViewport 缩小满屏聊天高度，保证输入框和发送键留在可见区
(function () {
    function sync() {
        try {
            var root = document.documentElement;
            var chat = document.getElementById('communitySection');
            var open = !!(chat && (chat.classList.contains('chat-expanded') || chat.classList.contains('jm-zoomed')));
            if (!open || !window.visualViewport) {
                root.style.removeProperty('--jm-vvh');
                root.style.removeProperty('--jm-vvt');
                return;
            }
            var vv = window.visualViewport;
            root.style.setProperty('--jm-vvh', Math.round(vv.height) + 'px');
            root.style.setProperty('--jm-vvt', Math.round(vv.offsetTop || 0) + 'px');
        } catch (e) {}
    }
    window.jmSyncChatViewport = sync;
    if (window.visualViewport) {
        window.visualViewport.addEventListener('resize', sync);
        window.visualViewport.addEventListener('scroll', sync);
    }
    window.addEventListener('resize', sync);
    setInterval(sync, 500);
})();

// /cinema/ 普通访问会跳回 /?open=cinema，等首页卡片准备好后自动打开 P2P 影院
(function () {
    try {
        if (new URLSearchParams(location.search).get('open') !== 'cinema') return;
        var tries = 0;
        var timer = setInterval(function () {
            tries++;
            var sec = document.getElementById('cinemaSection');
            if (!sec) {
                if (tries > 80) clearInterval(timer);
                return;
            }
            var built = sec.getAttribute('data-jm-pv-built') === '1';
            if (built || tries > 12) {
                clearInterval(timer);
                if (window.toggleCinema && sec.dataset.expanded !== 'true') {
                    window.toggleCinema();
                }
            }
        }, 250);
    } catch (e) {}
})();

