@echo off
chcp 65001 >nul
cd /d "%~dp0"
title JM NetDeck - 系统自检

:: 第一级点火：环境拉取后移交前台检修
set "PY=%~dp0python\python.exe"
if not exist "%PY%" set "PY=python.exe"

:: 【20261202】加引号。原来写 %PY% boot_check.py，没引号。
:: 装在 C:\Program Files\JMNetDeck\ 这种含空格的路径时，
:: cmd 会把路径按空格拆成两段，直接报「找不到 xxx」。
:: 本机无空格的路径能跑，所以这个坑平时看不出来。
"%PY%" boot_check.py

exit
