/* 文件传输右侧预览（2026-12-18）
   - 鼠标悬停自动预览（默认开启，localStorage 持久化）；关闭后单击文件预览
   - 单击始终只在右侧预览，不再打开整个 App 的全屏播放器层
   - 图片/文本/PDF 直读；音频、视频默认静音；视频显示每 10% 进度共 10 帧雪碧图（后端内存缓存）
   - 压缩包只显示虚拟目录树，不落盘、不解压；有密码先输入密码，口令只校验、不保存到磁盘
*/
(function () {
  'use strict';

  var HOVER_KEY = 'jm.filePreviewHover';
  var VIDEO_EXTS = ['mp4', 'webm', 'mov', 'avi', 'mkv', 'm4v', '3gp'];
  var AUDIO_EXTS = ['mp3', 'wav', 'ogg', 'flac', 'aac', 'm4a', 'wma'];
  var IMAGE_EXTS = ['jpg', 'jpeg', 'png', 'gif', 'bmp', 'webp', 'svg', 'ico'];
  var TEXT_EXTS = ['txt', 'md', 'markdown', 'json', 'xml', 'html', 'htm', 'css', 'scss', 'less', 'js', 'jsx', 'ts', 'tsx',
    'py', 'java', 'c', 'cpp', 'h', 'hpp', 'cs', 'go', 'rs', 'sh', 'bat', 'cmd', 'log', 'yaml', 'yml', 'toml', 'ini',
    'cfg', 'conf', 'env', 'csv', 'tsv', 'sql', 'srt', 'vtt', 'properties', 'lua', 'php', 'vue', 'nfo', 'rst', 'tex',
    'diff', 'patch', 'gitignore', 'dockerignore', 'editorconfig'];
  var TEXT_BASENAMES = ['readme', 'license', 'licence', 'makefile', 'dockerfile', 'procfile', 'gemfile', 'rakefile',
    'changelog', 'authors', 'notice', 'copying'];
  var ARCHIVE_RE = /\.(zip|tar|tar\.gz|tgz|tar\.bz2|tbz2?|tar\.xz|txz|7z|rar)$/i;
  var MAX_RENDER_NODES = 2500;

  var pane = null;
  var body = null;
  var list = null;
  var toggle = null;
  var wired = false;
  var st = {
    fid: '',
    name: '',
    size: 0,
    hover: true,
    loaded: false,
    selectedFid: '',
    hoverRow: null,
    lastHoverRow: null,
    hoverTimer: null,
    seq: 0,
    abort: null,
    storyAbort: null,
    storyCache: {},
    storyOrder: [],
    archiveCache: {},
    mediaPaused: false
  };

  function $(id) { return document.getElementById(id); }

  function kindOf(name) {
    var s = String(name || '').toLowerCase();
    if (ARCHIVE_RE.test(s)) return 'archive';
    var base = s.split('/').pop().split('\\').pop();
    if (base.indexOf('.') < 0 && TEXT_BASENAMES.indexOf(base) >= 0) return 'text';
    var ext = s.indexOf('.') >= 0 ? s.split('.').pop() : '';
    if (VIDEO_EXTS.indexOf(ext) >= 0) return 'video';
    if (AUDIO_EXTS.indexOf(ext) >= 0) return 'audio';
    if (IMAGE_EXTS.indexOf(ext) >= 0) return 'image';
    if (ext === 'pdf') return 'pdf';
    if (TEXT_EXTS.indexOf(ext) >= 0) return 'text';
    return 'other';
  }

  function fmtBytes(n) {
    n = Number(n) || 0;
    if (n >= 1073741824) return (n / 1073741824).toFixed(1) + ' GB';
    if (n >= 1048576) return (n / 1048576).toFixed(1) + ' MB';
    if (n >= 1024) return (n / 1024).toFixed(1) + ' KB';
    return n + ' B';
  }

  function extLabel(name) {
    var s = String(name || '');
    var m = s.match(/\.(tar\.gz|tar\.bz2|tar\.xz)$/i);
    if (m) return m[1].toUpperCase();
    return s.indexOf('.') >= 0 ? s.split('.').pop().toUpperCase() : '文件';
  }

  function rowInfo(tr) {
    if (!tr) return null;
    var fid = tr.getAttribute ? tr.getAttribute('data-fid') : '';
    if (!fid) return null;
    var name = tr.getAttribute('data-name') || fid;
    var size = Number(tr.getAttribute('data-size') || 0);
    return { fid: fid, name: name, size: isFinite(size) ? size : 0, row: tr };
  }

  function mediaUrl(fid) {
    return '/transfer/preview/media/' + encodeURIComponent(fid);
  }

  function clearHoverTimer() {
    if (st.hoverTimer) {
      clearTimeout(st.hoverTimer);
      st.hoverTimer = null;
    }
  }

  function abortStoryboard() {
    if (st.storyAbort) {
      try { st.storyAbort.abort(); } catch (e) {}
      st.storyAbort = null;
    }
  }

  function abortPending() {
    if (st.abort) {
      try { st.abort.abort(); } catch (e) {}
      st.abort = null;
    }
    abortStoryboard();
  }

  function stopMedia() {
    if (!body) return;
    try {
      body.querySelectorAll('video,audio').forEach(function (el) {
        try { el.pause(); } catch (e) {}
        try { el.removeAttribute('src'); el.load(); } catch (e) {}
      });
    } catch (e) {}
    st.mediaPaused = true;
  }

  function pauseMediaOnly() {
    if (!body) return;
    try {
      body.querySelectorAll('video,audio').forEach(function (el) {
        try { el.pause(); } catch (e) {}
      });
    } catch (e) {}
    st.mediaPaused = true;
  }

  function highlightRow(tr) {
    if (!list) return;
    list.querySelectorAll('tr.jm-file-selected, tr.jm-file-hover').forEach(function (r) {
      r.classList.remove('jm-file-selected');
      r.classList.remove('jm-file-hover');
    });
    var target = (tr && tr.isConnected && list.contains(tr)) ? tr : null;
    // 列表每 5 秒重建 tbody；如果行已被替换，按 fid 找回当前行，避免高亮加到脱离 DOM 的旧行
    if (!target && st.selectedFid) {
      var rows = list.querySelectorAll('tr.jm-file-row');
      for (var i = 0; i < rows.length; i++) {
        if (rows[i].getAttribute('data-fid') === st.selectedFid) { target = rows[i]; break; }
      }
    }
    if (target && target.classList) target.classList.add('jm-file-selected');
  }

  function emptyMarkup() {
    return '<div class="jm-file-detail-empty">' +
      '<i class="far fa-file-alt"></i>' +
      '<b>未选择文件</b>' +
      '<span id="jmFdEmptyHint">' + (st.hover ? '鼠标停在文件上，或单击文件在右侧预览' : '单击文件在右侧预览') + '</span>' +
      '</div>';
  }

  function resetEmpty() {
    st.fid = '';
    st.name = '';
    st.size = 0;
    st.loaded = false;
    st.selectedFid = '';
    if (body) body.innerHTML = emptyMarkup();
  }

  function updateEmptyHint() {
    var hint = $('jmFdEmptyHint');
    if (hint) hint.textContent = st.hover ? '鼠标停在文件上，或单击文件在右侧预览' : '单击文件在右侧预览';
  }

  function appendDetailHead(container, info, kind) {
    var head = document.createElement('div');
    head.className = 'jm-fd-head';
    var ico = document.createElement('i');
    var iconMap = {
      archive: 'fa-file-archive', video: 'fa-video', audio: 'fa-music', image: 'fa-image',
      pdf: 'fa-file-pdf', text: 'fa-file-alt', other: 'fa-file'
    };
    ico.className = 'fas ' + (iconMap[kind] || 'fa-file') + ' jm-fd-ico';
    var nm = document.createElement('b');
    nm.className = 'jm-fd-name';
    nm.textContent = info.name;
    nm.title = info.name;
    head.appendChild(ico);
    head.appendChild(nm);
    container.appendChild(head);

    var meta = document.createElement('div');
    meta.className = 'jm-fd-meta';
    var labels = ['大小', '类型'];
    var values = [fmtBytes(info.size) || '—', extLabel(info.name)];
    for (var i = 0; i < labels.length; i++) {
      var l = document.createElement('span');
      l.textContent = labels[i];
      var v = document.createElement('b');
      v.textContent = values[i];
      meta.appendChild(l);
      meta.appendChild(v);
    }
    container.appendChild(meta);
  }

  function makeNotice(text, cls) {
    var d = document.createElement('div');
    d.className = 'jm-fd-notice' + (cls ? ' ' + cls : '');
    d.textContent = text;
    return d;
  }

  function makeDownloadLink(fid, label) {
    var a = document.createElement('a');
    a.className = 'jm-fd-download-link';
    a.href = '/transfer/dl/' + encodeURIComponent(fid);
    a.target = '_blank';
    a.rel = 'noopener';
    a.textContent = label || '下载文件';
    return a;
  }

  function renderDetail(info) {
    body.textContent = '';
    var kind = kindOf(info.name);
    appendDetailHead(body, info, kind);
    var box = document.createElement('div');
    box.className = 'jm-fd-preview';
    body.appendChild(box);
    if (kind === 'archive') renderArchiveFlow(box, info);
    else if (kind === 'image') renderImage(box, info);
    else if (kind === 'video') renderVideo(body, box, info);
    else if (kind === 'audio') renderAudio(box, info);
    else if (kind === 'text') renderText(box, info);
    else if (kind === 'pdf') renderPdf(box, info);
    else {
      box.appendChild(makeNotice('这个格式不支持在线预览'));
      box.appendChild(makeDownloadLink(info.fid, '下载查看'));
    }
  }

  /* ---------- 图片 ---------- */

  function renderImage(box, info) {
    box.classList.add('jm-fd-media-box');
    var loading = makeNotice('正在加载图片…', 'jm-fd-loading');
    box.appendChild(loading);
    var img = document.createElement('img');
    img.className = 'jm-fd-img';
    img.alt = info.name;
    img.decoding = 'async';
    img.onload = function () {
      if (loading.parentNode) loading.parentNode.removeChild(loading);
    };
    img.onerror = function () {
      if (loading.parentNode) loading.parentNode.removeChild(loading);
      if (img.parentNode) img.parentNode.removeChild(img);
      box.appendChild(makeNotice('图片加载失败或格式无法显示'));
      box.appendChild(makeDownloadLink(info.fid, '下载原图'));
    };
    box.appendChild(img);
    img.src = mediaUrl(info.fid);
  }

  /* ---------- 音频（默认静音、不自动播放） ---------- */

  function renderAudio(box, info) {
    var wrap = document.createElement('div');
    wrap.className = 'jm-fd-audio-wrap';
    var ico = document.createElement('i');
    ico.className = 'fas fa-music jm-fd-audio-ico';
    wrap.appendChild(ico);
    var audio = document.createElement('audio');
    audio.className = 'jm-fd-audio';
    audio.controls = true;
    audio.preload = 'metadata';
    audio.muted = true;
    audio.defaultMuted = true;
    audio.autoplay = false;
    audio.setAttribute('muted', '');
    audio.setAttribute('playsinline', '');
    audio.src = mediaUrl(info.fid);
    audio.addEventListener('error', function () {
      if (!wrap.querySelector('.jm-fd-notice')) {
        wrap.appendChild(makeNotice('这个音频浏览器无法直接播放，可下载后查看'));
      }
    });
    wrap.appendChild(audio);
    box.appendChild(wrap);
    box.appendChild(makeNotice('默认静音，点播放器上的音量按钮可取消静音', 'jm-fd-tip'));
  }

  /* ---------- 视频（默认静音；每 10% 进度 10 帧雪碧图） ---------- */

  function loadStoryboardImage(fid, sheet, loading, grid, story, video, attempt) {
    if (st.storyCache[fid]) {
      sheet.src = st.storyCache[fid];
      return;
    }
    var ctrl = new AbortController();
    st.storyAbort = ctrl;
    fetch('/transfer/preview/storyboard/' + encodeURIComponent(fid), {
      credentials: 'same-origin',
      signal: ctrl.signal
    }).then(function (r) {
      if (r.status === 429 && attempt < 2) {
        return { retry: true, wait: 650 * (attempt + 1) };
      }
      if (!r.ok) throw new Error('HTTP ' + r.status);
      return r.blob();
    }).then(function (res) {
      if (st.storyAbort === ctrl) st.storyAbort = null;
      if (res && res.retry) {
        if (!sheet.isConnected || st.fid !== fid) return;
        setTimeout(function () {
          if (sheet.isConnected && st.fid === fid) {
            loadStoryboardImage(fid, sheet, loading, grid, story, video, attempt + 1);
          }
        }, res.wait);
        return;
      }
      if (!sheet.isConnected || st.fid !== fid) return;
      var url = URL.createObjectURL(res);
      st.storyCache[fid] = url;
      st.storyOrder.push(fid);
      while (st.storyOrder.length > 16) {
        var old = st.storyOrder.shift();
        if (old === fid) { st.storyOrder.push(old); continue; }
        try { URL.revokeObjectURL(st.storyCache[old]); } catch (e) {}
        delete st.storyCache[old];
      }
      sheet.src = url;
    }).catch(function (e) {
      if (st.storyAbort === ctrl) st.storyAbort = null;
      if (e && e.name === 'AbortError') return;
      if (!sheet.isConnected || st.fid !== fid) return;
      if (typeof sheet.onerror === 'function') sheet.onerror();
    });
  }

  function renderVideo(host, box, info) {
    var video = document.createElement('video');
    video.className = 'jm-fd-video';
    video.controls = true;
    video.preload = 'metadata';
    video.muted = true;
    video.defaultMuted = true;
    video.autoplay = false;
    video.playsInline = true;
    video.setAttribute('muted', '');
    video.setAttribute('playsinline', '');
    video.src = mediaUrl(info.fid);
    var vErr = false;
    video.addEventListener('error', function () {
      if (vErr) return;
      vErr = true;
      if (box.parentNode) {
        var tip = makeNotice('浏览器可能无法直接解码这个视频，仍可查看下方进度画面或下载');
        box.parentNode.insertBefore(tip, box.nextSibling);
      }
    });
    box.appendChild(video);

    var storyHead = document.createElement('div');
    storyHead.className = 'jm-fd-story-head';
    storyHead.textContent = '进度画面（每 10% 一帧，共 10 帧）';
    host.appendChild(storyHead);

    var story = document.createElement('div');
    story.className = 'jm-fd-story';
    var loading = document.createElement('div');
    loading.className = 'jm-fd-story-loading';
    loading.textContent = '正在生成进度画面…';
    story.appendChild(loading);
    var sheet = document.createElement('img');
    sheet.className = 'jm-fd-story-img';
    sheet.alt = '视频每 10% 进度画面';
    sheet.decoding = 'async';
    story.appendChild(sheet);
    var grid = document.createElement('div');
    grid.className = 'jm-fd-story-grid';
    for (var i = 1; i <= 10; i++) {
      (function (pct) {
        var b = document.createElement('button');
        b.type = 'button';
        b.className = 'jm-fd-story-cell';
        b.title = '跳到 ' + pct + '%';
        var lab = document.createElement('span');
        lab.textContent = pct + '%';
        b.appendChild(lab);
        b.addEventListener('click', function (e) {
          e.preventDefault();
          e.stopPropagation();
          try {
            var dur = isFinite(video.duration) ? video.duration : 0;
            if (dur > 0) {
              video.currentTime = Math.max(0, Math.min(dur - 0.05, dur * pct / 100));
              var pr = video.play();
              if (pr && pr.catch) pr.catch(function () {});
            }
          } catch (err) {}
        });
        grid.appendChild(b);
      })(i);
    }
    story.appendChild(grid);
    sheet.onload = function () {
      if (loading.parentNode) loading.parentNode.removeChild(loading);
    };
    sheet.onerror = function () {
      if (loading.parentNode) loading.parentNode.removeChild(loading);
      if (grid.parentNode) grid.parentNode.removeChild(grid);
      sheet.style.display = 'none';
      if (!story.querySelector('.jm-fd-story-err')) {
        var err = document.createElement('div');
        err.className = 'jm-fd-story-err';
        err.textContent = '进度画面暂不可用';
        story.appendChild(err);
      }
    };
    loadStoryboardImage(info.fid, sheet, loading, grid, story, video, 0);
    host.appendChild(story);
    host.appendChild(makeNotice('默认静音；点进度格可跳到对应位置，可在播放器里取消静音', 'jm-fd-tip'));
  }

  /* ---------- 文本 / PDF ---------- */

  function renderText(box, info) {
    var loading = makeNotice('正在读取文本…', 'jm-fd-loading');
    box.appendChild(loading);
    var ctrl = new AbortController();
    st.abort = ctrl;
    var mySeq = st.seq;
    fetch('/transfer/preview/text/' + encodeURIComponent(info.fid), { credentials: 'same-origin', signal: ctrl.signal })
      .then(function (r) {
        if (!r.ok) {
          if (r.status === 401) throw new Error('需要验证后预览');
          throw new Error('读取失败（' + r.status + '）');
        }
        return r.json();
      })
      .then(function (d) {
        if (mySeq !== st.seq) return;
        st.abort = null;
        box.textContent = '';
        if (!d || !d.ok) {
          box.appendChild(makeNotice((d && d.msg) || '这个文件不是可预览的文本'));
          box.appendChild(makeDownloadLink(info.fid, '下载文件'));
          return;
        }
        var pre = document.createElement('pre');
        pre.className = 'jm-fd-text';
        var isCode = ['js', 'py', 'java', 'c', 'cpp', 'h', 'hpp', 'cs', 'go', 'rs', 'ts', 'css', 'html', 'xml', 'json', 'yaml', 'yml', 'sh', 'bat'].indexOf((extLabel(info.name) || '').toLowerCase()) >= 0;
        if (!isCode) pre.classList.add('jm-fd-text-wrap');
        pre.textContent = d.text || '';
        box.appendChild(pre);
        if (d.truncated) {
          box.appendChild(makeNotice('仅显示前 ' + Math.round((d.limit || 262144) / 1024) + ' KB（文件共 ' + fmtBytes(d.size) + '）'));
        }
      })
      .catch(function (e) {
        if (e && e.name === 'AbortError') return;
        if (mySeq !== st.seq) return;
        st.abort = null;
        box.textContent = '';
        box.appendChild(makeNotice((e && e.message) || '无法读取文件内容'));
      });
  }

  function renderPdf(box, info) {
    var frame = document.createElement('iframe');
    frame.className = 'jm-fd-pdf';
    frame.src = mediaUrl(info.fid);
    frame.title = info.name;
    box.appendChild(frame);
  }

  /* ---------- 压缩包虚拟目录 ---------- */

  function archiveFetch(info, password, onDone, onFail) {
    abortPending();
    var ctrl = new AbortController();
    st.abort = ctrl;
    var mySeq = st.seq;
    var payload = password ? { password: password } : {};
    fetch('/transfer/preview/archive/' + encodeURIComponent(info.fid), {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
      signal: ctrl.signal
    }).then(function (r) {
      return r.json().catch(function () { return { ok: false, msg: '压缩包预览失败（' + r.status + '）' }; });
    }).then(function (d) {
      if (mySeq !== st.seq) return;
      st.abort = null;
      onDone(d || {});
    }).catch(function (e) {
      if (e && e.name === 'AbortError') return;
      if (mySeq !== st.seq) return;
      st.abort = null;
      onFail(e);
    });
  }

  function renderArchiveFlow(box, info) {
    var cached = st.archiveCache[info.fid];
    if (cached && cached.ok && cached.root) {
      renderArchiveTree(box, cached);
      return;
    }
    box.textContent = '';
    box.appendChild(makeNotice('正在读取压缩包目录…', 'jm-fd-loading'));
    archiveFetch(info, '', function (d) {
      if (!d.ok) {
        box.textContent = '';
        box.appendChild(makeNotice(d.msg || '压缩包无法预览'));
        box.appendChild(makeDownloadLink(info.fid, '下载压缩包'));
        return;
      }
      if (d.needs_password) {
        renderArchiveLock(box, info, d.msg || '此压缩包有密码，请输入密码后预览目录');
        return;
      }
      if (d.root) {
        st.archiveCache[info.fid] = d;
        renderArchiveTree(box, d);
      } else {
        box.textContent = '';
        box.appendChild(makeNotice(d.msg || '压缩包目录为空'));
      }
    }, function (e) {
      box.textContent = '';
      box.appendChild(makeNotice('压缩包预览失败：' + ((e && e.message) || '网络错误')));
    });
  }

  function renderArchiveLock(box, info, msg) {
    box.textContent = '';
    var wrap = document.createElement('div');
    wrap.className = 'jm-fd-archive-lock';
    var icon = document.createElement('i');
    icon.className = 'fas fa-lock jm-fd-lock-ico';
    wrap.appendChild(icon);
    var title = document.createElement('b');
    title.className = 'jm-fd-lock-title';
    title.textContent = '此压缩包有密码';
    wrap.appendChild(title);
    var desc = document.createElement('p');
    desc.className = 'jm-fd-lock-desc';
    desc.textContent = msg || '输入密码后才能查看解压后的目录结构；仅虚拟预览，不会解压到磁盘。';
    wrap.appendChild(desc);
    var form = document.createElement('form');
    form.className = 'jm-fd-archive-form';
    var inp = document.createElement('input');
    inp.type = 'password';
    inp.id = 'jmFdArchivePwd';
    inp.placeholder = '压缩包密码';
    inp.autocomplete = 'off';
    inp.setAttribute('autocapitalize', 'off');
    inp.setAttribute('spellcheck', 'false');
    var btn = document.createElement('button');
    btn.type = 'submit';
    btn.textContent = '解锁预览';
    form.appendChild(inp);
    form.appendChild(btn);
    wrap.appendChild(form);
    var err = document.createElement('div');
    err.className = 'jm-fd-err';
    err.id = 'jmFdArchiveErr';
    err.style.display = 'none';
    wrap.appendChild(err);
    var tip = makeNotice('密码只用于校验，不会保存到磁盘；解锁后仅在本次页面会话内记住目录。', 'jm-fd-tip');
    wrap.appendChild(tip);
    box.appendChild(wrap);

    form.addEventListener('submit', function (e) {
      e.preventDefault();
      var pwd = inp.value || '';
      if (!pwd) {
        err.textContent = '请输入密码';
        err.style.display = 'block';
        try { inp.focus(); } catch (x) {}
        return;
      }
      btn.disabled = true;
      btn.textContent = '验证中…';
      err.style.display = 'none';
      archiveFetch(info, pwd, function (d) {
        if (!d.ok) {
          btn.disabled = false;
          btn.textContent = '解锁预览';
          err.textContent = d.msg || (d.code === 'bad_password' ? '密码错误，无法查看压缩包目录' : '压缩包无法预览');
          err.style.display = 'block';
          try { inp.focus(); inp.select && inp.select(); } catch (x) {}
          return;
        }
        if (d.needs_password) {
          btn.disabled = false;
          btn.textContent = '解锁预览';
          err.textContent = d.msg || '密码错误，无法查看压缩包目录';
          err.style.display = 'block';
          return;
        }
        if (d.root) {
          st.archiveCache[info.fid] = d;
          renderArchiveTree(box, d);
        }
      }, function (e2) {
        btn.disabled = false;
        btn.textContent = '解锁预览';
        err.textContent = '验证失败：' + ((e2 && e2.message) || '网络错误');
        err.style.display = 'block';
      });
    });
    setTimeout(function () { try { inp.focus(); } catch (e) {} }, 30);
  }

  function renderArchiveTree(box, data) {
    box.textContent = '';
    box.classList.add('jm-fd-archive-box');
    var stData = data.stats || {};
    var stats = document.createElement('div');
    stats.className = 'jm-fd-archive-stats';
    stats.textContent = String(data.format || 'ZIP').toUpperCase() + ' · ' +
      (stData.files || 0) + ' 个文件 · ' + (stData.dirs || 0) + ' 个文件夹 · 解压后 ' +
      fmtBytes(stData.size || 0) + (data.encrypted ? ' · 已解锁（仅本次页面会话）' : '');
    box.appendChild(stats);
    if (data.truncated) {
      box.appendChild(makeNotice('压缩包条目超过 ' + (data.entry_limit || 4000) + ' 项，只显示前 ' + (data.entry_limit || 4000) + ' 项'));
    }
    var scroll = document.createElement('div');
    scroll.className = 'jm-fd-tree-scroll';
    var count = { n: 0 };
    function buildNode(node, isRoot) {
      var li = document.createElement('li');
      count.n++;
      var row = document.createElement('div');
      row.className = 'jm-fd-node ' + (node.type === 'dir' ? 'is-dir' : 'is-file');
      var ic = document.createElement('i');
      if (isRoot) ic.className = 'fas fa-file-archive';
      else if (node.type === 'dir') ic.className = 'fas fa-folder';
      else ic.className = 'fas fa-file';
      row.appendChild(ic);
      var nm = document.createElement('span');
      nm.className = 'nm';
      nm.textContent = node.name || '';
      nm.title = node.name || '';
      row.appendChild(nm);
      if (node.type === 'dir') {
        if (!isRoot) {
          var cnt = document.createElement('span');
          cnt.className = 'sz';
          cnt.textContent = (node.files || 0) + ' 项';
          row.appendChild(cnt);
        }
      } else {
        var sz = document.createElement('span');
        sz.className = 'sz';
        sz.textContent = fmtBytes(node.size);
        row.appendChild(sz);
      }
      li.appendChild(row);
      if (node.type === 'dir' && node.children && node.children.length) {
        var ul = document.createElement('ul');
        ul.className = 'jm-fd-tree';
        for (var i = 0; i < node.children.length; i++) {
          if (count.n >= MAX_RENDER_NODES) break;
          ul.appendChild(buildNode(node.children[i], false));
        }
        li.appendChild(ul);
      }
      return li;
    }
    var rootUl = document.createElement('ul');
    rootUl.className = 'jm-fd-tree jm-fd-tree-root';
    if (data.root) rootUl.appendChild(buildNode(data.root, true));
    scroll.appendChild(rootUl);
    box.appendChild(scroll);
    if (count.n >= MAX_RENDER_NODES) {
      box.appendChild(makeNotice('目录项较多，只渲染前 ' + MAX_RENDER_NODES + ' 项'));
    }
    box.appendChild(makeNotice('仅虚拟目录预览，没有在电脑上解压文件。', 'jm-fd-tip'));
  }

  /* ---------- 选择文件 ---------- */

  function selectFile(info) {
    if (!info || !info.fid || !body) return;
    clearHoverTimer();
    var same = st.fid === info.fid && st.name === info.name && st.loaded;
    st.selectedFid = info.fid;
    highlightRow(info.row || null);
    if (same) return;
    abortPending();
    stopMedia();
    st.fid = info.fid;
    st.name = info.name;
    st.size = Number(info.size) || 0;
    st.loaded = true;
    st.seq++;
    renderDetail(info);
  }

  function scheduleHover(tr) {
    clearHoverTimer();
    if (!st.hover) return;
    st.hoverTimer = setTimeout(function () {
      st.hoverTimer = null;
      if (!st.hover) return;
      var info = rowInfo(tr);
      if (!info) return;
      selectFile(info);
    }, 180);
  }

  function onListUpdated() {
    if (!list) return;
    var rows = list.querySelectorAll('tr.jm-file-row');
    if (!rows.length) {
      if (st.selectedFid) {
        stopMedia();
        abortPending();
        resetEmpty();
      }
      return;
    }
    if (!st.selectedFid) return;
    var found = null;
    for (var i = 0; i < rows.length; i++) {
      if (rows[i].getAttribute('data-fid') === st.selectedFid) { found = rows[i]; break; }
    }
    if (found) {
      highlightRow(found);
    } else if (st.fid) {
      stopMedia();
      abortPending();
      resetEmpty();
    }
  }

  function bindHoverToggle() {
    if (!toggle) return;
    try {
      var saved = localStorage.getItem(HOVER_KEY);
      st.hover = saved !== '0';
    } catch (e) {
      st.hover = true;
    }
    toggle.checked = st.hover;
    toggle.addEventListener('change', function () {
      st.hover = !!toggle.checked;
      try { localStorage.setItem(HOVER_KEY, st.hover ? '1' : '0'); } catch (e) {}
      if (!st.hover) {
        clearHoverTimer();
      } else {
        var tr = st.lastHoverRow;
        if (tr && tr.isConnected && tr.getAttribute('data-fid')) scheduleHover(tr);
      }
      updateEmptyHint();
    });
  }

  function bindList() {
    if (!list) return;
    list.addEventListener('pointerover', function (e) {
      if (e.pointerType && e.pointerType !== 'mouse' && e.pointerType !== 'pen') return;
      var tr = e.target && e.target.closest ? e.target.closest('tr.jm-file-row') : null;
      if (!tr) return;
      if (tr === st.hoverRow) return;
      st.hoverRow = tr;
      st.lastHoverRow = tr;
      if (st.hover) scheduleHover(tr);
    });
    list.addEventListener('pointerout', function (e) {
      var tr = e.target && e.target.closest ? e.target.closest('tr.jm-file-row') : null;
      if (!tr) return;
      var to = e.relatedTarget && e.relatedTarget.closest ? e.relatedTarget.closest('tr.jm-file-row') : null;
      if (to === tr) return;
      if (st.hoverRow === tr) {
        st.hoverRow = null;
        clearHoverTimer();
        if (!to && st.lastHoverRow === tr) st.lastHoverRow = null;
      }
    });
    list.addEventListener('click', function (e) {
      var tr = e.target && e.target.closest ? e.target.closest('tr.jm-file-row') : null;
      if (!tr) return;
      var act = e.target.closest ? e.target.closest('.file-actions') : null;
      if (act && !(e.target.closest && e.target.closest('.jm-file-preview-btn'))) return;
      var info = rowInfo(tr);
      if (!info) return;
      clearHoverTimer();
      selectFile(info);
    });
  }

  function observeZoomClose() {
    try {
      var overlay = document.getElementById('jmZoomOverlay');
      var card = document.getElementById('fileTransferSection');
      if (!window.MutationObserver) return;
      var check = function () {
        var zoomed = !!(card && card.classList.contains('jm-zoomed'));
        var shown = !!(overlay && overlay.classList.contains('show'));
        if (!zoomed || !shown) {
          clearHoverTimer();
          abortStoryboard();
          pauseMediaOnly();
        }
      };
      if (overlay) new MutationObserver(check).observe(overlay, { attributes: true, attributeFilter: ['class'] });
      if (card) new MutationObserver(check).observe(card, { attributes: true, attributeFilter: ['class'] });
    } catch (e) {}
  }

  function init() {
    pane = $('fileDetailPane');
    list = $('fileList');
    if (!pane || !list) return;
    if (wired) return;
    wired = true;
    body = document.getElementById('jmFileDetailBody');
    if (!body) {
      // 兼容旧 HTML：动态补右侧结构
      pane.textContent = '';
      var tb = document.createElement('div');
      tb.className = 'jm-fd-toolbar';
      tb.innerHTML = '<span class="jm-fd-toolbar-title"><i class="fas fa-eye"></i> 预览</span>' +
        '<label class="jm-fd-hover" title="开启后鼠标停在文件上即预览；关闭后单击文件预览"><input type="checkbox" id="jmFileHoverToggle" checked><span>鼠标悬停自动预览</span></label>';
      body = document.createElement('div');
      body.className = 'jm-fd-body';
      body.id = 'jmFileDetailBody';
      pane.appendChild(tb);
      pane.appendChild(body);
    }
    toggle = document.getElementById('jmFileHoverToggle');
    bindHoverToggle();
    bindList();
    observeZoomClose();
    resetEmpty();
  }

  window.jmFilePreviewInit = init;
  window.jmFilePreviewSelect = function (fid, name, size) {
    if (!wired) init();
    if (!wired || !list) return;
    var target = null;
    if (fid) {
      var rows = list.querySelectorAll('tr.jm-file-row');
      for (var i = 0; i < rows.length; i++) {
        if (rows[i].getAttribute('data-fid') === fid) { target = rows[i]; break; }
      }
    }
    var info = target ? rowInfo(target) : { fid: fid, name: name || fid, size: Number(size) || 0, row: null };
    if (info) selectFile(info);
  };
  window.jmFileListUpdated = onListUpdated;

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
