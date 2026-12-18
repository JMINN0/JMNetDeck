# plates/cinema.py
# 远程影院板块 - IPv6 P2P视频同步
# L20合并修复版：副本find_ffmpeg+NVENC检测 + 原版10-bit处理+init段缓存
import asyncio
import hmac
import json
import secrets
import shutil
import time
import logging
import os
import string
import subprocess
from pathlib import Path
from fastapi import APIRouter, WebSocket, Request
from fastapi.responses import JSONResponse, FileResponse, RedirectResponse

from . import PlateInfo, PlateRegistry

# ===== Windows 子进程统一隐藏窗口（2026-11-06）=====
_CNW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_DETACHED = getattr(subprocess, "DETACHED_PROCESS", 0)
_SI = None
if hasattr(subprocess, "STARTUPINFO"):
    _SI = subprocess.STARTUPINFO()
    _SI.dwFlags |= getattr(subprocess, "STARTF_USESHOWWINDOW", 1)


def _hidden_flags(cmd, kw):
    # shell=True 和 powershell/pwsh 拿不到 DETACHED 的输出，退回 CREATE_NO_WINDOW；
    # 直接 exec（ping/tracert/arp/netsh/ipconfig 等大头）用 DETACHED_PROCESS，完全不建 conhost。
    if kw.get("shell"):
        return _CNW
    if isinstance(cmd, (list, tuple)) and cmd:
        exe = str(cmd[0]).lower().replace("\\", "/").rsplit("/", 1)[-1]
        if exe in ("powershell", "powershell.exe", "pwsh", "pwsh.exe", "cmd", "cmd.exe"):
            return _CNW
    return _DETACHED


def _run(cmd, **kw):
    kw.setdefault("creationflags", _hidden_flags(cmd, kw))
    if _SI is not None:
        kw.setdefault("startupinfo", _SI)
    return subprocess.run(cmd, **kw)


def _popen(cmd, **kw):
    kw.setdefault("creationflags", _hidden_flags(cmd, kw))
    if _SI is not None:
        kw.setdefault("startupinfo", _SI)
    return subprocess.Popen(cmd, **kw)


def _check_output(cmd, **kw):
    kw.setdefault("creationflags", _hidden_flags(cmd, kw))
    if _SI is not None:
        kw.setdefault("startupinfo", _SI)
    return subprocess.check_output(cmd, **kw)


def _async_exec(*args, **kw):
    # asyncio 的 Windows 子进程最终也走 subprocess.Popen，这里统一不建控制台。
    kw.setdefault("creationflags", _hidden_flags(args[0] if args else "", kw))
    return asyncio.create_subprocess_exec(*args, **kw)


logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)



# ===== 安全管理 =====
CINEMA_BLACKLIST_FILE = Path(__file__).parent.parent / "cinema_blacklist.json"

def load_cinema_blacklist():
    try:
        with open(CINEMA_BLACKLIST_FILE, 'r', encoding='utf-8') as f:
            return json.load(f)
    except:
        return {"ips": []}

def save_cinema_blacklist(data):
    with open(CINEMA_BLACKLIST_FILE, 'w', encoding='utf-8') as f:
        json.dump(data, f)

cinema_blacklist = load_cinema_blacklist()

# ===== 访客开播审批 / 访客本机视频上传 =====
CINEMA_UPLOAD_ROOT = Path(__file__).parent.parent / "data" / "cinema_uploads"
CINEMA_REQUEST_TTL = 600.0      # 待审批申请 10 分钟有效
CINEMA_REQUEST_KEEP = 1800.0    # 审批结果保留 30 分钟供访客轮询
CINEMA_UPLOAD_MAX = 2 * 1024 * 1024 * 1024  # 单个视频上限 2GB
_VIDEO_EXTS = {".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".webm", ".m4v", ".ts", ".m2ts", ".3gp"}
cinema_requests = {}            # request_id -> {id, room_name, ip, dev, created_at, status, reason, approved_by}


def _purge_orphan_uploads():
    """清掉一天前遗留的上传视频；房间只在内存里，旧目录已经没人用了。

    只删超过 24 小时的目录，避免同一份 app 被别的进程/工具同时加载模块时误删
    正在使用的上传文件。
    """
    try:
        if not CINEMA_UPLOAD_ROOT.exists():
            return
        cutoff = time.time() - 86400.0
        for child in CINEMA_UPLOAD_ROOT.iterdir():
            try:
                if child.stat().st_mtime > cutoff:
                    continue
                if child.is_dir():
                    shutil.rmtree(child, ignore_errors=True)
                else:
                    child.unlink()
            except Exception:
                pass
    except Exception:
        pass


_purge_orphan_uploads()


def _ws_dev_cookie(ws) -> str:
    try:
        return str(ws.cookies.get("jm_dev", "") or "")
    except Exception:
        return ""


def _req_dev_cookie(req) -> str:
    try:
        return str(req.cookies.get("jm_dev", "") or "")
    except Exception:
        return ""


def _safe_eq(a, b) -> bool:
    """常量时间比较；非 ASCII cookie 等异常输入只判不等，不抛 500。"""
    sa = str(a or "")
    sb = str(b or "")
    if not sa or not sb:
        return False
    try:
        return bool(hmac.compare_digest(sa.encode("utf-8"), sb.encode("utf-8")))
    except Exception:
        return False


def _is_room_host(room, ip: str, dev: str = "") -> bool:
    """房主身份：绑定了设备标识的房间只认设备标识（换网络仍认）；本机服主房间按回环 IP。"""
    if not room:
        return False
    want = str(getattr(room, "host_dev", "") or "")
    if want:
        return bool(dev) and _safe_eq(want, dev)
    return str(ip) == str(room.host_ip)


def _attach_dev_cookie(resp, dev: str):
    """给还没有 jm_dev 的访客补发设备标识（属性与 transfer 登录时一致）。"""
    try:
        resp.set_cookie("jm_dev", dev, max_age=604800, httponly=True,
                        secure=True, samesite="strict", path="/")
    except Exception:
        pass
    return resp


def _is_room_host_req(room, req) -> bool:
    ip = req.client.host if req and req.client else ""
    return _is_room_host(room, ip, _req_dev_cookie(req))


def _staff_role(req) -> str:
    """当前网页请求的角色；只有 host/admin 可以审批开播申请。"""
    try:
        from .transfer import get_user_role
        ip = req.client.host if req and req.client else ""
        return get_user_role(ip, getattr(req, "scope", None), req)
    except Exception:
        return "guest"


def _panel_header_ok(req) -> bool:
    try:
        return (req.headers.get("x-jm-panel") or "").strip() == "1"
    except Exception:
        return False


def _same_requester(ip_a: str, dev_a: str, ip_b: str, dev_b: str) -> bool:
    """同一访客：带设备标识时按设备标识认（换网络不丢申请）；都没有标识时才退回比 IP。"""
    da = str(dev_a or "")
    db = str(dev_b or "")
    if da and db:
        return _safe_eq(da, db)
    return not da and not db and str(ip_a) == str(ip_b)


def _cleanup_cinema_requests(now=None):
    now = time.time() if now is None else now
    for rid, r in list(cinema_requests.items()):
        age = now - float(r.get("created_at") or 0)
        if r.get("status") == "pending" and age > CINEMA_REQUEST_TTL:
            r["status"] = "expired"
            r["reason"] = "申请已超时，请重新提交"
        if age > CINEMA_REQUEST_KEEP:
            cinema_requests.pop(rid, None)
    # 已批准但访客一直没进房的空房间，到点回收，避免长期占着房间名
    mgr = globals().get("cinema_manager")
    if mgr is not None:
        for room in list(mgr.rooms.values()):
            dl = float(getattr(room, "claim_deadline", 0) or 0)
            if dl and not room.host_ws and now > dl and not getattr(room, "auto_closing", False):
                room.auto_closing = True
                try:
                    asyncio.get_running_loop().create_task(_auto_close_unclaimed_room(mgr, room))
                except Exception:
                    mgr.close_room(room.room_name)
        for r in cinema_requests.values():
            if r.get("status") == "approved" and mgr.get_room(str(r.get("room_name") or "")) is None:
                r["status"] = "expired"
                r["reason"] = "获批后长时间未进入房间，请重新申请"


async def _auto_close_unclaimed_room(mgr, room):
    """超时未认领的批准房间：通知已在里面的观众并断开，再关闭房间。"""
    try:
        await room.broadcast({"type": "room_closed", "msg": "房间长时间无人认领，已自动关闭"})
    except Exception:
        pass
    for v in list(room.viewers.values()):
        try:
            await v["ws"].close()
        except Exception:
            pass
    try:
        mgr.close_room(room.room_name)
    except Exception:
        pass


def _cleanup_room_uploads(room):
    d = getattr(room, "upload_dir", None)
    if not d:
        return
    try:
        p = Path(d).resolve()
        root = CINEMA_UPLOAD_ROOT.resolve()
        if root in p.parents and p.exists():
            shutil.rmtree(p, ignore_errors=True)
    except Exception:
        pass


def _prune_room_uploads(room, keep=2):
    """只保留最近几个上传文件，旧的先删记录再尽力删盘，防止访客房间把磁盘塞满。"""
    items = list(getattr(room, "uploaded_videos", {}).items())
    if len(items) <= keep:
        return
    for uid, info in items[:-keep]:
        room.uploaded_videos.pop(uid, None)
        try:
            p = Path(str(info.get("path") or "")).resolve()
            root = CINEMA_UPLOAD_ROOT.resolve()
            if root in p.parents and p.exists():
                p.unlink()
        except Exception:
            pass


async def _notify_staff_cinema_request(payload: dict):
    """只通知服主/管理员的 WebSocket 连接（复用 transfer 的角色判断）；访客收不到。"""
    try:
        from . import transfer as _tr
        full = {"type": "cinema_request", **payload}
        for c in list(_tr.manager.conns):
            if _tr._conn_is_staff(c):
                try:
                    await c["ws"].send_json(full)
                except Exception:
                    pass
    except Exception:
        pass


# 未认证连接管理
pending_connections = {}  # {ip: {"ipv6": str, "time": timestamp, "room": str}}

# ===== FFmpeg Helper =====
def find_ffmpeg() -> str:
    """Find FFmpeg: system PATH -> imageio-ffmpeg -> project libs"""
    import subprocess
    from pathlib import Path
    
    # 1. System PATH
    try:
        result = _run(["ffmpeg", "-version"], capture_output=True, timeout=3)
        if result.returncode == 0:
            return "ffmpeg"
    except Exception as e:
        logger.debug(f"[FFmpeg] 系统PATH探测失败: {e}")
    
    # 2. imageio-ffmpeg package
    try:
        import imageio_ffmpeg
        ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
        if os.path.exists(ffmpeg_exe):
            return ffmpeg_exe
    except Exception as e:
        logger.debug(f"[FFmpeg] imageio_ffmpeg探测失败: {e}")
    
    # 3. Project libs directory
    project_root = Path(__file__).parent.parent
    libs_ffmpeg = project_root / "libs" / "imageio_ffmpeg" / "binaries" / "ffmpeg-win-x86_64-v7.1.exe"
    if libs_ffmpeg.exists():
        return str(libs_ffmpeg)
    
    # 4. python/libs directory (embedded)
    python_ffmpeg = project_root / "python" / "libs" / "ffmpeg.exe"
    if python_ffmpeg.exists():
        return str(python_ffmpeg)
    
    return None


# ===== FFmpeg Remux =====
async def stream_remux_to_host(room, video_path, host_ws, gen=None):
    """
    L25重构：纯Remux引擎 - 剥壳不压缩
    视频原样拷贝（-c:v copy），只转换不支持的音轨为AAC
    保留init段缓存机制；-re 按原速读取，避免大文件瞬间灌满浏览器内存
    """
    ffmpeg_path = find_ffmpeg()
    if not ffmpeg_path:
        await host_ws.send_json({"type": "error", "msg": "FFmpeg not found"})
        return
    
    # L25: 纯copy模式，不动用显卡/CPU转码
    cmd = [
        ffmpeg_path,
        "-re",                # 按源视频帧率节奏读取，长视频不会瞬间灌爆 WebSocket/内存
        "-i", video_path,
        "-c:v", "copy",       # 画面原样拷贝，不转码
        "-c:a", "aac",        # 不支持的音轨转AAC
        "-b:a", "256k",       # 保证高音质
        "-f", "mp4",
        "-movflags", "empty_moov+default_base_moof+frag_keyframe",
        "-flush_packets", "1",
        "-"
    ]
    logger.info("[Remux] L25纯Remux模式：剥壳不压缩，原画质输出")
    
    proc = None
    chunk_index = 0
    try:
        proc = await _async_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL
        )
        # 连续快速开播时，旧代次的任务在启动后发现自己已过期就直接退出
        if gen is not None and int(getattr(room, "remux_gen", 0)) != gen:
            return
        room.remux_process = proc
        room.is_playing = True
        room.remux_paused = False
        room.init_segment_cache = None
        room.init_segment_ready = False
        logger.info(f"[Remux] Started, PID: {proc.pid}")

        # Send remux_started notification
        await host_ws.send_json({"type": "remux_started"})

        chunk_size = 65536  # 64KB

        # Read chunks and send
        while True:
            if gen is not None and int(getattr(room, "remux_gen", 0)) != gen:
                break
            # 检查暂停状态（前端缓冲区控制）
            while room.remux_paused:
                await asyncio.sleep(0.1)
                if proc.returncode is not None:
                    break

            if proc.returncode is not None:
                break

            chunk = await proc.stdout.read(chunk_size)
            if not chunk:
                break
            # read 期间房主可能已经换片，旧任务不能再碰新任务的初始化缓存或广播旧分片
            if gen is not None and int(getattr(room, "remux_gen", 0)) != gen:
                break
            
            # 缓存开头的分片：给后加入的观众补初始数据；第一个分片前就通知房主和在场观众
            # 建 MediaSource，这样短片（不足 6 个分片）也能正常起播
            if not room.init_segment_ready:
                if room.init_segment_cache is None:
                    room.init_segment_cache = chunk
                    logger.info(f"[InitCache] 开始缓存初始化段，第1个chunk: {len(chunk)}字节")
                else:
                    room.init_segment_cache += chunk

                if chunk_index == 0:
                    try:
                        await host_ws.send_json({"type": "init_segment", "size": len(room.init_segment_cache)})
                    except Exception as e:
                        logger.warning(f"[InitCache] 发送给房主失败: {e}")
                    for viewer_ip, viewer_data in list(room.viewers.items()):
                        try:
                            vws = viewer_data.get("ws")
                            if viewer_data.get("ready", True) and vws and vws.client_state.name == 'CONNECTED':
                                await vws.send_json({"type": "init_segment", "size": len(room.init_segment_cache)})
                        except Exception as e:
                            logger.warning(f"[InitCache] 发送给观众 {viewer_ip} 失败: {e}")

                if chunk_index >= 5:
                    room.init_segment_ready = True
                    logger.info(f"[InitCache] 初始化段缓存完成: {len(room.init_segment_cache)}字节")

            if gen is not None and int(getattr(room, "remux_gen", 0)) != gen:
                break
            if host_ws.client_state.name == 'CONNECTED':
                # L25修正：房主chunk广播给所有观众
                chunk_index += 1
                
                # 广播给房主和观众
                # 房主也接收chunks播放（和观众同步）
                try:
                    if host_ws.client_state.name == 'CONNECTED':
                        await host_ws.send_bytes(chunk)
                except Exception as e:
                    logger.warning(f"[Remux] 发送给房主失败: {e}")
                
                # 广播给观众（还在补发 joined/init 的观众先跳过，避免分片抢在初始化段前面）
                for viewer_ip, viewer_data in list(room.viewers.items()):
                    try:
                        if viewer_data.get("ready", True) and viewer_data['ws'].client_state.name == 'CONNECTED':
                            await viewer_data['ws'].send_bytes(chunk)
                    except Exception as e:
                        logger.warning(f"[Remux] 发送给观众 {viewer_ip} 失败: {e}")
                
                total_players = 1 + len(room.viewers)  # 房主 + 观众
                if chunk_index % 100 == 0:
                    logger.info(f"[Remux] 已广播 {chunk_index} 个分片给 {total_players} 人（房主+观众）")
            else:
                logger.warning("[Remux] Host WebSocket disconnected, stopping")
                break
        
        # Normal end
        if gen is not None and int(getattr(room, "remux_gen", 0)) != gen:
            return
        if room.init_segment_cache:
            room.init_segment_ready = True
        if chunk_index == 0:
            try:
                if host_ws.client_state.name == 'CONNECTED':
                    await host_ws.send_json({"type": "remux_error", "msg": "视频无法解析或没有可播放内容"})
            except Exception:
                pass
            for viewer_data in list(room.viewers.values()):
                try:
                    vws = viewer_data.get("ws")
                    if viewer_data.get("ready", True) and vws and vws.client_state.name == 'CONNECTED':
                        await vws.send_json({"type": "remux_error", "msg": "视频无法解析或没有可播放内容"})
                except Exception:
                    pass
        else:
            try:
                if host_ws.client_state.name == 'CONNECTED':
                    await host_ws.send_json({"type": "remux_finished"})
            except Exception:
                pass
            for viewer_data in list(room.viewers.values()):
                try:
                    vws = viewer_data.get("ws")
                    if viewer_data.get("ready", True) and vws and vws.client_state.name == 'CONNECTED':
                        await vws.send_json({"type": "remux_finished"})
                except Exception:
                    pass
        logger.info(f"[Remux] Finished, total {chunk_index} chunks")

    except Exception as e:
        logger.error(f"[Remux] Error: {e}")
        try:
            if host_ws.client_state.name == 'CONNECTED':
                await host_ws.send_json({"type": "remux_error", "msg": str(e)})
        except:
            pass
        for viewer_data in list(room.viewers.values()):
            try:
                vws = viewer_data.get("ws")
                if viewer_data.get("ready", True) and vws and vws.client_state.name == 'CONNECTED':
                    await vws.send_json({"type": "remux_error", "msg": str(e)})
            except Exception:
                pass
    finally:
        # 只清理自己这个进程，避免旧任务结束时把新进程的引用清掉
        if room.remux_process is proc:
            room.is_playing = False
            room.remux_process = None
        if proc and proc.returncode is None:
            logger.info(f"[Remux] Terminating FFmpeg PID: {proc.pid}")
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
            logger.info("[Remux] Process killed, memory released")


async def _terminate_room_remux(room):
    """停掉房间当前的 FFmpeg 转播进程，启动新视频前先调用，避免旧进程变成孤儿。"""
    room.remux_gen = int(getattr(room, "remux_gen", 0)) + 1
    proc = getattr(room, "remux_process", None)
    room.remux_process = None
    room.is_playing = False
    if proc and proc.returncode is None:
        try:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
        except Exception:
            pass


def _start_room_remux(room, video_path, host_ws):
    """每次开播分配一个递增代次，连续开播时旧任务自动退出。"""
    room.remux_gen = int(getattr(room, "remux_gen", 0)) + 1
    gen = room.remux_gen
    return asyncio.create_task(stream_remux_to_host(room, video_path, host_ws, gen))


# ===== 影院房间 =====
class CinemaRoom:
    def __init__(self, room_name: str, host_ip: str, host_ipv6: str, host_dev: str = "", server_files_allowed: bool = True):
        self.room_name = room_name
        self.host_ip = host_ip
        self.host_ipv6 = host_ipv6
        self.host_dev = str(host_dev or "")
        self.server_files_allowed = bool(server_files_allowed)
        self.upload_dir = None
        self.uploaded_videos = {}
        self.uploading = 0          # 正在上传的请求数，限制同房间并发上传
        self.remux_gen = 0          # 转播代次，连续开播时旧任务看到代次变化就退出
        self.claim_deadline = 0.0   # 访客获批后必须在期限内连上房主 WS，否则回收空房间
        self.host_ws = None
        self.viewers = {}  # {ip: {"ws": ws, "ipv6": ipv6}}
        self.video_info = None  # {"name": ..., "size": ..., "duration": ...}
        self.play_state = {"playing": False, "current_time": 0, "duration": 0}
        self.created_at = time.time()
        self.remux_process = None  # FFmpeg process
        self.is_playing = False    # Remux state
        self.ffmpeg_path = None    # FFmpeg executable path
        # L20修复：添加init段缓存属性
        self.init_segment_cache = None  # fMP4初始化段缓存（ftyp+moov）
        self.init_segment_ready = False  # 标记初始化段是否已缓存
        self.remux_paused = False
        self.chat_history = []  # 聊天历史（最近100条）
        self.pending_viewers = {}  # 未认证观众 {ip: {"ipv6": str, "time": timestamp}}
  # 推送暂停状态
    
    def add_viewer(self, ip: str, ws: WebSocket, ipv6: str):
        self.viewers[ip] = {"ws": ws, "ipv6": ipv6}
    
    def remove_viewer(self, ip: str):
        if ip in self.viewers:
            del self.viewers[ip]
    
    def get_viewer_count(self):
        return len(self.viewers) + 1
    
    async def broadcast_chat_history(self, ws):
        """发送聊天历史给新连接"""
        for msg in self.chat_history[-100:]:
            try:
                await ws.send_json(msg)
            except:
                pass
    
    def add_chat_message(self, sender: str, text: str):
        """添加聊天消息到历史"""
        msg = {
            "type": "chat",
            "sender": sender,
            "text": text,
            "time": int(time.time() * 1000)
        }
        self.chat_history.append(msg)
        # 保留最近100条
        if len(self.chat_history) > 100:
            self.chat_history = self.chat_history[-100:]

    
    async def broadcast(self, msg: dict, exclude_ip: str = None):
        """广播给所有人（房主+观众）"""
        if self.host_ws and exclude_ip != self.host_ip:
            try:
                await self.host_ws.send_json(msg)
            except Exception as e: logger.warning(f"[系统异常捕获] 房主广播失败: {e}")
        for ip, v in self.viewers.items():
            if ip != exclude_ip:
                try:
                    await v["ws"].send_json(msg)
                except Exception as e: logger.warning(f"[系统异常捕获] 观众广播失败({ip}): {e}")


class CinemaManager:
    def __init__(self):
        self.rooms = {}
        self.host_rooms = {}
    
    def create_room(self, host_ip: str, host_ipv6: str, room_name: str,
                    host_dev: str = "", server_files_allowed: bool = True) -> str:
        if room_name in self.rooms:
            return None
        self.rooms[room_name] = CinemaRoom(room_name, host_ip, host_ipv6,
                                           host_dev=host_dev,
                                           server_files_allowed=server_files_allowed)
        self.host_rooms[host_ip] = room_name
        logger.info(f"[影院] 创建: {room_name}")
        return room_name

    def get_room(self, room_name: str) -> CinemaRoom:
        return self.rooms.get(room_name)

    def get_room_by_host(self, host_ip: str, host_dev: str = ""):
        """查找房主自己的房间：绑定设备的房间按设备标识找（换 IP 也认），本机房间按 IP 找。"""
        hd = str(host_dev or "")
        for room in list(self.rooms.values()):
            want = str(getattr(room, "host_dev", "") or "")
            if want:
                if hd and _safe_eq(want, hd):
                    return room
            elif not hd and str(room.host_ip) == str(host_ip):
                return room
        return None

    def close_room(self, room_name: str):
        if room_name in self.rooms:
            room = self.rooms[room_name]
            _cleanup_room_uploads(room)
            if self.host_rooms.get(room.host_ip) == room_name:
                del self.host_rooms[room.host_ip]
            del self.rooms[room_name]
            logger.info(f"[影院] 关闭: {room_name}")


cinema_manager = CinemaManager()


# ===== 拓扑管理 =====
class TopologyManager:
    def assign_parents(self, room: CinemaRoom, new_ip: str, new_ipv6: str) -> list:
        """分配父节点列表（最多2个）"""
        candidates = [{"ip": room.host_ip, "ipv6": room.host_ipv6, "is_host": True}]
        for ip, v in room.viewers.items():
            if v.get("ipv6") and ip != new_ip:
                candidates.append({"ip": ip, "ipv6": v["ipv6"], "is_host": False})
        candidates.sort(key=lambda x: len(room.viewers.get(x["ip"], {})))
        return candidates[:2]


topology_manager = TopologyManager()


# ===== 路由 =====
cinema_app = APIRouter()


@cinema_app.get("/")
async def home(request: Request):
    """独立旧影院页已停用：普通访问回到首页影院卡片；嵌入预览仍返回旧页。"""
    if request.query_params.get("embed") == "1":
        return FileResponse(Path(__file__).parent.parent / "static" / "cinema.html")
    return RedirectResponse(url="/?open=cinema", status_code=302)


@cinema_app.get("/rooms")
async def list_rooms(request: Request):
    _cleanup_cinema_requests()
    ip = request.client.host if request.client else ""
    dev = _req_dev_cookie(request)
    out = []
    for r in cinema_manager.rooms.values():
        mine = _is_room_host(r, ip, dev)
        item = {
            "name": r.room_name,
            "viewers": r.get_viewer_count(),
            "has_video": r.video_info is not None,
            "mine": mine,
        }
        if mine:
            item["server_files_allowed"] = bool(r.server_files_allowed)
        out.append(item)
    return {"rooms": out}


@cinema_app.get("/browse")
async def browse_files(path: str = "", req: Request = None):
    """Browse directories and video files - 物理封死路径穿越"""
    from .transfer import deny_non_admin
    denied = deny_non_admin(req)
    if denied:
        return denied
    video_exts = {".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".webm", ".m4v"}
    
    # 获取配置中的安全路径白名单
    from .transfer import config
    safe_root = config.get("video_scan_root", "")
    if not safe_root:
        return {"ok": False, "msg": "未配置 video_scan_root，不能浏览目录", "code": 403}
    
    # Empty path -> list drives (Windows)
    if not path:
        path = safe_root

    # Check path exists
    target = Path(path).resolve()  # 物理绝对路径解析
    
    # 路径穿越封死：只有白名单路径及其子目录才允许访问
    if safe_root:
        safe_root_path = Path(safe_root).resolve()
        try:
            # 检查目标路径是否在白名单路径下
            target.relative_to(safe_root_path)
        except ValueError:
            return {"ok": False, "msg": "Access denied - path traversal blocked", "code": 403}
    
    if not target.exists() or not target.is_dir():
        return {"ok": False, "msg": "Path not found"}
    
    items = []
    try:
        for entry in os.scandir(target):
            if entry.name.startswith('.'):
                continue
            if entry.is_dir():
                items.append({"name": entry.name, "path": entry.path, "type": "dir"})
            elif entry.is_file():
                ext = os.path.splitext(entry.name)[1].lower()
                if ext in video_exts:
                    items.append({"name": entry.name, "path": entry.path, "type": "file"})
    except PermissionError:
        return {"ok": False, "msg": "Permission denied"}
    
    # Sort: dirs first, then files
    items.sort(key=lambda x: (0 if x["type"] == "dir" else 1, x["name"]))
    return {"ok": True, "data": items}


@cinema_app.post("/create")
async def create_room(request: Request, room_name: str = "", host_ipv6: str = ""):
    ip = request.client.host if request.client else "?"
    room_name = str(room_name or "").strip()
    if not room_name:
        return JSONResponse({"ok": False, "msg": "房间名不能为空"}, status_code=400)
    if len(room_name) > 40 or any(ord(ch) < 32 for ch in room_name):
        return JSONResponse({"ok": False, "msg": "房间名最长 40 个字，不能含控制字符"}, status_code=400)
    if room_name in (".", "..") or any(ch in room_name for ch in "/\\?#%"):
        return JSONResponse({"ok": False, "msg": "房间名不能包含 / \\ ? # %，也不能是 . 或 .."}, status_code=400)
    # 先回收过期的未认领房间/申请，避免旧房间名把新申请挡住
    _cleanup_cinema_requests()

    role = _staff_role(request)
    dev = _req_dev_cookie(request)
    existing = cinema_manager.get_room_by_host(ip, dev)
    if existing:
        return {"ok": True, "room_name": existing.room_name, "pending": False,
                "server_files_allowed": bool(existing.server_files_allowed)}

    # 服主 / 管理员：保持原来的直接建房流程（本地服主用服务器文件开播）
    if role in ("host", "admin"):
        result = cinema_manager.create_room(
            ip, host_ipv6, room_name,
            host_dev=(dev if role == "admin" else ""),
            server_files_allowed=True,
        )
        if result is None:
            return JSONResponse({"ok": False, "msg": "房间已存在，请换个名字"}, status_code=400)
        try:
            from .transfer import add_log
            add_log("影院房间", "创建 %s" % room_name, ip, source="cinema",
                    category="cinema", role=role)
        except Exception:
            pass
        return {"ok": True, "room_name": room_name, "pending": False,
                "server_files_allowed": True}

    # 访客：先提交开播申请，管理员或服主同意后才创建房间
    # 没有 jm_dev 的访客（例如只靠已验证 IP 放行）补发一个设备标识，房间和上传都绑定这台设备
    dev_issued = False
    if not dev:
        dev = secrets.token_urlsafe(24)
        dev_issued = True
    if cinema_manager.get_room(room_name) is not None:
        return JSONResponse({"ok": False, "msg": "房间已存在，请换个名字"}, status_code=400)
    for r in cinema_requests.values():
        if r.get("status") == "pending" and _same_requester(r.get("ip"), r.get("dev"), ip, dev):
            return {"ok": True, "pending": True, "request_id": r["id"],
                    "room_name": r["room_name"],
                    "msg": "已提交开播申请，等待管理员或服主同意"}
    # 同一设备每分钟最多 10 条申请、同一 IP 最多 5 条待审批，防止刷满队列
    now_ts = time.time()
    recent_same_client = sum(1 for r in cinema_requests.values()
                             if _same_requester(r.get("ip"), r.get("dev"), ip, dev)
                             and now_ts - float(r.get("created_at") or 0) < 60.0)
    if recent_same_client >= 10:
        return JSONResponse({"ok": False, "msg": "提交开播申请太频繁，请稍后再试"}, status_code=429)
    pending_same_ip = sum(1 for r in cinema_requests.values()
                          if r.get("status") == "pending" and r.get("ip") == ip)
    if pending_same_ip >= 5:
        return JSONResponse({"ok": False, "msg": "这个网络下待审批的申请太多了，请等管理员处理"}, status_code=429)
    if any(r.get("status") == "pending" and r.get("room_name") == room_name
           for r in cinema_requests.values()):
        return JSONResponse({"ok": False, "msg": "这个房间名已有申请在等待审批"}, status_code=400)
    if sum(1 for r in cinema_requests.values() if r.get("status") == "pending") >= 50 \
            or len(cinema_requests) >= 500:
        return JSONResponse({"ok": False, "msg": "待审批申请过多，请稍后再试"}, status_code=429)
    rid = secrets.token_urlsafe(12)
    cinema_requests[rid] = {
        "id": rid, "room_name": room_name, "ip": ip, "dev": dev,
        "created_at": time.time(), "status": "pending", "reason": "", "approved_by": "",
    }
    try:
        from .transfer import add_log
        add_log("影院申请", "访客申请开播 %s" % room_name, ip, source="cinema",
                category="cinema", role="guest")
    except Exception:
        pass
    await _notify_staff_cinema_request({"request_id": rid, "room_name": room_name})
    resp = JSONResponse({"ok": True, "pending": True, "request_id": rid, "room_name": room_name,
                         "msg": "已提交开播申请，等待管理员或服主同意"})
    if dev_issued:
        _attach_dev_cookie(resp, dev)
    return resp


@cinema_app.get("/room_request_status")
async def room_request_status(request: Request, id: str = ""):
    """发起申请的访客轮询自己的申请状态。"""
    _cleanup_cinema_requests()
    rec = cinema_requests.get(str(id or ""))
    ip = request.client.host if request.client else ""
    dev = _req_dev_cookie(request)
    if not rec or not _same_requester(rec.get("ip"), rec.get("dev"), ip, dev):
        return JSONResponse({"ok": False, "msg": "申请不存在或已过期"}, status_code=404)
    sfa = False
    if rec.get("status") == "approved":
        rm = cinema_manager.get_room(str(rec.get("room_name") or ""))
        if rm:
            sfa = bool(rm.server_files_allowed)
    return {"ok": True, "status": rec.get("status"), "room_name": rec.get("room_name"),
            "reason": rec.get("reason", ""), "server_files_allowed": sfa}


@cinema_app.post("/room_request_cancel")
async def room_request_cancel(request: Request):
    """访客取消自己还没审批的申请。"""
    try:
        data = await request.json()
    except Exception:
        data = {}
    rid = str((data or {}).get("id") or "")
    ip = request.client.host if request.client else ""
    dev = _req_dev_cookie(request)
    rec = cinema_requests.get(rid)
    if not rec or not _same_requester(rec.get("ip"), rec.get("dev"), ip, dev):
        return JSONResponse({"ok": False, "msg": "申请不存在"}, status_code=404)
    if rec.get("status") == "pending":
        rec["status"] = "cancelled"
        rec["reason"] = "已取消"
    return {"ok": True}


@cinema_app.get("/room_requests")
async def list_room_requests(request: Request):
    """服主/管理员查看待审批的访客开播申请。"""
    role = _staff_role(request)
    if role not in ("host", "admin"):
        return JSONResponse({"ok": False, "msg": "只有管理员或服主可以审批开播申请"}, status_code=403)
    _cleanup_cinema_requests()
    out = []
    for r in cinema_requests.values():
        if r.get("status") == "pending":
            out.append({"id": r["id"], "room_name": r["room_name"],
                        "ip": r.get("ip", ""), "created_at": r.get("created_at", 0)})
    out.sort(key=lambda x: x.get("created_at", 0))
    return {"ok": True, "requests": out}


@cinema_app.post("/room_requests/approve")
async def approve_room_request(request: Request):
    role = _staff_role(request)
    if role not in ("host", "admin"):
        return JSONResponse({"ok": False, "msg": "只有管理员或服主可以同意开播申请"}, status_code=403)
    if not _panel_header_ok(request):
        return JSONResponse({"ok": False, "msg": "缺少确认头"}, status_code=403)
    try:
        data = await request.json()
    except Exception:
        data = {}
    rid = str((data or {}).get("id") or "")
    _cleanup_cinema_requests()
    rec = cinema_requests.get(rid)
    if not rec:
        return JSONResponse({"ok": False, "msg": "申请不存在"}, status_code=404)
    if rec.get("status") != "pending":
        return JSONResponse({"ok": False, "msg": "申请已处理或已过期"}, status_code=409)
    if cinema_manager.get_room(rec["room_name"]) is not None:
        rec["status"] = "rejected"
        rec["reason"] = "房间名已被占用，请让访客换个名字重新申请"
        return JSONResponse({"ok": False, "msg": "房间名已被占用，申请已驳回"}, status_code=400)
    if cinema_manager.get_room_by_host(rec["ip"], rec.get("dev", "")) is not None:
        rec["status"] = "rejected"
        rec["reason"] = "这台设备已经有开播中的房间"
        return JSONResponse({"ok": False, "msg": "该设备已有房间，申请已驳回"}, status_code=400)
    result = cinema_manager.create_room(
        rec["ip"], "", rec["room_name"],
        host_dev=rec.get("dev", ""), server_files_allowed=False,
    )
    if result is None:
        rec["status"] = "rejected"
        rec["reason"] = "房间创建失败"
        return JSONResponse({"ok": False, "msg": "房间创建失败"}, status_code=400)
    new_room = cinema_manager.get_room(rec["room_name"])
    if new_room is not None:
        new_room.claim_deadline = time.time() + CINEMA_REQUEST_TTL
    rec["status"] = "approved"
    rec["approved_by"] = role
    rec["reason"] = ""
    for other in cinema_requests.values():
        if other is not rec and other.get("status") == "pending" \
                and _same_requester(other.get("ip"), other.get("dev"), rec.get("ip"), rec.get("dev")):
            other["status"] = "rejected"
            other["reason"] = "同一设备其他开播申请已通过"
    try:
        from .transfer import add_log
        ip = request.client.host if request.client else ""
        add_log("影院审批", "同意 %s 开播 %s" % (rec.get("ip", ""), rec["room_name"]), ip,
                source="cinema", category="cinema", role=role)
    except Exception:
        pass
    return {"ok": True, "room_name": rec["room_name"], "request_id": rid}


@cinema_app.post("/room_requests/reject")
async def reject_room_request(request: Request):
    role = _staff_role(request)
    if role not in ("host", "admin"):
        return JSONResponse({"ok": False, "msg": "只有管理员或服主可以拒绝开播申请"}, status_code=403)
    if not _panel_header_ok(request):
        return JSONResponse({"ok": False, "msg": "缺少确认头"}, status_code=403)
    try:
        data = await request.json()
    except Exception:
        data = {}
    rid = str((data or {}).get("id") or "")
    _cleanup_cinema_requests()
    rec = cinema_requests.get(rid)
    if not rec:
        return JSONResponse({"ok": False, "msg": "申请不存在"}, status_code=404)
    if rec.get("status") != "pending":
        return JSONResponse({"ok": False, "msg": "申请已处理或已过期"}, status_code=409)
    rec["status"] = "rejected"
    rec["reason"] = "管理员或服主拒绝了开播申请"
    try:
        from .transfer import add_log
        ip = request.client.host if request.client else ""
        add_log("影院审批", "拒绝 %s 开播 %s" % (rec.get("ip", ""), rec["room_name"]), ip,
                source="cinema", category="cinema", role=role)
    except Exception:
        pass
    return {"ok": True, "request_id": rid}


@cinema_app.post("/upload_video")
async def upload_cinema_video(request: Request, room_name: str = "", filename: str = ""):
    """已获批准开播的房主上传本机视频，供服务器 FFmpeg 转播；只允许该房间房主。

    请求体是原始视频字节流（不是表单），边收边写盘，避免整段视频先进内存。
    """
    room = cinema_manager.get_room(str(room_name or "").strip())
    if not room:
        return JSONResponse({"ok": False, "msg": "房间不存在"}, status_code=404)
    if not _is_room_host_req(room, request):
        return JSONResponse({"ok": False, "msg": "只有该房间的房主可以上传视频"}, status_code=403)
    if int(getattr(room, "uploading", 0) or 0) >= 1:
        return JSONResponse({"ok": False, "msg": "这个房间正在上传视频，请等前一个传完"}, status_code=429)
    raw = os.path.basename(str(filename or "").replace("\\", "/"))
    ext = os.path.splitext(raw)[1].lower()
    if not raw or ext not in _VIDEO_EXTS:
        return JSONResponse({"ok": False, "msg": "只支持上传视频文件"}, status_code=400)
    try:
        clen = int(request.headers.get("content-length") or 0)
    except Exception:
        clen = 0
    if clen > CINEMA_UPLOAD_MAX:
        return JSONResponse({"ok": False, "msg": "视频超过 2GB 上限"}, status_code=413)
    existing_total = sum(int(v.get("size") or 0) for v in room.uploaded_videos.values())
    if existing_total + clen > CINEMA_UPLOAD_MAX * 2:
        return JSONResponse({"ok": False, "msg": "房间存储空间已满（最多约 4GB），请先关闭房间或等旧片清理"}, status_code=413)
    try:
        CINEMA_UPLOAD_ROOT.mkdir(parents=True, exist_ok=True)
        free_bytes = shutil.disk_usage(CINEMA_UPLOAD_ROOT.parent).free
        if free_bytes < 512 * 1024 * 1024 or (clen and free_bytes < clen + 256 * 1024 * 1024):
            return JSONResponse({"ok": False, "msg": "服务器磁盘空间不足，暂时不能上传"}, status_code=507)
    except Exception:
        pass
    dest = None
    total = 0
    room.uploading = int(getattr(room, "uploading", 0) or 0) + 1
    try:
        CINEMA_UPLOAD_ROOT.mkdir(parents=True, exist_ok=True)
        if not room.upload_dir:
            room.upload_dir = str(CINEMA_UPLOAD_ROOT / secrets.token_hex(8))
        updir = Path(room.upload_dir)
        updir.mkdir(parents=True, exist_ok=True)
        upload_id = secrets.token_urlsafe(12)
        dest = updir / (upload_id + ext)
        with open(dest, "wb") as f:
            async for chunk in request.stream():
                if not chunk:
                    continue
                total += len(chunk)
                if total > CINEMA_UPLOAD_MAX or existing_total + total > CINEMA_UPLOAD_MAX * 2:
                    f.close()
                    try:
                        dest.unlink()
                    except Exception:
                        pass
                    room.uploading = max(0, int(getattr(room, "uploading", 1) or 1) - 1)
                    return JSONResponse({"ok": False, "msg": "视频超过上限或房间存储已满"}, status_code=413)
                f.write(chunk)
    except Exception as e:
        if dest is not None:
            try:
                dest.unlink()
            except Exception:
                pass
        room.uploading = max(0, int(getattr(room, "uploading", 1) or 1) - 1)
        return JSONResponse({"ok": False, "msg": "上传失败：%s" % str(e)[:80]}, status_code=500)
    if total <= 0:
        try:
            dest.unlink()
        except Exception:
            pass
        room.uploading = max(0, int(getattr(room, "uploading", 1) or 1) - 1)
        return JSONResponse({"ok": False, "msg": "视频文件是空的"}, status_code=400)
    if cinema_manager.get_room(room.room_name) is not room:
        try:
            dest.unlink()
        except Exception:
            pass
        room.uploading = max(0, int(getattr(room, "uploading", 1) or 1) - 1)
        return JSONResponse({"ok": False, "msg": "房间已经关闭"}, status_code=404)
    room.uploaded_videos[upload_id] = {"path": str(dest), "name": raw[:120], "size": total}
    _prune_room_uploads(room, keep=1)
    room.uploading = max(0, int(getattr(room, "uploading", 1) or 1) - 1)
    try:
        from .transfer import add_log
        ip = request.client.host if request.client else ""
        add_log("影院上传", "%s · %s" % (room.room_name, raw[:60]), ip,
                source="cinema", category="cinema", role="guest")
    except Exception:
        pass
    return {"ok": True, "upload_id": upload_id, "name": raw[:120], "size": total}


@cinema_app.post("/close")
async def close_room(request: Request):
    ip = request.client.host if request.client else "?"
    dev = _req_dev_cookie(request)
    room = cinema_manager.get_room_by_host(ip, dev)
    if room and _is_room_host(room, ip, dev):
        # 先停掉转播再关房，否则 Windows 上 FFmpeg 还占着视频文件，上传目录删不干净
        await _terminate_room_remux(room)
        await room.broadcast({"type": "room_closed", "msg": "房主关闭了房间"})
        cinema_manager.close_room(room.room_name)
        try:
            from .transfer import add_log
            add_log("影院房间", "关闭 %s" % room.room_name, ip, source="cinema",
                    category="cinema", role=_staff_role(request))
        except Exception:
            pass
        return {"ok": True}
    return JSONResponse({"ok": False, "msg": "无房间"}, status_code=404)


# ===== WebSocket =====
@cinema_app.websocket("/room/{room_name}")
async def room_ws(ws: WebSocket, room_name: str):
    ip = ws.client.host if ws.client else "?"
    # 【V80g 安全加固】影院房间 WS 仅本机或已验证IP
    from .transfer import ws_trusted as _ws_trusted, ws_origin_ok as _ws_origin_ok
    if not _ws_origin_ok(ws):
        await ws.close(code=4403)
        return
    # 【20260913 修复】先 accept 再 close(4401), 否则浏览器收到 1006, 前端误判服务器死亡
    await ws.accept()
    if not _ws_trusted(ws):
        await ws.close(code=4401)
        return
    
    room = cinema_manager.get_room(room_name)
    if not room:
        await ws.send_json({"type": "error", "msg": "房间不存在"})
        await ws.close()
        return
    try:
        from .transfer import add_log
        add_log("影院房间", "加入 %s" % room_name, ip, source="cinema", category="cinema", role="guest")
    except Exception:
        pass
    
    viewer_ipv6 = None
    # 本机服主按回环即可；远程/访客房主必须同时对上源 IP 和设备 cookie
    is_host = _is_room_host(room, ip, _ws_dev_cookie(ws))

    try:
        init = json.loads(await asyncio.wait_for(ws.receive_text(), timeout=10))
        viewer_ipv6 = str(init.get("ipv6", "") or "")
    except:
        await ws.close()
        return

    if is_host:
        # ===== 房主 =====
        room.host_ws = ws
        room.claim_deadline = 0.0
        if viewer_ipv6:
            room.host_ipv6 = viewer_ipv6
        await ws.send_json({"type": "joined", "is_host": True, "viewer_count": room.get_viewer_count()})
        
        if room.video_info:
            await ws.send_json({"type": "video_info", **room.video_info})
        
        try:
            while True:
                msg = json.loads(await ws.receive_text())
                t = msg.get("type")
                
                if t == "video_info":
                    room.video_info = {"name": msg.get("name"), "size": msg.get("size"), "duration": msg.get("duration")}
                    await room.broadcast({"type": "video_info", **room.video_info}, exclude_ip=ip)
                
                elif t == "play_state":
                    room.play_state = {"playing": msg.get("playing"), "current_time": msg.get("current_time"), "duration": msg.get("duration")}
                    await room.broadcast({"type": "play_state", **room.play_state}, exclude_ip=ip)
                
                elif t == "start_remux":
                    upload_id = str(msg.get("upload_id") or "")
                    video_path = msg.get("video_path")
                    if upload_id:
                        info = room.uploaded_videos.get(upload_id)
                        use_path = ""
                        if info:
                            try:
                                p = Path(str(info.get("path") or "")).resolve()
                                updir = Path(str(room.upload_dir or "")).resolve()
                                if updir in p.parents and p.is_file():
                                    use_path = str(p)
                            except Exception:
                                use_path = ""
                        if not use_path:
                            await ws.send_json({"type": "error", "msg": "上传的视频不存在或已被清理"})
                        else:
                            await _terminate_room_remux(room)
                            _start_room_remux(room, use_path, ws)
                    elif not room.server_files_allowed:
                        # 访客房间不允许读取服务器上的任意路径，只能播自己上传的视频
                        await ws.send_json({"type": "error", "msg": "访客房主只能播放自己上传的视频", "code": 403})
                    else:
                        # 物理封死路径穿越 - 验证白名单
                        from .transfer import config
                        safe_root = config.get("video_scan_root", "")
                        path_blocked = False
                        if safe_root and video_path:
                            safe_root_path = Path(safe_root).resolve()
                            try:
                                Path(video_path).resolve().relative_to(safe_root_path)
                            except ValueError:
                                path_blocked = True

                        if path_blocked:
                            await ws.send_json({"type": "error", "msg": "Access denied - path traversal blocked", "code": 403})
                        elif not safe_root:
                            await ws.send_json({"type": "error", "msg": "未配置 video_scan_root，请改用本机视频上传", "code": 403})
                        elif not video_path or not os.path.exists(video_path):
                            await ws.send_json({"type": "error", "msg": "Video file not found"})
                        else:
                            await _terminate_room_remux(room)
                            _start_room_remux(room, video_path, ws)

                elif t == "stop_remux":
                    if room.remux_process and room.remux_process.returncode is None:
                        await _terminate_room_remux(room)
                        await ws.send_json({"type": "remux_stopped"})
                
                elif t == "pause_remux":
                    room.remux_paused = True
                
                elif t == "resume_remux":
                    room.remux_paused = False
                
                elif t == "chat":
                    # 房主收到chat，存储并广播
                    sender = msg.get("from", "观众")
                    text = msg.get("text", "")
                    if text:
                        room.add_chat_message(sender, text)
                        await room.broadcast({"type": "chat", "from": sender, "text": text})
                
                elif t in ("offer", "answer", "candidate"):
                    target = msg.get("target")
                    if target in room.viewers:
                        await room.viewers[target]["ws"].send_json({
                            "type": t,
                            "from": ip,
                            "from_ipv6": room.host_ipv6,
                            t: msg.get(t)
                        })
                    elif t == "offer" and target is None:
                        for v in room.viewers.values():
                            await v["ws"].send_json({
                                "type": "offer",
                                "from": ip,
                                "from_ipv6": room.host_ipv6,
                                "offer": msg.get("offer")
                            })
        
        except Exception as e:
            logger.info(f"[影院] 房主断开: {ip}")
        finally:
            # 只有当前这条连接还是房间的房主连接时才清理，避免旧连接收尾误关/误停新房主
            if room.host_ws is ws:
                if getattr(room, "remux_process", None):
                    await _terminate_room_remux(room)
                room.host_ws = None
                await room.broadcast({"type": "host_left", "msg": "房主已断开"})
                # 删除房间（房主离开时）- 物理修复命名空间崩溃
                if room_name in cinema_manager.rooms:
                    cinema_manager.close_room(room_name)  # 使用安全关闭方法
                    logger.info(f"[影院] 房间 {room_name} 已删除（房主离开）")
    
    else:
        # ===== 观众 =====
        # 检查黑名单
        if ip in cinema_blacklist.get("ips", []):
            await ws.send_json({"type": "error", "msg": "你已被列入黑名单"})
            await ws.close()
            return
        
        # 记录待批准观众（通知房主）
        room.pending_viewers[ip] = {"ipv6": viewer_ipv6, "time": time.time()}
        if room.host_ws:
            await room.host_ws.send_json({
                "type": "pending_viewer",
                "ip": ip,
                "ipv6": viewer_ipv6
            })
        
        # 直接加入（暂不强制批准流程）；先标成未就绪，等 joined/聊天历史/初始化段都发完再收实时分片
        room.add_viewer(ip, ws, viewer_ipv6)
        room.viewers[ip]["ready"] = False
        count = room.get_viewer_count()

        try:
            await ws.send_json({
                "type": "joined",
                "is_host": False,
                "viewer_count": count,
                "video_info": room.video_info,
                "play_state": room.play_state,
                "parents": topology_manager.assign_parents(room, ip, viewer_ipv6),
                "my_ipv6": viewer_ipv6
            })

            # 发送聊天历史
            await room.broadcast_chat_history(ws)

            # 给新观众补开头的初始化段（缓存还没满 6 个分片时也发，避免短片/中途加入的观众没有 MediaSource）
            if room.init_segment_cache:
                await ws.send_json({"type": "init_segment", "size": len(room.init_segment_cache)})
                await ws.send_bytes(room.init_segment_cache)
                logger.info(f"[InitCache] 发送初始化段给观众 {ip}: {len(room.init_segment_cache)}字节")
        except Exception as e:
            logger.error(f"[InitCache] 观众 {ip} 初始化失败: {e}")
            room.remove_viewer(ip)
            try:
                await ws.close()
            except Exception:
                pass
            return

        if ip in room.viewers:
            room.viewers[ip]["ready"] = True
        await room.broadcast({"type": "viewer_count", "count": room.get_viewer_count()})

        try:
            while True:
                msg = json.loads(await ws.receive_text())
                t = msg.get("type")
                
                if t == "answer" and room.host_ws:
                    await room.host_ws.send_json({
                        "type": "answer",
                        "from": ip,
                        "from_ipv6": viewer_ipv6,
                        "answer": msg.get("answer")
                    })
                
                elif t == "candidate":
                    target = msg.get("target", room.host_ip)
                    if target == room.host_ip and room.host_ws:
                        await room.host_ws.send_json({
                            "type": "candidate",
                            "from": ip,
                            "from_ipv6": viewer_ipv6,
                            "candidate": msg.get("candidate")
                        })
                    elif target in room.viewers:
                        await room.viewers[target]["ws"].send_json({
                            "type": "candidate",
                            "from": ip,
                            "from_ipv6": viewer_ipv6,
                            "candidate": msg.get("candidate")
                        })
        
        except Exception as e:
            logger.info(f"[影院] 观众断开: {ip}")
        finally:
            room.remove_viewer(ip)
            count = room.get_viewer_count()
            await room.broadcast({"type": "viewer_count", "count": count})



# ===== 房主黑名单管理 =====
@cinema_app.post("/host/blacklist")
async def host_add_blacklist(room_name: str = "", ip: str = "", req: Request = None):
    """房主将IP加入黑名单（仅服主/管理员开的房间可用；访客房主不允许改全局黑名单）"""
    room = cinema_manager.get_room(room_name)

    if not room or not _is_room_host_req(room, req):
        return JSONResponse({"ok": False, "msg": "无权限"}, status_code=403)
    if not room.server_files_allowed:
        return JSONResponse({"ok": False, "msg": "访客房间不支持全局黑名单"}, status_code=403)

    if ip and ip not in cinema_blacklist.get("ips", []):
        cinema_blacklist["ips"].append(ip)
        save_cinema_blacklist(cinema_blacklist)
        
        # 断开该IP的连接
        if ip in room.viewers:
            try:
                await room.viewers[ip]["ws"].close()
            except:
                pass
            room.remove_viewer(ip)
        
        # 广播黑名单更新
        await room.broadcast({"type": "blacklist_update", "ips": cinema_blacklist["ips"]})
        logger.info(f"[影院黑名单] {ip} 已被房主加入")
    
    return {"ok": True, "ips": cinema_blacklist["ips"]}

@cinema_app.get("/host/pending")
async def host_get_pending(room_name: str = "", req: Request = None):
    """获取未认证观众列表"""
    room = cinema_manager.get_room(room_name)

    if not room or not _is_room_host_req(room, req):
        return JSONResponse({"ok": False, "msg": "无权限"}, status_code=403)

    return {"pending": room.pending_viewers}


# 注册
PlateRegistry.register(PlateInfo(
    name="cinema",
    display_name="远程影院",
    description="IPv6 P2P视频同步",
    icon="fa-film",
    route_prefix="/cinema",
    color="#e91e63",
    status="active",
    module="cinema"
), cinema_app)