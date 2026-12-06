"""工时核销底单路由：底单导出/下载、收据回填、幂等核销、原编号查询与工序视图。

路由层只做请求解析与响应封装，业务规则全部在 ``app.services.reconcile``。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse

from app.services.reconcile import reconcile_service

router = APIRouter(prefix="/api", tags=["工时核销底单"])


async def _body(request: Request) -> dict[str, Any]:
    """兼容 ``{values: {...}}`` 与扁平 JSON 两种提交形态。"""
    try:
        raw = await request.json()
    except Exception:
        return {}
    if not isinstance(raw, dict):
        return {}
    values = raw.get("values")
    if isinstance(values, dict):
        merged = dict(values)
        merged.update({k: v for k, v in raw.items() if k != "values"})
        return merged
    return raw


def _csv_response(csv_text: str, filename: str) -> StreamingResponse:
    return StreamingResponse(
        iter([csv_text]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ---------------------------------------------------------------------------
# 办理依据
# ---------------------------------------------------------------------------

@router.get("/reconcile/policy")
def reconcile_policy() -> dict[str, Any]:
    """工时核销办理依据（撤回冲突、唯一核销、总额控制、幂等重试等成文规则）。"""
    return reconcile_service.policy()


# ---------------------------------------------------------------------------
# 经费项目核销概览
# ---------------------------------------------------------------------------

@router.get("/reconcile/projects")
def list_reconcile_projects(keyword: str | None = Query(default=None)) -> dict[str, Any]:
    return reconcile_service.list_projects(keyword=keyword)


@router.get("/reconcile/projects/{grant_id}")
def get_reconcile_project(grant_id: int) -> dict[str, Any]:
    result = reconcile_service.get_project(grant_id)
    if result is None:
        return {"ok": False, "message": f"经费项目 {grant_id} 不存在"}
    return result


# ---------------------------------------------------------------------------
# 工序工时完成记录（修复工序页的可核销 / 已核销视图）
# ---------------------------------------------------------------------------

@router.get("/reconcile/processes")
def list_work_processes(
    request: Request,
    keyword: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    size: int = Query(default=200, ge=1, le=500),
) -> dict[str, Any]:
    filters = {
        key: value.strip()
        for key, value in request.query_params.items()
        if key in ("book_no", "古籍编号", "status", "工序状态", "recon_status", "核销状态", "grant_id")
        and value.strip()
    }
    return reconcile_service.list_processes(filters=filters, keyword=keyword, page=page, size=size)


@router.post("/reconcile/processes")
async def create_work_process(request: Request) -> dict[str, Any]:
    return reconcile_service.create_process(await _body(request))


@router.get("/reconcile/processes/{code}")
def get_work_process(code: str) -> dict[str, Any]:
    result = reconcile_service.get_process(code)
    if result is None:
        return {"ok": False, "message": f"工序 {code} 不存在"}
    return result


@router.post("/reconcile/processes/{code}/actions")
async def act_work_process(code: str, request: Request) -> dict[str, Any]:
    body = await _body(request)
    action = str(body.get("action") or "").strip()
    remark = str(body.get("remark") or body.get("reason") or body.get("撤回原因") or "")
    return reconcile_service.act_process(code, action, remark)


@router.post("/reconcile/processes/{code}/withdraw")
async def withdraw_work_process(code: str, request: Request) -> dict[str, Any]:
    body = await _body(request)
    return reconcile_service.act_process(
        code, "撤回工序", str(body.get("reason") or body.get("remark") or body.get("撤回原因") or "")
    )


@router.get("/reconcile/restore/{restore_id}/work")
def restore_work(restore_id: int) -> dict[str, Any]:
    """某张修复单下挂的工时工序及其核销状态，供修复工序页展示。"""
    return reconcile_service.restore_work(restore_id)


# ---------------------------------------------------------------------------
# 工时核销底单
# ---------------------------------------------------------------------------

@router.get("/reconcile/sheets")
def list_reconcile_sheets(
    grant_id: int | None = Query(default=None),
    keyword: str | None = Query(default=None),
) -> dict[str, Any]:
    return reconcile_service.list_sheets(grant_id=grant_id, keyword=keyword)


@router.post("/reconcile/sheets")
async def create_reconcile_sheet(request: Request) -> dict[str, Any]:
    """从项目档案选定古籍范围，导出（生成）工时核销底单。"""
    return reconcile_service.create_sheet(await _body(request))


@router.post("/reconcile/sheet/export")
async def export_reconcile_sheet(request: Request) -> dict[str, Any]:
    """导出别名：生成底单并返回底单数据（文件下载走 /download）。"""
    return reconcile_service.create_sheet(await _body(request))


@router.get("/reconcile/sheets/{sheet_no}")
def get_reconcile_sheet(sheet_no: str) -> dict[str, Any]:
    sheet = reconcile_service.get_sheet(sheet_no)
    if sheet is None:
        return {"ok": False, "message": f"底单 {sheet_no} 不存在"}
    return {"ok": True, "sheet": sheet}


@router.get("/reconcile/sheets/{sheet_no}/download")
def download_reconcile_sheet(sheet_no: str) -> StreamingResponse:
    """下载底单文件（CSV，带 BOM，Excel 可直接打开）。"""
    csv_text = reconcile_service.sheet_csv(sheet_no)
    if csv_text is None:
        from fastapi import HTTPException

        raise HTTPException(status_code=404, detail=f"底单 {sheet_no} 不存在")
    return _csv_response(csv_text, f"{sheet_no}.csv")


@router.get("/reconcile/sheet/{sheet_no}/download")
def download_reconcile_sheet_alias(sheet_no: str) -> StreamingResponse:
    return download_reconcile_sheet(sheet_no)


@router.post("/reconcile/sheets/{sheet_no}/lines/{line_id}/fill")
async def fill_sheet_line(sheet_no: str, line_id: int, request: Request) -> dict[str, Any]:
    """回填某笔原收据编号、实际金额与未核销原因（保存草稿，不扣款）。"""
    return reconcile_service.fill_line(sheet_no, line_id, await _body(request))


# ---------------------------------------------------------------------------
# 收据受理与核销提交（幂等）
# ---------------------------------------------------------------------------

@router.post("/reconcile/receipts/accept")
async def accept_receipt(request: Request) -> dict[str, Any]:
    """财务受理原收据（已受理、未确认扣款）。"""
    return reconcile_service.accept_receipt(await _body(request))


@router.get("/reconcile/receipts")
def list_receipts(
    grant_id: int | None = Query(default=None),
    status: str | None = Query(default=None),
    keyword: str | None = Query(default=None),
) -> dict[str, Any]:
    return reconcile_service.list_receipts(grant_id=grant_id, status=status, keyword=keyword)


@router.get("/reconcile/receipts/{receipt_no}")
def get_receipt(receipt_no: str, grant_id: int | None = Query(default=None)) -> dict[str, Any]:
    """按原收据编号查明实际确认金额、回执与待核事项。"""
    result = reconcile_service.lookup_receipt(receipt_no, grant_id)
    if result is None:
        return {"ok": False, "message": f"未查到原收据 {receipt_no}"}
    return result


@router.get("/reconcile/lookup")
def lookup_receipt_alias(
    receipt_no: str = Query(...),
    grant_id: int | None = Query(default=None),
) -> dict[str, Any]:
    return get_receipt(receipt_no, grant_id)


@router.post("/reconcile/writeoffs/submit")
async def submit_writeoff(request: Request) -> dict[str, Any]:
    """核销提交：按原收据编号 + 项目幂等生成一笔回执并扣款。"""
    return reconcile_service.submit_writeoff(await _body(request))


@router.post("/reconcile/submit")
async def submit_writeoff_alias(request: Request) -> dict[str, Any]:
    return await submit_writeoff(request)


@router.post("/reconcile/receipts/confirm")
async def confirm_receipt(request: Request) -> dict[str, Any]:
    """确认已受理收据扣款（与核销提交同一幂等核心）。"""
    body = await _body(request)
    if "receipt_no" in body and "grant_id" not in body and "project_code" not in body:
        # 仅给收据编号时，从受理记录反查项目。
        result = reconcile_service.lookup_receipt(str(body["receipt_no"]))
        if result is not None and result.get("receipt"):
            body.setdefault("grant_id", result["receipt"].get("grant_id"))
    return reconcile_service.submit_writeoff(body)


@router.get("/reconcile/writeoffs")
def list_writeoffs(grant_id: int | None = Query(default=None)) -> dict[str, Any]:
    return reconcile_service.list_writeoffs(grant_id=grant_id)


# ---------------------------------------------------------------------------
# 经费项目路径下的快捷别名（与项目页面操作路径一致）
# ---------------------------------------------------------------------------

@router.get("/grant/{grant_id}/reconcile/sheets")
def grant_sheets(grant_id: int) -> dict[str, Any]:
    return reconcile_service.list_sheets(grant_id=grant_id)


@router.post("/grant/{grant_id}/reconcile/sheets")
async def create_grant_sheet(grant_id: int, request: Request) -> dict[str, Any]:
    body = await _body(request)
    body.setdefault("grant_id", grant_id)
    return reconcile_service.create_sheet(body)


@router.get("/grant/{grant_id}/reconcile/overview")
def grant_reconcile_overview(grant_id: int) -> dict[str, Any]:
    result = reconcile_service.get_project(grant_id)
    if result is None:
        return {"ok": False, "message": f"经费项目 {grant_id} 不存在"}
    return result


# ---------------------------------------------------------------------------
# 工时工序模块式别名（/api/workhour/...），方便按模块资源方式接入
# ---------------------------------------------------------------------------

@router.get("/workhour/processes")
def workhour_processes(
    keyword: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    size: int = Query(default=200, ge=1, le=500),
) -> dict[str, Any]:
    return reconcile_service.list_processes(keyword=keyword, page=page, size=size)


@router.post("/workhour/processes")
async def create_workhour_process(request: Request) -> dict[str, Any]:
    return reconcile_service.create_process(await _body(request))


@router.post("/workhour/processes/{code}/actions")
async def act_workhour_process(code: str, request: Request) -> dict[str, Any]:
    body = await _body(request)
    return reconcile_service.act_process(
        code, str(body.get("action") or ""), str(body.get("remark") or body.get("reason") or "")
    )


@router.get("/workhour/sheets")
def workhour_sheets() -> dict[str, Any]:
    return reconcile_service.list_sheets()


@router.post("/workhour/sheets")
async def create_workhour_sheet(request: Request) -> dict[str, Any]:
    return reconcile_service.create_sheet(await _body(request))


@router.post("/workhour/submit")
async def workhour_submit(request: Request) -> dict[str, Any]:
    return reconcile_service.submit_writeoff(await _body(request))
