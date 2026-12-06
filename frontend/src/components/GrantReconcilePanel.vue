<template>
  <section class="recon-panel" data-testid="grant-reconcile-panel">
    <header class="recon-panel-head">
      <div>
        <h3>工时核销底单</h3>
        <p class="page-desc">
          从项目档案选定古籍范围导出底单，逐笔回填原收据编号与实际金额；提交后按「原收据编号 + 项目」幂等生成回执。
        </p>
      </div>
      <button class="btn ghost" type="button" data-testid="policy-toggle" @click="policyOpen = !policyOpen">
        {{ policyOpen ? '收起办理依据' : '查看办理依据' }}
      </button>
    </header>

    <div v-if="policyOpen" class="policy-box" data-testid="policy-box">
      <article v-for="rule in rules" :key="rule.code" class="policy-item">
        <strong>{{ rule.title }}</strong>
        <p>{{ rule.rule }}</p>
      </article>
    </div>

    <div v-if="notice" class="recon-notice" role="status" data-testid="recon-notice">{{ notice }}</div>
    <p v-if="error" class="error-text recon-error" role="alert" data-testid="recon-error">{{ error }}</p>

    <form class="analysis-form recon-export-form" @submit.prevent="exportSheet">
      <label class="recon-field">
        <span>经费项目（项目档案）</span>
        <select v-model.number="selectedGrantId" data-testid="recon-grant-select" @change="onGrantChange">
          <option v-for="project in projects" :key="project.id" :value="project.id">
            {{ project.项目名称 }}（经费 {{ moneyText(project.经费金额) }}，余额 {{ moneyText(project.剩余可用金额) }}）
          </option>
        </select>
      </label>
      <label class="recon-field recon-grow">
        <span>选定古籍范围（馆藏编号，逗号分隔；留空取项目档案范围）</span>
        <input v-model="scopeInput" data-testid="scope-input" placeholder="例如：BK-0001" />
      </label>
      <button class="btn primary" type="submit" data-testid="export-sheet" :disabled="busy">
        {{ busy ? '导出中…' : '导出工时核销底单' }}
      </button>
    </form>

    <div v-if="selectedProject" class="stat-row recon-stats">
      <article class="stat-card">
        <span class="stat-label">项目经费</span>
        <strong class="stat-value">{{ moneyText(selectedProject.经费金额) }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">已确认核销</span>
        <strong class="stat-value">{{ moneyText(selectedProject.已核销总额) }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">已受理未确认</span>
        <strong class="stat-value">{{ moneyText(selectedProject.已受理未确认金额) }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">剩余可用金额</span>
        <strong class="stat-value recon-balance">{{ moneyText(selectedProject.剩余可用金额) }}</strong>
      </article>
    </div>

    <details class="pick-box" data-testid="process-picker">
      <summary>勾选底单工序（已确认且有实际工时的工序；不勾选则导出范围内全部合格工序，已选 {{ selectedCodes.length }} 道）</summary>
      <div class="pick-list">
        <label v-for="proc in eligibleProcesses" :key="proc.code" class="pick-item">
          <input
            type="checkbox"
            :value="proc.code"
            :checked="selectedCodes.includes(proc.code)"
            :disabled="proc.核销状态 === '已核销'"
            :data-testid="`pick-process-${proc.code}`"
            @change="toggleCode(proc.code, ($event.target as HTMLInputElement).checked)"
          />
          <span class="pick-code">{{ proc.工序编号 }}</span>
          <span>{{ proc.工序名称 }} · {{ proc.古籍编号 }}</span>
          <span class="pick-amount">{{ moneyText(proc.核定金额) }}（{{ proc.实际工时 }}工时）</span>
          <span class="badge" :class="badgeClass(proc.核销状态)">{{ proc.核销状态 }}</span>
        </label>
        <p v-if="!eligibleProcesses.length" class="empty-state">暂无可进入底单的工序工时记录</p>
      </div>
    </details>

    <h4 class="recon-section-title">已导出的工时核销底单</h4>
    <div class="table-scroll">
      <table class="data-table">
        <thead>
          <tr>
            <th>底单编号</th>
            <th>项目</th>
            <th>古籍范围</th>
            <th>工序数</th>
            <th>核定合计</th>
            <th>已核销</th>
            <th>状态</th>
            <th>导出时间</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="sheet in sheets" :key="sheet.sheet_no" :data-testid="`sheet-row-${sheet.sheet_no}`">
            <td>{{ sheet.底单编号 }}</td>
            <td>{{ sheet.项目名称 }}</td>
            <td>{{ sheet.古籍范围 || (sheet.scope_books || []).join('、') }}</td>
            <td>{{ sheet.明细数 }}</td>
            <td>{{ moneyText(sheet.核定合计) }}</td>
            <td>{{ moneyText(sheet.已核销金额) }}</td>
            <td><span class="badge" :class="sheetStatusClass(sheet.底单状态)">{{ sheet.底单状态 }}</span></td>
            <td>{{ sheet.created_at }}</td>
            <td class="row-actions">
              <button class="link" type="button" :data-testid="`download-sheet-${sheet.sheet_no}`" @click="downloadOne(sheet)">下载底单文件</button>
              <button class="link" type="button" :data-testid="`open-fill-${sheet.sheet_no}`" @click="openFill(sheet.底单编号)">回填 / 核销</button>
            </td>
          </tr>
          <tr v-if="!sheets.length">
            <td colspan="9" class="empty-state">暂无底单，请先选择项目与范围导出</td>
          </tr>
        </tbody>
      </table>
    </div>

    <h4 class="recon-section-title">按原收据编号查明</h4>
    <form class="analysis-form" @submit.prevent="doLookup">
      <label class="recon-field recon-grow">
        <span>原收据编号（也可输入核销回执编号）</span>
        <input v-model="lookupNo" data-testid="lookup-input" placeholder="例如：SJ-P1-JIA-001" />
      </label>
      <button class="btn" type="submit" data-testid="lookup-btn">查询实际确认金额 / 待核事项</button>
    </form>
    <div v-if="lookupResult" class="lookup-box" data-testid="lookup-result">
      <template v-if="lookupResult.receipt">
        <div class="lookup-head">
          <strong>收据 {{ lookupResult.receipt.receipt_no }}</strong>
          <span class="badge" :class="badgeClass(lookupResult.receipt.status === '已核销' ? '已核销' : '已受理待确认')">
            {{ lookupResult.receipt.status }}
          </span>
          <span>所属项目：{{ lookupResult.receipt.grant_name }}（#{{ lookupResult.receipt.grant_id }}）</span>
          <span>工序：{{ lookupResult.receipt.process_code }}</span>
        </div>
        <div class="lookup-grid">
          <div><span>收据金额</span><strong>{{ moneyText(lookupResult.receipt.amount) }}</strong></div>
          <div><span>实际确认核销金额</span><strong>{{ moneyText(lookupResult.actual_confirmed_amount) }}</strong></div>
          <div>
            <span>核销回执</span>
            <strong>{{ lookupResult.writeoff?.voucher_no ?? '尚未生成回执' }}</strong>
          </div>
          <div><span>核销时间</span><strong>{{ lookupResult.writeoff?.created_at ?? '—' }}</strong></div>
        </div>
        <ul v-if="lookupResult.pending_items.length" class="pending-list">
          <li v-for="(item, idx) in lookupResult.pending_items" :key="idx">{{ item }}</li>
        </ul>
        <div v-if="lookupResult.basis" class="basis-box">
          <strong>办理依据：</strong>{{ lookupResult.basis }}
        </div>
      </template>
    </div>

    <!-- 回填 / 核销弹窗 -->
    <div v-if="fillSheet" class="modal-backdrop" data-testid="fill-modal" @click.self="closeFill">
      <div class="modal recon-modal">
        <h3>回填收据与实际金额 · {{ fillSheet.底单编号 }}</h3>
        <p class="page-desc">
          逐笔录入各原收据编号与实际金额后提交核销；提交按「原收据编号 + 项目」幂等，断线重试不会重复扣款。
        </p>
        <div class="table-scroll">
          <table class="data-table fill-table">
            <thead>
              <tr>
                <th>工序</th><th>核定金额</th><th>原收据编号</th><th>实际金额</th>
                <th>未核销原因</th><th>状态 / 回执</th><th>操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="line in fillSheet.lines" :key="line.line_id" :data-testid="`fill-line-${line.line_id}`">
                <td>
                  {{ line.工序名称 }}<br />
                  <small>{{ line.工序编号 }} · {{ line.古籍编号 }}</small>
                </td>
                <td>{{ moneyText(line.核定金额) }}</td>
                <td>
                  <input
                    v-model="drafts[line.line_id].receipt_no"
                    class="cell-input"
                    :disabled="line.明细状态 === '已核销'"
                    :data-testid="`receipt-input-${line.line_id}`"
                    placeholder="原收据编号"
                  />
                </td>
                <td>
                  <input
                    v-model="drafts[line.line_id].amount"
                    class="cell-input narrow"
                    inputmode="decimal"
                    :disabled="line.明细状态 === '已核销'"
                    :data-testid="`amount-input-${line.line_id}`"
                    placeholder="0.00"
                  />
                </td>
                <td>
                  <input
                    v-model="drafts[line.line_id].reason"
                    class="cell-input"
                    :disabled="line.明细状态 === '已核销'"
                    :data-testid="`reason-input-${line.line_id}`"
                    placeholder="部分回填/差额原因"
                  />
                </td>
                <td>
                  <span class="badge" :class="lineBadgeClass(line.明细状态)">{{ line.明细状态 }}</span>
                  <small v-if="line.核销回执" class="voucher-no">{{ line.核销回执.voucher_no }}</small>
                  <small v-if="line.剩余可用金额 !== null" class="voucher-no">
                    核销后余额 {{ moneyText(line.剩余可用金额) }}
                  </small>
                </td>
                <td class="row-actions">
                  <template v-if="line.明细状态 !== '已核销'">
                    <button class="link" type="button" :data-testid="`save-draft-${line.line_id}`" @click="saveDraft(line)">保存回填</button>
                    <button class="link primary-link" type="button" :data-testid="`submit-line-${line.line_id}`" :disabled="lineBusy === line.line_id" @click="submitLine(line)">
                      {{ lineBusy === line.line_id ? '提交中…' : '提交核销' }}
                    </button>
                  </template>
                  <span v-else class="done-text">已核销</span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <div class="modal-foot">
          <button class="btn" type="button" data-testid="close-fill" @click="closeFill">关闭</button>
          <button class="btn primary" type="button" :disabled="submittingAll" data-testid="submit-all" @click="submitAll">
            {{ submittingAll ? '提交中…' : '逐笔提交全部待办' }}
          </button>
        </div>
      </div>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'

import {
  createSheet,
  downloadSheetCsv,
  fillSheetLine,
  fetchPolicy,
  getSheet,
  listProcesses,
  listProjects,
  listSheets,
  lookupReceipt,
  moneyText,
  submitWriteoff,
  type ReconcileRule,
  type ReconcileProject,
  type ReconcileSheet,
  type SheetLine,
  type WorkProcess,
  type LookupResult,
} from '@/api/reconcile'

type Draft = { receipt_no: string; amount: string; reason: string }

const projects = ref<ReconcileProject[]>([])
const selectedGrantId = ref<number | null>(null)
const scopeInput = ref('')
const processes = ref<WorkProcess[]>([])
const selectedCodes = ref<string[]>([])
const sheets = ref<ReconcileSheet[]>([])
const rules = ref<ReconcileRule[]>([])
const policyOpen = ref(false)

const busy = ref(false)
const lineBusy = ref<number | null>(null)
const submittingAll = ref(false)
const notice = ref('')
const error = ref('')

const fillSheet = ref<ReconcileSheet | null>(null)
const drafts = reactive<Record<number, Draft>>({})

const lookupNo = ref('')
const lookupResult = ref<LookupResult | null>(null)

const selectedProject = computed(() => projects.value.find((p) => p.id === selectedGrantId.value) ?? null)
const eligibleProcesses = computed(() => processes.value.filter((p) => p.可进入底单))

let loadToken = 0

async function reloadProjects() {
  const data = await listProjects()
  projects.value = data.items
  if (selectedGrantId.value === null && projects.value.length) {
    const p1 = projects.value.find((p) => p.项目名称 === 'P1') ?? projects.value[0]
    selectedGrantId.value = p1.id
    onGrantChange()
  }
}

async function reloadSheets() {
  const data = await listSheets(selectedGrantId.value ?? undefined)
  sheets.value = data.items
}

async function reloadProcesses() {
  const data = await listProcesses({ size: 500 })
  processes.value = data.items
}

function onGrantChange() {
  const project = selectedProject.value
  const codeMatch = project?.古籍范围?.match(/BK-\d{4}/)
  if (codeMatch) scopeInput.value = codeMatch[0]
  selectedCodes.value = []
  void reloadSheets()
}

function toggleCode(code: string, checked: boolean) {
  if (checked) {
    if (!selectedCodes.value.includes(code)) selectedCodes.value.push(code)
  } else {
    selectedCodes.value = selectedCodes.value.filter((c) => c !== code)
  }
}

function badgeClass(status: string): string {
  if (status === '已核销') return 'badge-ok'
  if (status === '已受理待确认' || status === '回填中' || status === '部分核销') return 'badge-warn'
  if (status === '已撤回') return 'badge-danger'
  return 'badge-muted'
}

function sheetStatusClass(status: string): string {
  if (status === '已完成') return 'badge-ok'
  if (status === '回填中') return 'badge-warn'
  return 'badge-muted'
}

function lineBadgeClass(status: string): string {
  if (status === '已核销') return 'badge-ok'
  if (status === '已受理') return 'badge-warn'
  if (status === '已回填') return 'badge-warn'
  return 'badge-muted'
}

function flash(message: string, isError = false) {
  if (isError) {
    error.value = message
    notice.value = ''
  } else {
    notice.value = message
    error.value = ''
  }
}

async function exportSheet() {
  error.value = ''
  notice.value = ''
  if (!selectedGrantId.value) {
    flash('请先选择经费项目', true)
    return
  }
  const scopeBooks = scopeInput.value.split(/[,，、\s]+/).map((s) => s.trim()).filter(Boolean)
  busy.value = true
  try {
    const res = await createSheet({
      grant_id: selectedGrantId.value,
      scope_books: scopeBooks.length ? scopeBooks : undefined,
      process_codes: selectedCodes.value.length ? [...selectedCodes.value] : undefined,
    })
    if (!res.ok || !res.sheet) {
      flash(res.message || '底单导出失败', true)
      return
    }
    flash(res.message || `底单 ${res.sheet.底单编号} 已导出`)
    await Promise.all([reloadProjects(), reloadSheets(), reloadProcesses()])
    try {
      await downloadSheetCsv(res.sheet.底单编号)
    } catch {
      // 文件下载被浏览器拦截时，仍可在列表中重新下载
    }
    await openFill(res.sheet.底单编号)
  } catch (e) {
    flash(e instanceof Error ? e.message : '底单导出失败', true)
  } finally {
    busy.value = false
  }
}

async function downloadOne(sheet: ReconcileSheet) {
  error.value = ''
  try {
    await downloadSheetCsv(sheet.底单编号)
  } catch (e) {
    flash(e instanceof Error ? e.message : '下载失败', true)
  }
}

function initDrafts(sheet: ReconcileSheet) {
  for (const line of sheet.lines) {
    drafts[line.line_id] = {
      receipt_no: line.原收据编号 || '',
      amount: line.实际金额 === null || line.实际金额 === undefined ? '' : String(line.实际金额),
      reason: line.未核销原因 || '',
    }
  }
}

async function openFill(sheetNo: string) {
  error.value = ''
  try {
    const res = await listSheets()
    const sheet = res.items.find((s) => s.底单编号 === sheetNo) ?? null
    if (!sheet) {
      const detail = await fetchSheetDetail(sheetNo)
      if (!detail) {
        flash('底单不存在或已被删除', true)
        return
      }
      fillSheet.value = detail
      initDrafts(detail)
      return
    }
    fillSheet.value = sheet
    initDrafts(sheet)
  } catch (e) {
    flash(e instanceof Error ? e.message : '底单读取失败', true)
  }
}

async function fetchSheetDetail(sheetNo: string): Promise<ReconcileSheet | null> {
  const res = await getSheet(sheetNo)
  return res.sheet ?? null
}

function closeFill() {
  fillSheet.value = null
}

async function refreshFillSheet() {
  if (!fillSheet.value) return
  const no = fillSheet.value.底单编号
  const detail = await fetchSheetDetail(no)
  if (detail) {
    fillSheet.value = detail
    initDrafts(detail)
  }
}

async function saveDraft(line: SheetLine) {
  const draft = drafts[line.line_id]
  try {
    const res = await fillSheetLine(fillSheet.value!.底单编号, line.line_id, {
      receipt_no: draft.receipt_no.trim(),
      amount: draft.amount ? Number(draft.amount) : undefined,
      reason: draft.reason.trim(),
    })
    if (!res.ok) {
      flash(res.message || '回填保存失败', true)
      return
    }
    flash('回填内容已保存（提交核销后才扣款）')
    await refreshFillSheet()
  } catch (e) {
    flash(e instanceof Error ? e.message : '回填保存失败', true)
  }
}

async function submitLine(line: SheetLine) {
  const draft = drafts[line.line_id]
  if (!draft.receipt_no.trim()) {
    flash(`请先录入「${line.工序名称}」的原收据编号`, true)
    return
  }
  const amount = Number(draft.amount)
  if (!draft.amount || !Number.isFinite(amount) || amount <= 0) {
    flash(`请录入「${line.工序名称}」有效的实际金额`, true)
    return
  }
  lineBusy.value = line.line_id
  try {
    const res = await submitWriteoff({
      grant_id: fillSheet.value!.grant_id,
      sheet_no: fillSheet.value!.底单编号,
      line_id: line.line_id,
      receipt_no: draft.receipt_no.trim(),
      amount,
      reason: draft.reason.trim(),
    })
    if (!res.ok) {
      flash(res.message || '核销提交失败', true)
      return
    }
    flash(res.message || '核销成功')
    await Promise.all([reloadProjects(), reloadSheets(), reloadProcesses(), refreshFillSheet()])
  } catch (e) {
    flash(e instanceof Error ? e.message : '核销提交失败', true)
  } finally {
    lineBusy.value = null
  }
}

async function submitAll() {
  if (!fillSheet.value) return
  const pending = fillSheet.value.lines.filter((l) => l.明细状态 !== '已核销')
  if (!pending.length) {
    flash('该底单所有明细均已核销')
    return
  }
  submittingAll.value = true
  let failures = 0
  for (const line of pending) {
    const draft = drafts[line.line_id]
    if (!draft?.receipt_no.trim() || !draft.amount || Number(draft.amount) <= 0) {
      failures += 1
      continue
    }
    const res = await submitWriteoff({
      grant_id: fillSheet.value.grant_id,
      sheet_no: fillSheet.value.底单编号,
      line_id: line.line_id,
      receipt_no: draft.receipt_no.trim(),
      amount: Number(draft.amount),
      reason: draft.reason.trim(),
    })
    if (!res.ok) {
      failures += 1
      error.value = res.message || '部分明细核销失败'
      break
    }
  }
  submittingAll.value = false
  await Promise.all([reloadProjects(), reloadSheets(), reloadProcesses(), refreshFillSheet()])
  if (failures === 0) flash('全部待办明细已提交核销，回执已生成')
}

async function doLookup() {
  if (!lookupNo.value.trim()) return
  error.value = ''
  lookupResult.value = null
  try {
    const result = await lookupReceipt(lookupNo.value.trim(), selectedGrantId.value ?? undefined)
    if (!result.ok && !result.receipt) {
      flash(result.message || '未查到该收据', true)
      return
    }
    lookupResult.value = result
  } catch (e) {
    flash(e instanceof Error ? e.message : '查询失败', true)
  }
}

onMounted(async () => {
  const token = ++loadToken
  try {
    const [policy] = await Promise.all([fetchPolicy(), reloadProjects(), reloadProcesses()])
    if (token !== loadToken) return
    rules.value = policy.rules
    await reloadSheets()
  } catch (e) {
    if (token === loadToken) error.value = e instanceof Error ? e.message : '工时核销数据加载失败'
  }
})
</script>
