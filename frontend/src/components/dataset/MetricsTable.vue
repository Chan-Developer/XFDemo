<script setup>
import { computed, ref } from 'vue'
import { Search } from 'lucide-vue-next'
import { count, pct, scores } from './metrics'

const props = defineProps({ catalog: { type: Object, required: true } })
defineEmits(['pick'])
const split = ref('strict')
const level = ref('components')
const keyword = ref('')
const rows = computed(() => props.catalog[level.value].filter(row =>
  row.name.includes(keyword.value.trim()) || row.id === keyword.value.trim().toLowerCase()))
const testing = computed(() => ['strict', 'detector', 'test'].includes(split.value))
const options = [
  ['strict', '历史排重'], ['detector', '检测器排重'], ['test', '原测试'], ['train', '训练回算'], ['val', '训练验证'], ['clean', '清洗对照']
]
const columns = computed(() => testing.value
  ? [...(level.value === 'components' ? ['含该类图'] : []), '真值框', '命中', '误检', '漏检', '精确率', '召回率', 'F1']
  : ['精确率', '召回率', 'AP50', 'AP50–95'])
const fields = row => {
  const value = row[split.value]
  if (!value) return ['待回算', '—', '—', '—']
  if (!testing.value) return value.map(pct)
  const imageCounts = level.value === 'components' ? [value.images ?? '—'] : []
  return [...imageCounts, value.tp + value.fn, value.tp, value.fp, value.fn, ...scores(value).map(pct)]
}
</script>

<template>
  <section class="experiments">
    <div class="controls">
      <div class="options">
        <button v-for="[key, label] in options" :key="key" :aria-pressed="split === key" @click="split = key">{{ label }}</button>
      </div>
      <select v-model="level" aria-label="统计层级">
        <option value="components">64 个组件</option>
        <option value="groups">11 个设施大类</option>
      </select>
      <label class="lookup"><Search :size="15" /><input v-model="keyword" type="search" placeholder="筛选类别" /></label>
    </div>
    <div class="context">
      <template v-if="split === 'strict'">{{ catalog.audit.size }} 张 · 覆盖 {{ catalog.audit.classes }}/64 类。按文件摘要排除已知历史清单重叠，仅汇总归档预测，非独立盲测。</template>
      <template v-else-if="split === 'detector'">{{ catalog.audit.detectorSize }} 张 · 覆盖 {{ catalog.audit.detectorClasses }}/64 类。排除两代检测器训练、验证图，仍有 {{ catalog.audit.sftOverlap }} 张见于隐患微调训练清单。</template>
      <template v-else-if="split === 'test'">485 张 · 其中 {{ catalog.audit.oldTrain }} 张见于旧权重训练清单。仅供历史对照。</template>
      <template v-else-if="split === 'train'">4,021 张 · 同一权重在训练图上重新评测，只反映拟合程度。</template>
      <template v-else-if="split === 'clean'">3,988 张清洗训练图 · M6 对照权重在相同 550 张验证图上的表现。</template>
      <template v-else>550 张 · 原权重的训练阶段验证，参与选型，不是独立测试。</template>
      {{ testing ? '按框统计，IoU ≥ 0.5；无真值不计分。' : '按组件取宏平均。' }} 组件定位不代表异常判对。
    </div>
    <div class="grid-wrap">
      <table>
        <thead><tr><th>类别</th><th v-for="c in columns" :key="c">{{ c }}</th></tr></thead>
        <tbody>
          <tr class="overall"><th>全部组件</th><td v-for="(v,i) in fields(catalog.overall)" :key="i">{{ v }}</td></tr>
          <tr v-for="row in rows" :key="row.id">
            <th><button @click="$emit('pick', row)"><small>{{ row.id.toUpperCase() }}</small> {{ row.name }}</button></th>
            <td v-for="(v,i) in fields(row)" :key="i">{{ v }}</td>
          </tr>
          <tr v-if="!rows.length"><td :colspan="columns.length+1">没有匹配的类别</td></tr>
        </tbody>
      </table>
    </div>
    <small>YOLOv8s · 1280　/　{{ split === 'clean' ? 'M6' : catalog.weight.slice(0, 12) }}　/　参考库 {{ count(catalog.audit.references) }} 个文件摘要</small>
  </section>
</template>

<style scoped>
.experiments { flex:1; min-height:0; display:flex; flex-direction:column; gap:12px; }
.controls, .options, .lookup { display:flex; align-items:center; gap:8px; }
.controls, .options { flex-wrap:wrap; }
.options { margin-right:auto; gap:3px; }
button, select, .lookup { color:var(--text-secondary); font-size:13px; }
.options button, select, .lookup { padding:7px 10px; border-radius:6px; background:white; border:1px solid var(--color-gray-200); }
.options button[aria-pressed=true] { color:white; background:var(--color-primary-dark); border-color:transparent; }
input { width:130px; border:0; background:none; }
.context, small { font-size:13px; color:var(--text-secondary); }
.grid-wrap { overflow:auto; flex:1; background:white; border:1px solid var(--color-gray-200); border-radius:8px; }
table { width:100%; border-spacing:0; text-align:right; font-size:13px; white-space:nowrap; }
th,td { padding:10px 14px; border-bottom:1px solid var(--color-gray-100); }
th:first-child { position:sticky; left:0; text-align:left; background:white; max-width:330px; white-space:normal; }
thead th { position:sticky; top:0; background:#f9faf9 !important; z-index:1; }
thead th:first-child { z-index:2; }
tbody tr:hover, tbody tr:hover th { background:#fafafa; }
th button { color:var(--color-primary-dark); text-align:left; }
th button:hover { text-decoration:underline; }
.overall { font-weight:650; }
@media(max-width:700px){
  th,td { padding:8px; }
  th:first-child { min-width:124px; max-width:152px; }
  .options button { font-size:12px; padding:6px; }
  .experiments { gap:6px; overflow:auto; }
  .context, small { font-size:11px; }
  .grid-wrap { min-height:145px; }
}
</style>
