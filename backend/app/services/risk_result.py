"""风险评估领域服务。

“评估确认”是分类回执被风险评估采纳的唯一入口：

* 模型分类产生的等价回执必须处于 ``已完成`` 才能确认；处理中/失败/中断的
  结果一律不被采纳（不改变状态，返回 ok=False 语义的失败说明）；
* 确认时读取分类评估等价回执快照（实际采用的原文 + 旧格式分数），并把
  回执视图随办理结果返回；身份以风险行内嵌/台账的条款主键为准，不按
  可能同号的合同编号或重复的条款编号串档；
* 人工登记的风险记录（含手输 ``0.500`` 这类文本分数）没有模型回执标记，
  依旧按原字段独立办理，任何分类补算都不会替换它。

列表/详情/动作返回的旧字段（评估编号、条款编号、风险等级、置信度值等）
保持原样。
"""
from __future__ import annotations

from typing import Any

from app.classification import (
    K_CLAUSE_ID,
    K_RECEIPT_NO,
    K_SOURCE,
    K_STATUS,
    MODEL_SOURCE,
    STATUS_COMPLETED,
    receipt_view_from_risk,
)
from app.services.base import BaseModuleService


class RiskResultService(BaseModuleService):
    MODULE = "risk_result"
    ENTITY = "风险评估"
    OPERATION_TERM = "评估确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["评估编号", "条款编号", "风险等级", "置信度值", "负责人", "附注"]
    REQUIRED_FIELDS = ["评估编号", "条款编号", "风险等级"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"评估确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def run_action(self, entry_id: int, action: str):
        if (action or "").strip() == "评估确认":
            return self.confirm_assessment(entry_id)
        return super().run_action(entry_id, action)

    def confirm_assessment(
        self, entry_id: int
    ) -> tuple[dict[str, Any] | None, str]:
        row = self.get_entry(entry_id)
        if row is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"

        is_model_receipt = (
            row.get(K_SOURCE) == MODEL_SOURCE or bool(row.get(K_RECEIPT_NO))
        )
        if is_model_receipt:
            status = row.get(K_STATUS)
            if status != STATUS_COMPLETED:
                # 未完成结果始终不能被风险评估采纳：不动状态、不写确认痕迹。
                return None, (
                    f"分类回执「{row.get(K_RECEIPT_NO) or entry_id}」当前为"
                    f"「{status or '未完成'}」，模型结果尚未完成，不能评估确认；"
                    f"可从原条款登记继续办理或重试"
                )
            receipt_view = receipt_view_from_risk(row)
            entry, message = super().run_action(entry_id, "评估确认")
            if entry is not None:
                # 随办理回执返回：注明实际采用的原文与旧格式分数。
                entry["分类回执"] = receipt_view
                entry["办理回执"] = {
                    "动作": "评估确认",
                    "评估编号": entry.get("评估编号"),
                    "风险等级": entry.get("风险等级"),
                    "置信度值": entry.get("置信度值"),
                    "实际采用的原文": (receipt_view or {}).get("原文"),
                    "旧格式分数": (receipt_view or {}).get("置信度值"),
                    "分类回执编号": entry.get(K_RECEIPT_NO),
                }
            return entry, message

        # 人工登记或重构前的旧风险记录：按原字段独立确认，不串联分类回执。
        entry, message = super().run_action(entry_id, "评估确认")
        if entry is not None:
            entry["办理回执"] = {
                "动作": "评估确认",
                "来源": "人工登记",
                "评估编号": entry.get("评估编号"),
                "条款编号": entry.get("条款编号"),
                "风险等级": entry.get("风险等级"),
                "置信度值": entry.get("置信度值"),
            }
        return entry, message

    def read_classification_receipt(self, entry_id: int) -> dict[str, Any] | None:
        """供显式回执查询接口使用：读取本风险记录对应的分类评估等价回执。"""
        row = self.get_entry(entry_id)
        if row is None:
            return None
        return receipt_view_from_risk(row)

    # 语义别名：风险评估确认即读取并采纳分类回执的统一入口。
    def confirm(self, entry_id: int):
        return self.confirm_assessment(entry_id)
