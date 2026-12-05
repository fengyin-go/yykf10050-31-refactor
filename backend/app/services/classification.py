"""分类回执台账服务：回执由 ``app.classification`` 共用接口写入，

这里只把它接入统一资源路由（``/api/classification``），便于查询每份条款的
分类评估等价回执、尝试历史与采纳状态。业务编排不在路由层。
"""
from __future__ import annotations

from app.classification import (
    ClassificationError,
    STATUS_COMPLETED,
    STATUS_FAILED,
    STATUS_RUNNING,
    STATUS_INTERRUPTED,
    build_receipt,
    classify_text,
    load_receipt,
    process_clause,
    receipt_view,
)
from app.services.base import BaseModuleService


class ClassificationService(BaseModuleService):
    MODULE = "classification"
    ENTITY = "分类回执"
    OPERATION_TERM = "回执查询"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "分类回执编号",
        "条款编号",
        "风险等级",
        "置信度值",
        "分类状态",
        "分类来源",
        "关联合同编号",
        "分类原文",
        "回执更新时间",
    ]
    REQUIRED_FIELDS: list[str] = []
    STATUS_ORDER = [STATUS_RUNNING, STATUS_COMPLETED, STATUS_FAILED, STATUS_INTERRUPTED]
    ACTION_RULES: dict[str, str] = {}
    NEGATIVE_ACTIONS: list[str] = []

    def list_receipts(self) -> list[dict]:
        rows, _ = self.list_entries(page=1, size=200)
        return [receipt_view(row) or row for row in rows]

    def receipt_for_clause(self, clause_id: int) -> dict | None:
        return receipt_view(load_receipt(clause_id))


__all__ = [
    "ClassificationService",
    "ClassificationError",
    "classify_text",
    "build_receipt",
    "process_clause",
    "load_receipt",
    "receipt_view",
]
