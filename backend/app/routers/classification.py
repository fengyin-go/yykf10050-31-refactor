"""分类衔接的显式接口：条款办理/续办/重试与风险回执读取。

通用资源路由（``/api/{module}`` + ``/actions``）已覆盖全部动作；这里再给出
语义化的分类接口路径，内部全部委派给 ``ClauseService`` / ``RiskResultService``
与 ``app.classification`` 共用实现，不做任何业务判断。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from app.schemas import ActionResult
from app.services import SERVICES
from app.services.clause import ClauseService
from app.services.risk_result import RiskResultService

router = APIRouter(prefix="/api", tags=["条款分类衔接"])

clause_service: ClauseService = SERVICES["clause"]  # type: ignore[assignment]
risk_service: RiskResultService = SERVICES["risk_result"]  # type: ignore[assignment]

_PROCESS_PATHS = {
    "classification": "分类办理",
    "classify": "分类办理",
    "process": "分类办理",
    "handle": "条款办理",
    "continue": "续办",
    "resume": "续办",
    "retry": "分类重试",
}


@router.post("/clause/{entry_id}/{step}", response_model=ActionResult)
def clause_classification_step(
    entry_id: int, step: str, payload: dict[str, Any] | None = None
) -> ActionResult:
    """条款分类办理的显式入口；step 取 classification/classify/continue/retry 等。

    动作语义由路径 step 决定，请求体可省略；若带 ``action`` 则仅用于回执文案。
    """
    action = _PROCESS_PATHS.get(step.strip().lower())
    if action is None:
        return JSONResponse(
            status_code=404,
            content={"ok": False, "message": f"未知的分类办理步骤：{step}"},
        )
    if payload and payload.get("action"):
        action = str(payload["action"]).strip() or action
    entry, message = clause_service.process_classification(entry_id, action=action)
    return ActionResult(ok=entry is not None, message=message, entry=entry)


@router.get("/clause/{entry_id}/classification")
def clause_classification_receipt(entry_id: int) -> dict:
    """读取某条款最近一次分类回执（含尝试历史与状态）。"""
    clause = clause_service.get_entry(entry_id)
    if clause is None:
        return JSONResponse(status_code=404, content={"detail": f"条款 {entry_id} 不存在或已归档"})
    from app.classification import load_receipt, receipt_view

    return receipt_view(load_receipt(entry_id)) or {"分类状态": "尚未产生模型结果", "条款记录id": entry_id}


@router.get("/risk_result/{entry_id}/classification-receipt")
def risk_classification_receipt(entry_id: int) -> dict:
    """风险评估确认时读取的分类评估等价回执（实际原文 + 旧格式分数）。"""
    receipt = risk_service.read_classification_receipt(entry_id)
    if receipt is None:
        return JSONResponse(status_code=404, content={"detail": f"风险评估 {entry_id} 不存在"})
    return receipt
