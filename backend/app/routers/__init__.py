"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。"""
from __future__ import annotations

from app.routers import cross_module, reconcile, resource

# reconcile 提供 /api/reconcile、/api/workhour、/api/grant/{id}/reconcile 等
# 专用路径，必须排在通用资源路由 resource 之前注册，避免被 /api/{module} 抢占。
ROUTERS = [cross_module, reconcile, resource]
