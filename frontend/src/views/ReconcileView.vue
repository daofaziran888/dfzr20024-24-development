<template>
  <section class="page" data-testid="reconcile-page">
    <header class="page-head">
      <div>
        <h2>工时核销底单</h2>
        <p class="page-desc">
          经费项目按古籍范围导出工时核销底单，回填原收据编号与实际金额办理核销；
          修复工序的可核销与已核销工作在此与修复工序页同源展示。
        </p>
      </div>
    </header>
    <GrantReconcilePanel />
    <RestoreReconcilePanel />
  </section>
</template>

<script setup lang="ts">
import GrantReconcilePanel from '@/components/GrantReconcilePanel.vue'
import RestoreReconcilePanel from '@/components/RestoreReconcilePanel.vue'
</script>
