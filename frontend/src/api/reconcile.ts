/** 工时核销底单前端接口封装：底单、工序、收据、核销回执与原编号查询。 */
import { request } from './client'

export interface ReconcileRule {
  code: string
  title: string
  rule: string
}

export interface ReconcileProject {
  id: number
  grant_id: number
  项目名称: string
  项目编号: string
  经费来源: string
  经费金额: number
  金额?: number | string
  起止时间?: string
  负责人?: string
  古籍范围: string
  进度?: string
  status?: string
  已核销总额: number
  已受理未确认金额: number
  底单数量: number
  关联工序数: number
  剩余可用金额: number
}

export interface WriteoffVoucher {
  id: number
  voucher_no: string
  idem_key: string
  receipt_no: string
  grant_id: number
  grant_name: string
  project_code: string
  process_code: string
  process_name: string
  book_no: string
  amount: number
  handler: string
  sheet_id: number | null
  line_id: number | null
  basis: string
  project_remaining: number
  created_at: string
}

export interface ReceiptRecord {
  id: number
  receipt_no: string
  grant_id: number
  grant_name: string
  project_code: string
  process_code: string
  amount: number
  handler: string
  status: string
  accepted_at: string
  confirmed_at: string
  sheet_id: number | null
  line_id: number | null
  basis: string
  idem_key: string
}

export interface SheetLine {
  id: number
  line_id: number
  line_no: number
  序号: number
  process_code: string
  工序编号: string
  book_no: string
  古籍编号: string
  process_name: string
  工序名称: string
  planned_amount: number
  核定金额: number
  actual_hours: number
  实际工时: number
  receipt_no: string | null
  原收据编号: string
  actual_amount: number | null
  实际金额: number | null
  reason: string
  未核销原因: string
  remaining_after: number | null
  剩余可用金额: number | null
  line_status: string
  明细状态: string
  经办人: string
  核销回执: WriteoffVoucher | null
  工序当前状态: string
  工序核销状态: string
  工序未办差额: number
}

export interface ReconcileSheet {
  id: number
  sheet_no: string
  底单编号: string
  grant_id: number
  grant_name: string
  项目名称: string
  project_code: string
  项目编号: string
  scope_text: string
  古籍范围: string
  scope_books: string[]
  status: string
  底单状态: string
  total_amount: number
  核定合计: number
  exported_by: string
  created_at: string
  remark?: string
  lines: SheetLine[]
  明细数: number
  已核销金额: number
}

export interface WorkProcess {
  id: number
  code: string
  工序编号: string
  book_no: string
  古籍编号: string
  book_title?: string
  restore_id: number | null
  name: string
  工序名称: string
  stage: string
  工序阶段: string
  actual_hours: number
  实际工时: number
  hour_rate: number
  工时单价: number
  amount: number
  核定金额: number
  handler: string
  经办人: string
  completed_at: string
  实际完成日期: string
  status: string
  工序状态: string
  completed: number
  withdraw_reason: string
  撤回原因: string
  withdrawn_at: string
  撤回时间: string
  核销状态: string
  可进入底单: boolean
  eligible: boolean
  已核销金额: number
  未办差额: number
  核销回执: WriteoffVoucher | null
  核销记录: WriteoffVoucher[]
  收据记录: ReceiptRecord[]
}

export type ReconResponse<T = Record<string, unknown>> = {
  ok: boolean
  message?: string
  duplicated?: boolean
} & T

export interface LookupResult {
  ok: boolean
  message?: string
  receipt: ReceiptRecord | null
  writeoff: WriteoffVoucher | null
  voucher: WriteoffVoucher | null
  process: WorkProcess | null
  actual_confirmed_amount: number
  pending_items: string[]
  basis: string
  can_confirm: boolean
}

async function getJson<T>(path: string): Promise<T> {
  const response = await request(path)
  if (!response.ok) throw new Error(`接口返回 ${response.status}`)
  return (await response.json()) as T
}

async function postJson<T>(path: string, body: Record<string, unknown>): Promise<T> {
  const response = await request(path, { method: 'POST', body: JSON.stringify(body) })
  if (!response.ok) throw new Error(`接口返回 ${response.status}`)
  return (await response.json()) as T
}

export function fetchPolicy(): Promise<{ ok: boolean; title: string; rules: ReconcileRule[] }> {
  return getJson('/api/reconcile/policy')
}

export function listProjects(): Promise<{ ok: boolean; items: ReconcileProject[]; total: number }> {
  return getJson('/api/reconcile/projects')
}

export function listProcesses(params: Record<string, string | number> = {}): Promise<{
  ok: boolean
  items: WorkProcess[]
  total: number
  page: number
  size: number
}> {
  const query = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) query.set(key, String(value))
  const suffix = query.toString() ? `?${query.toString()}` : ''
  return getJson(`/api/reconcile/processes${suffix}`)
}

export function createProcess(values: Record<string, unknown>): Promise<ReconResponse<{ entry: WorkProcess }>> {
  return postJson('/api/reconcile/processes', { values })
}

export function actProcess(code: string, action: string, remark = ''): Promise<ReconResponse<{ entry: WorkProcess }>> {
  return postJson(`/api/reconcile/processes/${encodeURIComponent(code)}/actions`, { action, remark })
}

export function getProcess(code: string): Promise<{ ok: boolean; process?: WorkProcess; message?: string }> {
  return getJson(`/api/reconcile/processes/${encodeURIComponent(code)}`)
}

export function listSheets(grantId?: number): Promise<{ ok: boolean; items: ReconcileSheet[]; total: number }> {
  return getJson(`/api/reconcile/sheets${grantId ? `?grant_id=${grantId}` : ''}`)
}

export function createSheet(body: {
  grant_id: number
  scope_books?: string[]
  process_codes?: string[]
  exported_by?: string
}): Promise<ReconResponse<{ sheet: ReconcileSheet }>> {
  return postJson('/api/reconcile/sheets', body)
}

export function getSheet(sheetNo: string): Promise<{ ok: boolean; sheet?: ReconcileSheet; message?: string }> {
  return getJson(`/api/reconcile/sheets/${encodeURIComponent(sheetNo)}`)
}

export function fillSheetLine(
  sheetNo: string,
  lineId: number,
  body: { receipt_no?: string; amount?: number | string; reason?: string },
): Promise<ReconResponse> {
  return postJson(`/api/reconcile/sheets/${encodeURIComponent(sheetNo)}/lines/${lineId}/fill`, body)
}

export function submitWriteoff(body: {
  grant_id: number
  receipt_no: string
  amount: number | string
  process_code?: string
  sheet_no?: string
  line_id?: number
  reason?: string
  handler?: string
}): Promise<ReconResponse<{ voucher: WriteoffVoucher; receipt: ReceiptRecord; project: ReconcileProject }>> {
  return postJson('/api/reconcile/writeoffs/submit', body)
}

export function acceptReceipt(body: {
  grant_id: number
  process_code: string
  receipt_no: string
  amount: number | string
  handler?: string
}): Promise<ReconResponse<{ receipt: ReceiptRecord }>> {
  return postJson('/api/reconcile/receipts/accept', body)
}

export function lookupReceipt(receiptNo: string, grantId?: number): Promise<LookupResult> {
  const query = grantId ? `?grant_id=${grantId}` : ''
  return getJson(`/api/reconcile/receipts/${encodeURIComponent(receiptNo)}${query}`)
}

export async function downloadSheetCsv(sheetNo: string): Promise<void> {
  const response = await request(`/api/reconcile/sheets/${encodeURIComponent(sheetNo)}/download`)
  if (!response.ok) throw new Error('底单文件下载失败')
  const url = URL.createObjectURL(await response.blob())
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `${sheetNo}.csv`
  document.body.appendChild(anchor)
  anchor.click()
  document.body.removeChild(anchor)
  URL.revokeObjectURL(url)
}

export function moneyText(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return '—'
  return `¥${Number(value).toFixed(2)}`
}
