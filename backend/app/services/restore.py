"""修复工序领域服务：工序时间线（job-timeline），关联古籍、纸页检测。"""
from __future__ import annotations
from datetime import datetime
from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class RestoreService(BaseModuleService):
    MODULE = "restore"
    ENTITY = "修复单"
    OPERATION_TERM = "提交确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["古籍编号", "损坏描述", "修复方案", "修复师", "预计工时", "开始日期", "当前状态"]
    REQUIRED_FIELDS = ["古籍编号", "损坏描述", "修复方案"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"提交确认": "待确认", "提交修复单": "已确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, missing
        start_date = str(values.get("开始日期", "")).strip()
        if start_date:
            try:
                sd = datetime.strptime(start_date, "%Y-%m-%d")
                if sd > datetime.now():
                    return None, [f"开始日期 {start_date} 不能晚于今天"]
            except ValueError:
                return None, [f"开始日期 {start_date} 格式不正确，请使用YYYY-MM-DD格式"]
        # 校验古籍编号是否存在
        book_id = str(values.get("古籍编号", "")).strip()
        if book_id:
            book_rows = [r for r in store.rows("book") if str(r.get("馆藏编号", "")) == book_id]
            if not book_rows:
                return None, [f"古籍编号 {book_id} 在古籍登记中未找到，请先登记古籍"]
        rows = store.rows(self.MODULE)
        entry = {"id": max((int(row.get("id", 0)) for row in rows), default=0) + 1}
        entry.update({field: values.get(field) for field in self.LIST_FIELDS})
        entry["status"] = self.STATUS_ORDER[0]
        entry["pending"] = True
        entry["abnormal"] = False
        rows.append(entry)
        return entry, []

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry, message = super().run_action(entry_id, action)
        # 修复单撤回提交后（modules 事务已提交、写锁已释放）联动其下挂工时工序：
        # 工序置为已撤回，但已受理收据与已核销回执全部保留。
        if entry is not None and action == "撤回记录":
            try:
                from app.services.reconcile import reconcile_service

                reconcile_service.on_restore_withdrawn(entry_id, f"修复单 {entry_id} 撤回联动")
            except Exception:
                # 核销表尚未就绪等极端情况下不阻断既有修复单流转。
                pass
        return entry, message

    def job_timeline(self) -> list[dict[str, Any]]:
        """返回修复工序时间线数据。"""
        rows = store.rows(self.MODULE)
        timeline = []
        for r in rows:
            timeline.append({
                "id": r["id"],
                "古籍编号": r.get("古籍编号"),
                "损坏描述": r.get("损坏描述"),
                "修复师": r.get("修复师"),
                "开始日期": r.get("开始日期"),
                "预计工时": r.get("预计工时"),
                "状态": r.get("status"),
                "当前进度": r.get("当前状态"),
            })
        timeline.sort(key=lambda x: str(x.get("开始日期", "")) or "9999", reverse=True)
        return timeline

    def domain_snapshot(self) -> dict[str, Any]:
        rows = store.rows(self.MODULE)
        by_status = {
            status: sum(1 for row in rows if row.get("status") == status)
            for status in self.STATUS_ORDER
        }
        # 关联古籍信息
        book_rows = store.rows("book")
        book_map = {str(b.get("馆藏编号", "")): b for b in book_rows}
        # 关联纸页检测
        paper_rows = store.rows("paper_test")
        paper_by_book = {}
        for p in paper_rows:
            bid = str(p.get("古籍编号", ""))
            paper_by_book[bid] = paper_by_book.get(bid, 0) + 1

        related_books = set()
        for r in rows:
            bid = str(r.get("古籍编号", ""))
            if bid in book_map:
                related_books.add(bid)

        return {
            "module": self.MODULE, "entity": self.ENTITY,
            "artifact": f"{self.ENTITY}状态记录", "count": len(rows),
            "by_status": by_status, "abnormal": sum(1 for r in rows if r.get("abnormal")),
            "related_books": len(related_books),
            "related_paper_tests": sum(paper_by_book.values()),
            "timeline": self.job_timeline()[:10],
        }