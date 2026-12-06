<template>
  <section class="recon-panel" data-testid="restore-reconcile-panel">
    <header class="recon-panel-head">
      <div>
        <h3>工序工时核销视图</h3>
        <p class="page-desc">
          依据工时核销底单显示每道工序的可核销 / 已核销状态、已确认核销金额与未办差额；
          撤回工序不影响撤回前已受理收据继续核销，已核销账目保留。
        </p>
      </div>
      <div class="panel-head-actions">
        <button class="btn" type="button" data-testid="refresh-restore-work" @click="reload">刷新</button>
        <button class="btn primary" type="button" data-testid="open-create-process" @click="openCreate">登记工序工时</button>
      </div>
    </header>

    <div v-if="notice" class="recon-notice" role="status" data-testid="restore-notice">{{ notice }}</div>
    <p v-if="error" class="error-text recon-error" role="alert" data-testid="restore-error">{{ error }}</p>

    <div class="basis-strip" data-testid="withdraw-basis-strip">
      <strong>撤回办理依据：</strong>{{ withdrawBasis }}
    </div>

    <div class="table-scroll">
      <table class="data-table">
        <thead>
          <tr>
            <th>工序编号</th>
            <th>古籍</th>
            <th>工序名称</th>
            <th>实际工时</th>
            <th>核定金额</th>
            <th>工序状态</th>
            <th>核销状态</th>
            <th>已核销金额</th>
            <th>未办差额</th>
            <th>回执 / 收据</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="proc in processes" :key="proc.code" :data-testid="`work-row-${proc.code}`" :data-status="proc.工序状态">
            <td>{{ proc.工序编号 }}</td>
            <td>{{ proc.古籍编号 }}<small v-if="proc.book_title"> · {{ proc.book_title }}</small></td>
            <td>{{ proc.工序名称 }}<small v-if="proc.经办人"> · {{ proc.经办人 }}</small></td>
            <td>{{ proc.实际工时 }}</td>
            <td>{{ moneyText(proc.核定金额) }}</td>
            <td>
              <span class="badge" :class="proc.工序状态 === '已撤回' ? 'badge-danger' : 'badge-ok'">
                {{ proc.工序状态 }}
              </span>
              <small v-if="proc.撤回时间" class="voucher-no">{{ proc.撤回时间 }}</small>
            </td>
            <td><span class="badge" :class="badgeClass(proc.核销状态)">{{ proc.核销状态 }}</span></td>
            <td>{{ moneyText(proc.已核销金额) }}</td>
            <td :class="{ 'gap-value': proc.未办差额 > 0 }">{{ moneyText(proc.未办差额) }}</td>
            <td>
              <template v-if="proc.核销回执">
                <span class="voucher-no">{{ proc.核销回执.voucher_no }}</span><br />
                <small>{{ proc.核销回执.receipt_no }} · {{ proc.核销回执.created_at }}</small>
              </template>
              <template v-else-if="proc.收据记录.length">
                <span v-for="r in proc.收据记录" :key="r.id" class="voucher-no">{{ r.receipt_no }}（{{ r.status }}）</span>
              </template>
              <span v-else>—</span>
            </td>
            <td class="row-actions">
              <button class="link" type="button" :data-testid="`work-detail-${proc.code}`" @click="openDetail(proc.code)">核销详情</button>
              <template v-if="proc.工序状态 === '已确认' && proc.核销状态 !== '已核销'">
                <button
                  v-if="confirmCode !== proc.code"
                  class="link danger-link"
                  type="button"
                  :data-testid="`withdraw-process-${proc.code}`"
                  @click="confirmCode = proc.code"
                >撤回工序</button>
                <template v-else>
                  <button class="link danger-link" type="button" :data-testid="`confirm-withdraw-${proc.code}`" @click="doWithdraw(proc.code)">确认撤回？</button>
                  <button class="link" type="button" @click="confirmCode = null">取消</button>
                </template>
              </template>
            </td>
          </tr>
          <tr v-if="!processes.length">
            <td colspan="11" class="empty-state">暂无工序工时记录，可先登记实际完成的工序工时</td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- 登记工序工时 -->
    <div v-if="showCreate" class="modal-backdrop" data-testid="create-process-modal" @click.self="showCreate = false">
      <form class="modal" @submit.prevent="submitCreate">
        <h3>登记工序工时完成记录</h3>
        <div class="create-grid">
          <label class="create-field"><span>工序编号 *</span><input v-model="form.code" data-testid="create-process-code" placeholder="GX-BK0001-03" /></label>
          <label class="create-field"><span>古籍馆藏编号 *</span><input v-model="form.book_no" data-testid="create-process-book" placeholder="BK-0001" /></label>
          <label class="create-field"><span>工序名称 *</span><input v-model="form.name" data-testid="create-process-name" placeholder="丙工序" /></label>
          <label class="create-field"><span>关联修复单 id</span><input v-model="form.restore_id" data-testid="create-process-restore" placeholder="可留空" /></label>
          <label class="create-field"><span>实际工时</span><input v-model="form.actual_hours" inputmode="decimal" data-testid="create-process-hours" placeholder="20" /></label>
          <label class="create-field"><span>工时单价(元/工时)</span><input v-model="form.hour_rate" inputmode="decimal" data-testid="create-process-rate" placeholder="5" /></label>
          <label class="create-field"><span>核定金额(元)</span><input v-model="form.amount" inputmode="decimal" data-testid="create-process-amount" placeholder="100" /></label>
          <label class="create-field"><span>经办人</span><input v-model="form.handler" data-testid="create-process-handler" placeholder="张师傅" /></label>
        </div>
        <p class="page-desc">工序须为「已确认」且实际工时大于 0，才会进入项目工时核销底单候选范围。</p>
        <div class="page-actions">
          <button class="btn" type="button" @click="showCreate = false">取消</button>
          <button class="btn primary" type="submit" data-testid="submit-create-process" :disabled="creating">{{ creating ? '提交中…' : '确认登记' }}</button>
        </div>
      </form>
    </div>

    <!-- 核销详情 -->
    <div v-if="detail" class="modal-backdrop" data-testid="process-detail-modal" @click.self="detail = null">
      <div class="modal recon-modal">
        <h3>工序核销详情 · {{ detail.process?.工序名称 }}（{{ detail.process?.工序编号 }}）</h3>
        <template v-if="detail.process">
          <div class="lookup-grid">
            <div><span>古籍编号</span><strong>{{ detail.process.古籍编号 }}</strong></div>
            <div><span>工序状态</span><strong>{{ detail.process.工序状态 }}</strong></div>
            <div><span>核销状态</span><strong>{{ detail.process.核销状态 }}</strong></div>
            <div><span>核定金额</span><strong>{{ moneyText(detail.process.核定金额) }}</strong></div>
            <div><span>已核销金额</span><strong>{{ moneyText(detail.process.已核销金额) }}</strong></div>
            <div><span>未办差额</span><strong>{{ moneyText(detail.process.未办差额) }}</strong></div>
          </div>
          <h4>收据记录</h4>
          <ul class="record-list">
            <li v-for="r in detail.process.收据记录" :key="r.id">
              {{ r.receipt_no }} · {{ moneyText(r.amount) }} · {{ r.status }} · 受理于 {{ r.accepted_at }}
            </li>
            <li v-if="!detail.process.收据记录.length" class="empty-state">暂无收据记录</li>
          </ul>
          <h4>核销回执</h4>
          <ul class="record-list">
            <li v-for="w in detail.process.核销记录" :key="w.id">
              {{ w.voucher_no }} · 收据 {{ w.receipt_no }} · {{ moneyText(w.amount) }} · 核销于 {{ w.created_at }} · 核销后项目余额 {{ moneyText(w.project_remaining) }}
            </li>
            <li v-if="!detail.process.核销记录.length" class="empty-state">暂无核销回执</li>
          </ul>
          <div v-if="detail.process.工序状态 === '已撤回'" class="basis-box">
            <strong>撤回办理依据：</strong>{{ withdrawBasis }}
          </div>
        </template>
        <div class="modal-foot">
          <button class="btn primary" type="button" data-testid="close-process-detail" @click="detail = null">关闭</button>
        </div>
      </div>
    </div>
  </section>
</template>

<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'

import {
  actProcess,
  createProcess,
  fetchPolicy,
  getProcess,
  listProcesses,
  moneyText,
  type WorkProcess,
} from '@/api/reconcile'

const processes = ref<WorkProcess[]>([])
const error = ref('')
const notice = ref('')
const confirmCode = ref<string | null>(null)
const showCreate = ref(false)
const creating = ref(false)
const detail = ref<{ process: WorkProcess | null } | null>(null)
const withdrawBasis = ref('')

const form = reactive({
  code: '', book_no: 'BK-0001', name: '', restore_id: '',
  actual_hours: '', hour_rate: '5', amount: '', handler: '',
})

function badgeClass(status: string): string {
  if (status === '已核销') return 'badge-ok'
  if (status === '已受理待确认') return 'badge-warn'
  if (status === '已撤回') return 'badge-danger'
  return 'badge-muted'
}

async function reload() {
  error.value = ''
  try {
    const data = await listProcesses({ size: 500 })
    processes.value = data.items
  } catch (e) {
    error.value = e instanceof Error ? e.message : '工序工时数据加载失败'
  }
}

function openCreate() {
  form.code = ''
  form.book_no = 'BK-0001'
  form.name = ''
  form.restore_id = ''
  form.actual_hours = ''
  form.hour_rate = '5'
  form.amount = ''
  form.handler = ''
  showCreate.value = true
}

async function submitCreate() {
  creating.value = true
  error.value = ''
  try {
    const values: Record<string, unknown> = {
      code: form.code.trim(),
      book_no: form.book_no.trim(),
      name: form.name.trim(),
      actual_hours: form.actual_hours ? Number(form.actual_hours) : 0,
      hour_rate: form.hour_rate ? Number(form.hour_rate) : 0,
      amount: form.amount ? Number(form.amount) : undefined,
      handler: form.handler.trim(),
    }
    if (form.restore_id.trim()) values.restore_id = Number(form.restore_id.trim())
    const res = await createProcess(values)
    if (!res.ok) {
      error.value = res.message || '工序登记失败'
      return
    }
    showCreate.value = false
    notice.value = res.message || '工序工时已登记'
    await reload()
  } catch (e) {
    error.value = e instanceof Error ? e.message : '工序登记失败'
  } finally {
    creating.value = false
  }
}

async function doWithdraw(code: string) {
  error.value = ''
  notice.value = ''
  try {
    const res = await actProcess(code, '撤回工序', '修复工序页办理撤回')
    if (!res.ok) {
      error.value = res.message || '撤回失败'
      return
    }
    notice.value = res.message || '工序已撤回'
    confirmCode.value = null
    await reload()
  } catch (e) {
    error.value = e instanceof Error ? e.message : '撤回失败'
  }
}

async function openDetail(code: string) {
  error.value = ''
  try {
    const res = await getProcess(code)
    detail.value = { process: res.process ?? null }
  } catch (e) {
    error.value = e instanceof Error ? e.message : '详情读取失败'
  }
}

onMounted(async () => {
  await reload()
  try {
    const policy = await fetchPolicy()
    const rule = policy.rules.find((r) => r.code === 'WITHDRAW_ACCEPTED')
    if (rule) withdrawBasis.value = rule.rule
  } catch {
    withdrawBasis.value = '撤回前已受理的原收据可凭原编号继续核销；已核销费用不因撤回丢账。'
  }
})
</script>
