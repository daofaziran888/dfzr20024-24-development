# 古籍数字化修复管理平台

图书馆登记古籍、管理修复工序与扫描批次，追踪每册从入库到数字化的全流程。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 古籍登记 | `book` | 古籍 | 书名、著者、版本年代 |
| 修复工序 | `restore` | 修复单 | 古籍编号、损坏描述、修复方案 |
| 纸页检测 | `paper_test` | 检测记录 | 古籍编号、页号、纤维成分 |
| 扫描批次 | `scan_batch` | 扫描批 | 古籍编号、扫描页数、分辨率 |
| 版本比对 | `version_diff` | 比对记录 | 古籍编号、对照版本、异文条数 |
| 库房管理 | `storage` | 库房位置 | 库房编号、架号、层号 |
| 调阅记录 | `lend` | 调阅单 | 古籍编号、调阅人、调阅目的 |
| 专家鉴定 | `expert` | 鉴定单 | 古籍编号、鉴定领域、指派专家 |
| 损坏报告 | `damage` | 损坏记录 | 古籍编号、损坏类型、发现日期 |
| 数字发布 | `publish` | 数字版本 | 古籍编号、文件大小、开放范围 |
| 编目扩展 | `catalog` | 编目条目 | 古籍编号、分类号、主题词 |
| 读者反馈 | `feedback` | 反馈记录 | 古籍编号、反馈内容、反馈人 |
| 经费项目 | `grant` | 项目档案 | 项目名称、经费来源、金额 |
| 展览策划 | `exhibit` | 展览活动 | 展览主题、展品数量、开展日期 |
| 保险登记 | `insurance` | 保险单 | 古籍编号、保险公司、保额 |
| 释读记录 | `transcript` | 释读稿 | 古籍编号、原文段落、释读结果 |
| 温湿度监控 | `temp_monitor` | 环境数据 | 库房编号、记录时间、温度 |
| 缩微拍摄 | `microfilm` | 缩微胶卷 | 古籍编号、胶卷编号、拍摄帧数 |
| 装帧修复 | `bind_repair` | 装帧记录 | 古籍编号、装帧类型、修复材料 |
| 应急方案 | `emergency` | 应急记录 | 方案名称、适用场景、演练日期 |

## 工时核销底单（经费项目 × 修复工序）

经费项目除登记金额外，新增按实际工序工时办理核销的「工时核销底单」能力，
后端领域逻辑在 `backend/app/services/reconcile.py`，独立表（`wr_process`、
`wr_sheet`、`wr_sheet_line`、`wr_receipt`、`wr_writeoff`）与模块 JSON 同库存储，
不改变既有 20 个业务模块的数量与通用资源路由。

业务流程与规则：

1. 财务在「经费项目」页（或独立的「工时核销底单」页 `/reconcile`）选择项目档案
   与古籍范围（可勾选具体工序），导出底单 CSV；底单只收录**项目范围内、状态
   已确认且实际工时大于 0** 的工序。
2. 在底单弹窗逐笔录入原收据编号与实际金额（可保存草稿或直接提交核销）；部分回填
   时保留未核销原因，并在明细与回执上记录该笔之后的项目剩余可用金额与工序未办差额。
3. 核销提交按 **「原收据编号 + 经费项目」幂等**：断线重试命中同一幂等键只返回
   同一笔回执，不重复扣款。
4. 同一工序完成记录只能由一个项目核销（跨项目重复核销被拒绝）；同一项目已确认
   核销总额不得超过项目经费，超额提交被拒绝。
5. 确认收据期间工序撤回的：**撤回前已受理的原收据仍可凭原编号继续核销**（受理在先、
   办理依据存续，依据见 `GET /api/reconcile/policy` 的 `WITHDRAW_ACCEPTED`）；
   撤回后无在先受理的新收据不予核销；已核销回执与账目不因撤回冲销或丢账；同一底单
   内其他工序（如乙工序）独立核销。
6. 可按原收据编号查询实际确认金额、回执编号、核销时间与待核事项；「修复工序」页
   新增工序工时核销视图，展示每道工序的可核销 / 已核销状态、已核销金额与未办差额，
   并支持工序撤回与详情查看。

主要接口（均返回 HTTP 200，业务失败以 `{ok:false,message}` 表达）：

| 方法与路径 | 作用 |
| --- | --- |
| `GET /api/reconcile/policy` | 工时核销办理依据（成文规则） |
| `GET /api/reconcile/projects` | 项目核销概览（经费、已核销、剩余余额） |
| `GET /api/reconcile/processes` | 工序工时记录及核销状态（可按古籍/状态过滤） |
| `POST /api/reconcile/processes` | 登记工序工时完成记录（`{values:{...}}` 或扁平） |
| `POST /api/reconcile/processes/{code}/actions` | 工序动作：`确认完成` / `撤回工序` / `恢复工序` |
| `GET /api/reconcile/restore/{restore_id}/work` | 某修复单下挂工序的核销视图 |
| `POST /api/reconcile/sheets` | 按项目+范围+可选 `process_codes` 导出底单 |
| `GET /api/reconcile/sheets` / `/{sheet_no}` | 底单列表 / 明细 |
| `GET /api/reconcile/sheets/{sheet_no}/download` | 下载底单 CSV 文件 |
| `POST /api/reconcile/sheets/{sheet_no}/lines/{line_id}/fill` | 回填收据编号、实际金额、未核销原因 |
| `POST /api/reconcile/receipts/accept` | 受理原收据（已受理、未扣款） |
| `POST /api/reconcile/writeoffs/submit` | 核销提交（幂等生成回执、扣减余额） |
| `POST /api/reconcile/receipts/confirm` | 确认已受理收据扣款（同一幂等核心） |
| `GET /api/reconcile/receipts/{receipt_no}` | 按原收据编号查明确认金额/回执/待核事项 |
| `GET /api/reconcile/writeoffs` | 核销回执列表 |

`/api/workhour/...` 与 `/api/grant/{grant_id}/reconcile/...` 提供等价别名。
示例场景由服务引导幂等写入：项目 **P1**（经费 200 元，范围 BK-0001）、
`GX-BK0001-JIA` 甲工序 100 元（原收据 `SJ-P1-JIA-001` 已受理待确认）、
`GX-BK0001-YI` 乙工序 80 元，底单 `HD-P1-BK0001-001`。

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。
