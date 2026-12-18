#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
JM托盘图标模块
左键点击：打开桌面 app（已在跑就切到前台）
右键菜单：打开应用 / 在浏览器打开 / 重启服务器 / 退出
"""
import subprocess
import sys
import os
from pathlib import Path
import time
import socket
import threading
import json

# 【20261103】外部命令一律隐藏控制台窗口，避免托盘和重启时闪黑窗/蓝窗
try:
    import jm_hidewin  # noqa: F401
except Exception:
    pass

TRAY_SUPPORT = False   # 【78】延迟导入：真正可用性在 setup_tray 内判定
TRAY_VERSION = "2.2"   # 【20260920】生命周期管理: 启动/重启先清本项目进程, 关闭清全部相关进程

tray_icon = None
server_process = None
venv_python = None
venv_pythonw = None
main_py_path = None

SERVER_PORT = 2356
PORT_FILE = Path(__file__).parent / ".jm_port"
LOCK_FILE = Path(__file__).parent / ".jm_tray.pid"
TLS_CERT = Path(__file__).parent / "data" / "tls" / "jm-server.crt"
LOCAL_HTTP_PORT = 2357
# 【20261124】后端只写这个文件，托盘 5 秒轮询后弹 Windows 通知再删掉
HEALTH_NOTIFY_FILE = Path(__file__).parent / "data" / "server_panel" / ".notify.json"
HEALTH_NOTIFY_DIR = Path(__file__).parent / "data" / "server_panel" / ".notify"
_health_notify_started = False

# 【20261212】Windows 通知默认显示 pythonw.exe 的“Python”。给托盘进程一个
# 自己的 AppUserModelID，并注册显示名，通知标题才会显示 JMNetDeck。
APP_AUMID = "JMINNO.JMNetDeck"


def _setup_app_user_model_id():
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_AUMID)
    except Exception:
        pass
    try:
        import winreg
        key = winreg.CreateKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Classes\AppUserModelId\%s" % APP_AUMID)
        winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, "JMNetDeck")
        try:
            icon = get_icon_path()
            if icon:
                winreg.SetValueEx(key, "IconUri", 0, winreg.REG_SZ, os.path.abspath(icon))
        except Exception:
            pass
        winreg.CloseKey(key)
    except Exception:
        pass


_BOOT_T0 = time.time()


def _boot_mark(name):
    """启动计时，和 launcher.py 写同一个文件，用 wall clock 对齐。"""
    try:
        p = Path(__file__).parent / "data" / "jm_boot_timing.log"
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write("%d\t%s\tpid=%d\telapsed=%.0fms\n" % (
                int(time.time() * 1000), name, os.getpid(),
                (time.time() - _BOOT_T0) * 1000))
    except Exception:
        pass


_boot_mark("tray_imported")


def ipv6_available():
    """本机能不能用 IPv6 回环。能绑上 ::1 就说明系统有 IPv6 栈。"""
    try:
        s = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
        try:
            s.bind(("::1", 0))
            return True
        finally:
            s.close()
    except Exception:
        return False


def browse_url(port):
    """给浏览器用的地址：有证书走 https，有 IPv6 走 [::1]。"""
    scheme = "https" if TLS_CERT.exists() else "http"
    host = "[::1]" if ipv6_available() else "127.0.0.1"
    return f"{scheme}://{host}:{port}/"


def local_http_base(port):
    """本机脚本自己调接口：TLS 启动后改走后开的 HTTP 端口，免得校验证书。"""
    if TLS_CERT.exists():
        return f"http://127.0.0.1:{LOCAL_HTTP_PORT}"
    return f"http://127.0.0.1:{port}"

def _pid_alive(pid):
    """毫秒级判断 PID 是否还活着（OpenProcess）。"""
    try:
        import ctypes
        SYNCHRONIZE = 0x00100000
        h = ctypes.windll.kernel32.OpenProcess(SYNCHRONIZE, False, int(pid))
        if not h:
            return False
        ctypes.windll.kernel32.CloseHandle(h)
        return True
    except Exception:
        return False


def acquire_lock():
    """单例锁——套接字试绑定秒速检测 + 进程树清理"""
    msg = None
    try:
        # 快速路径：90%+情况下端口空闲，1ms完成
        if is_port_free(SERVER_PORT) and not LOCK_FILE.exists():
            LOCK_FILE.write_text(str(os.getpid()))
            return True, None

        if LOCK_FILE.exists():
            try:
                old_pid = int(LOCK_FILE.read_text().strip())
            except Exception:
                old_pid = None
            # 【20261121】锁文件残留但进程早就死了：直接接管，不要 taskkill/netstat/等待。
            # 冷启动时 boot_check 已经杀过一轮，这里 99% 都是这种情况，原来白花 3.8 秒。
            if old_pid and not _pid_alive(old_pid):
                LOCK_FILE.write_text(str(os.getpid()))
                return True, None
            try:
                if old_pid and old_pid in _jm_pids():
                    print(f"[JM工具箱] 检测到旧托盘 (PID={old_pid})，正在清除...")
                    subprocess.run(
                        ["taskkill", "/f", "/t", "/pid", str(old_pid)],
                        capture_output=True, timeout=5
                    )
                    print(f"[JM工具箱] 旧托盘进程已关闭")
                # 【20260920 JMINNO】按项目路径清全部相关进程 + 端口兜底
                kill_all_jm(wait=0.8)
                kill_server_by_port()
                time.sleep(0.7)
                if LOCK_FILE.exists():
                    LOCK_FILE.unlink()
                print(f"[JM工具箱] 旧进程已全部清除，正在启动新服务...")
                msg = "已清除旧进程，启动新服务"
            except:
                pass
        elif not is_port_free(SERVER_PORT):
            # 锁文件不存在但端口被占（其他程序占用）
            print(f"[JM工具箱] 端口{SERVER_PORT}被占用，正在清除...")
            kill_server_by_port()
            if not is_port_free(SERVER_PORT):
                print(f"[JM工具箱] 端口{SERVER_PORT}仍被占用，请手动关闭占用程序")
                return False, None

        LOCK_FILE.write_text(str(os.getpid()))
        return True, msg
    except:
        return True, None

def is_port_free(port=2356):
    """套接字试绑定快速检测——1ms完成，不调用netstat/taskkill"""
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", port))
        s.close()
        return True
    except OSError:
        return False

def kill_server_by_port():
    """杀掉占用服务端口的进程（不杀自己）
    【20261121】端口只在循环外取一次。原来每行 netstat 都调 get_actual_port()，
    服务停着时要 484 次 socket 探测，stop_server 会卡两三分钟。
    """
    try:
        port = get_actual_port()
        result = subprocess.run(["netstat", "-ano"], capture_output=True, timeout=5)
        for line in result.stdout.decode('gbk', errors='ignore').split('\n'):
            if f':{port}' in line and 'LISTEN' in line:
                parts = line.split()
                if len(parts) >= 5:
                    pid = parts[-1]
                    if pid.isdigit() and pid != str(os.getpid()):
                        subprocess.run(["taskkill", "/f", "/t", "/pid", pid],
                                       capture_output=True, timeout=3)
                        print(f"[JM工具箱] 端口{port}占用进程 PID={pid} 已关闭")
    except:
        pass


def _jm_pids(include_boot=False):
    """【20260920 JMINNO】本项目相关进程 PID：
    - python/pythonw：命令行须含项目目录，且脚本为 launcher.py / tray_app.py（include_boot=True 时含 boot_check.py）
    - ffmpeg：命令行含项目目录
    - JmStrip.exe / JmSensorHub.exe / JMNetDeck.exe：路径在项目目录下
    注意：托盘/启动流程里清理时不要包含 boot_check.py —— 它是托盘的父进程，/t 会连带杀死自己
    【20261121】先按进程名过滤，只对 python/ffmpeg 读命令行；原来给每个进程都取 cmdline/exe，
    实测冷启动时一个待清理进程都没有也要 1.0 秒。
    【20261202 修】原来只认 python/pythonw/ffmpeg，C# 写的那几个 exe 从来没被关过。
    实测：按下 Ctrl+Shift+Q 之后 JmStrip.exe 和 JmSensorHub.exe 还在跑，
    2358 端口被占着，下次启动 MaybeStartHub() 连上这个孤儿，
    它会用旧的 Home 路径读写文件 —— 目录再改一次名就出事。
    """
    try:
        import psutil
    except ImportError:
        return []
    base = str(Path(__file__).parent.resolve()).lower()
    me = os.getpid()
    known_scripts = ['launcher.py', 'tray_app.py']
    if include_boot:
        known_scripts.append('boot_check.py')

    # 这几个是本项目的 C# 程序，按路径判断归属（比命令行更可靠，
    # 因为 JmStrip.exe 启动时命令行可能只有它自己）
    #
    # 注意 JMNetDeck.exe 在「项目根」，不在 app\ 下：
    #   <根>\JMNetDeck.exe       ← 外层入口，用户双击的那个
    #   <根>\app\shell\JMNetDeck.exe  ← 副本
    #   <根>\app\shell\JmStrip.exe
    #   <根>\app\shell\JmSensorHub.exe
    # 所以要同时认 base（=app）和 base 的上一层（=项目根）。
    base_parent = str(Path(__file__).parent.resolve().parent).lower()
    native_exes = ('jmstrip.exe', 'jmsensorhub.exe', 'jmnetdeck.exe')

    out = []
    for p in psutil.process_iter(['pid', 'name']):
        try:
            pid = p.info['pid']
            if pid == me:
                continue
            name = (p.info['name'] or '').lower()
            if name in ('python.exe', 'pythonw.exe'):
                cmd = ' '.join(p.cmdline() or []).lower()
                if base in cmd and any(s in cmd for s in known_scripts):
                    out.append(pid)
            elif name == 'ffmpeg.exe':
                cmd = ' '.join(p.cmdline() or []).lower()
                exe = (p.exe() or '').lower()
                if base in cmd or base in exe:
                    out.append(pid)
            elif name in native_exes:
                # 【20261202】C# 程序：exe 在 app\shell\ 或项目根，两个都认。
                #
                # 【重要】JMNetDeck.exe 是外壳窗口，只有用户明确要「全关」
                # （include_boot=True，即 stop_server.py）时才杀。
                #
                # 为什么：boot_check.py 启动时会调 kill_all_jm(include_boot=False)
                # 清旧实例。如果这里无条件匹配 JMNetDeck.exe，就会把
                # 「正在启动自己的那个外壳」杀掉 —— 实测现象是
                # 双击 exe 后 2 秒内主窗口消失、boot_check 一个字都没跑起来，
                # 而手动执行同一个 bat 完全正常，极难查。
                if name == 'jmnetdeck.exe' and not include_boot:
                    continue
                try:
                    exe = (p.exe() or '').lower()
                except Exception:
                    exe = ''
                if base in exe or base_parent in exe:
                    out.append(pid)
                    continue
                try:
                    cmd = ' '.join(p.cmdline() or []).lower()
                except Exception:
                    cmd = ''
                if base in cmd:
                    out.append(pid)
        except Exception:
            continue
    return out


def kill_all_jm(wait=1.5, include_boot=False):
    """【20260920 JMINNO】关闭本项目所有相关进程（launcher/tray/ffmpeg），
    供"关闭服务器"和"重启服务器"使用；不碰非本项目的进程。
    include_boot=True 仅用于 stop_server（用户明确要全关）
    【20261121】没杀到任何进程时不再白等：冷启动时旧实例已经清过，这段等待没有意义。
    """
    killed = []
    for pid in _jm_pids(include_boot=include_boot):
        try:
            subprocess.run(["taskkill", "/f", "/t", "/pid", str(pid)],
                           capture_output=True, timeout=5,
                           creationflags=CREATE_NO_WINDOW)
            killed.append(pid)
        except Exception:
            pass
    if wait and killed:
        # 【20261219 提速】taskkill /f 返回时进程通常已经退出；只在进程仍存活时小步等待，
        # 不再固定睡满 1 秒。最长仍不超过原来的 wait。
        try:
            import psutil as _ps
        except Exception:
            _ps = None
        if _ps is None:
            time.sleep(wait)
        else:
            deadline = time.time() + float(wait)
            while time.time() < deadline:
                alive = False
                for _pid in killed:
                    try:
                        if _ps.pid_exists(_pid) and _ps.Process(_pid).is_running():
                            alive = True
                            break
                    except Exception:
                        pass
                if not alive:
                    break
                time.sleep(0.05)
    return killed

def release_lock():
    try:
        if LOCK_FILE.exists():
            LOCK_FILE.unlink()
    except:
        pass

# Windows静默执行标志
CREATE_NO_WINDOW = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, 'CREATE_NO_WINDOW') else 0x08000000


def get_actual_port():
    """从 launcher.py 写入的端口文件中读取实际端口（校验确实在监听，避免读陈旧文件）"""
    def _listening(p):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.settimeout(0.2)
            r = s.connect_ex(("127.0.0.1", p))
            s.close()
            return r == 0
        except Exception:
            return False
    try:
        if PORT_FILE.exists():
            port = int(PORT_FILE.read_text().strip())
            if _listening(port):
                return port
            if _listening(SERVER_PORT):
                return SERVER_PORT
            return port
    except Exception:
        pass
    return SERVER_PORT


def get_icon_path():
    base_dir = os.path.dirname(os.path.abspath(__file__))
    # 【2026-10-18】图标统一文件名 tubiao.png（所有软件同名，换图标直接替换文件即可）
    for name in ("tubiao.png",):
        icon_path = os.path.join(base_dir, name)
        if os.path.exists(icon_path):
            return icon_path
    return None


def load_icon_image():
    from PIL import Image  # 【78】延迟导入
    icon_path = get_icon_path()
    if icon_path:
        try:
            img = Image.open(icon_path)
            img = img.convert("RGBA")  # 【2026-10-18】保留透明通道；原来 convert("RGB") 会把透明底变黑色
            target_size = (64, 64)
            img = img.resize(target_size, Image.Resampling.LANCZOS)
            return img
        except:
            pass
    fallback = Image.new("RGBA", (64, 64), (0, 120, 215, 255))
    return fallback


def check_server():
    """服务是不是**真的已经就绪**（不只是端口有人在听）。

    【20261202 修复】原来只做 TCP connect：
        r = sock.connect_ex(("127.0.0.1", get_actual_port()))
        return r == 0

    这个判定有两个问题：

    1. 只要那个端口上有任何程序在监听就算成功 —— 哪怕是别的程序，
       哪怕它根本不回 HTTP。实测：在 2356 上开一个只 listen 不响应的
       socket，check_server() 立刻返回 True，start_server() 就提前
       认为启动成功了，而 launcher 一个字都没跑起来。

    2. 更严重的：2356 被外来程序占着时，launcher 的 find_port 会
       自动换到 2358。但 check_server 连的是 SERVER_PORT（2356），
       连上的还是那个外来程序，于是永远"成功"但永远不是我们的服务。

    现在改成：必须真的请求到本项目的接口，并且拿到预期字段。
    代价是多花 5-20 毫秒，换来的是「说就绪就是真的就绪」。
    """
    port = get_actual_port()
    try:
        import urllib.request as _ur
        url = "%s/transfer/password_status" % local_http_base(port)
        with _ur.urlopen(_ur.Request(url, headers={"Cache-Control": "no-store"}),
                         timeout=0.8) as r:
            if r.status != 200:
                return False
            body = r.read(400).decode("utf-8", "ignore")
            return '"password_set"' in body
    except Exception:
        return False


def cleanup_orphaned_servers():
    """【20260920 JMINNO】启动前清理本项目残留进程(按命令行/路径匹配) + 端口占用兜底；
    只动本项目的 python/pythonw/ffmpeg，不再使用已废弃的 wmic，也不误杀其它程序"""
    try:
        killed = kill_all_jm(wait=0.5)
        if killed:
            print(f"[清理] 已关闭本项目残留进程: {killed}")
    except Exception as e:
        print(f"[清理异常] {e}")
    if not is_port_free(SERVER_PORT):
        kill_server_by_port()


def init_paths():
    global venv_python, venv_pythonw, main_py_path
    base_dir = os.path.dirname(os.path.abspath(__file__))
    
    # 1. 优先使用嵌入版 python 目录
    embed_python = os.path.join(base_dir, "python", "python.exe")
    embed_pythonw = os.path.join(base_dir, "python", "pythonw.exe")
    
    # 2. 检查 .venv 目录
    venv_python = os.path.join(base_dir, ".venv", "Scripts", "python.exe")
    venv_pythonw = os.path.join(base_dir, ".venv", "Scripts", "pythonw.exe")
    
    # 3. 选择可用的路径
    if os.path.exists(embed_python):
        venv_python = embed_python
        if os.path.exists(embed_pythonw):
            venv_pythonw = embed_pythonw
        else:
            venv_pythonw = embed_python
    elif not os.path.exists(venv_python):
        # 使用当前 Python
        venv_python = sys.executable
        if not os.path.exists(venv_pythonw):
            venv_pythonw = venv_python
    
    main_py_path = os.path.join(base_dir, "launcher.py")


def sync_dependencies():
    """启动前同步 requirements.txt 依赖 - 静默执行
    【78】先做毫秒级 metadata 快检，全部就绪则跳过 pip（此前每次启动都跑 pip 且参数有 bug）；
    仅在缺失时安装（参数已修正 --quiet）。"""
    base_dir = os.path.dirname(os.path.abspath(__file__))
    req_file = os.path.join(base_dir, "requirements.txt")
    if not (os.path.exists(req_file) and venv_python):
        return
    try:
        import importlib.metadata as _md
        import re as _re
        missing = []
        for line in open(req_file, encoding="utf-8"):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            pkg = _re.split(r'[=<>\[~]', line)[0].strip()
            if 'imageio-ffmpeg' in pkg.lower():
                try:
                    import imageio_ffmpeg  # noqa
                    continue
                except ImportError:
                    missing.append(pkg)
                    continue
            try:
                _md.version(pkg)
            except _md.PackageNotFoundError:
                missing.append(pkg)
        if not missing:
            return  # 快速路径：全部就绪，零网络
    except Exception:
        missing = None  # 快检异常 → 保守走一次安装
    try:
        if missing is not None and not missing:
            return
        subprocess.run(
            [venv_python, "-m", "pip", "install", "-r", req_file,
             "-i", "https://pypi.tuna.tsinghua.edu.cn/simple",
             "--quiet", "--no-warn-script-location", "--disable-pip-version-check"],
            capture_output=True, timeout=120,
            creationflags=CREATE_NO_WINDOW
        )
    except:
        pass


def check_ffmpeg():
    """检测 FFmpeg 是否可用 - 廉价路径优先【78】：缓存(回查)→已知文件→PATH→imageio"""
    # 0. 状态缓存（必须回查有效性）
    try:
        import json as _json
        st = _json.loads((Path(__file__).parent / ".jm_state.json").read_text(encoding="utf-8"))
        p = st.get("ffmpeg_path")
        if p and os.path.exists(p):
            return p
    except Exception:
        pass

    base_dir = os.path.dirname(os.path.abspath(__file__))
    # 1. 已知文件路径（含 imageio-ffmpeg 自带 binaries）
    import glob as _glob
    cands = [
        os.path.join(base_dir, "libs", "ffmpeg.exe"),
        os.path.join(base_dir, "python", "libs", "ffmpeg.exe"),
        os.path.join(base_dir, "ffmpeg.exe"),
    ] + _glob.glob(os.path.join(base_dir, "python", "Lib", "site-packages", "imageio_ffmpeg", "binaries", "ffmpeg*.exe"))
    for c in cands:
        if os.path.exists(c):
            return c
    # 2. 系统 PATH
    import shutil as _sh
    w = _sh.which("ffmpeg")
    if w:
        return w
    # 3. imageio-ffmpeg 包
    try:
        import imageio_ffmpeg
        ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
        if os.path.exists(ffmpeg_exe):
            return ffmpeg_exe
    except:
        pass
    return None


def ensure_ffmpeg():
    """确保 FFmpeg 可用 - 自动触发 imageio-ffmpeg 下载"""
    ffmpeg_path = check_ffmpeg()
    if ffmpeg_path:
        return True
    
    # 尝试通过 pip 安装 imageio-ffmpeg 并触发下载
    if venv_python:
        try:
            # 安装 imageio-ffmpeg（如果 requirements.txt 已同步则已安装）
            subprocess.run(
                [venv_python, "-m", "pip", "install", "imageio-ffmpeg",
                 "-i", "https://pypi.tuna.tsinghua.edu.cn/simple",
                 "--quiet"],
                capture_output=True, timeout=60,
                creationflags=CREATE_NO_WINDOW
            )
            
            # 触发下载：运行 Python 代码调用 get_ffmpeg_exe()
            subprocess.run(
                [venv_python, "-c", 
                 "import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())"],
                capture_output=True, timeout=120,
                creationflags=CREATE_NO_WINDOW
            )
            
            # 再次检查
            ffmpeg_path = check_ffmpeg()
            if ffmpeg_path:
                return True
        except:
            pass
    
    return False


def start_server():
    global server_process
    _boot_mark("start_server_enter")
    if server_process is not None:
        try:
            server_process.terminate()
            server_process.wait(timeout=3)
        except:
            try:
                server_process.kill()
                server_process.wait(timeout=3)
            except:
                pass
        server_process = None

    # 【20260920 JMINNO】先清本项目残留(launcher/tray/ffmpeg)，保证“启动/重启即换新进程”
    # 【20261121】boot_check 刚刚已经清理过一遍（JM_BOOT_WATCH=1），这里再清一次是重复劳动，
    # 实测多花 1.6 秒。只在托盘自己重启服务时清理。
    if os.environ.get("JM_BOOT_WATCH") != "1":
        leftover = kill_all_jm(wait=0.6)
        if leftover:
            print(f"[JM工具箱] 启动前清理残留进程: {leftover}")

    if not is_port_free(SERVER_PORT):
        cleanup_orphaned_servers()   # 端口被占用时再做一次兜底清理
    _boot_mark("before_sync")
    sync_dependencies()
    _boot_mark("after_sync")
    ensure_ffmpeg()
    _boot_mark("after_ffmpeg")

    try:
        proc = subprocess.Popen(
            [venv_python, main_py_path],
            creationflags=CREATE_NO_WINDOW,
            cwd=os.path.dirname(main_py_path),
            env={**os.environ, "JM_MANAGED_BY_TRAY": "1"},
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL
        )
        server_process = proc
        _boot_mark("launcher_spawned")
        # 【78】慢机器放宽到 20s；超时不退出托盘，交给后台 watcher 继续等
        for _ in range(200):  # 200×100ms = 20秒上限
            time.sleep(0.1)
            if check_server():
                _boot_mark("server_ready")
                threading.Thread(target=_broadcast_lock_delayed, daemon=True).start()
                return True
        threading.Thread(target=_background_watch_until_ready, daemon=True).start()
        return False
    except:
        return False


def _background_watch_until_ready():
    """【78】启动仍在进行时的后台哨兵：就绪后广播锁定 + （非自检窗口驱动时）打开一次浏览器"""
    deadline = time.time() + 60
    while time.time() < deadline:
        time.sleep(0.5)
        if check_server():
            _broadcast_lock_delayed()
            if os.environ.get("JM_BOOT_WATCH") != "1":
                open_browser()
            return


def _broadcast_lock_delayed():
    """延迟广播锁定消息，等待 WebSocket 客户端连接"""
    time.sleep(2)  # 等待客户端连接
    port = get_actual_port()
    if not port:
        return
    try:
        import urllib.request
        req = urllib.request.Request(
            f"{local_http_base(port)}/transfer/admin/broadcast_lock",
            method='POST'
        )
        urllib.request.urlopen(req, timeout=5)
    except:
        pass


BROWSER_STAMP = Path(__file__).parent / ".jm_browser_open"


def open_browser(force: bool = False):
    """静默打开浏览器（跨进程节流 + 自检窗口驱动时不抢开）"""
    global _browser_opened
    # 【20261104】设置里「启动时跳转网页」默认关闭；托盘菜单 force=True 不受影响
    if not force:
        try:
            import jm_app_settings
            if not jm_app_settings.open_browser_on_start():
                return
        except Exception:
            pass
    # 【20261103】force 必须先判断：托盘菜单「在浏览器打开」要能绕过节流和自检标记
    if not force:
        if os.environ.get("JM_BOOT_WATCH") == "1":
            return
        if _browser_opened:
            return
        try:
            if BROWSER_STAMP.exists():
                age = time.time() - BROWSER_STAMP.stat().st_mtime
                if 0 <= age < 300:
                    _browser_opened = True
                    return
        except Exception:
            pass
    _browser_opened = True
    try:
        BROWSER_STAMP.write_text(str(int(time.time())))
    except Exception:
        pass
    threading.Thread(target=_open_browser_bg, daemon=True).start()


_browser_opened = False


def _open_browser_bg():
    time.sleep(0.5)
    if check_server():
        url = browse_url(get_actual_port())
        try:
            # 静默打开浏览器
            subprocess.run(
                ["cmd", "/c", "start", url],
                creationflags=CREATE_NO_WINDOW,
                timeout=10
            )
        except:
            # 兜底方案
            import webbrowser
            webbrowser.open(url)


def restart_server():
    threading.Thread(target=_do_restart, daemon=True).start()


def _do_restart():
    # 1. Notify all clients before restart
    try:
        port = get_actual_port()
        import urllib.request
        url = f"{local_http_base(port)}/transfer/admin/notify_restart"
        req = urllib.request.Request(url, method='POST')
        urllib.request.urlopen(req, timeout=2)
    except:
        pass  # Ignore errors
    
    # 2. Wait a moment for clients to receive notification
    time.sleep(1)

    # 3. 【20260920 JMINNO】关闭本项目所有相关进程(托盘自己除外), 再拉起全新服务
    # 【20261121】这个入口等价于 boot_check.py --fresh：先杀干净再起，不复用现有服务。
    # 它直接走 kill_all_jm + start_server，不经过 boot_check.py，所以没有 --fresh 参数可传。
    try:
        killed = kill_all_jm(wait=1.0)
        print(f"[JM工具箱] 重启服务器: 已关闭旧进程 {killed}")
    except Exception as e:
        print(f"[JM工具箱] 重启清理异常: {e}")
    start_server()


def exit_app():
    def _do_exit():
        global tray_icon, server_process
        if tray_icon:
            tray_icon.stop()
        # 【20260920 JMINNO】关闭本项目全部相关进程(launcher/ffmpeg/tray), 不误杀其它 python 程序
        leftover = kill_all_jm(wait=1.0)
        server_process = None
        release_lock()
        try:
            for f in ('.jm_port', '.jm_tray.pid'):
                p = Path(__file__).parent / f
                if p.exists():
                    p.unlink()
        except Exception:
            pass
        print(f"[JM工具箱] 服务器已关闭，相关进程: {leftover}")
        os._exit(0)
    t = threading.Thread(target=_do_exit, daemon=False)
    t.start()
    t.join(timeout=5)
    os._exit(0)


STRIP_EXE = Path(__file__).parent / "shell" / "JmStrip.exe"
STRIP_PY = Path(__file__).parent / "jm_taskbar.py"

# 【20261202 目录改造】和 jm_app_settings.py 保持一致：
# 优先用项目根目录的 JMNetDeck.exe（发布结构），没有再退回 shell 那份。
# 两份都能跑，但根目录那份的 ResolveHome 走发布结构分支，语义更清楚。
_APP_EXE_CANDIDATES = [
    Path(__file__).parent.parent / "JMNetDeck.exe",   # 发布结构
    Path(__file__).parent / "shell" / "JMNetDeck.exe",  # 开发结构
]
APP_EXE = next((p for p in _APP_EXE_CANDIDATES if p.is_file()),
               _APP_EXE_CANDIDATES[0])


def _foreground_window_for_pid(pid):
    """把指定进程的主窗口切到前台；没有可见窗口就返回 False。"""
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        found = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def _enum(hwnd, _lparam):
            try:
                proc = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(proc))
                if proc.value != pid:
                    return True
                if not user32.IsWindowVisible(hwnd):
                    return True
                n = user32.GetWindowTextLengthW(hwnd)
                if n <= 0:
                    return True
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                title = buf.value or ""
                # 只看真正的主窗口，跳过托盘/隐藏辅助窗
                if title.strip():
                    found.append((hwnd, title))
                    return False
            except Exception:
                pass
            return True

        user32.EnumWindows(_enum, 0)
        if not found:
            return False
        hwnd, _title = found[0]
        SW_RESTORE = 9
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
        # 后台进程调用 SetForegroundWindow 常被前台锁挡住，先模拟一下 Alt 解锁
        try:
            VK_MENU = 0x12
            KEYEVENTF_KEYUP = 0x0002
            user32.keybd_event(VK_MENU, 0, 0, 0)
            user32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, 0)
        except Exception:
            pass
        try:
            user32.SwitchToThisWindow(hwnd, True)
        except Exception:
            pass
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


def open_app():
    """打开桌面 app；已经在跑就切到前台，不重复开第二个。"""
    try:
        import psutil
        want = str(APP_EXE).lower()
        for p in psutil.process_iter(["pid", "name", "exe"]):
            try:
                exe = (p.info.get("exe") or "").lower()
                name = (p.info.get("name") or "").lower()
                if exe == want or (name == APP_EXE.name.lower() and exe.endswith(APP_EXE.name.lower())):
                    pid = p.info["pid"]
                    # app 刚启动时窗口还没建好，等一小会儿再切
                    for _ in range(12):
                        if _foreground_window_for_pid(pid):
                            return True
                        time.sleep(0.25)
                    return True
            except Exception:
                continue
    except Exception:
        pass
    if not APP_EXE.is_file():
        # app 不在时退回浏览器，至少让用户能进工具箱
        open_browser(force=True)
        return False
    try:
        subprocess.Popen(
            [str(APP_EXE)],
            cwd=str(APP_EXE.parent),
            creationflags=getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            close_fds=True,
        )
        return True
    except Exception:
        open_browser(force=True)
        return False


def _strip_running():
    """监控条是否已经在跑（C# 版看进程名，旧 Python 版看命令行）。"""
    try:
        import jm_strip_control
        return jm_strip_control.strip_running()
    except Exception:
        pass
    try:
        import psutil
        me = os.getpid()
        for p in psutil.process_iter(["pid", "name", "cmdline"]):
            try:
                if p.info["pid"] == me:
                    continue
                if (p.info.get("name") or "").lower() == "jmstrip.exe":
                    return True
                argv = p.info.get("cmdline") or []
                if any(str(a).lower().endswith("jm_taskbar.py") for a in argv):
                    return True
            except Exception:
                continue
    except Exception:
        pass
    return False


def _start_taskbar_strip():
    """拉起任务栏监控条（优先 C# WPF 版，已经有一个就不重复开）。"""
    try:
        import jm_strip_control
        return jm_strip_control.start_strip()
    except Exception:
        return False


def _sysmon_menu_text():
    """托盘菜单第一行：实时状态。每次打开菜单时现算。"""
    try:
        import jm_sysmon
        d = jm_sysmon.sample()
        parts = []
        if d.get("cpu") is not None:
            parts.append(f"CPU {d['cpu']:.0f}%")
        if d.get("mem") is not None:
            parts.append(f"内存 {d['mem']:.0f}%")
        if d.get("gpu") is not None:
            parts.append(f"GPU {d['gpu']}%")
        if d.get("gpu_temp") is not None:
            parts.append(f"{d['gpu_temp']}°C")
        parts.append(f"↓{jm_sysmon.fmt_speed(d.get('net_down'))} ↑{jm_sysmon.fmt_speed(d.get('net_up'))}")
        return "  ".join(parts)
    except Exception:
        return "系统状态读取中…"


def _health_notify_log(msg):
    try:
        p = Path(__file__).parent / "data" / "server_panel" / "notify.log"
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + str(msg) + "\n")
    except Exception:
        pass


def _health_notify_loop():
    """每 5 秒扫一次通知队列；托盘还没挂上时文件留着，下一轮再试。"""
    first = True
    while True:
        time.sleep(10 if first else 5)
        first = False
        icon = tray_icon
        if icon is None:
            continue
        batch = []
        try:
            # 队列目录：聊天消息、VPS 告警都在这里，不会互相覆盖
            if HEALTH_NOTIFY_DIR.exists():
                for p in sorted(HEALTH_NOTIFY_DIR.glob("*.json"))[:5]:
                    try:
                        with open(p, encoding="utf-8") as f:
                            d = json.load(f)
                        if isinstance(d, dict):
                            batch.append((str(d.get("title") or "工具箱消息"),
                                          str(d.get("msg") or "")))
                        p.unlink()
                    except Exception:
                        try:
                            p.unlink()
                        except Exception:
                            pass
            # 兼容旧单槽文件
            if HEALTH_NOTIFY_FILE.exists():
                with open(HEALTH_NOTIFY_FILE, encoding="utf-8") as f:
                    d = json.load(f)
                if isinstance(d, dict):
                    batch.append((str(d.get("title") or "VPS 掉线"),
                                  str(d.get("msg") or "")))
                os.remove(HEALTH_NOTIFY_FILE)
            for title, msg in batch:
                icon.notify(msg, title)
                _health_notify_log("已弹通知：%s | %s" % (title, msg))
        except Exception as e:
            _health_notify_log("弹通知失败：%r" % (e,))


def _start_health_notifier():
    global _health_notify_started
    if _health_notify_started:
        return
    _health_notify_started = True
    t = threading.Thread(target=_health_notify_loop, name="jm-health-notify", daemon=True)
    t.start()


def setup_tray():
    global tray_icon, TRAY_SUPPORT
    try:
        import pystray  # noqa
        TRAY_SUPPORT = True
    except ImportError:
        TRAY_SUPPORT = False
        return None
    try:
        icon_img = load_icon_image()
        menu = pystray.Menu(
            pystray.MenuItem("打开应用 / Open App", lambda _: open_app(), default=True),
            pystray.MenuItem("在浏览器打开 / Open in Browser", lambda _: open_browser(force=True)),
            pystray.MenuItem("重启服务器 / Restart", lambda _: restart_server()),
            pystray.MenuItem("退出 / Exit", lambda _: exit_app()),
            pystray.MenuItem(lambda _: _sysmon_menu_text(), None, enabled=False)
        )
        tray_icon = pystray.Icon(
            "JM_Network_Toolbox",
            icon_img,
            "JM NetDeck / JMNetDeck",
            menu=menu
        )
        return tray_icon
    except:
        return None


def run_tray():
    global tray_icon
    _setup_app_user_model_id()
    _boot_mark("run_tray_enter")
    init_paths()
    _boot_mark("init_paths_done")

    # 【20261104】先把监控条拉起来：它自己会轮询，等后端就绪后自然出数值。
    # 放在启服务之前，避免服务冷启动十几秒时监控条一直不出现。
    try:
        _start_taskbar_strip()
    except Exception:
        pass
    _boot_mark("strip_started")

    # 【20261103 单实例】先把别的托盘进程收掉，避免出现两个图标、两个都去拉服务
    # 【20261121】boot_check 冷启动路径已经清理过（JM_BOOT_WATCH=1），这里再全量枚举进程
    # 要白花 1.1 秒。单实例由锁文件 + acquire_lock 保证，不需要每次都扫。
    if os.environ.get("JM_BOOT_WATCH") != "1":
        try:
            import psutil as _ps
            _me = os.getpid()
            _home = str(Path(__file__).parent).lower()
            for _p in _ps.process_iter(["pid", "name", "cmdline"]):
                try:
                    if _p.info["pid"] == _me:
                        continue
                    if (_p.info.get("name") or "").lower() not in ("python.exe", "pythonw.exe"):
                        continue
                    _argv = _p.info.get("cmdline") or []
                    if not any(str(a).lower().endswith("tray_app.py") for a in _argv):
                        continue
                    if not any(_home in str(a).lower() for a in _argv):
                        continue
                    _p.kill()
                except Exception:
                    continue
        except Exception:
            pass

    # 【20260926】由 launcher 自动拉起的托盘(服务已在跑): 只挂图标, 不再清理/重启服务
    _boot_mark("psutil_scan_done")
    attach_only = (os.environ.get("JM_SERVER_ALREADY_RUNNING") == "1") and check_server()
    _boot_mark("attach_probe_done")

    if not attach_only:
        ok, msg = acquire_lock()
        if not ok:
            return
    _boot_mark("lock_done")

    if not os.path.exists(main_py_path):
        return

    # 检测服务器是否已运行
    # 【20261219 提速】boot_check 冷启动路径已确认没有健康服务，并传 JM_SKIP_SERVER_PROBE=1；
    # 这里直接当作“未运行”，省掉一次注定失败的探活（约 0.8 秒）。
    if os.environ.get("JM_SKIP_SERVER_PROBE") == "1":
        server_already_running = False
    else:
        server_already_running = check_server()
    _boot_mark("server_probe_done")
    
    if not server_already_running:
        ok = start_server()
        # 【78】启动未就绪不再退出托盘：托盘保持可用，watcher 就绪后自动收尾，菜单仍可"重启服务器"
        if not ok:
            print("[JM工具箱] 引擎启动仍在进行中，托盘保持运行（就绪后自动打开页面）")

    tray = setup_tray()
    # 【20261124】VPS 掉线通知：5 秒轮询后端写下的 .notify.json
    try:
        _start_health_notifier()
    except Exception:
        pass
    # 【20261104】不管托盘图标有没有挂上，监控条都要拉起来（服务重启后靠这一句自己回来）
    try:
        _start_taskbar_strip()
    except Exception:
        pass
    if tray:
        # 【20261103】托盘提示改成实时监控：CPU / 内存 / 显卡 / 网速
        try:
            import jm_sysmon
            jm_sysmon.start_tray_updater(lambda: tray_icon, interval=2.0)
        except Exception:
            pass
        t = threading.Thread(target=lambda: tray.run(), daemon=False)
        t.start()

    # 【20260917 JMINNO】服务本就在跑（复用场景）时不再自动开浏览器，避免多开标签页留下重复"在线"痕迹
    if not server_already_running:
        open_browser()

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        exit_app()


if __name__ == "__main__":
    run_tray()