"""工时核销底单领域服务。

业务主线：

1. 财务在经费项目档案选定古籍范围，导出「工时核销底单」——底单只收录项目范围内
   状态已确认且确有实际完成工时的工序；
2. 财务回填各笔原收据编号与实际金额，提交核销后生成对应金额回执并扣减项目余额；
3. 核销提交按「原收据编号 + 经费项目」幂等，断线重试只产生一笔回执；
4. 同一工序完成记录不得跨项目重复核销，同一项目确认核销总额不得超过项目经费；
5. 工序撤回时，撤回前已受理的原收据仍可凭原编号继续核销，已核销账目不因撤回丢失；
6. 修复工序页按底单数据展示可核销 / 已核销工作与未办差额。

所有状态流转与校验都集中在本文件，路由层只做参数解析与响应封装。
"""
from __future__ import annotations

import re
import secrets
from datetime import datetime
from typing import Any

from app.reconcile_store import ReconcileStore, reconcile_store
from app.store import store

# ---------------------------------------------------------------------------
# 明确办理依据：撤回冲突、重复核销、超额等情形的成文规则，接口与界面共同引用。
# ---------------------------------------------------------------------------

WITHDRAW_ACCEPTED_BASIS = (
    "依据《工时核销底单办理规则》：收据在工序撤回前已经财务受理的，受理关系与"
    "核对金额在先成立；工序撤回只终止后续施工，不消灭已受理收据的核销资格。"
    "财务可凭原收据编号继续确认核销，系统留痕办理依据；已经核销的费用随回执和"
    "底单永久留账，不因工序撤回冲销或丢账；同底单内其他工序独立办理核销。"
)

POLICY_RULES: list[dict[str, str]] = [
    {
        "code": "SHEET_ADMISSION",
        "title": "底单准入范围",
        "rule": "工时核销底单仅列项目古籍范围内、工序状态为「已确认」且确有实际"
                "完成工时（实际工时大于 0）的工序；待确认、已撤回或无实际工时的"
                "工序不得进入新底单。",
    },
    {
        "code": "SINGLE_COMPLETION",
        "title": "完成记录唯一核销",
        "rule": "同一工序完成记录只能由一个经费项目确认核销；另一经费项目不得依据"
                "同一完成记录重复核销，系统按工序编号与核销回执双重校验。",
    },
    {
        "code": "BUDGET_CAP",
        "title": "项目经费总额控制",
        "rule": "同一项目已确认核销总额（已生成回执的金额合计）不得超过项目档案登记"
                "经费；每笔核销后回写该项目剩余可用金额，超额提交一律拒绝。",
    },
    {
        "code": "PARTIAL_FILL",
        "title": "部分回填与未办差额",
        "rule": "部分回填或实际金额小于工序核定金额时，必须保留未核销原因；每笔"
                "核销记录该笔之后的项目剩余可用金额，工序维度保留「核定金额－已"
                "核销金额」的未办差额。",
    },
    {
        "code": "IDEMPOTENT_RETRY",
        "title": "断线重试幂等",
        "rule": "底单导出后核销提交断线的，按「原收据编号 + 经费项目」重试只生成"
                "一笔对应金额回执；命中同一幂等键时原样返回已有回执，不重复扣款。",
    },
    {
        "code": "WITHDRAW_ACCEPTED",
        "title": "工序撤回与已受理收据",
        "rule": WITHDRAW_ACCEPTED_BASIS,
    },
    {
        "code": "RECEIPT_LOOKUP",
        "title": "原收据编号可查",
        "rule": "财务可按原收据编号查明实际确认金额、回执编号、核销时间与待核事项；"
                "查询结果同时给出适用办理依据，已核销记录可追溯、不丢账。",
    },
]


def money(value: Any) -> float:
    """金额统一保留两位小数，避免浮点累加误差。"""
    try:
        return round(float(value or 0), 2)
    except (TypeError, ValueError):
        return 0.0


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def today_text() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _new_voucher_no() -> str:
    return "HZ" + datetime.now().strftime("%Y%m%d%H%M%S") + secrets.token_hex(2).upper()


def _new_sheet_no(project_code: str) -> str:
    code = re.sub(r"[^0-9A-Za-z一-龥-]", "", str(project_code or "P"))[:12] or "P"
    return f"HD-{code}-{datetime.now().strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(2).upper()}"


# 工序状态动作别名：前端按钮文案与通用动作名均可命中。
PROCESS_ACTIONS: dict[str, tuple[str, str]] = {
    "确认完成": ("已确认", "confirm"),
    "确认工序": ("已确认", "confirm"),
    "完成确认": ("已确认", "confirm"),
    "提交确认": ("已确认", "confirm"),
    "撤回工序": ("已撤回", "withdraw"),
    "撤回": ("已撤回", "withdraw"),
    "撤回记录": ("已撤回", "withdraw"),
    "恢复工序": ("已确认", "restore"),
    "恢复": ("已确认", "restore"),
}


class ReconcileService:
    """工时核销底单领域服务（无路由依赖）。"""

    def __init__(self, db: ReconcileStore | None = None) -> None:
        self.db = db or reconcile_store

    # ------------------------------------------------------------------ #
    # 办理依据
    # ------------------------------------------------------------------ #

    def policy(self) -> dict[str, Any]:
        return {"ok": True, "title": "工时核销底单办理依据", "rules": POLICY_RULES}

    # ------------------------------------------------------------------ #
    # 经费项目视图（项目档案仍来自 grant 模块）
    # ------------------------------------------------------------------ #

    def _grant_rows(self) -> list[dict[str, Any]]:
        return list(store.rows("grant"))

    def find_grant(self, body: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
        """按 grant_id / 项目编号 / 项目名称定位经费项目。"""
        grants = self._grant_rows()
        grant_id = body.get("grant_id") or body.get("grantId") or body.get("project_id")
        if grant_id not in (None, ""):
            try:
                gid = int(grant_id)
            except (TypeError, ValueError):
                return None, f"经费项目编号 {grant_id} 无效"
            grant = next((g for g in grants if int(g.get("id", -1)) == gid), None)
            if grant is None:
                return None, f"经费项目档案 {gid} 不存在，请先在经费项目模块登记"
            return grant, None
        code = str(body.get("project_code") or body.get("项目编号") or body.get("项目编码") or "").strip()
        name = str(body.get("grant_name") or body.get("project_name") or body.get("项目名称") or body.get("项目") or "").strip()
        if code:
            grant = next(
                (g for g in grants
                 if str(g.get("项目编号") or g.get("项目编码") or "") == code
                 or str(g.get("项目名称") or "") == code),
                None,
            )
            if grant:
                return grant, None
        if name:
            grant = next((g for g in grants if str(g.get("项目名称") or "") == name), None)
            if grant is None:
                grant = next((g for g in grants if name in str(g.get("项目名称") or "")), None)
            if grant is None:
                return None, f"未找到经费项目「{name}」，请先在经费项目模块登记"
            return grant, None
        return None, "请指定经费项目（grant_id 或项目编号/项目名称）"

    def project_totals(self, db: Any, grant_id: int) -> dict[str, float]:
        confirmed = self.db.one(
            db,
            "SELECT COALESCE(SUM(amount),0) AS total FROM wr_writeoff WHERE grant_id=?",
            (grant_id,),
        )["total"]
        accepted = self.db.one(
            db,
            "SELECT COALESCE(SUM(amount),0) AS total FROM wr_receipt WHERE grant_id=? AND status='已受理'",
            (grant_id,),
        )["total"]
        sheets = self.db.one(
            db, "SELECT COUNT(*) AS n FROM wr_sheet WHERE grant_id=?", (grant_id,)
        )["n"]
        processes = self.db.one(
            db,
            "SELECT COUNT(*) AS n FROM wr_process p WHERE EXISTS("
            "SELECT 1 FROM wr_sheet_line l JOIN wr_sheet s ON s.id=l.sheet_id "
            "WHERE s.grant_id=? AND l.process_code=p.code)",
            (grant_id,),
        )["n"]
        return {
            "已核销总额": money(confirmed),
            "已受理未确认金额": money(accepted),
            "底单数量": int(sheets),
            "关联工序数": int(processes),
        }

    def project_dto(self, grant: dict[str, Any], db: Any | None = None) -> dict[str, Any]:
        own_conn = db is None
        if own_conn:
            conn = self.db.connect()
            try:
                totals = self.project_totals(conn, int(grant["id"]))
            finally:
                conn.close()
        else:
            totals = self.project_totals(db, int(grant["id"]))
        budget = money(grant.get("金额"))
        return {
            "id": grant["id"],
            "grant_id": grant["id"],
            "项目名称": grant.get("项目名称", ""),
            "项目编号": grant.get("项目编号") or grant.get("项目编码") or "",
            "经费来源": grant.get("经费来源", ""),
            "经费金额": budget,
            "金额": grant.get("金额"),
            "起止时间": grant.get("起止时间", ""),
            "负责人": grant.get("负责人", ""),
            "古籍范围": grant.get("古籍范围", ""),
            "进度": grant.get("进度", ""),
            "status": grant.get("status", ""),
            **totals,
            "剩余可用金额": money(budget - totals["已核销总额"]),
        }

    def list_projects(self, keyword: str | None = None) -> dict[str, Any]:
        with self.db.connect() as db:
            items = [self.project_dto(g, db) for g in self._grant_rows()]
        if keyword:
            kw = keyword.strip().casefold()
            items = [
                p for p in items
                if kw in str(p.get("项目名称", "")).casefold()
                or kw in str(p.get("项目编号", "")).casefold()
                or kw in str(p.get("古籍范围", "")).casefold()
            ]
        items.sort(key=lambda p: int(p["id"]))
        return {"ok": True, "items": items, "total": len(items)}

    def get_project(self, grant_id: int) -> dict[str, Any] | None:
        grant = next((g for g in self._grant_rows() if int(g.get("id", -1)) == grant_id), None)
        if grant is None:
            return None
        with self.db.connect() as db:
            dto = self.project_dto(grant, db)
            dto["sheets"] = self.db.all(
                db,
                "SELECT * FROM wr_sheet WHERE grant_id=? ORDER BY id DESC",
                (grant_id,),
            )
        return {"ok": True, "project": dto}

    # ------------------------------------------------------------------ #
    # 工序工时完成记录
    # ------------------------------------------------------------------ #

    def _book_map(self) -> dict[str, dict[str, Any]]:
        return {
            str(b.get("馆藏编号", "")): b for b in store.rows("book")
            if str(b.get("馆藏编号", ""))
        }

    def process_dto(self, db: Any, p: dict[str, Any]) -> dict[str, Any]:
        writeoffs = self.db.all(
            db,
            "SELECT * FROM wr_writeoff WHERE process_code=? ORDER BY id",
            (p["code"],),
        )
        receipts = self.db.all(
            db,
            "SELECT * FROM wr_receipt WHERE process_code=? ORDER BY id",
            (p["code"],),
        )
        confirmed = money(sum(w["amount"] for w in writeoffs))
        latest_wo = writeoffs[-1] if writeoffs else None
        accepted = [r for r in receipts if r["status"] == "已受理"]
        if latest_wo is not None:
            recon_status = "已核销"
        elif accepted:
            recon_status = "已受理待确认"
        elif p.get("status") == "已撤回":
            recon_status = "已撤回"
        else:
            recon_status = "可核销"
        eligible = (
            p.get("status") == "已确认"
            and bool(p.get("completed"))
            and money(p.get("actual_hours")) > 0
        )
        return {
            **p,
            "id": p["id"],
            "工序编号": p["code"],
            "古籍编号": p["book_no"],
            "工序名称": p["name"],
            "工序阶段": p.get("stage", ""),
            "实际工时": money(p.get("actual_hours")),
            "工时单价": money(p.get("hour_rate")),
            "核定金额": money(p.get("amount")),
            "经办人": p.get("handler", ""),
            "实际完成日期": p.get("completed_at", ""),
            "工序状态": p.get("status", ""),
            "核销状态": recon_status,
            "可进入底单": eligible,
            "已核销金额": confirmed,
            "未办差额": money(money(p.get("amount")) - confirmed),
            "核销回执": latest_wo,
            "核销记录": writeoffs,
            "收据记录": receipts,
            "撤回原因": p.get("withdraw_reason", ""),
            "撤回时间": p.get("withdrawn_at", ""),
        }

    def list_processes(
        self,
        *,
        filters: dict[str, str] | None = None,
        keyword: str | None = None,
        page: int = 1,
        size: int = 20,
    ) -> dict[str, Any]:
        filters = filters or {}
        sql = "SELECT * FROM wr_process WHERE 1=1"
        params: list[Any] = []
        if filters.get("book_no") or filters.get("古籍编号"):
            sql += " AND book_no=?"
            params.append(filters.get("book_no") or filters.get("古籍编号"))
        if filters.get("status") or filters.get("工序状态"):
            sql += " AND status=?"
            params.append(filters.get("status") or filters.get("工序状态"))
        if filters.get("recon_status") or filters.get("核销状态"):
            # 核销状态在 Python 侧组装后过滤
            pass
        if keyword:
            sql += " AND (code LIKE ? OR name LIKE ? OR book_no LIKE ?)"
            kw = f"%{keyword.strip()}%"
            params.extend([kw, kw, kw])
        with self.db.connect() as db:
            rows = self.db.all(db, sql, tuple(params))
            items = [self.process_dto(db, p) for p in rows]
        recon_filter = filters.get("recon_status") or filters.get("核销状态")
        if recon_filter:
            items = [i for i in items if i["核销状态"] == recon_filter]
        if filters.get("grant_id"):
            gid = int(filters["grant_id"])
            with self.db.connect() as db:
                linked = {
                    r["process_code"]
                    for r in self.db.all(
                        db,
                        "SELECT DISTINCT l.process_code FROM wr_sheet_line l "
                        "JOIN wr_sheet s ON s.id=l.sheet_id WHERE s.grant_id=?",
                        (gid,),
                    )
                }
            items = [i for i in items if i["工序编号"] in linked]
        total = len(items)
        start = (page - 1) * size
        return {"ok": True, "items": items[start:start + size], "total": total,
                "page": page, "size": size}

    def create_process(self, body: dict[str, Any]) -> dict[str, Any]:
        code = str(body.get("code") or body.get("工序编号") or "").strip()
        book_no = str(body.get("book_no") or body.get("古籍编号") or "").strip()
        name = str(body.get("name") or body.get("工序名称") or "").strip()
        missing = [
            label for value, label in [(code, "工序编号"), (book_no, "古籍编号"), (name, "工序名称")]
            if not value
        ]
        if missing:
            return {"ok": False, "message": f"缺少必填字段：{'、'.join(missing)}"}
        book_map = self._book_map()
        book = book_map.get(book_no)
        if book is None:
            return {"ok": False, "message": f"古籍编号 {book_no} 在古籍登记中未找到，请先登记古籍"}
        hours = money(body.get("actual_hours") or body.get("实际工时"))
        rate = money(body.get("hour_rate") or body.get("工时单价"))
        amount = body.get("amount") or body.get("核定金额") or body.get("金额")
        if amount in (None, "", 0) and hours and rate:
            amount = money(hours * rate)
        amount = money(amount)
        if amount <= 0:
            return {"ok": False, "message": "工序核定金额必须大于 0（可填写实际工时与单价自动计算）"}
        status = str(body.get("status") or "已确认").strip()
        if status not in ("待确认", "已确认", "已撤回"):
            return {"ok": False, "message": f"工序状态「{status}」不合法"}
        completed = 1 if body.get("completed") is not False and body.get("确有实际完成工时", True) is not False else 0
        completed_at = str(body.get("completed_at") or body.get("实际完成日期") or "").strip()
        if status == "已确认" and not completed_at:
            completed_at = today_text()
        with self.db.tx() as db:
            exists = self.db.one(db, "SELECT id FROM wr_process WHERE code=?", (code,))
            if exists:
                return {"ok": False, "message": f"工序编号 {code} 已存在，不能重复登记"}
            cur = db.execute(
                "INSERT INTO wr_process(code,book_no,book_title,restore_id,name,stage,"
                "actual_hours,hour_rate,amount,handler,completed_at,status,completed) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    code, book_no, book.get("书名", ""),
                    body.get("restore_id") or body.get("修复单id"),
                    name, str(body.get("stage") or body.get("工序阶段") or ""),
                    hours, rate, amount,
                    str(body.get("handler") or body.get("经办人") or ""),
                    completed_at, status, 1 if (status == "已确认" and hours > 0) else completed,
                ),
            )
            pid = cur.lastrowid
            p = self.db.one(db, "SELECT * FROM wr_process WHERE id=?", (pid,))
            dto = self.process_dto(db, p)
        return {"ok": True, "message": f"工序「{name}」工时记录已登记，核定金额 {amount:.2f} 元", "entry": dto}

    def act_process(self, code: str, action: str, remark: str = "") -> dict[str, Any]:
        mapping = PROCESS_ACTIONS.get(str(action).strip())
        if mapping is None:
            return {"ok": False, "message": f"动作「{action}」不属于工时工序可执行范围"}
        target, kind = mapping
        with self.db.tx() as db:
            p = self.db.one(db, "SELECT * FROM wr_process WHERE code=?", (code,))
            if p is None:
                return {"ok": False, "message": f"工序 {code} 不存在"}
            if kind == "withdraw":
                withdrawn_at = now_text()
                reason = remark or p.get("withdraw_reason") or "工序撤回"
                db.execute(
                    "UPDATE wr_process SET status='已撤回', withdrawn_at=?, withdraw_reason=? WHERE id=?",
                    (withdrawn_at, reason, p["id"]),
                )
                # 撤回不动任何收据/回执：已受理与已核销账目全部保留。
                accepted = self.db.all(
                    db,
                    "SELECT receipt_no FROM wr_receipt WHERE process_code=? AND status='已受理'",
                    (code,),
                )
                writeoffs = self.db.all(
                    db, "SELECT voucher_no FROM wr_writeoff WHERE process_code=?", (code,)
                )
                message = f"工序「{p['name']}」已撤回"
                if accepted:
                    nos = "、".join(r["receipt_no"] for r in accepted)
                    message += (
                        f"；撤回前已受理收据 {nos} 按办理依据仍可凭原编号继续核销，"
                        "不影响其确认扣款"
                    )
                if writeoffs:
                    message += f"；已有核销回执 {'、'.join(w['voucher_no'] for w in writeoffs)} 继续留账，不因撤回丢账"
            elif kind == "restore":
                db.execute(
                    "UPDATE wr_process SET status='已确认', withdrawn_at='', withdraw_reason='' WHERE id=?",
                    (p["id"],),
                )
                message = f"工序「{p['name']}」已恢复为已确认"
            else:
                db.execute(
                    "UPDATE wr_process SET status='已确认', completed=1, "
                    "completed_at=COALESCE(NULLIF(completed_at,''),?) WHERE id=?",
                    (today_text(), p["id"]),
                )
                message = f"工序「{p['name']}」已确认完成工时"
            p2 = self.db.one(db, "SELECT * FROM wr_process WHERE id=?", (p["id"],))
            dto = self.process_dto(db, p2)
        return {"ok": True, "message": message, "entry": dto}

    def get_process(self, code: str) -> dict[str, Any] | None:
        with self.db.connect() as db:
            p = self.db.one(db, "SELECT * FROM wr_process WHERE code=?", (code,))
            if p is None:
                return None
            dto = self.process_dto(db, p)
            dto["policy"] = [r for r in POLICY_RULES if r["code"] in
                             ("WITHDRAW_ACCEPTED", "SINGLE_COMPLETION", "BUDGET_CAP")]
        return {"ok": True, "process": dto}

    def on_restore_withdrawn(self, restore_id: int, reason: str = "") -> int:
        """通用修复单执行「撤回记录」时，联动撤回其下挂的工时工序（保留账目）。"""
        with self.db.tx() as db:
            rows = self.db.all(
                db,
                "SELECT * FROM wr_process WHERE restore_id=? AND status!='已撤回'",
                (restore_id,),
            )
            for p in rows:
                db.execute(
                    "UPDATE wr_process SET status='已撤回', withdrawn_at=?, withdraw_reason=? WHERE id=?",
                    (now_text(), reason or f"修复单 {restore_id} 撤回联动", p["id"]),
                )
            return len(rows)

    def restore_work(self, restore_id: int) -> dict[str, Any]:
        with self.db.connect() as db:
            rows = self.db.all(db, "SELECT * FROM wr_process WHERE restore_id=? ORDER BY id", (restore_id,))
            items = [self.process_dto(db, p) for p in rows]
        return {"ok": True, "restore_id": restore_id, "items": items, "total": len(items)}

    # ------------------------------------------------------------------ #
    # 古籍范围解析与底单导出
    # ------------------------------------------------------------------ #

    def _resolve_scope(self, grant: dict[str, Any], body: dict[str, Any]) -> tuple[list[str], str]:
        raw_books = body.get("scope_books") or body.get("scopeBooks") or body.get("books") or []
        if isinstance(raw_books, str):
            raw_books = re.split(r"[,，、\s]+", raw_books)
        books = [str(b).strip() for b in raw_books if str(b).strip()]
        scope_text = str(
            body.get("scope") or body.get("scope_text") or body.get("古籍范围")
            or grant.get("古籍范围") or ""
        ).strip()
        # 项目档案上可能直接挂了范围编号。
        extra = grant.get("scope_books") or grant.get("古籍范围编号")
        if isinstance(extra, list):
            books.extend(str(b).strip() for b in extra if str(b).strip())
        elif isinstance(extra, str) and extra.strip():
            books.extend(re.findall(r"BK-\d{4}", extra))
        if not books and scope_text:
            books.extend(re.findall(r"BK-\d{4}", scope_text))
        return sorted(set(books)), scope_text

    def _scope_matches(self, p: dict[str, Any], book: dict[str, Any] | None, books: list[str], scope_text: str) -> bool:
        if books:
            return p["book_no"] in books
        # 未给出明确编号时，按范围文本中的朝代/关键词匹配版本年代。
        if scope_text:
            era = str((book or {}).get("版本年代", "")) + str((book or {}).get("书名", ""))
            keywords = [kw for kw in ("宋", "元", "明", "清", "民国") if kw in scope_text]
            if keywords:
                return any(kw in era for kw in keywords)
            return scope_text in p["book_no"] or scope_text in str((book or {}).get("书名", ""))
        return True

    def create_sheet(self, body: dict[str, Any]) -> dict[str, Any]:
        grant, error = self.find_grant(body)
        if error:
            return {"ok": False, "message": error}
        books, scope_text = self._resolve_scope(grant, body)
        book_map = self._book_map()
        exported_by = str(body.get("exported_by") or body.get("经办人") or "财务").strip()
        selected = body.get("process_codes") or body.get("codes") or body.get("工序编号") or []
        if isinstance(selected, str):
            selected = [c.strip() for c in re.split(r"[,，、\s]+", selected) if c.strip()]
        selected = [str(c).strip() for c in selected if str(c).strip()]
        with self.db.tx() as db:
            processes = self.db.all(db, "SELECT * FROM wr_process ORDER BY id")
            by_code = {p["code"]: p for p in processes}
            if selected:
                missing = [c for c in selected if c not in by_code]
                if missing:
                    return {"ok": False, "message": f"选定工序不存在：{'、'.join(missing)}"}
                candidates = [by_code[c] for c in selected]
                for p in candidates:
                    if not (p["status"] == "已确认" and bool(p["completed"]) and money(p["actual_hours"]) > 0):
                        return {
                            "ok": False,
                            "message": f"工序 {p['code']}（{p['name']}）不是「已确认且确有实际完成工时」状态，"
                                       "按底单准入规则不能列入工时核销底单",
                        }
                    if books and p["book_no"] not in books:
                        return {
                            "ok": False,
                            "message": f"工序 {p['code']} 所属古籍 {p['book_no']} 不在项目选定古籍范围"
                                       f"（{'、'.join(books)}）内",
                        }
            else:
                candidates = [
                    p for p in processes
                    if p["status"] == "已确认" and bool(p["completed"]) and money(p["actual_hours"]) > 0
                    and self._scope_matches(p, book_map.get(p["book_no"]), books, scope_text)
                ]
            if not candidates:
                return {"ok": False, "message": "选定古籍范围内没有「已确认且确有实际完成工时」的工序，无法导出底单"}
            sheet_no = str(body.get("sheet_no") or _new_sheet_no(str(grant.get("项目编号") or grant["id"])))
            if self.db.one(db, "SELECT id FROM wr_sheet WHERE sheet_no=?", (sheet_no,)):
                return {"ok": False, "message": f"底单编号 {sheet_no} 已存在"}
            total = money(sum(p["amount"] for p in candidates))
            cur = db.execute(
                "INSERT INTO wr_sheet(sheet_no,grant_id,grant_name,project_code,scope_text,"
                "scope_books,status,total_amount,exported_by,created_at,remark) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    sheet_no, grant["id"], str(grant.get("项目名称", "")),
                    str(grant.get("项目编号") or ""), scope_text,
                    self.dumps_json(books), "已导出", total, exported_by, now_text(),
                    str(body.get("remark") or ""),
                ),
            )
            sheet_id = cur.lastrowid
            for idx, p in enumerate(candidates, start=1):
                # 已存在受理/核销的工序，把既有收据状态带入底单明细，避免重复回填。
                wo = self.db.one(
                    db, "SELECT * FROM wr_writeoff WHERE process_code=? ORDER BY id DESC LIMIT 1",
                    (p["code"],),
                )
                accepted = self.db.one(
                    db,
                    "SELECT * FROM wr_receipt WHERE process_code=? AND status='已受理' ORDER BY id DESC LIMIT 1",
                    (p["code"],),
                )
                receipt_no = ""
                actual_amount = None
                line_status = "待回填"
                writeoff_id = None
                if wo:
                    receipt_no = wo["receipt_no"]
                    actual_amount = wo["amount"]
                    line_status = "已核销"
                    writeoff_id = wo["id"]
                elif accepted:
                    receipt_no = accepted["receipt_no"]
                    actual_amount = accepted["amount"]
                    line_status = "已受理"
                db.execute(
                    "INSERT INTO wr_sheet_line(sheet_id,line_no,process_code,book_no,book_title,"
                    "process_name,planned_amount,actual_hours,receipt_no,actual_amount,reason,"
                    "line_status,writeoff_id,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        sheet_id, idx, p["code"], p["book_no"], p.get("book_title", ""),
                        p["name"], money(p["amount"]), money(p["actual_hours"]),
                        receipt_no, actual_amount, "", line_status, writeoff_id, now_text(),
                    ),
                )
            sheet = self.db.one(db, "SELECT * FROM wr_sheet WHERE id=?", (sheet_id,))
            dto = self.sheet_dto(db, sheet)
        return {"ok": True, "message": f"工时核销底单 {sheet_no} 已导出，共 {len(candidates)} 道工序、核定金额 {total:.2f} 元", "sheet": dto}

    @staticmethod
    def dumps_json(value: Any) -> str:
        import json
        return json.dumps(value, ensure_ascii=False)

    def sheet_dto(self, db: Any, sheet: dict[str, Any]) -> dict[str, Any]:
        lines = self.db.all(
            db, "SELECT * FROM wr_sheet_line WHERE sheet_id=? ORDER BY line_no", (sheet["id"],)
        )
        process_cache: dict[str, dict[str, Any]] = {}
        line_dtos = []
        for line in lines:
            p = process_cache.get(line["process_code"])
            if p is None:
                p_row = self.db.one(db, "SELECT * FROM wr_process WHERE code=?", (line["process_code"],))
                p = self.process_dto(db, p_row) if p_row else None
                process_cache[line["process_code"]] = p or {}
            line_wo = None
            if line.get("writeoff_id"):
                line_wo = self.db.one(db, "SELECT * FROM wr_writeoff WHERE id=?", (line["writeoff_id"],))
            line_dtos.append({
                **line,
                "line_id": line["id"],
                "序号": line["line_no"],
                "工序编号": line["process_code"],
                "古籍编号": line["book_no"],
                "工序名称": line["process_name"],
                "核定金额": money(line["planned_amount"]),
                "实际工时": money(line["actual_hours"]),
                "原收据编号": line["receipt_no"],
                "实际金额": line["actual_amount"],
                "未核销原因": line["reason"],
                "剩余可用金额": line["remaining_after"],
                "明细状态": line["line_status"],
                "经办人": (p or {}).get("经办人", ""),
                "核销回执": line_wo,
                "工序当前状态": (p or {}).get("工序状态"),
                "工序核销状态": (p or {}).get("核销状态"),
                "工序未办差额": (p or {}).get("未办差额"),
            })
        from app.reconcile_store import loads
        return {
            **sheet,
            "sheet_no": sheet["sheet_no"],
            "底单编号": sheet["sheet_no"],
            "项目编号": sheet.get("project_code", ""),
            "项目名称": sheet.get("grant_name", ""),
            "古籍范围": sheet.get("scope_text", ""),
            "范围古籍": loads(sheet.get("scope_books"), []),
            "底单状态": sheet.get("status", ""),
            "核定合计": money(sheet.get("total_amount")),
            "lines": line_dtos,
            "明细数": len(line_dtos),
            "已核销金额": money(sum(l["actual_amount"] or 0 for l in line_dtos if l["line_status"] == "已核销")),
        }

    def list_sheets(self, grant_id: int | None = None, keyword: str | None = None) -> dict[str, Any]:
        sql = "SELECT * FROM wr_sheet WHERE 1=1"
        params: list[Any] = []
        if grant_id:
            sql += " AND grant_id=?"
            params.append(grant_id)
        if keyword:
            sql += " AND (sheet_no LIKE ? OR grant_name LIKE ? OR project_code LIKE ?)"
            kw = f"%{keyword.strip()}%"
            params.extend([kw, kw, kw])
        sql += " ORDER BY id DESC"
        with self.db.connect() as db:
            sheets = self.db.all(db, sql, tuple(params))
            items = [self.sheet_dto(db, s) for s in sheets]
        return {"ok": True, "items": items, "total": len(items)}

    def get_sheet(self, sheet_no: str) -> dict[str, Any] | None:
        with self.db.connect() as db:
            sheet = self.db.one(db, "SELECT * FROM wr_sheet WHERE sheet_no=?", (sheet_no,))
            if sheet is None:
                return None
            return self.sheet_dto(db, sheet)

    def fill_line(self, sheet_no: str, line_id: int, body: dict[str, Any]) -> dict[str, Any]:
        receipt_no = str(body.get("receipt_no") or body.get("收据编号") or "").strip()
        amount_raw = body.get("amount") or body.get("actual_amount") or body.get("实际金额")
        reason = str(body.get("reason") or body.get("未核销原因") or "").strip()
        handler = str(body.get("handler") or body.get("经办人") or "").strip()
        with self.db.tx() as db:
            sheet = self.db.one(db, "SELECT * FROM wr_sheet WHERE sheet_no=?", (sheet_no,))
            if sheet is None:
                return {"ok": False, "message": f"底单 {sheet_no} 不存在"}
            line = self.db.one(
                db, "SELECT * FROM wr_sheet_line WHERE id=? AND sheet_id=?", (line_id, sheet["id"])
            )
            if line is None:
                return {"ok": False, "message": f"底单 {sheet_no} 中没有明细 {line_id}"}
            if line["line_status"] == "已核销":
                return {"ok": False, "message": f"该明细已核销（回执关联 {line['writeoff_id']}），不能重复回填"}
            actual = money(amount_raw) if amount_raw not in (None, "") else None
            if actual is not None and actual <= 0:
                return {"ok": False, "message": "实际金额必须大于 0"}
            planned = money(line["planned_amount"])
            if actual is not None and actual < planned and not reason:
                reason = f"部分回填：核定 {planned:.2f} 元、实报 {actual:.2f} 元，差额 {money(planned-actual):.2f} 元待核"
            if receipt_no:
                db.execute(
                    "UPDATE wr_sheet_line SET receipt_no=?, actual_amount=COALESCE(?,actual_amount), "
                    "reason=?, line_status=CASE WHEN line_status='待回填' THEN '已回填' ELSE line_status END, "
                    "updated_at=? WHERE id=?",
                    (receipt_no, actual, reason, now_text(), line_id),
                )
            else:
                db.execute(
                    "UPDATE wr_sheet_line SET actual_amount=COALESCE(?,actual_amount), reason=?, "
                    "updated_at=? WHERE id=?",
                    (actual, reason, now_text(), line_id),
                )
            if handler:
                db.execute(
                    "UPDATE wr_process SET handler=CASE WHEN handler='' THEN ? ELSE handler END WHERE code=?",
                    (handler, line["process_code"]),
                )
            self._refresh_sheet_status(db, sheet["id"])
            dto = self.get_sheet(sheet_no)
            line_dto = next((l for l in dto["lines"] if l["line_id"] == line_id), None)
        return {"ok": True, "message": "回填内容已保存（提交核销后才扣款并生成回执）", "line": line_dto, "sheet": dto}

    def _refresh_sheet_status(self, db: Any, sheet_id: int) -> None:
        lines = self.db.all(db, "SELECT line_status FROM wr_sheet_line WHERE sheet_id=?", (sheet_id,))
        if not lines:
            status = "已导出"
        elif all(l["line_status"] == "已核销" for l in lines):
            status = "已完成"
        elif any(l["line_status"] in ("已回填", "已受理", "已核销") for l in lines):
            status = "回填中"
        else:
            status = "已导出"
        db.execute("UPDATE wr_sheet SET status=? WHERE id=?", (status, sheet_id))

    def sheet_csv(self, sheet_no: str) -> str | None:
        import csv
        import io

        dto = self.get_sheet(sheet_no)
        if dto is None:
            return None
        output = io.StringIO()
        output.write("﻿")  # UTF-8 BOM，便于 Excel 直接打开中文
        writer = csv.writer(output, lineterminator="\n")
        writer.writerow([
            "底单编号", "项目编号", "项目名称", "古籍范围", "明细序号", "工序编号", "古籍编号",
            "工序名称", "实际工时", "核定金额(元)", "经办人", "原收据编号", "实际金额(元)",
            "未核销原因", "明细状态", "核销回执编号", "核销金额(元)", "核销时间",
            "核销后项目剩余可用金额(元)", "办理依据",
        ])
        for line in dto["lines"]:
            wo = line.get("核销回执") or {}
            basis = ""
            if line["line_status"] == "已核销" and wo:
                basis = wo.get("basis", "")
            writer.writerow([
                dto["底单编号"], dto["项目编号"], dto["项目名称"], dto["古籍范围"],
                line["序号"], line["工序编号"], line["古籍编号"], line["工序名称"],
                line["实际工时"], f'{line["核定金额"]:.2f}', line.get("经办人", ""),
                line["原收据编号"],
                "" if line["实际金额"] is None else f'{money(line["实际金额"]):.2f}',
                line["未核销原因"], line["明细状态"],
                wo.get("voucher_no", ""),
                f'{money(wo.get("amount")):.2f}' if wo else "",
                wo.get("created_at", ""),
                "" if line["剩余可用金额"] is None else f'{money(line["剩余可用金额"]):.2f}',
                basis,
            ])
        # 合计行
        writer.writerow([
            "合计", "", "", "", "", "", "", "",
            f'{sum(l["实际工时"] for l in dto["lines"]):.2f}',
            f'{dto["核定合计"]:.2f}', "", "",
            f'{sum(money(l["实际金额"]) for l in dto["lines"]):.2f}', "", "", "",
            f'{dto["已核销金额"]:.2f}', "", "", "", "",
        ])
        return output.getvalue()

    # ------------------------------------------------------------------ #
    # 收据受理、核销提交（幂等核心）与原编号查询
    # ------------------------------------------------------------------ #

    def _idem_key(self, grant_id: int, receipt_no: str) -> str:
        return f"{int(grant_id)}::{str(receipt_no).strip()}"

    def accept_receipt(self, body: dict[str, Any]) -> dict[str, Any]:
        """财务受理原收据：登记为「已受理」，此时不扣款、不生成核销回执。"""
        grant, error = self.find_grant(body)
        if error:
            return {"ok": False, "message": error}
        receipt_no = str(body.get("receipt_no") or body.get("收据编号") or "").strip()
        process_code = str(body.get("process_code") or body.get("工序编号") or "").strip()
        if not receipt_no:
            return {"ok": False, "message": "缺少原收据编号 receipt_no"}
        if not process_code:
            return {"ok": False, "message": "缺少工序编号 process_code"}
        amount = money(body.get("amount") or body.get("实际金额"))
        if amount <= 0:
            return {"ok": False, "message": "收据实际金额必须大于 0"}
        key = self._idem_key(grant["id"], receipt_no)
        with self.db.tx() as db:
            existing = self.db.one(db, "SELECT * FROM wr_receipt WHERE idem_key=?", (key,))
            if existing:
                return {"ok": True, "duplicated": True,
                        "message": f"收据 {receipt_no} 已受理（状态：{existing['status']}），不重复登记",
                        "receipt": existing}
            p = self.db.one(db, "SELECT * FROM wr_process WHERE code=?", (process_code,))
            if p is None:
                return {"ok": False, "message": f"工序 {process_code} 不存在"}
            # 跨项目已核销校验（受理阶段即提示）
            cross_wo = self.db.one(
                db,
                "SELECT * FROM wr_writeoff WHERE process_code=? AND grant_id<>? LIMIT 1",
                (process_code, int(grant["id"])),
            )
            if cross_wo:
                return {"ok": False,
                        "message": f"工序 {process_code} 的完成记录已由项目 {cross_wo['grant_name']} "
                                   f"核销（回执 {cross_wo['voucher_no']}），不能重复受理"}
            cur = db.execute(
                "INSERT INTO wr_receipt(receipt_no,grant_id,grant_name,project_code,process_code,"
                "amount,handler,status,accepted_at,idem_key) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    receipt_no, int(grant["id"]), str(grant.get("项目名称", "")),
                    str(grant.get("项目编号") or ""), process_code, amount,
                    str(body.get("handler") or body.get("经办人") or ""),
                    "已受理", now_text(), key,
                ),
            )
            receipt = self.db.one(db, "SELECT * FROM wr_receipt WHERE id=?", (cur.lastrowid,))
        return {"ok": True, "message": f"原收据 {receipt_no}（{amount:.2f} 元）已受理，待确认扣款",
                "receipt": receipt}

    def submit_writeoff(self, body: dict[str, Any]) -> dict[str, Any]:
        """核销提交：幂等生成回执并扣减项目余额。

        幂等键：(grant_id, receipt_no)。断线重试命中已有回执时原样返回。
        """
        grant, error = self.find_grant(body)
        if error:
            return {"ok": False, "message": error}
        gid = int(grant["id"])
        receipt_no = str(body.get("receipt_no") or body.get("收据编号") or "").strip()
        if not receipt_no:
            return {"ok": False, "message": "缺少原收据编号 receipt_no"}
        key = self._idem_key(gid, receipt_no)
        handler = str(body.get("handler") or body.get("经办人") or "").strip()
        reason = str(body.get("reason") or body.get("未核销原因") or "").strip()

        with self.db.tx() as db:
            # 1) 幂等重试：同一收据 + 同一项目已有回执 → 只返回那一笔。
            prior_wo = self.db.one(db, "SELECT * FROM wr_writeoff WHERE idem_key=?", (key,))
            if prior_wo:
                project_dto = self.project_dto(grant, db)
                return {
                    "ok": True, "duplicated": True,
                    "message": f"收据 {receipt_no} 已生成回执 {prior_wo['voucher_no']}，"
                               "重试不重复扣款",
                    "voucher": prior_wo,
                    "receipt": self.db.one(db, "SELECT * FROM wr_receipt WHERE idem_key=?", (key,)),
                    "project": project_dto,
                    "basis": prior_wo.get("basis", ""),
                }

            # 2) 定位工序：显式编号 → 底单明细 → 已受理收据。
            process_code = str(body.get("process_code") or body.get("工序编号") or "").strip()
            sheet_no = str(body.get("sheet_no") or body.get("底单编号") or "").strip()
            line_id = body.get("line_id") or body.get("lineId")
            line = None
            sheet = None
            if line_id and sheet_no:
                sheet = self.db.one(db, "SELECT * FROM wr_sheet WHERE sheet_no=?", (sheet_no,))
                if sheet:
                    line = self.db.one(
                        db, "SELECT * FROM wr_sheet_line WHERE id=? AND sheet_id=?",
                        (int(line_id), sheet["id"]),
                    )
            if line is None and sheet_no:
                sheet = self.db.one(db, "SELECT * FROM wr_sheet WHERE sheet_no=?", (sheet_no,))
                if sheet and receipt_no:
                    line = self.db.one(
                        db,
                        "SELECT * FROM wr_sheet_line WHERE sheet_id=? AND receipt_no=?",
                        (sheet["id"], receipt_no),
                    )
            if not process_code and line is not None:
                process_code = line["process_code"]
            existing_receipt = self.db.one(db, "SELECT * FROM wr_receipt WHERE idem_key=?", (key,))
            if not process_code and existing_receipt:
                process_code = existing_receipt["process_code"]
            if not process_code:
                return {"ok": False, "message": "无法定位核销工序：请提供 process_code 或底单明细"}

            p = self.db.one(db, "SELECT * FROM wr_process WHERE code=?", (process_code,))
            if p is None:
                return {"ok": False, "message": f"工序 {process_code} 不存在"}

            # 3) 金额：本次录入实际金额优先，其次沿用已受理收据金额。
            amount = money(body.get("amount") or body.get("actual_amount") or body.get("实际金额"))
            if amount <= 0 and existing_receipt:
                amount = money(existing_receipt["amount"])
            if amount <= 0 and line is not None and line.get("actual_amount") is not None:
                amount = money(line["actual_amount"])
            if amount <= 0:
                return {"ok": False, "message": "请录入该笔原收据的实际金额（大于 0）"}

            # 4) 完成记录唯一核销：同一工序只能有一笔确认核销。
            same_process_wo = self.db.one(
                db, "SELECT * FROM wr_writeoff WHERE process_code=? ORDER BY id LIMIT 1",
                (process_code,),
            )
            if same_process_wo is not None:
                if int(same_process_wo["grant_id"]) == gid:
                    return {
                        "ok": True, "duplicated": True,
                        "message": f"工序 {process_code} 已由本项目回执 {same_process_wo['voucher_no']} 核销，"
                                   "不重复扣款",
                        "voucher": same_process_wo,
                        "project": self.project_dto(grant, db),
                    }
                return {"ok": False,
                        "message": f"工序 {process_code} 的完成记录已由项目「{same_process_wo['grant_name']}」"
                                   f"凭回执 {same_process_wo['voucher_no']} 核销，另一经费项目不得重复核销"}

            # 5) 撤回冲突的明确办理依据：撤回前已受理收据可继续；否则拒绝新核销。
            basis = ""
            withdrawn = p.get("status") == "已撤回"
            pre_withdraw_accepted = False
            if withdrawn:
                accepted_ref = existing_receipt or self.db.one(
                    db,
                    "SELECT * FROM wr_receipt WHERE process_code=? AND status='已受理' "
                    "ORDER BY accepted_at LIMIT 1",
                    (process_code,),
                )
                if accepted_ref is not None and accepted_ref.get("accepted_at") and p.get("withdrawn_at") \
                        and accepted_ref["accepted_at"] <= p["withdrawn_at"]:
                    pre_withdraw_accepted = True
                    basis = WITHDRAW_ACCEPTED_BASIS
                if not pre_withdraw_accepted:
                    return {"ok": False,
                            "message": f"工序「{p['name']}」已于 {p.get('withdrawn_at')} 撤回，"
                                       "且没有撤回前经财务受理的原收据；按办理依据不得办理新核销。"
                                       "若该收据在撤回前已受理，请凭原收据编号重试或先办理受理"}

            # 6) 项目经费总额控制。
            budget = money(grant.get("金额"))
            used = money(self.db.one(
                db, "SELECT COALESCE(SUM(amount),0) AS total FROM wr_writeoff WHERE grant_id=?", (gid,),
            )["total"])
            if money(used + amount) > budget + 0.001:
                remaining = money(budget - used)
                return {"ok": False, "code": "BUDGET_EXCEEDED",
                        "message": f"项目「{grant.get('项目名称')}」经费 {budget:.2f} 元，已确认核销 "
                                   f"{used:.2f} 元，剩余可用 {remaining:.2f} 元；本次核销 {amount:.2f} 元超出余额，"
                                   "请核减金额或登记未核销原因"}
            remaining_after = money(budget - used - amount)

            # 7) 落收据（受理态→核销态）与唯一回执。
            sheet_id = sheet["id"] if sheet else (line["sheet_id"] if line else None)
            line_id_int = line["id"] if line else (int(line_id) if line_id else None)
            if existing_receipt is None:
                cur = db.execute(
                    "INSERT INTO wr_receipt(receipt_no,grant_id,grant_name,project_code,process_code,"
                    "amount,handler,status,accepted_at,confirmed_at,sheet_id,line_id,basis,idem_key) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        receipt_no, gid, str(grant.get("项目名称", "")),
                        str(grant.get("项目编号") or ""), process_code, amount, handler,
                        "已核销", now_text(), now_text(), sheet_id, line_id_int, basis, key,
                    ),
                )
                receipt_id = cur.lastrowid
            else:
                receipt_id = existing_receipt["id"]
                db.execute(
                    "UPDATE wr_receipt SET amount=?, status='已核销', confirmed_at=?, "
                    "handler=COALESCE(NULLIF(handler,''),?), sheet_id=COALESCE(sheet_id,?), "
                    "line_id=COALESCE(line_id,?), basis=? WHERE id=?",
                    (amount, now_text(), handler, sheet_id, line_id_int, basis, receipt_id),
                )

            voucher_no = _new_voucher_no()
            while self.db.one(db, "SELECT id FROM wr_writeoff WHERE voucher_no=?", (voucher_no,)):
                voucher_no = _new_voucher_no()
            cur = db.execute(
                "INSERT INTO wr_writeoff(voucher_no,idem_key,receipt_no,grant_id,grant_name,project_code,"
                "process_code,process_name,book_no,amount,handler,sheet_id,line_id,basis,"
                "project_remaining,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    voucher_no, key, receipt_no, gid, str(grant.get("项目名称", "")),
                    str(grant.get("项目编号") or ""), process_code, p["name"], p["book_no"],
                    amount, handler or p.get("handler", ""), sheet_id, line_id_int, basis,
                    remaining_after, now_text(),
                ),
            )
            wo_id = cur.lastrowid

            # 8) 回写底单明细：收据、实际金额、状态、每笔后剩余可用、未核销原因。
            if line is not None:
                planned = money(line["planned_amount"])
                if not reason and amount < planned:
                    reason = (f"部分回填：核定 {planned:.2f} 元、实际核销 {amount:.2f} 元，"
                              f"工序未办差额 {money(planned-amount):.2f} 元待核")
                db.execute(
                    "UPDATE wr_sheet_line SET receipt_no=?, actual_amount=?, reason=?, "
                    "remaining_after=?, line_status='已核销', writeoff_id=?, updated_at=? WHERE id=?",
                    (receipt_no, amount, reason, remaining_after, wo_id, now_text(), line["id"]),
                )
                if sheet is not None:
                    self._refresh_sheet_status(db, sheet["id"])
            elif sheet_id:
                # 没有命中明细但挂了底单：按工序补写匹配行。
                db.execute(
                    "UPDATE wr_sheet_line SET receipt_no=?, actual_amount=?, remaining_after=?, "
                    "line_status='已核销', writeoff_id=?, updated_at=? WHERE sheet_id=? AND process_code=?",
                    (receipt_no, amount, remaining_after, wo_id, now_text(), sheet_id, process_code),
                )
                self._refresh_sheet_status(db, sheet_id)

            voucher = self.db.one(db, "SELECT * FROM wr_writeoff WHERE id=?", (wo_id,))
            receipt = self.db.one(db, "SELECT * FROM wr_receipt WHERE id=?", (receipt_id,))
            project_dto = self.project_dto(grant, db)
            p_dto = self.process_dto(db, p)
            diff = money(money(p["amount"]) - amount)
            message = f"核销成功：原收据 {receipt_no} 生成回执 {voucher_no}，确认扣款 {amount:.2f} 元"
            if withdrawn and pre_withdraw_accepted:
                message += "（工序撤回前已受理，依据办理规则继续核销，账目保留）"
            if diff > 0.001:
                message += f"；该工序核定金额与实报差额 {diff:.2f} 元已记入未办差额"
            return {
                "ok": True, "duplicated": False, "message": message,
                "voucher": voucher, "receipt": receipt,
                "project": project_dto, "process": p_dto,
                "remaining_after": remaining_after, "basis": basis,
            }

    def lookup_receipt(self, receipt_no: str, grant_id: int | None = None) -> dict[str, Any] | None:
        receipt_no = str(receipt_no or "").strip()
        if not receipt_no:
            return None
        with self.db.connect() as db:
            sql = "SELECT * FROM wr_receipt WHERE receipt_no=?"
            params: list[Any] = [receipt_no]
            if grant_id:
                sql += " AND grant_id=?"
                params.append(grant_id)
            receipt = self.db.one(db, sql + " ORDER BY id DESC LIMIT 1", tuple(params))
            if receipt is None:
                # 也允许直接用回执编号查询
                wo = self.db.one(db, "SELECT * FROM wr_writeoff WHERE voucher_no=?", (receipt_no,))
                if wo is None:
                    return None
                receipt = self.db.one(db, "SELECT * FROM wr_receipt WHERE idem_key=?", (wo["idem_key"],))
            wo = self.db.one(db, "SELECT * FROM wr_writeoff WHERE idem_key=?", (receipt["idem_key"],)) if receipt else None
            p = self.db.one(db, "SELECT * FROM wr_process WHERE code=?", (receipt["process_code"],)) if receipt else None
            line = None
            if receipt and receipt.get("line_id"):
                line = self.db.one(db, "SELECT * FROM wr_sheet_line WHERE id=?", (receipt["line_id"],))
            pending: list[str] = []
            if receipt:
                if receipt["status"] == "已受理" and wo is None:
                    pending.append(f"收据已受理（{receipt['accepted_at']}），尚未确认扣款，待财务办理核销")
                if p and p["status"] == "已撤回":
                    if wo is not None:
                        pending.append("工序虽已撤回，但该收据核销在先/凭撤回前受理依据办理，"
                                       "已核销账目随回执与底单保留，不因撤回丢账")
                    elif receipt.get("accepted_at") and p.get("withdrawn_at") \
                            and receipt["accepted_at"] <= p["withdrawn_at"]:
                        pending.append("工序已撤回，但收据受理在先，可凭本编号继续确认核销（依据 WITHDRAW_ACCEPTED）")
                    else:
                        pending.append("工序已撤回且无撤回前受理记录，新核销受限")
                if p and wo is None:
                    gap = money(p["amount"]) - money(receipt["amount"])
                    if abs(gap) > 0.001:
                        pending.append(f"收据金额与工序核定金额差额 {gap:.2f} 元，待核对")
                if wo:
                    pending.append(f"已确认核销 {money(wo['amount']):.2f} 元，回执 {wo['voucher_no']}，"
                                   f"核销时间 {wo['created_at']}")
            return {
                "ok": True,
                "receipt": receipt,
                "writeoff": wo,
                "voucher": wo,
                "process": self.process_dto(db, p) if p else None,
                "sheet_line": line,
                "actual_confirmed_amount": money(wo["amount"]) if wo else 0.0,
                "pending_items": pending,
                "basis": (wo or receipt or {}).get("basis") or (
                    WITHDRAW_ACCEPTED_BASIS if p and p["status"] == "已撤回" else ""
                ),
                "can_confirm": bool(receipt and receipt["status"] == "已受理" and wo is None),
            }

    def list_receipts(self, grant_id: int | None = None, status: str | None = None,
                      keyword: str | None = None) -> dict[str, Any]:
        sql = "SELECT * FROM wr_receipt WHERE 1=1"
        params: list[Any] = []
        if grant_id:
            sql += " AND grant_id=?"
            params.append(grant_id)
        if status:
            sql += " AND status=?"
            params.append(status)
        if keyword:
            sql += " AND (receipt_no LIKE ? OR process_code LIKE ?)"
            kw = f"%{keyword.strip()}%"
            params.extend([kw, kw])
        sql += " ORDER BY id DESC"
        with self.db.connect() as db:
            items = self.db.all(db, sql, tuple(params))
        return {"ok": True, "items": items, "total": len(items)}

    def list_writeoffs(self, grant_id: int | None = None) -> dict[str, Any]:
        sql = "SELECT * FROM wr_writeoff WHERE 1=1"
        params: list[Any] = []
        if grant_id:
            sql += " AND grant_id=?"
            params.append(grant_id)
        sql += " ORDER BY id DESC"
        with self.db.connect() as db:
            items = self.db.all(db, sql, tuple(params))
        return {"ok": True, "items": items, "total": len(items)}

    # ------------------------------------------------------------------ #
    # 示例场景 bootstrap：P1 项目（余额 200）+ BK-0001 甲(100)/乙(80)
    # + 甲收据撤回前已受理。幂等，重复执行不产生重复数据。
    # ------------------------------------------------------------------ #

    def bootstrap_canonical(self) -> None:
        # 1) 确保 P1 项目档案存在于 grant 模块（既有模块数量仍为 20）。
        p1 = next((g for g in store.rows("grant") if str(g.get("项目名称", "")).strip() == "P1"), None)
        if p1 is None:
            with store.edit("grant"):
                rows = store.rows("grant")
                if not any(str(g.get("项目名称", "")).strip() == "P1" for g in rows):
                    new_id = max((int(g.get("id", 0)) for g in rows), default=0) + 1
                    rows.append({
                        "id": new_id,
                        "status": "已确认", "pending": False, "abnormal": False,
                        "项目名称": "P1",
                        "项目编号": "P1",
                        "经费来源": "古籍修复工时核销试点专项",
                        "金额": 200,
                        "起止时间": "2026-01-01~2026-12-31",
                        "负责人": "财务李",
                        "古籍范围": "BK-0001",
                        "进度": "BK-0001 甲工序、乙工序已实际完成，甲收据已受理待确认",
                    })
        p1 = next((g for g in store.rows("grant") if str(g.get("项目名称", "")).strip() == "P1"), None)
        if p1 is None:  # 极端情况下也不阻断服务
            return
        gid = int(p1["id"])
        book_title = self._book_map().get("BK-0001", {}).get("书名", "大般若波罗蜜多经卷第一百三十四")

        processes = [
            {
                "code": "GX-BK0001-JIA", "name": "甲工序", "stage": "甲",
                "actual_hours": 20, "hour_rate": 5, "amount": 100,
                "handler": "张师傅", "completed_at": "2026-11-20",
                "receipt_no": "SJ-P1-JIA-001", "receipt_at": "2026-12-02 09:30:00",
                "line_status": "已受理",
            },
            {
                "code": "GX-BK0001-YI", "name": "乙工序", "stage": "乙",
                "actual_hours": 16, "hour_rate": 5, "amount": 80,
                "handler": "张师傅", "completed_at": "2026-11-25",
                "receipt_no": "", "receipt_at": "", "line_status": "待回填",
            },
        ]
        with self.db.tx() as db:
            for p in processes:
                exists = self.db.one(db, "SELECT id FROM wr_process WHERE code=?", (p["code"],))
                if exists is None:
                    db.execute(
                        "INSERT INTO wr_process(code,book_no,book_title,restore_id,name,stage,"
                        "actual_hours,hour_rate,amount,handler,completed_at,status,completed) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,'已确认',1)",
                        (
                            p["code"], "BK-0001", book_title, 1, p["name"], p["stage"],
                            p["actual_hours"], p["hour_rate"], p["amount"], p["handler"],
                            p["completed_at"],
                        ),
                    )

            sheet_no = "HD-P1-BK0001-001"
            sheet = self.db.one(db, "SELECT * FROM wr_sheet WHERE sheet_no=?", (sheet_no,))
            if sheet is None:
                cur = db.execute(
                    "INSERT INTO wr_sheet(sheet_no,grant_id,grant_name,project_code,scope_text,"
                    "scope_books,status,total_amount,exported_by,created_at,remark) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        sheet_no, gid, "P1", "P1", "BK-0001",
                        self.dumps_json(["BK-0001"]), "回填中", 180, "财务王",
                        "2026-12-01 10:00:00", "P1 项目 BK-0001 甲/乙工序工时核销底单（示例）",
                    ),
                )
                sheet_id = cur.lastrowid
                line_ids: dict[str, int] = {}
                for idx, p in enumerate(processes, start=1):
                    cur = db.execute(
                        "INSERT INTO wr_sheet_line(sheet_id,line_no,process_code,book_no,book_title,"
                        "process_name,planned_amount,actual_hours,receipt_no,actual_amount,reason,"
                        "line_status,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            sheet_id, idx, p["code"], "BK-0001", book_title, p["name"],
                            p["amount"], p["actual_hours"], p["receipt_no"] or None,
                            p["amount"] if p["receipt_no"] else None,
                            "", p["line_status"],
                            p["receipt_at"] or "2026-12-01 10:00:00",
                        ),
                    )
                    line_ids[p["code"]] = cur.lastrowid
                jia = processes[0]
                key = self._idem_key(gid, jia["receipt_no"])
                if self.db.one(db, "SELECT id FROM wr_receipt WHERE idem_key=?", (key,)) is None:
                    db.execute(
                        "INSERT INTO wr_receipt(receipt_no,grant_id,grant_name,project_code,"
                        "process_code,amount,handler,status,accepted_at,sheet_id,line_id,basis,idem_key) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            jia["receipt_no"], gid, "P1", "P1", jia["code"], 100,
                            "张师傅（经办人核对）", "已受理", jia["receipt_at"],
                            sheet_id, line_ids[jia["code"]], "", key,
                        ),
                    )


reconcile_service = ReconcileService()
reconcile_service.bootstrap_canonical()
