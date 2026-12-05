"""共用分类接口的稳定别名入口。

真正的求分/组装/回执实现位于 ``app.classification``；本模块提供与
“分类器服务”直觉一致的名字（``Classifier``、``classify_clause`` 等），
供条款服务、风险评估以及验收脚本按任一习惯导入，行为完全同源。
"""
from __future__ import annotations

from typing import Any, Callable

from app.classification import (
    ClassificationError,
    assemble_receipt,
    build_receipt,
    classify_text,
    legacy_score_text,
    process_clause,
    receipt_view,
    resolve_contract,
)


class Classifier:
    """本地分类模型适配：默认走重构前的关键词口径，可注入慢/失败模型。"""

    def __init__(self, scorer: Callable[[str], dict[str, Any]] | None = None):
        self.scorer = scorer

    def classify(self, text: str) -> dict[str, Any]:
        return classify_text(text, scorer=self.scorer)

    def score_text(self, text: str) -> dict[str, Any]:
        return self.classify(text)

    def score_receipt_fields(self, text: str) -> dict[str, Any]:
        result = self.classify(text)
        return {
            "category": result["category"],
            "confidence": result["confidence"],
            "置信度值": legacy_score_text(result["confidence"]),
        }


# 函数式别名。
classify = classify_text
score_text = classify_text
build_score = Classifier().score_receipt_fields
#: 对已登记条款执行完整办理（求分+组装+回执落库）。
classify_clause = process_clause
handle_clause = process_clause
continue_clause = process_clause
retry_clause = process_clause


__all__ = [
    "Classifier",
    "ClassificationError",
    "classify",
    "classify_text",
    "score_text",
    "build_score",
    "build_receipt",
    "assemble_receipt",
    "legacy_score_text",
    "resolve_contract",
    "classify_clause",
    "handle_clause",
    "continue_clause",
    "retry_clause",
    "receipt_view",
]
