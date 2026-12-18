# plates/__init__.py
# 板块基类与自动发现机制
#
# 【20261130 架构改动】这个文件不能 import fastapi。
#
# 原因：这里只做登记，把 PlateInfo 和 router 存进一个 dict。
# 但只要文件顶部写了 `from fastapi import APIRouter`，
# 任何 `import plates.xxx` 都会连带把 fastapi 整个装进来。
# 实测：import plates 要 523ms，其中 490ms 是 fastapi，plates 自己只占 6ms。
# 纯算法模块（plates/ont/classify.py，232 行）也因此白等 500ms。
#
# 现在 router 用 typing.Any 接住，谁传进来什么就是什么，
# 这个文件对 FastAPI 一无所知。真正要用 FastAPI 类型的地方
# 自己 import fastapi，成本由它自己承担。
#
# 改动只有这一处：删掉 fastapi 的 import，把注解换成 Any。
# 回退办法：把本文件换回 _archive_backups/架构改造-阶段1-20261130/plates__init__.py

from dataclasses import dataclass
from typing import Any, List


@dataclass
class PlateInfo:
    name: str
    display_name: str
    description: str
    icon: str          # FontAwesome 图标类名
    route_prefix: str  # 路由前缀，如 "/transfer"
    color: str         # 卡片主题色
    status: str        # "active" | "coming_soon"
    module: str        # 模块名


class PlateRegistry:
    _plates: List[PlateInfo] = []
    _routers: dict = {}

    @classmethod
    def register(cls, plate: PlateInfo, router: Any):
        """登记一个板块。

        router 是 FastAPI 的 APIRouter，但这里不 import fastapi，
        只用 Any 接住。调用方（板块模块）自己负责 import。
        """
        cls._plates.append(plate)
        cls._routers[plate.module] = router

    @classmethod
    def get_all(cls) -> List[PlateInfo]:
        return cls._plates

    @classmethod
    def get_router(cls, module: str) -> Any:
        return cls._routers.get(module)


def get_plates():
    """返回所有已注册板块"""
    return PlateRegistry.get_all()
