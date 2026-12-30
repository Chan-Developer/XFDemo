<script setup>
import { computed, ref } from 'vue'
import { ChevronRight, Search } from 'lucide-vue-next'
import { counts, coverage } from './metrics'

const props = defineProps({ catalog: { type:Object, required:true } })
defineEmits(['pick'])
const filters = ['全部', '正反齐备', '单侧标签', '仅待核', '本轮未测']
const filter = ref(filters[0])
const query = ref('')
const tested = row => Object.values(row.cases).some(items => items.length)
const subset = label => props.catalog.hazards.filter(row => {
  if (label === '全部') return true
  if (label === '本轮未测') return !tested(row)
  if (label === '单侧标签') return ['缺正例', '缺反例'].includes(coverage(row))
  return coverage(row) === label
})
const visible = computed(() => {
  const q = query.value.trim().toLowerCase()
  return subset(filter.value).filter(row => /^h\d+$/.test(q) ? row.id === q
    : (row.name + props.catalog.groups[row.group].name).toLowerCase().includes(q))
})
</script>

<template>
  <section class="coverage">
    <div class="filters">
      <button v-for="key in filters" :key="key" :aria-pressed="filter === key" @click="filter=key">
        {{ key }} {{ subset(key).length }}
      </button>
      <label><Search :size="15"/><input v-model="query" type="search" placeholder="搜索异常或设施" /></label>
    </div>
    <p>
      {{ catalog.totals.images.toLocaleString() }} 张图，{{ catalog.totals.entries.toLocaleString() }} 个图项配对。
      正反例已含有方向的困难例，待核单列。{{ catalog.regression.version }} 开发回归共 {{ catalog.regression.size }} 张，覆盖 {{ catalog.regression.checks }} 项。
    </p>
    <div class="rows">
      <div class="record head">
        <span>异常检查项</span><span>总数</span><span>正例</span><span>反例</span><span><span class="prefix">其中</span>困难</span><span>待核</span>
        <span>明确 / 疑似 / 未命中</span><span/>
      </div>
      <button v-for="node in visible" :key="node.id" class="record" @click="$emit('pick',node)">
        <span><small>{{ node.id.toUpperCase() }}</small>{{ node.name }}</span><strong>{{ node.total }}</strong>
        <span v-for="(value,i) in counts(node)" :key="i" :class="{gap:i<2 && !value}">{{ value }}</span>
        <span v-if="tested(node)">{{ node.cases.direct.length }} / {{ node.cases.risk.length }} / {{ node.cases.miss.length }}</span>
        <span v-else class="muted">未测</span>
        <ChevronRight :size="14"/>
      </button>
      <p v-if="!visible.length">没有匹配的检查项</p>
    </div>
  </section>
</template>

<style scoped>
.coverage { min-height:0; display:flex; flex-direction:column; gap:10px; flex:1; overflow:auto; }
.filters, label { display:flex; align-items:center; flex-wrap:wrap; gap:6px; }
label, .filters button { background:white; padding:7px 10px; border:1px solid var(--color-gray-200); border-radius:6px; color:#52615c; font-size:13px; }
.filters button[aria-pressed=true] { color:white; background:var(--color-primary-dark); border-color:transparent; }
label { margin-left:auto; }
input { width:150px; border:0; }
p, .muted { font-size:13px; color:var(--text-secondary); }
.rows { border:1px solid var(--color-gray-200); border-radius:8px; overflow:auto; background:white; min-height:165px; }
.record { width:100%; display:grid; grid-template-columns:minmax(0,1fr) repeat(5,9%) 16% 18px; align-items:center; text-align:right;
  border-bottom:1px solid var(--color-gray-100); padding:12px 18px; font-size:13px; color:var(--text-primary); }
.record > span:first-child { display:flex; align-items:baseline; text-align:left; gap:10px; }
small { color:var(--text-secondary); font-size:12px; min-width:28px; }
.head { background:#fafbfa; position:sticky; top:0; color:var(--text-secondary); }
.gap { color:var(--color-primary-dark); }
.record svg { justify-self:end; color:var(--text-secondary); }
.record:hover:not(.head) { background:#fafbfa; }
@media(max-width:860px) {
  label { margin-left:0; flex:1; }
  label, .filters button { font-size:12px; padding:5px; }
  input { width:110px; }
  .record { grid-template-columns:minmax(0,1fr) repeat(5,10%) 23%; padding:9px; font-size:12px; }
  .record svg, small { display:none; }
}
@media(max-width:620px) {
  .record { grid-template-columns:repeat(5,1fr) 108px; text-align:center; gap:2px; }
  .record > span:first-child { grid-column:1/-1; font-weight:600; margin-bottom:4px; }
  .head > span:first-child, .head > span:last-child, .prefix { display:none; }
  .head { padding-block:5px; font-size:11px; }
  .muted, p { font-size:11px; }
}
</style>
