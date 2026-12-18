# plates/streamer_api.py
# 流媒体API路由
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pathlib import Path
import os
import logging

from . import PlateInfo, PlateRegistry
from .streamer import stream_manager
from . import transfer as _transfer

logger = logging.getLogger(__name__)

streamer_app = APIRouter(tags=["streamer"])

# HLS输出目录 - 使用项目目录
OUTPUT_BASE = Path(__file__).parent.parent / "stream_output"


@streamer_app.post("/start")
async def start_stream(request: Request):
    _admin_denied = _transfer.deny_non_admin(request)
    if _admin_denied:
        return _admin_denied
    """开始转码流"""
    data = await request.json()
    source_file = data.get("file")
    session_id = data.get("session_id") or data.get("room_name", "default")
    bitrates = data.get("bitrates", ["720p", "480p"])
    
    if not source_file or not os.path.exists(source_file):
        raise HTTPException(400, "Source file not found")
    
    success = await stream_manager.start_transcode(
        session_id, source_file, bitrates
    )
    
    if success:
        return {"ok": True, "session_id": session_id}
    else:
        raise HTTPException(500, "Failed to start transcode")


@streamer_app.post("/stop")
async def stop_stream(request: Request):
    _admin_denied = _transfer.deny_non_admin(request)
    if _admin_denied:
        return _admin_denied
    """停止转码"""
    data = await request.json()
    session_id = data.get("session_id")
    
    if not session_id:
        raise HTTPException(400, "session_id required")
    
    stream_manager.stop_transcode(session_id)
    return {"ok": True}


@streamer_app.get("/sessions")
async def list_sessions():
    """列出所有流媒体会话"""
    return {"sessions": stream_manager.list_sessions()}


@streamer_app.get("/session/{session_id}")
async def get_session(session_id: str):
    """获取会话详情"""
    session = stream_manager.get_session(session_id)
    if not session:
        raise HTTPException(404, "Session not found")
    
    return {
        "session_id": session.session_id,
        "source": session.source_file,
        "status": session.status,
        "progress": session.progress,
        "viewers": session.viewers,
        "duration": session.duration,
        "current_segment": session.current_segment
    }


@streamer_app.get("/hls/{session_id}/{filename}")
async def get_hls_file(session_id: str, filename: str):
    """获取HLS文件（m3u8或ts分片）"""
    file_path = OUTPUT_BASE / session_id / filename
    
    if not file_path.exists():
        raise HTTPException(404, "File not found")
    
    # m3u8文件
    if filename.endswith(".m3u8"):
        return FileResponse(
            file_path,
            media_type="application/vnd.apple.mpegurl",
            headers={
                "Cache-Control": "no-cache",
                "Access-Control-Allow-Origin": "*"
            }
        )
    
    # ts分片
    if filename.endswith(".ts"):
        return FileResponse(
            file_path,
            media_type="video/mp2t",
            headers={
                "Cache-Control": "max-age=3600",
                "Access-Control-Allow-Origin": "*"
            }
        )
    
    raise HTTPException(400, "Invalid file type")


@streamer_app.get("/master/{session_id}")
async def get_master_playlist(session_id: str):
    """获取主播放列表"""
    master_path = OUTPUT_BASE / session_id / "master.m3u8"
    
    if not master_path.exists():
        raise HTTPException(404, "Master playlist not found")
    
    content = master_path.read_text()
    
    # 重写URL为绝对路径
    lines = content.split("\n")
    new_lines = []
    for line in lines:
        if line.endswith(".m3u8") and not line.startswith("#"):
            new_lines.append(f"/streamer/hls/{session_id}/{line}")
        else:
            new_lines.append(line)
    
    return Response(
        content="\n".join(new_lines),
        media_type="application/vnd.apple.mpegurl",
        headers={
            "Cache-Control": "no-cache",
            "Access-Control-Allow-Origin": "*"
        }
    )


@streamer_app.post("/viewer/join")
async def viewer_join(request: Request):
    """观众加入"""
    data = await request.json()
    session_id = data.get("session_id")
    viewer_ip = data.get("viewer_ip")
    
    if not session_id or not viewer_ip:
        raise HTTPException(400, "session_id and viewer_ip required")
    
    stream_manager.add_viewer(session_id, viewer_ip)
    return {"ok": True}


@streamer_app.post("/viewer/leave")
async def viewer_leave(request: Request):
    """观众离开"""
    data = await request.json()
    session_id = data.get("session_id")
    viewer_ip = data.get("viewer_ip")
    
    if session_id and viewer_ip:
        stream_manager.remove_viewer(session_id, viewer_ip)
    
    return {"ok": True}


@streamer_app.delete("/session/{session_id}")
async def delete_session(session_id: str, request: Request):
    _admin_denied = _transfer.deny_non_admin(request)
    if _admin_denied:
        return _admin_denied
    """删除会话"""
    stream_manager.cleanup_session(session_id)
    return {"ok": True}


# 注册板块
PlateRegistry.register(PlateInfo(
    name="streamer",
    display_name="流媒体转码",
    description="实时转码HLS流媒体服务",
    icon="fa-video",
    route_prefix="/streamer",
    color="#4caf50",
    status="active",
    module="streamer"
), streamer_app)