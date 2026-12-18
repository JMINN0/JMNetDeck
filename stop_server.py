#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""JM 网络工具箱 - 关闭服务器

关闭本项目所有相关进程（launcher / tray / ffmpeg），并清理 .jm_port / .jm_tray.pid 残留。
只动本项目进程（命令行或路径包含项目目录），不误杀其它 python 程序。
"""
import sys
from pathlib import Path

BASE = Path(__file__).parent.resolve()
sys.path.insert(0, str(BASE))


def main():
    try:
        import tray_app
    except Exception as e:
        print(f"[JM工具箱] 无法加载清理模块: {e}")
        return 1
    try:
        killed = tray_app.kill_all_jm(wait=1.0, include_boot=True)
        try:
            tray_app.kill_server_by_port()
        except Exception:
            pass
        for name in ('.jm_port', '.jm_tray.pid'):
            p = BASE / name
            try:
                if p.exists():
                    p.unlink()
            except Exception:
                pass
        if killed:
            print(f"[JM工具箱] 已关闭相关进程: {killed}")
        else:
            print("[JM工具箱] 未发现运行中的相关进程，已清理残留标记文件")
        return 0
    except Exception as e:
        print(f"[JM工具箱] 关闭失败: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
