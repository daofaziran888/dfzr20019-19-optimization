"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。"""
from __future__ import annotations

from app.routers import resource, review

# 复核专用固定路径先注册，避免被 /api/{module} 动态路由抢先匹配。
ROUTERS = [review, resource]
