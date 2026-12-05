"""Durable module records; a write transaction holds its snapshot through validation.

每个业务模块（以及分类回执台账这类辅助集合）都是 modules 表中的一行 JSON 文档。
写事务在提交时按主键 upsert，因此新集合也能可靠落库；分类器等慢调用必须在
事务之外执行，避免一条挂起的模型调用占住写锁、阻塞互不相关的办理。
"""

from contextlib import closing, contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import sqlite3

from app.seed import SEED_ROWS

BACKEND_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = BACKEND_DIR / "runtime" / "workbench.sqlite3"


class Store:
    def __init__(self, path: str | os.PathLike | None = None):
        self.path = Path(path) if path is not None else Path(
            os.environ.get("WORKBENCH_DB") or DEFAULT_DB_PATH
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.active = ContextVar("workbench_transaction", default=None)
        with closing(self.connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)"
            )
            db.executemany(
                "INSERT OR IGNORE INTO modules VALUES (?,?)",
                [
                    (name, json.dumps(rows, ensure_ascii=False))
                    for name, rows in SEED_ROWS.items()
                ],
            )

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    @contextmanager
    def edit(self, module):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            records = self.read(db, module)
            token = self.active.set((db, module, records))
            try:
                yield
                # upsert：既支持 18 个种子模块，也支持分类回执台账等运行期新增集合。
                db.execute(
                    "INSERT INTO modules (name, records) VALUES (?, ?) "
                    "ON CONFLICT(name) DO UPDATE SET records = excluded.records",
                    (module, json.dumps(records, ensure_ascii=False)),
                )
            finally:
                self.active.reset(token)

    @staticmethod
    def read(db, module):
        row = db.execute(
            "SELECT records FROM modules WHERE name=?", (module,)
        ).fetchone()
        return json.loads(row[0]) if row else []

    def module_names(self):
        return sorted(SEED_ROWS)

    def rows(self, module):
        active = self.active.get()
        if active:
            db, current, records = active
            return records if module == current else self.read(db, module)
        with closing(self.connect()) as db:
            return self.read(db, module)

    def find(self, module, entry_id):
        return next((row for row in self.rows(module) if row["id"] == entry_id), None)

    def overview(self):
        with closing(self.connect()) as db:
            modules = []
            for key, encoded in db.execute(
                "SELECT name, records FROM modules ORDER BY name"
            ):
                rows = json.loads(encoded)
                modules.append(
                    dict(
                        name=key,
                        created=len(rows),
                        pending=sum(bool(r.get("pending")) for r in rows),
                        abnormal=sum(bool(r.get("abnormal")) for r in rows),
                    )
                )
        cards = [{"label": "业务模块", "value": len(SEED_ROWS)}]
        for field, label in [
            ("created", "记录总数"),
            ("pending", "待处理"),
            ("abnormal", "异常量"),
        ]:
            cards.append({"label": label, "value": sum(row[field] for row in modules if row["name"] in SEED_ROWS)})
        return {"cards": cards, "modules": modules}


store = Store()


def reset_store(path: str | os.PathLike | None = None) -> Store:
    """重启语义的测试/运维入口：指向同一个（或新的）库文件重建仓库单例。

    各服务通过 ``app.store.store`` 模块属性动态取仓库，替换单例后即看到新库，
    可在不重启进程的情况下模拟“重启后从原库继续”。
    """
    global store
    if path is not None:
        os.environ["WORKBENCH_DB"] = str(path)
    store = Store()
    return store
