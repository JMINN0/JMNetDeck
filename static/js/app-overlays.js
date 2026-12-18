/* 浮动应用层：不改变主页面地址，用 iframe 承载下载器 / 远程服务器 / 线路池 */
(function () {
    var MAP = {
        download: { url: "/apps/download/?embed=1", tab: "download" },
        server: { url: "/apps/server/?embed=1", tab: "server" },
        cinema: { url: null, tab: "cinema" }
    };
    var current = "";

    function overlay() { return document.getElementById("jmAppOverlay"); }
    function frame() { return document.getElementById("jmAppFrame"); }
    function downloadFrame() { return document.getElementById("jmAppFrameDownload"); }
    function frameFor(kind) { return kind === "download" ? downloadFrame() : frame(); }
    function notifyFrame(f, visible) {
        try {
            if (f && f.contentWindow) f.contentWindow.postMessage({ type: "jm-panel-visible", visible: !!visible }, location.origin);
        } catch (e) {}
    }
    function notifyAppFrame(visible) { notifyFrame(frameFor(current), visible); }
    function showFrame(kind) {
        var s = frame(), d = downloadFrame();
        if (s) s.style.display = kind === "server" ? "block" : "none";
        if (d) d.style.display = kind === "download" ? "block" : "none";
    }

    function setTab(kind) {
        if (!MAP[kind]) return;
        if (kind === "cinema") {
            window.jmCloseApp();
            if (typeof window.toggleCinema === "function") window.toggleCinema();
            return;
        }
        var old = current;
        if (old && old !== kind) notifyFrame(frameFor(old), false);
        current = kind;
        var f = frameFor(kind);
        if (f && f.getAttribute("src") !== MAP[kind].url) f.setAttribute("src", MAP[kind].url);
        showFrame(kind);
        document.querySelectorAll("#jmAppOverlay .jm-app-tabs button").forEach(function (b) {
            b.classList.toggle("active", b.getAttribute("data-app") === MAP[kind].tab);
        });
        setTimeout(function () {
            var o = overlay();
            if (o && !o.classList.contains("hidden")) notifyFrame(f, true);
        }, 50);
    }

    window.jmOpenApp = function (kind) {
        if (!MAP[kind]) return;
        var o = overlay();
        if (!o) return;
        o.classList.remove("hidden");
        setTab(kind);
        setTimeout(function () { notifyAppFrame(true); }, 60);
    };

    window.jmCloseApp = function () {
        var o = overlay();
        notifyFrame(frame(), false);
        notifyFrame(downloadFrame(), false);
        if (o) o.classList.add("hidden");
        current = "";
    };

    function mcpOverlay() { return document.getElementById("jmMcpOverlay"); }
    function mcpFrame() { return document.getElementById("jmMcpFrame"); }

    window.jmOpenMcp = function () {
        var o = mcpOverlay();
        if (!o) return;
        var f = mcpFrame();
        if (f && f.getAttribute("src") !== "/apps/mcp/?embed=1") f.setAttribute("src", "/apps/mcp/?embed=1");
        o.classList.remove("hidden");
        document.body.style.overflow = "hidden";
        notifyAppFrame(false);
    };
    window.jmCloseMcp = function () {
        var o = mcpOverlay();
        if (o) o.classList.add("hidden");
        var chat = document.getElementById("communitySection");
        if (!chat || !chat.classList.contains("chat-expanded")) document.body.style.overflow = "";
        var app = overlay();
        if (app && !app.classList.contains("hidden")) setTimeout(function () { notifyAppFrame(true); }, 40);
    };

    document.addEventListener("DOMContentLoaded", function () {
        var o = overlay();
        if (!o) return;
        o.addEventListener("click", function (e) {
            if (e.target === o) window.jmCloseApp();
        });
        document.querySelectorAll("#jmAppOverlay .jm-app-tabs button").forEach(function (b) {
            b.addEventListener("click", function () { setTab(b.getAttribute("data-app")); });
        });
        var close = document.getElementById("jmAppClose");
        if (close) close.addEventListener("click", window.jmCloseApp);
        [frame(), downloadFrame()].forEach(function (fd) {
            if (fd) fd.addEventListener("load", function () {
                if (!o.classList.contains("hidden") && fd === frameFor(current)) notifyFrame(fd, true);
            });
        });
        document.addEventListener("keydown", function (e) {
            if (e.key === "Escape" && !o.classList.contains("hidden")) window.jmCloseApp();
        });
    });

    document.addEventListener("DOMContentLoaded", function () {
        var o = mcpOverlay();
        if (!o) return;
        o.addEventListener("click", function (e) {
            if (e.target === o) window.jmCloseMcp();
        });
        var close = document.getElementById("jmMcpClose");
        if (close) close.addEventListener("click", window.jmCloseMcp);
        document.addEventListener("keydown", function (e) {
            if (e.key === "Escape" && !o.classList.contains("hidden")) window.jmCloseMcp();
        });
    });
})();
