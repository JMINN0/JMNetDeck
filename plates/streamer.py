# plates/streamer.py
# 实时转码流媒体服务器 - 支持所有视频格式
import os
import json
import asyncio
import subprocess
import logging
from pathlib import Path
from typing import Optional, Dict, List
from dataclasses import dataclass, field
import time
import shutil

# ===== Windows 子进程统一隐藏窗口（2026-11-06）=====
# Windows Terminal 作为默认终端宿主时，每个 console 子进程都会弹一个窗口；
# ping/tracert 并发扫描会瞬间堆出几百个窗口。这里统一加 CREATE_NO_WINDOW +
# STARTF_USESHOWWINDOW，不改并发、不限速。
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

# === 显卡算力自适应降级机制 ===
def get_encoder(ffmpeg_path: str = "ffmpeg") -> tuple:
    """物理探测底层驱动支持的编码器，实现算力自适应降级"""
    try:
        # 物理探测底层驱动支持的编码器
        res = _run([ffmpeg_path, "-encoders"], capture_output=True, text=True, timeout=2)
        if "h264_nvenc" in res.stdout:
            logger.info("[编码器] 检测到NVIDIA NVENC，启用硬解")
            return "h264_nvenc", "p4"  # NVENC预设
    except Exception as e:
        logger.warning(f"[编码器] 探测失败: {e}")
    
    # 算力降级：回退到CPU软解，并使用极速预设保全算力
    logger.info("[编码器] 无NVENC，降级到CPU软解 libx264")
    return "libx264", "ultrafast"

@dataclass
class StreamSession:
    """流媒体会话"""
    session_id: str
    source_file: str
    output_dir: str
    status: str = "pending"  # pending, transcoding, ready, error, stopped
    created_at: float = field(default_factory=time.time)
    viewers: List[str] = field(default_factory=list)
    current_segment: int = 0
    total_segments: int = 0
    progress: float = 0.0
    duration: float = 0.0
    ffmpeg_process: Optional[subprocess.Popen] = None
    bitrates: Dict[str, int] = field(default_factory=lambda: {
        "1080p": 5000000,
        "720p": 2500000,
        "480p": 1000000,
        "360p": 500000
    })
    
class StreamManager:
    """流媒体管理器"""
    
    def __init__(self, output_base: str = None):
        if output_base is None:
            # 使用项目目录下的 stream_output
            output_base = Path(__file__).parent.parent / "stream_output"
        self.output_base = Path(output_base)
        self.output_base.mkdir(parents=True, exist_ok=True)
        self.sessions: Dict[str, StreamSession] = {}
        
    def get_ffmpeg_path(self) -> str:
        """获取FFmpeg路径"""
        # 尝试从环境变量获取
        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg:
            return ffmpeg
        # 尝试常见安装路径
        common_paths = [
            "C:/ffmpeg/bin/ffmpeg.exe",
            "C:/Program Files/ffmpeg/bin/ffmpeg.exe",
        ]
        for p in common_paths:
            if os.path.exists(p):
                return p
        return "ffmpeg"
    
    def probe_video(self, file_path: str) -> Dict:
        """获取视频信息"""
        ffprobe = shutil.which("ffprobe") or "ffprobe"
        cmd = [
            ffprobe, "-v", "quiet",
            "-print_format", "json",
            "-show_format", "-show_streams",
            file_path
        ]
        try:
            result = _run(cmd, capture_output=True, text=True, timeout=30)
            if result.returncode == 0:
                return json.loads(result.stdout)
        except Exception as e:
            logger.error(f"Probe failed: {e}")
        return {}
    
    def get_video_info(self, file_path: str) -> Dict:
        """提取关键视频信息"""
        probe = self.probe_video(file_path)
        if not probe:
            return {}
        
        info = {
            "duration": float(probe.get("format", {}).get("duration", 0)),
            "size": int(probe.get("format", {}).get("size", 0)),
            "bitrate": int(probe.get("format", {}).get("bit_rate", 0)),
            "format": probe.get("format", {}).get("format_name", ""),
            "video": {},
            "audio": []
        }
        
        for stream in probe.get("streams", []):
            if stream.get("codec_type") == "video":
                # 安全帧率解析 - 物理切除eval() RCE漏洞
                rate_str = stream.get("r_frame_rate", "0/1")
                try:
                    if '/' in rate_str:
                        num, den = rate_str.split('/')
                        fps = float(num) / float(den) if float(den) != 0 else 0
                    else:
                        fps = float(rate_str)
                except:
                    fps = 0
                
                info["video"] = {
                    "codec": stream.get("codec_name", ""),
                    "width": int(stream.get("width", 0)),
                    "height": int(stream.get("height", 0)),
                    "fps": fps,
                    "bitrate": int(stream.get("bit_rate", 0) or 0)
                }
            elif stream.get("codec_type") == "audio":
                info["audio"].append({
                    "codec": stream.get("codec_name", ""),
                    "channels": int(stream.get("channels", 0)),
                    "sample_rate": int(stream.get("sample_rate", 0)),
                    "language": stream.get("tags", {}).get("language", "und")
                })
        
        return info
    
    async def start_transcode(self, session_id: str, source_file: str, 
                               target_bitrates: List[str] = ["720p", "480p"]) -> bool:
        """启动转码任务"""
        if session_id in self.sessions:
            logger.warning(f"Session {session_id} already exists")
            return False
        
        # 创建输出目录
        output_dir = self.output_base / session_id
        output_dir.mkdir(parents=True, exist_ok=True)
        
        # 获取视频信息
        video_info = self.get_video_info(source_file)
        if not video_info:
            logger.error(f"Cannot probe video: {source_file}")
            return False
        
        # 创建会话
        session = StreamSession(
            session_id=session_id,
            source_file=source_file,
            output_dir=str(output_dir),
            duration=video_info.get("duration", 0)
        )
        self.sessions[session_id] = session
        
        # 确定源视频分辨率
        source_height = video_info.get("video", {}).get("height", 1080)
        
        # 构建FFmpeg命令
        ffmpeg_cmd = self._build_ffmpeg_command(
            source_file, output_dir, source_height, target_bitrates
        )
        
        logger.info(f"Starting transcode: {' '.join(ffmpeg_cmd[:10])}...")
        
        # 启动FFmpeg进程
        try:
            session.ffmpeg_process = _popen(
                ffmpeg_cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True
            )
            session.status = "transcoding"
            
            # 启动监控任务
            asyncio.create_task(self._monitor_transcode(session_id))
            
            return True
        except Exception as e:
            logger.error(f"Failed to start FFmpeg: {e}")
            session.status = "error"
            return False
    
    def _build_ffmpeg_command(self, source: str, output_dir: Path, 
                                source_height: int, 
                                target_bitrates: List[str]) -> List[str]:
        """构建FFmpeg转码命令"""
        ffmpeg = self.get_ffmpeg_path()
        
        # 分辨率映射
        resolutions = {
            "1080p": (1920, 1080, 5000000),
            "720p": (1280, 720, 2500000),
            "480p": (854, 480, 1000000),
            "360p": (640, 360, 500000)
        }
        
        # 只选择不超过源视频分辨率的码率
        valid_bitrates = []
        for br in target_bitrates:
            if br in resolutions:
                _, height, _ = resolutions[br]
                if height <= source_height:
                    valid_bitrates.append(br)
        
        if not valid_bitrates:
            valid_bitrates = ["480p"]  # 默认
        
        cmd = [
            ffmpeg,
            "-i", source,
            "-y",  # 覆盖输出
        ]
        
        # 构建多码率输出
        filter_complex = []
        output_maps = []
        
        for i, br in enumerate(valid_bitrates):
            width, height, bitrate = resolutions[br]
            
            # 视频滤镜：缩放
            filter_complex.append(
                f"[0:v]scale=w={width}:h={height}:force_original_aspect_ratio=decrease,"
                f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2[v{i}]"
            )
            
            # 输出映射 - 显卡算力自适应降级
            encoder, preset = get_encoder(self.ffmpeg_path)  # 物理探测编码器
            output_maps.extend([
                "-map", f"[v{i}]",
                "-map", "0:a:0",  # 第一个音频轨道
                "-c:v", encoder,  # 自适应编码器（NVENC或libx264）
                "-preset", preset,  # 自适应预设（p4或ultrafast）
                "-b:v", str(bitrate),
                "-maxrate", str(int(bitrate * 1.2)),
                "-bufsize", str(int(bitrate * 2)),
                "-c:a", "aac",  # 音频转AAC
                "-b:a", "128k",
                "-ac", "2",  # 立体声
                "-f", "hls",
                "-hls_time", "6",  # 每片6秒
                "-hls_list_size", "0",  # 保留所有分片
                "-hls_segment_filename", str(output_dir / f"{br}_%03d.ts"),
                str(output_dir / f"{br}.m3u8")
            ])
        
        if len(valid_bitrates) > 1:
            # 多码率需要filter_complex
            cmd.extend(["-filter_complex", ";".join(filter_complex)])
        else:
            # 单码率直接用vf
            br = valid_bitrates[0]
            width, height, _ = resolutions[br]
            cmd.extend(["-vf", f"scale={width}:{height}:force_original_aspect_ratio=decrease"])
        
        cmd.extend(output_maps)
        
        # 生成主播放列表
        master_playlist = output_dir / "master.m3u8"
        cmd.extend([
            "-master_pl_name", "master.m3u8"
        ])
        
        return cmd
    
    async def _monitor_transcode(self, session_id: str):
        """监控转码进度"""
        session = self.sessions.get(session_id)
        if not session or not session.ffmpeg_process:
            return
        
        process = session.ffmpeg_process
        
        while True:
            if process.poll() is not None:
                # 进程结束
                if process.returncode == 0:
                    session.status = "ready"
                    logger.info(f"Transcode completed: {session_id}")
                else:
                    session.status = "error"
                    stderr = process.stderr.read() if process.stderr else ""
                    logger.error(f"Transcode failed: {session_id}, {stderr[:500]}")
                break
            
            # 检查分片数量
            output_dir = Path(session.output_dir)
            ts_files = list(output_dir.glob("*.ts"))
            session.current_segment = len(ts_files)
            
            # 估算进度
            if session.duration > 0:
                session.progress = min(100, (session.current_segment * 6 / session.duration) * 100)
            
            await asyncio.sleep(2)
    
    def stop_transcode(self, session_id: str):
        """停止转码"""
        session = self.sessions.get(session_id)
        if session and session.ffmpeg_process:
            session.ffmpeg_process.terminate()
            session.status = "stopped"
            logger.info(f"Transcode stopped: {session_id}")
    
    def get_session(self, session_id: str) -> Optional[StreamSession]:
        """获取会话"""
        return self.sessions.get(session_id)
    
    def list_sessions(self) -> List[Dict]:
        """列出所有会话"""
        return [
            {
                "session_id": s.session_id,
                "source": s.source_file,
                "status": s.status,
                "progress": s.progress,
                "viewers": len(s.viewers),
                "duration": s.duration
            }
            for s in self.sessions.values()
        ]
    
    def add_viewer(self, session_id: str, viewer_ip: str):
        """添加观众"""
        session = self.sessions.get(session_id)
        if session and viewer_ip not in session.viewers:
            session.viewers.append(viewer_ip)
    
    def remove_viewer(self, session_id: str, viewer_ip: str):
        """移除观众"""
        session = self.sessions.get(session_id)
        if session and viewer_ip in session.viewers:
            session.viewers.remove(viewer_ip)
    
    def cleanup_session(self, session_id: str):
        """清理会话"""
        session = self.sessions.get(session_id)
        if session:
            self.stop_transcode(session_id)
            # 删除输出文件
            output_dir = Path(session.output_dir)
            if output_dir.exists():
                shutil.rmtree(output_dir)
            del self.sessions[session_id]
            logger.info(f"Session cleaned up: {session_id}")


# 全局实例
stream_manager = StreamManager()