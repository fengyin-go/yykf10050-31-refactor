"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。

分类衔接的语义化路由作为补充入口一并注册；通用资源路由保持在前，
``/api/{module}/{id}/actions`` 等既有路径优先匹配。
"""
from __future__ import annotations

from app.routers import classification, resource

ROUTERS = [resource, classification]
