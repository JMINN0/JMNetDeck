PawnIO.Modules — 第三方模块来源与许可声明
==========================================

本目录下的 .bin 文件是 PawnIO 的预编译模块。JM 网络工具箱只通过这些模块提供的
「读 MSR / SMN」通道访问硬件寄存器，模块本身不含任何本项目代码。

为什么要带这个目录
------------------
在 x86 上读 CPU 温度需要执行 rdmsr / SMN 访问，该指令只有 ring 0 权限才能执行，
用户态程序无法直接读取。这是处理器和操作系统的设计限制，不是软件能绕过的。
因此本项目使用系统上已安装的 PawnIO 驱动作为底层通道，由本项目自己完成：

  · 选择哪个模块
  · 读哪个寄存器偏移
  · 位域如何解码（温度）
  · 功耗如何积分（能量差值 ÷ 时间）
  · 超时、重试、降级逻辑

这与使用 NVIDIA 的 nvml.dll 读取显卡温度属于同一种分工。

文件来源
--------
  项目地址   https://github.com/namazso/PawnIO.Modules
  版本       0.2.12
  发布文件   https://github.com/namazso/PawnIO.Modules/releases/download/0.2.12/release_0_2_12.zip
  本目录文件 AMDFamily17.bin、IntelMSR.bin

  SHA256（与官方 release_0_2_12.zip 内的文件逐位一致）
    AMDFamily17.bin  DAE74615761B78BDF064DFB3E136252DDCC6FC727D88F14738D0E5800D427A91
    IntelMSR.bin     30A5A302283DE1E080DFEE99E686ECA91D7E53E911095CB91A320FB961F1CE12

  src/AMDFamily17.p   对应源码，取自同一 tag 的仓库根目录
  src/IntelMSR.p      对应源码，取自同一 tag 的仓库根目录

许可
----
  PawnIO Modules, Copyright (C) 2025 namazso <admin@namazso.eu>
  SPDX-License-Identifier: LGPL-2.1-or-later

  完整许可文本见同目录的 COPYING-PawnIO-Modules.txt。
  对应源码已随本目录一并提供于 src/ 下；如需完整源码包，可从上面的项目地址按
  tag 0.2.12 获取。

关于 PawnIO 驱动本体
--------------------
本目录不包含 PawnIO 驱动（PawnIO.sys）或其安装程序。驱动需要用户在系统中
自行安装一次，安装包从官方渠道获取：

  https://pawnio.eu

驱动本体采用 GPL-2.0 并附带特殊例外：通过设备 IOCTL 接口与之通信的独立模块，
不受 GPL 传染。本项目正是通过该 IOCTL 接口调用，未链接、未修改、未重新分发
PawnIO 驱动或其客户端库（PawnIOLib.dll）。

本项目与 PawnIO 及其作者无隶属关系。PawnIO 是独立项目，本项目仅将其作为
可选的底层硬件访问通道使用。
