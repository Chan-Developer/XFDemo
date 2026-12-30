<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { Activity, Link2, RefreshCw } from 'lucide-vue-next'
import { fetchInspectionStatus } from '@/api'

const emit = defineEmits(['blocked'])
const labels = { ready: '正常', offline: '离线', busy: '忙碌', degraded: '异常', pending: '检查中', unknown: '未连接' }
const states = ref(['pending', 'pending', 'pending'])
const checkedAt = ref('')
const shared = ref(false)
const checking = ref(false)
const notice = computed(() => {
  if (states.value.includes('unknown')) return '未获取到状态，请检查网络或重新登录'
  if (states.value.includes('offline')) return '检测暂不可用，服务恢复后可重试'
  if (states.value.includes('busy')) return '心跳响应较慢，正在复查'
  if (states.value.includes('degraded')) return '最近一次调用异常，可重试'
  return ''
})
let timer
let controller

function stop() {
  window.clearTimeout(timer)
  controller?.abort()
  controller = null
  checking.value = false
}

async function refresh() {
  if (document.hidden || checking.value) return
  window.clearTimeout(timer)
  const request = new AbortController()
  controller = request
  checking.value = true
  try {
    const payload = await fetchInspectionStatus(request.signal)
    if (controller !== request) return
    const next = [1, 2, 3].map(id => payload.models.find(model => model.id === id)?.state)
    if (!next.every(value => ['ready', 'offline', 'busy', 'degraded'].includes(value))) throw new Error('invalid status')
    states.value = next
    shared.value = payload.shared === true
    checkedAt.value = new Date(payload.checkedAt).toLocaleTimeString('zh-CN', { hour12: false })
    emit('blocked', next.includes('offline'))
  } catch {
    if (controller !== request) return
    states.value = ['unknown', 'unknown', 'unknown']
    checkedAt.value = ''
    shared.value = false
    // 网络瞬断时保留原图，实际提交仍由后端重新预检。
    emit('blocked', false)
  } finally {
    if (controller === request) {
      checking.value = false
      controller = null
      timer = window.setTimeout(refresh, 15000)
    }
  }
}

function onVisibility() {
  if (document.hidden) stop()
  else refresh()
}

onMounted(() => {
  document.addEventListener('visibilitychange', onVisibility)
  refresh()
})
onBeforeUnmount(() => {
  document.removeEventListener('visibilitychange', onVisibility)
  stop()
})
defineExpose({ refresh })
</script>

<template>
  <section class="pulse" aria-label="模型状态">
    <div class="pulse__line">
      <Activity :size="18" :stroke-width="2" aria-hidden="true" />
      <ul aria-live="polite">
        <li v-for="(state, i) in states" :key="i" :class="state">
          <span>模型 {{ i + 1 }}</span>
          <strong><i aria-hidden="true"></i>{{ labels[state] }}</strong>
        </li>
      </ul>
      <button type="button" title="刷新模型状态" aria-label="刷新模型状态" :disabled="checking" @click="refresh">
        <RefreshCw :size="15" :class="{ spinning: checking }" aria-hidden="true" />
      </button>
    </div>
    <div class="pulse__meta">
      <span v-if="notice" role="status" class="notice">{{ notice }}</span>
      <span v-else-if="shared"><Link2 :size="14" aria-hidden="true" />模型 2、3 共用服务</span>
      <time v-if="checkedAt">{{ checkedAt }} 更新</time>
      <span v-else-if="checking">正在检查状态</span>
    </div>
  </section>
</template>

<style scoped>
.pulse { color: var(--text-secondary); font-size: 13px; }
.pulse__line, ul, li, strong, button, .pulse__meta, .pulse__meta span {
  display: flex;
  align-items: center;
}
.pulse__line { gap: 14px; }
.pulse__line > svg { color: var(--color-primary); flex: none; }
ul { list-style: none; margin: 0; padding: 0; flex: 1; }
li { gap: 9px; padding: 0 16px; font-weight: 500; color: var(--text-primary); white-space: nowrap; }
li:first-child { padding-left: 0; }
li:last-child { padding-right: 0; }
li + li { border-left: 1px solid #d9dddf; }
strong { gap: 6px; font-size: 12px; font-weight: 500; color: #657078; min-width: 49px; }
.ready strong { color: #14704c; }
.offline strong { color: #bd2926; }
.degraded strong, .busy strong, .notice { color: #9d5209; }
i { width: 7px; height: 7px; border-radius: 50%; background: currentColor; }
.ready i { background: #19a66b; box-shadow: 0 0 0 3px #19a66b17; }
button { width: 32px; height: 32px; flex: none; border: 0; border-radius: 50%; background: transparent; color: inherit; justify-content: center; cursor: pointer; }
button:hover { background: #00000009; color: var(--text-primary); }
button:focus-visible { outline: 2px solid var(--color-primary); }
.pulse__meta { font-size: 12px; min-height: 20px; gap: 6px 14px; flex-wrap: wrap; justify-content: flex-end; padding-right: 8px; }
.pulse__meta span { gap: 5px; }
time { font-variant-numeric: tabular-nums; white-space: nowrap; }
@media (prefers-reduced-motion: no-preference) {
  .spinning { animation: spin 1s linear infinite; }
}
@keyframes spin { to { transform: rotate(360deg); } }
@media (max-width: 800px) {
  .pulse { width: 100%; }
  .pulse__line { gap: 7px; }
  ul { display: grid; grid-template-columns: repeat(3, 1fr); }
  li { padding: 0 6px; justify-content: center; gap: 6px; }
  .pulse__meta { padding: 4px 0 0; justify-content: space-between; }
}
@media (max-width: 450px) {
  .pulse__line > svg { display: none; }
  li { flex-direction: column; gap: 2px; }
  strong { justify-content: center; }
}
</style>
