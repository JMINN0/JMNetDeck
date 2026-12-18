"""让所有外部命令行调用都不弹控制台窗口。

Windows 上 subprocess 调控制台程序（powershell、ipconfig、arp、tracert、
nvidia-smi、taskkill……）默认会新建一个控制台窗口。常驻服务每隔几秒调一次，
用户看到的就是「一直在弹窗」。这里在进程启动最开始把 subprocess 的几个入口
包一层，统一补上 CREATE_NO_WINDOW。

只影响当前进程和它派生的程序，不改系统设置。调用方显式传了 creationflags 时
不覆盖。
"""

from __future__ import annotations

import subprocess as _sp

_FLAG = getattr(_sp, "CREATE_NO_WINDOW", 0)


def install() -> bool:
    if not _FLAG:
        return False
    if getattr(_sp, "_jm_hidewin_installed", False):
        return True

    def wrap(name: str):
        original = getattr(_sp, name, None)
        if original is None:
            return

        def patched(*args, **kwargs):
            kwargs.setdefault("creationflags", _FLAG)
            return original(*args, **kwargs)

        patched.__name__ = name
        patched.__doc__ = getattr(original, "__doc__", None)
        setattr(_sp, name, patched)

    for name in ("run", "Popen", "call", "check_call", "check_output"):
        wrap(name)

    _sp._jm_hidewin_installed = True
    return True


install()
