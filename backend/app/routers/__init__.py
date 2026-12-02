"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。"""
from __future__ import annotations

from app.routers import resource, cross_module

# cross_module 必须先于 resource 注册：其 /api/cross/... 固定路径需要优先匹配，
# 否则会被 resource 的 /api/{module}/{entry_id} 动态路径抢先匹配（entry_id 解析失败）。
ROUTERS = [cross_module, resource]
