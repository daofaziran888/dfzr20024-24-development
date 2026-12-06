<template>
  <div class="app-shell">
    <aside class="app-side">
      <h1 class="app-title">古籍数字化修复管理平台</h1>
      <nav class="nav-list">
        <RouterLink v-for="item in navItems" :key="item.path" :to="item.path" class="nav-item">
          {{ item.label }}
        </RouterLink>
      </nav>
    </aside>
    <main class="app-main">
      <header class="app-head">
        <span class="head-desc">图书馆登记古籍、管理修复工序与扫描批次，追踪每册从入库到数字化的全流程。</span>
      </header>
      <RouterView :key="$route.path" />
    </main>
  </div>
</template>

<script setup lang="ts">
const navItems = [{ label: "运营概览", path: "/" }, { label: "古籍登记", path: "/book" }, { label: "修复工序", path: "/restore" }, { label: "纸页检测", path: "/paper_test" }, { label: "扫描批次", path: "/scan_batch" }, { label: "版本比对", path: "/version_diff" }, { label: "库房管理", path: "/storage" }, { label: "调阅记录", path: "/lend" }, { label: "专家鉴定", path: "/expert" }, { label: "损坏报告", path: "/damage" }, { label: "数字发布", path: "/publish" }, { label: "编目扩展", path: "/catalog" }, { label: "读者反馈", path: "/feedback" }, { label: "经费项目", path: "/grant" }, { label: "工时核销底单", path: "/reconcile" }, { label: "展览策划", path: "/exhibit" }, { label: "保险登记", path: "/insurance" }, { label: "释读记录", path: "/transcript" }, { label: "温湿度监控", path: "/temp_monitor" }, { label: "缩微拍摄", path: "/microfilm" }, { label: "装帧修复", path: "/bind_repair" }, { label: "应急方案", path: "/emergency" }]
</script>
