<script setup>
import { computed, nextTick, ref, watch } from 'vue'
import { Boxes, ChartNoAxesColumn, ChevronRight, Folder, ListTree, Search, TriangleAlert, X } from 'lucide-vue-next'
import NodeDetail from './NodeDetail.vue'
import MetricsTable from './MetricsTable.vue'
import CheckCoverage from './CheckCoverage.vue'
import { count, sum } from './metrics'

const props = defineProps({
  catalog: { type: Object, required: true },
  imageUrl: { type: Function, default: id => '/api/dataset/examples/' + id + '.webp' }
})
const tab = ref('tree')
const keyword = ref('')
const drawer = ref(false)
const detail = ref(null)
const selected = ref(props.catalog.groups[0])
const expanded = ref(new Set(['g0']))
const branch = computed(() => props.catalog.groups[selected.value.group] || selected.value)
const stats = computed(() => {
  const { groups, components, hazards, totals } = props.catalog
  return [[groups.length,'设施'], [components.length,'组件'], [hazards.length,'异常'],
    [count(sum(groups.map(row => sum(row.n)))),'检测图'], [count(totals.images),'异常库图片']]
})
const tree = computed(() => props.catalog.groups.map((group, i) => ({
  ...group,
  sections: [
    { name:'异常检查', key:'h', icon:TriangleAlert, nodes: props.catalog.hazards.filter(x => x.group === i) },
    { name:'组件标注', key:'c', icon:Boxes, nodes: props.catalog.components.filter(x => x.group === i) }
  ]
})))
const filtered = computed(() => {
  const q = keyword.value.trim().toLowerCase()
  if (!q) return tree.value
  return tree.value.map(group => ({
    ...group,
    sections: group.sections.map(section => ({
      ...section,
      nodes: section.nodes.filter(item => /^[ch]\d+$/.test(q)
        ? item.id === q
        : [group.name, item.name, item.question].some(text => text.toLowerCase().includes(q)))
    })).filter(section => section.nodes.length)
  })).filter(group => group.sections.length)
})
function toggle(id) {
  if (expanded.value.has(id)) expanded.value.delete(id)
  else expanded.value.add(id)
}
const open = id => !!keyword.value || expanded.value.has(id)
async function pick(node) {
  const fromTable = tab.value !== 'tree'
  tab.value = 'tree'
  drawer.value = false
  selected.value = node
  expanded.value.add(branch.value.id)
  if (node.group != null) expanded.value.add(branch.value.id + '-' + node.id[0])
  else expanded.value.add(node.id + '-h')
  if (fromTable) keyword.value = ''
  await nextTick()
  if (detail.value) detail.value.scrollTop = 0
}
watch(tab, () => { drawer.value = false })
</script>

<template>
  <div class="catalog container" @keydown.esc="drawer = false">
    <header class="catalog-head">
      <h1>数据集</h1>
      <div class="modes">
        <button :aria-pressed="tab === 'tree'" @click="tab='tree'"><ListTree :size="16"/>分类目录</button>
        <button :aria-pressed="tab === 'checks'" @click="tab='checks'"><TriangleAlert :size="16"/>异常覆盖</button>
        <button :aria-pressed="tab === 'metrics'" @click="tab='metrics'"><ChartNoAxesColumn :size="16"/>实验指标</button>
      </div>
      <small>{{ catalog.version }} · 统一组件 V2 / 异常 V1.1</small>
      <slot />
    </header>
    <div v-if="tab === 'tree'" class="workspace">
      <aside :class="{ visible:drawer }">
        <div class="search">
          <Search :size="16" />
          <input v-model.trim="keyword" type="search" aria-label="搜索目录" placeholder="搜索设施、组件或异常" />
          <button class="mobile" aria-label="关闭目录" @click="drawer=false"><X :size="18"/></button>
        </div>
        <div class="branches">
          <p v-if="!filtered.length">没有匹配的节点</p>
          <div v-for="group in filtered" :key="group.id">
            <div class="line parent" :class="{ chosen: selected.id === group.id }">
              <button class="toggle" :aria-label="'展开或收起'+group.name" :aria-expanded="open(group.id)" @click="toggle(group.id)">
                <ChevronRight :size="15"/>
              </button>
              <button class="name" @click="pick(group)"><Folder :size="16" />{{ group.name }}<small>{{ count(sum(group.n)) }} 图</small></button>
            </div>
            <div v-if="open(group.id)" class="subtree">
              <div v-for="section in group.sections" :key="section.key">
                <button class="category" :aria-expanded="open(group.id+'-'+section.key)" @click="toggle(group.id+'-'+section.key)">
                  <ChevronRight :size="14" /><component :is="section.icon" :size="14" />{{ section.name }}<small>{{ section.nodes.length }}</small>
                </button>
                <div v-if="open(group.id+'-'+section.key)" class="leaves">
                  <button v-for="node in section.nodes" :key="node.id" class="leaf"
                          :aria-current="selected.id === node.id ? 'true' : undefined"
                          :class="{chosen:selected.id === node.id}" @click="pick(node)">
                    <span>{{ node.title }}</span>
                    <small>{{ count(node.total ?? sum(node.n)) }}</small>
                  </button>
                </div>
              </div>
            </div>
          </div>
        </div>
      </aside>
      <div class="right">
        <div class="summary">
          <button class="mobile" @click="drawer=true"><ListTree :size="18"/>目录</button>
          <span v-for="[number, label] in stats" :key="label"><b>{{ number }}</b>{{ label }}</span>
        </div>
        <div ref="detail" class="detail">
          <NodeDetail :key="selected.id" :node="selected" :group="branch" :catalog="catalog"
                      :image-url="imageUrl" @pick="pick"/>
        </div>
      </div>
    </div>
    <CheckCoverage v-show="tab==='checks'" :catalog="catalog" @pick="pick" />
    <MetricsTable v-show="tab==='metrics'" :catalog="catalog" @pick="pick" />
  </div>
</template>

<style scoped>
.catalog { padding-block:18px 22px; min-height:0; display:flex; flex-direction:column; gap:16px; font-variant-numeric:tabular-nums; }
.catalog-head, .modes, .modes button, .summary, .line, .category, .name, .leaf, .search, .toggle {
  display:flex; align-items:center; gap:8px;
}
.catalog-head { gap:18px; }
h1 { font-size:22px; }
.catalog-head small { margin-left:auto; font-size:12px; color:var(--text-secondary); }
.catalog-head :deep(a) { font-size:12px; color:var(--color-primary-dark); }
.modes { gap:2px; padding:3px; background:#e6ebe9; border-radius:7px; }
.modes button { font-size:13px; font-weight:600; padding:7px 13px; border-radius:5px; color:var(--text-secondary); }
.modes button[aria-pressed=true] { background:white; box-shadow:var(--shadow-sm); color:var(--text-primary); }
.workspace { min-height:0; flex:1; display:grid; grid-template-columns: minmax(266px,26%) minmax(0,1fr); position:relative; background:white; border:1px solid var(--color-gray-200); border-radius:8px; overflow:hidden; }
aside, .right { min-height:0; display:flex; flex-direction:column; }
aside { border-right:1px solid var(--color-gray-200); background:#fcfdfd; }
.branches, .detail { overflow:auto; overscroll-behavior:contain; scrollbar-width:thin; }
.branches { padding:0 10px 16px; font-size:13px; }
.search { margin:14px; padding:7px 10px; background:white; border:1px solid var(--color-gray-200); border-radius:6px; color:var(--text-secondary); }
.search:focus-within { border-color:var(--color-primary); }
.search input { flex:1; min-width:0; border:0; outline:0; font-size:13px; }
button { color:inherit; font-size:inherit; }
.line, .category, .leaf { width:100%; padding:0 10px 0 4px; border-radius:5px; text-align:left; gap:5px; }
.line { font-weight:650; gap:0; }
.name { flex:1; min-height:38px; }
.category, .leaf { padding-block:7px; color:#4a5653; line-height:1.5; }
.category { font-weight:600; }
.toggle { padding:8px 5px; color:var(--text-secondary); }
[aria-expanded=true] > svg:first-child { transform:rotate(90deg); }
.subtree, .leaves { margin-left:16px; padding-left:6px; border-left:1px solid #e4e9e7; }
.leaf { padding-left:12px; font-size:12.5px; }
.leaf small, .name small, .category small { margin-left:auto; color:var(--text-secondary); font-weight:400; font-size:12px; white-space:nowrap; }
.line:hover, .leaf:hover, .category:hover { background:#f1f4f3; }
.chosen, .chosen:hover { background:var(--color-primary-subtle); color:var(--color-primary-dark); }
.summary { flex-wrap:wrap; gap:10px 24px; padding:16px 24px; border-bottom:1px solid var(--color-gray-100); font-size:12px; color:var(--text-secondary); }
.summary b { font-size:16px; color:var(--text-primary); padding-right:5px; }
.detail { padding:22px 26px; flex:1; }
.mobile { display:none; }
@media(max-width:820px) {
  .workspace { grid-template-columns:minmax(0,1fr); }
  .mobile { display:inline-flex; align-items:center; gap:4px; color:var(--color-primary-dark); }
  aside { position:absolute; inset:0; z-index:2; display:none; }
  aside.visible { display:flex; }
  .summary { padding:11px 14px; gap:12px; }
  .summary span:nth-last-child(-n+2), .catalog-head small { display:none; }
  .summary b { font-size:13px; }
  .detail { padding:14px; }
  .catalog { padding:10px; gap:10px; }
  h1 { font-size:18px; }
  .catalog-head { gap:6px; justify-content:space-between; flex-wrap:wrap; }
  .modes button { padding:6px; gap:3px; font-size:12px; }
}
@media(max-width:520px) {
  .modes { order:3; width:100%; }
  .modes button { flex:1; justify-content:center; white-space:nowrap; }
}
</style>
