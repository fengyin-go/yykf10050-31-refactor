"""条款抽取领域服务。

登记只负责把原条款落库；分类器求分、结果组装和办理回执统一收拢到
``app.classification`` 共用接口。分类办理在登记事务提交之后执行，
慢模型（或挂起的模型调用）不再持有 SQLite 写锁，互不相关的人工办理
可以并发完成；旧条款没有模型结果时，可通过“分类办理/续办”等动作
从原登记记录继续分类，失败可重试。
"""
from __future__ import annotations

from typing import Any

from app.classification import (
    ClassificationError,
    classify_text,
    process_clause,
    receipt_view,
)
from app.services.base import BaseModuleService

#: 条款侧的共用分类接口写法，与 ``app.classification.classify_text`` 同源；
#: 验收/测试可 monkeypatch ``app.services.clause.classify`` 注入慢模型或失败模型。
classify = classify_text


class ClauseService(BaseModuleService):
    MODULE = "clause"
    ENTITY = "条款"
    OPERATION_TERM = "条款确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["条款编号", "条款内容", "条款分类", "关联合同", "负责人", "附注"]
    REQUIRED_FIELDS = ["条款编号", "条款内容", "条款分类"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"条款确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    #: 分类办理类动作的统一写法别名，全部走同一个共用分类接口；
    #: 不改变条款自身状态，条款状态仍只由 ACTION_RULES 的三个流转动作控制。
    PROCESS_ACTIONS = frozenset({
        "分类",
        "分类办理",
        "办理分类",
        "处理分类",
        "分类处理",
        "执行分类",
        "开始分类",
        "条款分类",
        "条款办理",
        "办理条款",
        "抽取办理",
        "分类续办",
        "续办分类",
        "续办",
        "继续办理",
        "重新办理",
        "再次办理",
        "重新分类",
        "分类重试",
        "重试分类",
        "补算",
        "分类补算",
        "补算分类",
        "重试",
        "办理",
    })

    def create_entry(self, values: dict[str, Any]):
        # 登记事务内只做校验与落库，不调用分类器（避免慢模型占写锁）。
        with self.store.edit(self.MODULE):
            entry, missing = self._create_entry(values)
        if missing or entry is None:
            return entry, missing
        # 登记已安全提交；随后在事务外办理分类并生成等价风险回执。
        # 办理失败不影响登记本身（process_classification 内部已捕获并留痕，可重试）。
        processed, _message = self.process_classification(entry["id"], action="条款登记分类")
        return processed or (self.get_entry(entry["id"]) or entry), []

    def after_create(self, entry):
        """分类衔接已上移到 create_entry 提交后的共用流程，此处保持钩子为空。"""
        return None

    def run_action(self, entry_id: int, action: str):
        action = (action or "").strip()
        if action in self.PROCESS_ACTIONS:
            return self.process_classification(entry_id, action=action)
        return super().run_action(entry_id, action)

    def process_classification(
        self,
        entry_id: int,
        *,
        action: str = "分类办理",
        scorer=None,
    ) -> tuple[dict[str, Any] | None, str]:
        """对原登记条款执行（或续办/重试）一轮分类办理，返回统一办理回执。"""
        clause = self.get_entry(entry_id)
        if clause is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if scorer is None:
            # 运行时解析模块全局：允许 monkeypatch app.services.clause.classify。
            scorer = globals()["classify"]
        try:
            receipt = process_clause(entry_id, scorer=scorer, reason=action)
        except ClassificationError as exc:
            # 失败尝试已写入回执/风险记录，原登记与历史不动，可再次办理。
            latest = self.get_entry(entry_id)
            if latest is not None:
                latest["分类回执"] = receipt_view(
                    self._failed_receipt_snapshot(entry_id)
                )
            return None, str(exc)
        entry = self.get_entry(entry_id)
        if entry is not None:
            entry["分类回执"] = receipt_view(receipt)
        category = receipt.get("风险等级") or receipt.get("category") or "未知"
        score_text = receipt.get("置信度值") or receipt.get("模型分数文本") or ""
        return entry, (
            f"条款已办理分类：{category}（{score_text}），"
            f"回执 {receipt.get('分类回执编号')}；风险评估可按确认流程采纳"
        )

    # 业务措辞别名：续办、重试、办理都是同一个共用流程。
    def classify_clause(self, entry_id: int, *, scorer=None):
        return self.process_classification(entry_id, action="分类办理", scorer=scorer)

    def continue_processing(self, entry_id: int, *, scorer=None):
        return self.process_classification(entry_id, action="续办", scorer=scorer)

    def retry_classification(self, entry_id: int, *, scorer=None):
        return self.process_classification(entry_id, action="分类重试", scorer=scorer)

    def handle(self, entry_id: int, *, scorer=None):
        return self.process_classification(entry_id, action="条款办理", scorer=scorer)

    @staticmethod
    def _failed_receipt_snapshot(entry_id: int) -> dict[str, Any] | None:
        from app.classification import load_receipt

        return load_receipt(entry_id)
