"""条款分类的共用接口：原文求分、结果组装与办理回执在此统一收口。

重构目标：条款抽取登记与风险评估确认都只通过本模块衔接分类器和风险记录，
不再各自内联 ``app.model.classify`` 或直接拼 risk_result 行。

口径（与重构前 ``app.model.classify`` 完全一致，可用重构前返回值对照）：

* 没有任何关键词命中 → 类别 ``未知``、置信度 ``0.0``；
* 多个类别并列时，按 ``RISK_KW`` 的声明顺序（高 > 中 > 低）取首个最高分；
  例如“赔偿”（高）与“调整”（中）各命中一次 → 高，``round(1/2, 3) = 0.5``；
  仅命中“通知”（低）→ 低，``1.0``；
* 模型分数写入旧字段 ``置信度值`` 的文本写法固定为 ``str(round(confidence, 3))``
  （``0.5`` / ``1.0`` / ``0.0``）；人工录入的 ``0.500`` 等字符串原样保留，
  任何补算/回执都不得改写人工字段。

身份（防止同号合同串档）：回执以条款记录主键 ``条款记录id`` 绑定具体条款，
并快照实际采用的 ``分类原文`` 与其指纹；合同身份优先使用合同记录主键，
绝不只凭可能重复的 ``合同编号`` 做跨记录串联。回执落库后即使“重启”，
风险评估确认读取的也是当时快照的原文与旧格式分数。

生命周期：每次办理生成一个尝试（attempt）。开始时先落 ``处理中`` 的等价风险
回执（短事务），随后在**事务外**调用分类器——慢模型挂起不会持有 SQLite 写锁；
成功后组装 ``已完成`` 回执并回写同一条模型风险记录（一条条款始终只有一份
模型结果）；失败/中断只留下 ``失败``/``处理中`` 的尝试，可随时从原登记重试，
且未完成结果永远不能被风险评估采纳。
"""
from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any, Callable

from app import store as store_module
from app import model as model_module

# ---- 回执元数据字段（直接作为持久化行上的中文键，风险旧字段保持不变） ----
K_RECEIPT_NO = "分类回执编号"
K_CLAUSE_ID = "条款记录id"
K_RISK_ID = "等价风险记录id"
K_CONTRACT_ID = "关联合同记录id"
K_CONTRACT_NO = "关联合同编号"
K_TEXT = "分类原文"
K_HASH = "原文指纹"
K_SCORE_TEXT = "模型分数文本"
K_STATUS = "分类状态"
K_SOURCE = "分类来源"
K_ATTEMPTS = "分类尝试"
K_TOKEN = "本次尝试令牌"
K_CREATED = "回执创建时间"
K_UPDATED = "回执更新时间"
K_ERROR = "分类错误"

MODEL_SOURCE = "模型分类"
MANUAL_SOURCE = "人工登记"

STATUS_RUNNING = "处理中"
STATUS_COMPLETED = "已完成"
STATUS_FAILED = "失败"
STATUS_INTERRUPTED = "已中断"

RECEIPT_MODULE = "classification"
RISK_MODULE = "risk_result"
CLAUSE_MODULE = "clause"
CONTRACT_MODULE = "contract"

Scorer = Callable[[str], dict[str, Any]]


class ClassificationError(RuntimeError):
    """分类办理失败：模型未返回、抛出异常或返回格式无效。失败尝试已留痕，可重试。"""


# ---------------------------------------------------------------------------
# 1) 原文求分：唯一的分类器调用口，口径委托给重构前的本地模型
# ---------------------------------------------------------------------------

_scorer_override: Scorer | None = None


def set_scorer(scorer: Scorer | None) -> None:
    """替换分类器实现（测试注入慢模型/失败模型用）；传 None 恢复本地模型。"""
    global _scorer_override
    _scorer_override = scorer


def default_scorer(text: str) -> dict[str, Any]:
    # 经模块属性动态查找，monkeypatch ``app.model.classify`` 同样生效。
    return model_module.classify(text)


def normalize_text(text: Any) -> str:
    if text is None:
        return ""
    return text if isinstance(text, str) else str(text)


def classify_text(text: Any, scorer: Scorer | None = None) -> dict[str, Any]:
    """对原文求分，返回与 ``app.model.classify`` 同构的 ``{category, confidence}``。"""
    source = scorer or _scorer_override or default_scorer
    raw = source(normalize_text(text))
    if not isinstance(raw, dict) or "category" not in raw or "confidence" not in raw:
        raise ClassificationError("分类接口未返回有效的 category/confidence 结果")
    return {"category": raw["category"], "confidence": raw["confidence"]}


# 语义化别名：共用分类接口的统一写法。
classify = classify_text
score_text = classify_text


def legacy_score_text(confidence: Any) -> str:
    """模型分数的旧文本写法：str(round(x, 3))，保留 0.5 / 1.0 / 0.0 这类原样。"""
    try:
        return str(round(float(confidence), 3))
    except (TypeError, ValueError):
        # 理论上模型值都是数值；无法量化时原样保留，绝不擅自格式化人工值。
        return str(confidence)


def text_fingerprint(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def receipt_no_for(clause_id: Any) -> str:
    return f"CLS-RCP-C{clause_id}"


def build_receipt(
    *,
    text: Any = "",
    score: dict[str, Any] | None = None,
    category: str | None = None,
    confidence: Any = None,
    clause_id: Any = None,
    clause_no: str = "",
    contract_id: Any = None,
    contract_no: str = "",
    source: str = MODEL_SOURCE,
    status: str = STATUS_COMPLETED,
    attempt: int = 1,
    attempts: list[dict[str, Any]] | None = None,
    created_at: str | None = None,
) -> dict[str, Any]:
    """结果组装：把原文求分结果装配成统一的分类回执（纯函数，不落库）。

    回执同时携带旧字段（风险等级/置信度值，分数为旧文本写法）和身份快照
    （条款记录主键、原文与指纹、合同记录主键/编号）。办理流程在此基础上
    追加尝试历史并持久化为“分类评估等价回执”。
    """
    raw_text = normalize_text(text)
    if score is not None:
        category = score["category"]
        confidence = score["confidence"]
    score_text = legacy_score_text(confidence) if confidence is not None else ""
    ts = created_at or now_text()
    token = hashlib.sha1(f"{clause_id}:{ts}:{attempt}".encode("utf-8")).hexdigest()[:12]
    return {
        K_RECEIPT_NO: receipt_no_for(clause_id) if clause_id is not None else "",
        K_CLAUSE_ID: clause_id,
        K_RISK_ID: None,
        "条款编号": clause_no,
        K_CONTRACT_ID: contract_id,
        K_CONTRACT_NO: contract_no,
        "合同名称": "",
        K_TEXT: raw_text,
        K_HASH: text_fingerprint(raw_text),
        "category": category,
        "风险等级": category or "",
        "confidence": confidence,
        "置信度值": score_text,
        K_SCORE_TEXT: score_text,
        K_STATUS: status,
        K_SOURCE: source,
        K_ATTEMPTS: attempts if attempts is not None else [
            {"attempt": attempt, "status": status, "started_at": ts,
             "finished_at": ts, "token": token,
             **({"category": category, "score_text": score_text} if status == STATUS_COMPLETED else {})}
        ],
        K_TOKEN: token,
        K_CREATED: ts,
        K_UPDATED: ts,
        K_ERROR: "",
        "status": status,
    }


# 结果组装的语义别名。
assemble_receipt = build_receipt


# ---------------------------------------------------------------------------
# 2) 身份解析：记录主键优先；同号编号在多匹配时不猜测
# ---------------------------------------------------------------------------

def resolve_contract(
    clause: dict[str, Any],
    contracts: list[dict[str, Any]],
    *,
    sticky_contract_id: Any = None,
) -> dict[str, Any] | None:
    """把条款关联到具体合同记录。

    优先级：已落回执的合同主键（重试粘滞，防止同号新合同串档）→ 条款上的
    显式合同主键字段 → ``关联合同`` 直接写了合同 id → 合同编号唯一匹配 →
    合同名称唯一匹配。同号且无法区分时返回 None，由回执保留原始关联文本，
    绝不把条款挂到同号的另一份合同上。
    """
    if sticky_contract_id not in (None, "", 0, "0"):
        hit = next((c for c in contracts if str(c.get("id")) == str(sticky_contract_id)), None)
        if hit is not None:
            return hit

    for key in ("关联合同记录id", "合同记录id", "关联合同id", "合同id"):
        raw = clause.get(key)
        if raw not in (None, ""):
            hit = next((c for c in contracts if str(c.get("id")) == str(raw)), None)
            if hit is not None:
                return hit

    link = str(clause.get("关联合同", "") or "").strip()
    if not link:
        return None

    hit = next((c for c in contracts if str(c.get("id")) == link), None)
    if hit is not None:
        return hit

    by_no = [c for c in contracts if str(c.get("合同编号", "") or "").strip() == link]
    if len(by_no) == 1:
        return by_no[0]

    by_name = [c for c in contracts if str(c.get("合同名称", "") or "").strip() == link]
    if len(by_name) == 1:
        return by_name[0]

    return None


# ---------------------------------------------------------------------------
# 3) 回执视图：给接口/风险确认读取的统一形状（含实际原文与旧格式分数）
# ---------------------------------------------------------------------------

def receipt_view(receipt: dict[str, Any] | None) -> dict[str, Any] | None:
    """把持久化回执行整理成“分类评估等价回执”的对外视图。"""
    if not receipt:
        return None
    status = receipt.get(K_STATUS) or receipt.get("分类状态")
    source = receipt.get(K_SOURCE) or receipt.get("分类来源") or MODEL_SOURCE
    text = receipt.get(K_TEXT) if K_TEXT in receipt else receipt.get("分类原文", "")
    score_text = receipt.get(K_SCORE_TEXT) if K_SCORE_TEXT in receipt else receipt.get("置信度值")
    category = receipt.get("风险等级") or receipt.get("category")
    confidence = receipt.get("confidence")
    if confidence is None:
        confidence = receipt.get("数值置信度")
    return {
        "回执编号": receipt.get(K_RECEIPT_NO) or receipt.get("分类回执编号"),
        "回执类型": "分类评估等价回执",
        "分类来源": source,
        "分类状态": status,
        "条款记录id": receipt.get(K_CLAUSE_ID) or receipt.get("条款记录id"),
        "条款编号": receipt.get("条款编号"),
        "关联合同记录id": receipt.get(K_CONTRACT_ID) or receipt.get("关联合同记录id"),
        "关联合同编号": receipt.get(K_CONTRACT_NO) or receipt.get("关联合同编号"),
        "原文": text,
        "实际采用的原文": text,
        "分类原文": text,
        "原文指纹": receipt.get(K_HASH) or receipt.get("原文指纹"),
        "风险等级": category,
        "类别": category,
        "分数": score_text,
        "旧格式分数": score_text,
        "置信度值": score_text,
        "模型分数文本": score_text,
        "数值置信度": confidence,
        "等价风险记录id": receipt.get(K_RISK_ID) or receipt.get("等价风险记录id"),
        "尝试次数": len(receipt.get(K_ATTEMPTS) or receipt.get("分类尝试") or []),
        "分类尝试": receipt.get(K_ATTEMPTS) or receipt.get("分类尝试") or [],
        "错误": receipt.get(K_ERROR) or receipt.get("分类错误"),
        "更新时间": receipt.get(K_UPDATED) or receipt.get("回执更新时间"),
    }


def receipt_view_from_risk(row: dict[str, Any]) -> dict[str, Any]:
    """风险评估确认时读取的等价回执：优先台账，其次风险行内嵌快照。"""
    receipt = _load_ledger_receipt(row.get(K_CLAUSE_ID) or row.get("条款记录id"))
    if receipt is not None:
        view = receipt_view(receipt)
        # 风险行上的旧字段是最终对外口径，以风险行为准补齐。
        view["风险等级"] = row.get("风险等级", view.get("风险等级"))
        view["置信度值"] = row.get("置信度值", view.get("置信度值"))
        view["分数"] = row.get("置信度值", view.get("分数"))
        return view
    return receipt_view({
        K_RECEIPT_NO: row.get(K_RECEIPT_NO),
        K_CLAUSE_ID: row.get(K_CLAUSE_ID),
        K_RISK_ID: row.get("id"),
        K_CONTRACT_ID: row.get(K_CONTRACT_ID),
        K_CONTRACT_NO: row.get(K_CONTRACT_NO),
        K_TEXT: row.get(K_TEXT),
        K_HASH: row.get(K_HASH),
        K_SCORE_TEXT: row.get(K_SCORE_TEXT) or row.get("置信度值"),
        K_STATUS: row.get(K_STATUS),
        K_SOURCE: row.get(K_SOURCE) or MANUAL_SOURCE,
        K_ATTEMPTS: row.get(K_ATTEMPTS),
        K_ERROR: row.get(K_ERROR),
        K_UPDATED: row.get(K_UPDATED),
        "条款编号": row.get("条款编号"),
        "风险等级": row.get("风险等级"),
        "置信度值": row.get("置信度值"),
    })


# ---------------------------------------------------------------------------
# 4) 持久化小工具：每个短事务只写一个集合，绝不在事务内调用模型
# ---------------------------------------------------------------------------

def _store():
    return store_module.store


def _find_model_risk_row(rows: list[dict[str, Any]], clause_id: Any) -> dict[str, Any] | None:
    """一条条款对应唯一一份模型分类风险记录；按条款主键+来源识别，不按编号串。"""
    for row in rows:
        if str(row.get(K_CLAUSE_ID, "")) == str(clause_id) and row.get(K_SOURCE) == MODEL_SOURCE:
            return row
    return None


def _find_ledger_receipt(rows: list[dict[str, Any]], clause_id: Any) -> dict[str, Any] | None:
    return next(
        (r for r in rows if str(r.get(K_CLAUSE_ID, "")) == str(clause_id)),
        None,
    )


def _upsert_ledger(receipt: dict[str, Any]) -> dict[str, Any]:
    st = _store()
    with st.edit(RECEIPT_MODULE):
        rows = st.rows(RECEIPT_MODULE)
        existing = _find_ledger_receipt(rows, receipt[K_CLAUSE_ID])
        if existing is None:
            receipt["id"] = max((int(r.get("id", 0)) for r in rows), default=0) + 1
            rows.append(receipt)
        else:
            receipt["id"] = existing["id"]
            existing.update(receipt)
            receipt = existing
    return receipt


def _upsert_clause_ref(clause_id: Any, receipt: dict[str, Any], status: str) -> None:
    st = _store()
    with st.edit(CLAUSE_MODULE):
        rows = st.rows(CLAUSE_MODULE)
        clause = next((r for r in rows if r.get("id") == clause_id), None)
        if clause is None:
            return
        clause[K_RECEIPT_NO] = receipt[K_RECEIPT_NO]
        clause[K_RISK_ID] = receipt.get(K_RISK_ID)
        clause[K_STATUS] = status
        clause[K_UPDATED] = now_text()


def _upsert_risk_skeleton(
    *,
    clause: dict[str, Any],
    receipt: dict[str, Any],
    contract: dict[str, Any] | None,
) -> dict[str, Any]:
    """创建或复用该条款唯一的模型风险记录，先落“处理中”回执骨架。"""
    st = _store()
    clause_id = clause["id"]
    with st.edit(RISK_MODULE) as _:
        rows = st.rows(RISK_MODULE)
        row = _find_model_risk_row(rows, clause_id)
        if row is None:
            rid = max((int(r.get("id", 0)) for r in rows), default=0) + 1
            row = {
                "id": rid,
                "status": "草稿",
                "pending": True,
                "abnormal": False,
                # 风险评估旧字段照常返回，写法与重构前一致。
                "评估编号": f"RS-{rid}",
                "条款编号": clause.get("条款编号", ""),
                "风险等级": "",
                "置信度值": "",
                "负责人": clause.get("负责人", ""),
                "附注": "",
                # 分类评估等价回执元数据。
                K_RECEIPT_NO: receipt[K_RECEIPT_NO],
                K_CLAUSE_ID: clause_id,
                K_RISK_ID: rid,
                K_CONTRACT_ID: receipt.get(K_CONTRACT_ID),
                K_CONTRACT_NO: receipt.get(K_CONTRACT_NO),
                K_TEXT: receipt[K_TEXT],
                K_HASH: receipt[K_HASH],
                K_SCORE_TEXT: "",
                K_STATUS: STATUS_RUNNING,
                K_SOURCE: MODEL_SOURCE,
                K_ATTEMPTS: receipt[K_ATTEMPTS],
                K_TOKEN: receipt[K_TOKEN],
                K_CREATED: receipt[K_CREATED],
                K_UPDATED: receipt[K_UPDATED],
            }
            rows.append(row)
        else:
            row[K_RECEIPT_NO] = receipt[K_RECEIPT_NO]
            row[K_CLAUSE_ID] = clause_id
            row[K_CONTRACT_ID] = receipt.get(K_CONTRACT_ID)
            row[K_CONTRACT_NO] = receipt.get(K_CONTRACT_NO)
            row[K_TEXT] = receipt[K_TEXT]
            row[K_HASH] = receipt[K_HASH]
            row[K_STATUS] = STATUS_RUNNING
            row[K_SOURCE] = MODEL_SOURCE
            row[K_ATTEMPTS] = receipt[K_ATTEMPTS]
            row[K_TOKEN] = receipt[K_TOKEN]
            row[K_UPDATED] = receipt[K_UPDATED]
            # 重试时把上一轮失败/中断的行拉回待处理，但不改动人工确认状态之外的字段。
            if row.get("status") == "已撤回":
                row["status"] = "草稿"
                row["pending"] = True
        receipt[K_RISK_ID] = row["id"]
        return dict(row)


def _complete_risk_row(
    risk_id: int,
    *,
    category: str,
    score_text: str,
    confidence: Any,
    receipt: dict[str, Any],
) -> dict[str, Any]:
    st = _store()
    with st.edit(RISK_MODULE):
        rows = st.rows(RISK_MODULE)
        row = next((r for r in rows if r.get("id") == risk_id), None)
        if row is None:
            raise ClassificationError(f"等价风险记录 {risk_id} 丢失，无法组装结果")
        row["风险等级"] = category
        row["置信度值"] = score_text
        row["abnormal"] = bool(isinstance(confidence, (int, float)) and confidence < 0.5)
        row[K_SCORE_TEXT] = score_text
        row[K_STATUS] = STATUS_COMPLETED
        row[K_SOURCE] = MODEL_SOURCE
        row[K_TEXT] = receipt[K_TEXT]
        row[K_HASH] = receipt[K_HASH]
        row[K_ATTEMPTS] = receipt[K_ATTEMPTS]
        row[K_TOKEN] = receipt[K_TOKEN]
        row[K_ERROR] = ""
        row[K_UPDATED] = receipt[K_UPDATED]
        # 模型结果刚完成时保持草稿/待采纳，由风险评估“评估确认”按原流程确认。
        if row.get("status") not in ("已确认",):
            row["status"] = "草稿"
            row["pending"] = True
        return dict(row)


def _fail_risk_row(risk_id: int | None, receipt: dict[str, Any], error: str, *, interrupted: bool = False) -> None:
    if risk_id is None:
        return
    st = _store()
    status = STATUS_INTERRUPTED if interrupted else STATUS_FAILED
    with st.edit(RISK_MODULE):
        rows = st.rows(RISK_MODULE)
        row = next((r for r in rows if r.get("id") == risk_id), None)
        if row is None:
            return
        row[K_STATUS] = status
        row[K_ERROR] = error
        row[K_ATTEMPTS] = receipt[K_ATTEMPTS]
        row[K_UPDATED] = receipt[K_UPDATED]


def _mark_ledger_terminal(receipt: dict[str, Any], status: str, error: str = "") -> dict[str, Any]:
    receipt[K_STATUS] = status
    receipt[K_ERROR] = error
    receipt[K_UPDATED] = now_text()
    return _upsert_ledger(receipt)


def _load_ledger_receipt(clause_id: Any) -> dict[str, Any] | None:
    if clause_id is None:
        return None
    rows = _store().rows(RECEIPT_MODULE)
    return _find_ledger_receipt(rows, clause_id)


def load_receipt(clause_id: Any) -> dict[str, Any] | None:
    """按条款主键读取分类回执（重启后同样可用，数据在 sqlite 中）。"""
    return _load_ledger_receipt(clause_id)


# ---------------------------------------------------------------------------
# 5) 办理主流程：从原登记记录继续分类，失败可重试，未完成不可采纳
# ---------------------------------------------------------------------------

def process_clause(
    clause_id: int,
    *,
    scorer: Scorer | None = None,
    reason: str = "分类办理",
) -> dict[str, Any]:
    """对已登记条款执行一轮分类办理，返回完成（或失败留痕）后的回执 dict。

    流程：读取原条款记录 → 解析身份（粘滞）→ 短事务落“处理中”回执与等价
    风险记录 → 事务外调用共用分类接口 → 短事务组装完成结果。分类器抛错时
    记录失败尝试并抛出 ``ClassificationError``，原登记与历史均保留，
    调用方可以用同一 clause_id 再次办理。
    """
    st = _store()
    clause = st.find(CLAUSE_MODULE, clause_id)
    if clause is None:
        raise ClassificationError(f"条款 {clause_id} 不存在或已归档，无法从原登记办理")

    text = normalize_text(clause.get("条款内容", ""))
    contracts = list(st.rows(CONTRACT_MODULE))

    existing_risk = _find_model_risk_row(list(st.rows(RISK_MODULE)), clause_id)
    existing_receipt = _load_ledger_receipt(clause_id)

    sticky_contract_id = None
    if existing_receipt is not None:
        sticky_contract_id = existing_receipt.get(K_CONTRACT_ID)
    elif existing_risk is not None:
        sticky_contract_id = existing_risk.get(K_CONTRACT_ID)

    contract = resolve_contract(clause, contracts, sticky_contract_id=sticky_contract_id)
    contract_id = (contract or {}).get("id", sticky_contract_id)
    contract_no = (
        (contract or {}).get("合同编号")
        or clause.get("关联合同")
        or (existing_receipt or {}).get(K_CONTRACT_NO)
        or (existing_risk or {}).get(K_CONTRACT_NO)
        or ""
    )

    prior_attempts: list[dict[str, Any]] = []
    if existing_receipt is not None and isinstance(existing_receipt.get(K_ATTEMPTS), list):
        prior_attempts = list(existing_receipt[K_ATTEMPTS])
    elif existing_risk is not None and isinstance(existing_risk.get(K_ATTEMPTS), list):
        prior_attempts = list(existing_risk[K_ATTEMPTS])

    started = now_text()
    token = hashlib.sha1(f"{clause_id}:{started}:{len(prior_attempts)}".encode("utf-8")).hexdigest()[:12]
    attempt_no = len(prior_attempts) + 1
    attempt = {
        "attempt": attempt_no,
        "reason": reason,
        "started_at": started,
        "status": STATUS_RUNNING,
        "token": token,
    }
    attempts = [*prior_attempts, attempt]

    receipt: dict[str, Any] = {
        "id": (existing_receipt or {}).get("id"),
        K_RECEIPT_NO: receipt_no_for(clause_id),
        K_CLAUSE_ID: clause_id,
        K_RISK_ID: (existing_risk or {}).get("id"),
        "条款编号": clause.get("条款编号", ""),
        K_CONTRACT_ID: contract_id,
        K_CONTRACT_NO: contract_no,
        "合同名称": (contract or {}).get("合同名称", ""),
        K_TEXT: text,
        K_HASH: text_fingerprint(text),
        "category": None,
        "风险等级": "",
        "confidence": None,
        "置信度值": "",
        K_SCORE_TEXT: "",
        K_STATUS: STATUS_RUNNING,
        K_SOURCE: MODEL_SOURCE,
        K_ATTEMPTS: attempts,
        K_TOKEN: token,
        K_CREATED: (existing_receipt or {}).get(K_CREATED) or started,
        K_UPDATED: started,
        K_ERROR: "",
        "status": STATUS_RUNNING,
    }

    # 第一步：短事务落骨架（台账 + 等价风险行 + 条款引用），随后才离开事务调模型。
    risk_snapshot = _upsert_risk_skeleton(clause=clause, receipt=receipt, contract=contract)
    receipt[K_RISK_ID] = risk_snapshot["id"]
    _upsert_ledger(receipt)
    _upsert_clause_ref(clause_id, receipt, STATUS_RUNNING)

    # 第二步：原文求分 + 结果组装（慢模型/挂起都在这里，不持有任何写事务/锁）。
    try:
        score = classify_text(text, scorer=scorer)
        category = score["category"]
        confidence = score["confidence"]
        score_text = legacy_score_text(confidence)
    except Exception as exc:  # 模型未返回/失败/格式错：留痕后交给调用方重试
        error = f"{type(exc).__name__}: {exc}"
        attempt["status"] = STATUS_FAILED
        attempt["finished_at"] = now_text()
        attempt["error"] = error
        receipt[K_STATUS] = STATUS_FAILED
        receipt[K_ERROR] = error
        receipt[K_UPDATED] = now_text()
        _fail_risk_row(receipt[K_RISK_ID], receipt, error)
        _upsert_ledger(receipt)
        _upsert_clause_ref(clause_id, receipt, STATUS_FAILED)
        raise ClassificationError(f"条款 {clause.get('条款编号', clause_id)} 分类失败：{error}") from exc

    # 第三步：组装完成回执并回写唯一的模型风险记录。
    attempt["status"] = STATUS_COMPLETED
    attempt["finished_at"] = now_text()
    attempt["category"] = category
    attempt["score_text"] = score_text
    receipt.update({
        "category": category,
        "风险等级": category,
        "confidence": confidence,
        "置信度值": score_text,
        K_SCORE_TEXT: score_text,
        K_STATUS: STATUS_COMPLETED,
        K_ERROR: "",
        K_UPDATED: now_text(),
        "status": STATUS_COMPLETED,
    })
    _complete_risk_row(
        receipt[K_RISK_ID],
        category=category,
        score_text=score_text,
        confidence=confidence,
        receipt=receipt,
    )
    _upsert_ledger(receipt)
    _upsert_clause_ref(clause_id, receipt, STATUS_COMPLETED)
    return receipt


# 面向业务措辞的别名：续办 / 重试 / 办理都是同一个共用流程。
handle_clause = process_clause
continue_clause = process_clause
retry_clause = process_clause


def adoptable_model_receipt(row: dict[str, Any]) -> dict[str, Any] | None:
    """风险评估采纳门槛：仅“模型分类且已完成”的回执可被确认采纳。

    人工登记行（无模型来源标记）返回 None，由风险服务按原字段独立办理。
    处理中/失败/中断的模型行返回带原因的判断结果（这里返回回执视图，
    调用方据 ``分类状态`` 拒绝确认）。
    """
    if row.get(K_SOURCE) != MODEL_SOURCE and not row.get(K_RECEIPT_NO):
        return None
    return receipt_view_from_risk(row)
