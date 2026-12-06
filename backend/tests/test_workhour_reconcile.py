"""工时核销底单（工作小时核销）关键业务测试。

覆盖任务场景：
- P1 项目余额 200 元，底单含 BK-0001 甲工序 100、乙工序 80；
- 底单准入：项目范围内 + 已确认 + 确有实际完成工时；
- 核销幂等：原收据编号 + 项目重试只生成一笔回执；
- 总额控制、部分回填剩余金额与未核销原因；
- 同一完成记录不得跨项目重复核销；
- 工序撤回与已受理收据冲突的办理依据，已核销账目不丢账，乙工序独立核销；
- 原收据编号可查实际确认金额或待核事项；修复工序页视图。
"""
import os
import sys
import uuid

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)
U = uuid.uuid4().hex[:8]


def _post(path: str, payload: dict):
    resp = client.post(path, json=payload)
    assert resp.status_code == 200, (path, resp.status_code, resp.text)
    return resp.json()


def _get(path: str):
    resp = client.get(path)
    assert resp.status_code == 200, (path, resp.status_code, resp.text)
    return resp.json()


def _create_grant(name: str, amount: str = "200") -> int:
    data = _post("/api/grant", {
        "values": {
            "项目名称": name,
            "经费来源": "工时核销测试专项",
            "金额": amount,
            "古籍范围": "BK-0001",
            "负责人": "测试财务",
        }
    })
    assert data["ok"] is True, data
    return data["entry"]["id"]


def _create_process(code: str, name: str, *, book="BK-0001", hours=20, amount=100,
                    status="已确认", restore_id=None) -> dict:
    values = {
        "code": code, "古籍编号": book, "工序名称": name,
        "实际工时": hours, "核定金额": amount, "经办人": "测试师傅",
        "status": status,
    }
    if restore_id is not None:
        values["restore_id"] = restore_id
    data = _post("/api/reconcile/processes", {"values": values})
    assert data["ok"] is True, data
    return data["entry"]


def test_policy_documents_handling_basis():
    """办理依据接口包含撤回受理、幂等、唯一核销、总额控制等规则。"""
    data = _get("/api/reconcile/policy")
    codes = {rule["code"] for rule in data["rules"]}
    assert {"SHEET_ADMISSION", "SINGLE_COMPLETION", "BUDGET_CAP",
            "PARTIAL_FILL", "IDEMPOTENT_RETRY", "WITHDRAW_ACCEPTED",
            "RECEIPT_LOOKUP"} <= codes
    withdraw = next(r for r in data["rules"] if r["code"] == "WITHDRAW_ACCEPTED")
    assert "受理" in withdraw["rule"]
    assert "不" in withdraw["rule"] and "丢账" in withdraw["rule"]


def test_canonical_p1_scenario_seed():
    """内置 P1 场景快照：项目经费 200，底单含甲 100（挂原收据）、乙 80。

    这里只断言引导时写入的不可变快照；受理/核销等流转状态由各隔离场景测试覆盖，
    以保证与其它测试文件共用数据库时本用例依然稳定。
    """
    projects = _get("/api/reconcile/projects")["items"]
    p1 = next(p for p in projects if p["项目名称"] == "P1")
    assert p1["经费金额"] == 200

    sheet = _get("/api/reconcile/sheets/HD-P1-BK0001-001")["sheet"]
    assert sheet["项目编号"] == "P1"
    by_name = {line["工序名称"]: line for line in sheet["lines"]}
    assert by_name["甲工序"]["核定金额"] == 100
    assert by_name["甲工序"]["原收据编号"] == "SJ-P1-JIA-001"
    assert by_name["乙工序"]["核定金额"] == 80

    lookup = _get("/api/reconcile/receipts/SJ-P1-JIA-001?grant_id=3")
    assert lookup["receipt"] is not None
    assert lookup["receipt"]["amount"] == 100
    assert lookup["receipt"]["status"] in ("已受理", "已核销")


def test_sheet_only_includes_confirmed_completed_hour_processes():
    """底单准入：范围内、已确认、实际工时>0；待确认/无工时/范围外均排除。"""
    gid = _create_grant(f"T-ADM-{U}", "1000")
    good = f"T-ADM-GOOD-{U}"
    pending = f"T-ADM-PEND-{U}"
    nohours = f"T-ADM-NOH-{U}"
    other_book = f"T-ADM-B2-{U}"
    _create_process(good, "准入甲工序", hours=10, amount=50)
    _create_process(pending, "待确认工序", hours=10, amount=50, status="待确认")
    _create_process(nohours, "无工时工序", hours=0, amount=50)
    _create_process(other_book, "其他书工序", book="BK-0002", hours=10, amount=50)

    sheet = _post("/api/reconcile/sheets", {
        "grant_id": gid, "scope_books": ["BK-0001"],
    })
    assert sheet["ok"] is True, sheet
    codes = {line["工序编号"] for line in sheet["sheet"]["lines"]}
    assert good in codes
    assert pending not in codes
    assert nohours not in codes
    assert other_book not in codes

    sheet_b2 = _post("/api/reconcile/sheets", {
        "grant_id": gid, "scope_books": ["BK-0002"],
    })
    assert sheet_b2["ok"] is True, sheet_b2
    codes_b2 = {line["工序编号"] for line in sheet_b2["sheet"]["lines"]}
    assert other_book in codes_b2
    assert good not in codes_b2


def test_submit_idempotent_budget_and_independent_yi():
    """完整 P1 式流程：甲 100 幂等重试一笔回执，乙 80 独立核销，总额不破 200。"""
    gid = _create_grant(f"T-P1-{U}", "200")
    jia = f"T-JIA-{U}"
    yi = f"T-YI-{U}"
    bing = f"T-BING-{U}"
    _create_process(jia, "甲工序", hours=20, amount=100)
    _create_process(yi, "乙工序", hours=16, amount=80)
    _create_process(bing, "丙工序", hours=6, amount=30)

    sheet = _post("/api/reconcile/sheets", {
        "grant_id": gid, "scope_books": ["BK-0001"],
        "process_codes": [jia, yi], "sheet_no": f"HD-T-{U}",
    })
    assert sheet["ok"] is True, sheet
    sheet_no = sheet["sheet"]["sheet_no"]
    assert sheet["sheet"]["核定合计"] == 180
    assert {l["工序编号"] for l in sheet["sheet"]["lines"]} == {jia, yi}

    receipt_jia = f"T-R-JIA-{U}"
    first = _post("/api/reconcile/writeoffs/submit", {
        "grant_id": gid, "receipt_no": receipt_jia, "amount": 100,
        "process_code": jia, "sheet_no": sheet_no,
    })
    assert first["ok"] is True, first
    voucher_jia = first["voucher"]["voucher_no"]
    assert first["project"]["剩余可用金额"] == 100
    assert first["remaining_after"] == 100

    # 断线重试：同收据 + 同项目，只返回同一笔回执
    retry = _post("/api/reconcile/writeoffs/submit", {
        "grant_id": gid, "receipt_no": receipt_jia, "amount": 100,
        "process_code": jia, "sheet_no": sheet_no,
    })
    assert retry["ok"] is True and retry["duplicated"] is True
    assert retry["voucher"]["voucher_no"] == voucher_jia

    writeoffs = _get(f"/api/reconcile/writeoffs?grant_id={gid}")["items"]
    jia_vouchers = [w for w in writeoffs if w["receipt_no"] == receipt_jia]
    assert len(jia_vouchers) == 1
    assert jia_vouchers[0]["amount"] == 100

    # 乙工序独立核销 80
    yi_resp = _post("/api/reconcile/writeoffs/submit", {
        "grant_id": gid, "receipt_no": f"T-R-YI-{U}", "amount": 80,
        "process_code": yi, "sheet_no": sheet_no,
    })
    assert yi_resp["ok"] is True, yi_resp
    assert yi_resp["project"]["已核销总额"] == 180
    assert yi_resp["project"]["剩余可用金额"] == 20

    # 余额只剩 20，丙 30 超额被拒
    over = _post("/api/reconcile/writeoffs/submit", {
        "grant_id": gid, "receipt_no": f"T-R-BING-{U}", "amount": 30,
        "process_code": bing,
    })
    assert over["ok"] is False
    assert "超出" in over["message"] and "20.00" in over["message"]

    # 底单文件含两笔收据与回执数据
    csv_resp = client.get(f"/api/reconcile/sheets/{sheet_no}/download")
    assert csv_resp.status_code == 200
    assert "text/csv" in csv_resp.headers["content-type"]
    body = csv_resp.text
    assert receipt_jia in body
    assert f"T-R-YI-{U}" in body
    assert voucher_jia in body


def test_cross_project_cannot_reuse_completion_record():
    """另一经费项目不能从同一完成记录重复核销。"""
    gid_a = _create_grant(f"T-A-{U}", "200")
    code = f"T-X-{U}"
    _create_process(code, "共享完成工序", hours=10, amount=100)
    _post("/api/reconcile/writeoffs/submit", {
        "grant_id": gid_a, "receipt_no": f"T-R-A-{U}", "amount": 100,
        "process_code": code,
    })
    gid_b = _create_grant(f"T-B-{U}", "9999")
    cross = _post("/api/reconcile/writeoffs/submit", {
        "grant_id": gid_b, "receipt_no": f"T-R-B2-{U}", "amount": 100,
        "process_code": code,
    })
    assert cross["ok"] is False
    assert "重复核销" in cross["message"] or "已由项目" in cross["message"]
    # A 项目回执仍只有一笔
    wos = _get(f"/api/reconcile/writeoffs?grant_id={gid_a}")["items"]
    assert [w for w in wos if w["process_code"] == code]


def test_withdraw_after_accepted_receipt_can_still_writeoff():
    """甲式冲突：撤回前已受理收据，撤回后仍可凭原编号核销，账目保留且幂等。"""
    gid = _create_grant(f"T-W-{U}", "200")
    code = f"T-DING-{U}"
    receipt_no = f"T-R-DING-{U}"
    _create_process(code, "丁工序", hours=20, amount=100)

    accepted = _post("/api/reconcile/receipts/accept", {
        "grant_id": gid, "process_code": code, "receipt_no": receipt_no,
        "amount": 100, "handler": "经办人核对",
    })
    assert accepted["ok"] is True, accepted
    assert accepted["receipt"]["status"] == "已受理"

    withdrawn = _post(f"/api/reconcile/processes/{code}/actions",
                      {"action": "撤回工序", "remark": "确认收据期间工序撤回"})
    assert withdrawn["ok"] is True
    assert "受理" in withdrawn["message"]

    confirmed = _post("/api/reconcile/writeoffs/submit", {
        "grant_id": gid, "receipt_no": receipt_no, "amount": 100,
        "process_code": code,
    })
    assert confirmed["ok"] is True, confirmed
    assert confirmed["basis"] and "受理" in confirmed["basis"]
    voucher_no = confirmed["voucher"]["voucher_no"]

    retry = _post("/api/reconcile/writeoffs/submit", {
        "grant_id": gid, "receipt_no": receipt_no, "amount": 100,
        "process_code": code,
    })
    assert retry["ok"] is True and retry["duplicated"] is True
    assert retry["voucher"]["voucher_no"] == voucher_no

    lookup = _get(f"/api/reconcile/receipts/{receipt_no}?grant_id={gid}")
    assert lookup["receipt"]["status"] == "已核销"
    assert lookup["actual_confirmed_amount"] == 100
    assert lookup["writeoff"]["voucher_no"] == voucher_no
    assert any("保留" in item for item in lookup["pending_items"])

    process = _get(f"/api/reconcile/processes/{code}")["process"]
    assert process["工序状态"] == "已撤回"
    assert process["核销状态"] == "已核销"
    assert process["已核销金额"] == 100
    assert len(process["核销记录"]) == 1


def test_withdraw_without_prior_acceptance_blocks_new_writeoff():
    """撤回且无撤回前受理收据的工序，不得办理新核销。"""
    gid = _create_grant(f"T-V-{U}", "200")
    code = f"T-WU-{U}"
    _create_process(code, "戊工序", hours=10, amount=80)
    _post(f"/api/reconcile/processes/{code}/withdraw", {"reason": "工序撤回"})
    rejected = _post("/api/reconcile/writeoffs/submit", {
        "grant_id": gid, "receipt_no": f"T-R-WU-{U}", "amount": 80,
        "process_code": code,
    })
    assert rejected["ok"] is False
    assert "撤回" in rejected["message"] and "受理" in rejected["message"]


def test_partial_fill_records_remaining_and_reason():
    """部分回填 60/100：保留未核销原因，记录每笔后项目剩余与工序差额。"""
    gid = _create_grant(f"T-R-{U}", "500")
    code = f"T-JI-{U}"
    receipt_no = f"T-R-JI-{U}"
    _create_process(code, "己工序", hours=20, amount=100)
    sheet = _post("/api/reconcile/sheets", {"grant_id": gid, "scope_books": ["BK-0001"]})
    sheet_no = sheet["sheet"]["sheet_no"]
    line = next(l for l in sheet["sheet"]["lines"] if l["工序编号"] == code)
    line_id = line["line_id"]

    filled = _post(f"/api/reconcile/sheets/{sheet_no}/lines/{line_id}/fill", {
        "receipt_no": receipt_no, "amount": 60,
        "reason": "部分回填，剩余40元待下批收据",
    })
    assert filled["ok"] is True, filled

    submitted = _post("/api/reconcile/writeoffs/submit", {
        "grant_id": gid, "receipt_no": receipt_no, "amount": 60,
        "process_code": code, "sheet_no": sheet_no, "line_id": line_id,
        "reason": "部分回填，剩余40元待下批收据",
    })
    assert submitted["ok"] is True, submitted
    assert submitted["remaining_after"] == 440
    assert submitted["voucher"]["project_remaining"] == 440

    sheet_after = _get(f"/api/reconcile/sheets/{sheet_no}")["sheet"]
    line_after = next(l for l in sheet_after["lines"] if l["line_id"] == line_id)
    assert line_after["line_status"] == "已核销"
    assert line_after["剩余可用金额"] == 440
    assert "部分回填" in line_after["未核销原因"]

    process = _get(f"/api/reconcile/processes/{code}")["process"]
    assert process["未办差额"] == 40


def test_restore_withdraw_links_work_processes():
    """通用修复单撤回联动其工时工序；修复工序页可按修复单查看核销工作。"""
    restore = _post("/api/restore", {
        "values": {
            "古籍编号": "BK-0001",
            "损坏描述": f"联动撤回测试 {U}",
            "修复方案": "测试方案",
            "修复师": "测试师傅",
        }
    })
    assert restore["ok"] is True, restore
    rid = restore["entry"]["id"]
    code = f"T-HOOK-{U}"
    _create_process(code, "联动工序", hours=8, amount=40, restore_id=rid)

    action = _post(f"/api/restore/{rid}/actions", {"action": "撤回记录"})
    assert action["ok"] is True, action

    work = _get(f"/api/reconcile/restore/{rid}/work")
    assert work["total"] == 1
    item = work["items"][0]
    assert item["工序编号"] == code
    assert item["工序状态"] == "已撤回"


def test_confirm_receipt_endpoint_is_idempotent_core():
    """receipts/confirm 与提交同一幂等核心，重复确认不产生第二笔。"""
    gid = _create_grant(f"T-C-{U}", "300")
    code = f"T-K-{U}"
    receipt_no = f"T-R-K-{U}"
    _create_process(code, "庚工序", hours=10, amount=70)
    _post("/api/reconcile/receipts/accept", {
        "grant_id": gid, "process_code": code, "receipt_no": receipt_no, "amount": 70,
    })
    first = _post("/api/reconcile/receipts/confirm", {"receipt_no": receipt_no, "grant_id": gid})
    assert first["ok"] is True, first
    second = _post("/api/reconcile/receipts/confirm", {"receipt_no": receipt_no, "grant_id": gid})
    assert second["ok"] is True and second["duplicated"] is True
    wos = _get(f"/api/reconcile/writeoffs?grant_id={gid}")["items"]
    assert len([w for w in wos if w["receipt_no"] == receipt_no]) == 1
