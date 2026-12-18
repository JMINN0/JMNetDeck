@echo off
chcp 65001 >nul
cd /d "%~dp0"
title JM NetDeck - 关闭服务器

echo Stopping server ...
echo 正在停止服务器（仅关闭本工具箱相关进程）...

set "PY=%~dp0python\python.exe"
if not exist "%PY%" set "PY=python.exe"
"%PY%" stop_server.py

echo.
echo Server stopped.
echo 服务器已停止

:: 【20261202】只有用户手动双击时才暂停等按键。
::
:: 原来无条件 pause。外壳按 Ctrl+Shift+Q 时也是启动这个 bat，
:: 结果是窗口关了但留下一个黑框显示「请按任意键继续」，
:: 用户得再点一下才能消失。
::
:: 现在外壳传 --quiet，跳过 pause。
if /i "%~1"=="--quiet" goto :eof
pause
