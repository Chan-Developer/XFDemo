<script setup>
import { computed, ref } from 'vue'
import { ArrowUpRight, ChevronRight, Maximize2, X } from 'lucide-vue-next'
import { pct, scores, count, counts, coverage, sum } from './metrics'

const props = defineProps({
  catalog: { type:Object, required:true }, node: { type:Object, required:true },
  group: { type:Object, required:true }, imageUrl: { type:Function, required:true }
})
defineEmits(['pick'])
const components = computed(() => props.catalog.components.filter(n => 'g' + n.group === props.group.id))
const checks = computed(() => props.catalog.hazards.filter(n => 'g' + n.group === props.group.id))
const showComponents = ref(false)
const example = ref(0)
const zoom = ref(null)
const isGroup = props.node.id === props.group.id
const isCheck = !!props.node.examples
const samples = computed(() => isCheck ? props.node.examples : [isGroup
  ? components.value.reduce((a,b) => a.n[0] >= b.n[0] ? a : b)
  : props.node])
const sample = computed(() => samples.value[example.value])
const box = computed(() => {
  if (!sample.value.box) return null
  const [x,y,w,h] = sample.value.box
  return { left:(x-w/2)*100+'%', top:(y-h/2)*100+'%', width:w*100+'%', height:h*100+'%' }
})
const labels = ['正例','反例','其中困难','待核']
const distribution = computed(() => isCheck ? counts(props.node) : props.node.n)
const splitNames = ['训练图','验证图','原测试图']
const buckets = {direct:'明确判对',risk:'仅疑似',miss:'未命中'}
const cases = computed(() => Object.values(props.node.cases || {}).flat())
const missing = ref(false)
</script>

<template>
  <div class="breadcrumb">
    <button v-if="!isGroup" @click="$emit('pick',group)">{{ group.name }}</button>
    <span v-else>设施大类</span>
    <ChevronRight :size="14"/>{{ isGroup ? '数据概况' : (isCheck ? '异常检查' : '组件标注') }}
    <span class="key">{{ node.id.toUpperCase() }}</span>
  </div>
  <h2>{{ node.name }}</h2>
  <div class="facts">
    <div class="media">
      <button class="frame" :disabled="missing" title="放大样例" :aria-label="'放大样例：'+node.name" @click="zoom.showModal()">
        <span v-if="missing">未找到样例缩略图</span>
        <span v-else class="photo">
          <img :src="imageUrl(sample.image)" :alt="sample.kind || sample.name" @error="missing=true"/>
          <span v-if="box && !isGroup" class="region" :style="box"/>
        </span>
        <Maximize2 v-if="!missing" :size="26" class="expand"/>
      </button>
      <div class="caption">
        <span>{{ sample.kind || ('训练图 · '+sample.title) }}</span>
        <code>{{ sample.source }}</code>
      </div>
      <div v-if="samples.length>1" class="example-tabs">
        <button v-for="(item,i) in samples" :key="item.kind" :aria-pressed="example===i"
                @click="example=i; missing=false">{{ item.kind }}</button>
      </div>
      <p v-if="isCheck" class="observation">{{ sample.note }}<template v-if="sample.difficulty && !sample.note.includes(sample.difficulty)"> · {{ sample.difficulty }}</template></p>
    </div>

    <div class="description">
      <div class="amount">
        <strong>{{ count(isCheck ? node.total : sum(node.n)) }} 张</strong>
        <span>{{ isCheck ? coverage(node) : count(sum(node.boxes)) + ' 个标注框' }}</span>
      </div>
      <div class="breakdown">
        <div v-for="(n,i) in distribution" :key="i">
          <small>{{ (isCheck ? labels : splitNames)[i] }}</small><b>{{ count(n) }}</b>
        </div>
      </div>
      <template v-if="isCheck">
        <p class="hint">困难正例 {{ node.counts[2] }}、困难反例 {{ node.counts[3] }} 已计入正反例。待核不计方向。</p>
        <h3>检查依据</h3><p>{{ node.question }}</p>
        <h3>异常描述范例 <small>非图中结论</small></h3><p>{{ node.description }}</p>
        <h3>补采要点</h3><p>{{ node.notes }}</p>
        <p class="hint">另有旧口径 {{ node.counts[5] }} 条、冲突 {{ node.counts[6] }} 条，未计入。</p>
        <h3>{{ catalog.regression.version }} 开发回归 <small>实验版 · 非独立测试</small></h3>
        <template v-if="cases.length">
          <p v-for="(label,key) in buckets" :key="key" class="case-line">
            <b>{{ label }} {{ node.cases[key].length }}</b>
            <span v-for="[id,sign] in node.cases[key]" :key="id">#{{ id }}{{ sign==='+' ? ' 正' : ' 反' }}</span>
          </p>
        </template>
        <p v-else>本轮未测该项。</p>
      </template>
      <template v-else>
        <template v-if="!isGroup"><h3>组件核验</h3><p>{{ node.question }}</p></template>
        <template v-else>
          <h3>{{ components.length }} 类组件 · {{ checks.length }} 项异常</h3>
          <p>{{ checks.filter(n=>coverage(n)==='正反齐备').length }} 项有正反对照。
            <template v-if="group.key==='evacuation_passage'">应急灯具线路按独立检查分支核验。</template>
            <template v-else>异常样本按图与检查项配对，一张图可对应多个异常。</template>
          </p>
        </template>
        <h3>定位表现 <small>{{ isGroup ? '组件汇总' : '单类' }}</small></h3>
        <dl>
          <div><dt>训练 AP50</dt><dd>{{ pct(node.train?.[2]) }}</dd></div>
          <div><dt>验证 AP50</dt><dd>{{ pct(node.val[2]) }}</dd></div>
          <div><dt>历史排重 F1</dt><dd>{{ pct(scores(node.strict)[2]) }}</dd></div>
        </dl>
        <p class="hint">历史排重 {{ catalog.audit.size }} 张 · <template v-if="!isGroup">{{ node.strict.images }} 张含该类，</template>{{ node.strict.tp + node.strict.fn }} 个真值框，{{ node.strict.fp }} 个误检，{{ node.strict.fn }} 个漏检。{{ !node.strict.tp && !node.strict.fn ? '无真值，不计算得分。' : '不代表异常判定准确率。' }}</p>
      </template>
    </div>
  </div>

  <template v-if="isGroup">
    <div class="switch">
      <button :aria-pressed="!showComponents" @click="showComponents=false">异常检查 {{ checks.length }}</button>
      <button :aria-pressed="showComponents" @click="showComponents=true">组件标注 {{ components.length }}</button>
    </div>
    <div class="listing">
      <div class="row legend"><span>名称</span><span v-for="key in (showComponents?splitNames:labels)" :key="key">{{ key }}</span><span/></div>
      <button v-for="item in (showComponents?components:checks)" :key="item.id" class="row" @click="$emit('pick', item)">
        <span>{{ item.title }}</span>
        <span v-for="(num,i) in (showComponents?item.n:counts(item))" :key="i">{{ num }}</span>
        <ArrowUpRight :size="14"/>
      </button>
    </div>
    <p class="hint">组件按含该类的图片计数。异常正反例包含已标明方向的困难例，待核单列。</p>
  </template>
  <dialog ref="zoom" aria-label="样例大图" @click.self="zoom.close()">
    <button aria-label="关闭" @click="zoom.close()"><X :size="20"/></button>
    <img :src="imageUrl(sample.image)" :alt="node.title"/>
  </dialog>
</template>

<style scoped>
.breadcrumb,.amount,.caption,.breakdown,.switch,.example-tabs,dl { display:flex; align-items:center; gap:8px; }
.breadcrumb, .caption, small, .hint, .observation { color:var(--text-secondary); font-size:12px; font-weight:400; }
.breadcrumb button { font-size:inherit; color:var(--color-primary-dark); }
.key { margin-left:auto; font-variant-numeric:tabular-nums; }
h2 { margin:5px 0 17px; font-size:21px; line-height:1.4; overflow-wrap:anywhere; }
h3 { font-size:14px; margin:14px 0 4px; }
p { font-size:13px; color:#42504b; line-height:1.7; }
.facts { display:grid; grid-template-columns:minmax(0,1fr) minmax(0,1.07fr); gap:26px; align-items:start; }
.frame { width:100%; display:grid; place-items:center; background:#f1f3f2; position:relative; border-radius:6px; overflow:hidden; cursor:zoom-in; height:clamp(195px,30vh,300px); }
.photo { position:relative; display:block; max-width:100%; }
.photo img { max-width:100%; max-height:clamp(195px,30vh,300px); }
.region { position:absolute; border:2px solid #e73428; box-shadow:0 0 0 1px white; }
.frame:active .region { visibility:hidden; }
.expand { position:absolute; right:9px; bottom:9px; background:#ffffffef; color:#39483e; padding:5px; border-radius:5px; }
.caption { justify-content:space-between; padding-top:7px; }
.amount { justify-content:space-between; font-size:12px; color:#51615a; }
.amount strong { font-size:19px; color:var(--text-primary); }
.breakdown { border-block:1px solid #e7ece9; margin-top:10px; padding:9px 0; }
.breakdown div, dl div { flex:1; }
.breakdown b { display:block; font-size:17px; }
dl { font-size:12px; color:var(--text-secondary); }
dd { font-size:15px; font-weight:650; color:var(--text-primary); }
.hint,.observation { margin-top:9px; overflow-wrap:anywhere; }
.case-line { display:flex; gap:4px 10px; flex-wrap:wrap; font-size:12px; }
.case-line b { min-width:76px; }
.example-tabs { margin-top:12px; flex-wrap:wrap; gap:4px; }
.example-tabs button { padding:5px 8px; border-radius:4px; font-size:12px; color:var(--text-secondary); background:var(--bg-secondary); }
.example-tabs button[aria-pressed=true] { color:var(--color-primary-dark); background:var(--color-primary-subtle); }
.switch { margin-top:20px; gap:20px; border-bottom:1px solid var(--color-gray-200); }
.switch button { padding:8px 0; border-bottom:2px solid transparent; font-size:14px; font-weight:650; color:var(--text-secondary); }
.switch button[aria-pressed=true] { color:var(--color-primary-dark); border-color:currentColor; }
.row { display:grid; width:100%; grid-template-columns:minmax(0, 1fr) repeat(4, 11%) 18px; gap:6px; align-items:center; font-size:13px; color:var(--text-primary); text-align:right; padding:10px 5px; border-bottom:1px solid var(--color-gray-100); }
.row:has(> :nth-child(5):last-child) { grid-template-columns:minmax(0,1fr) repeat(3,13%) 18px; }
.row span:first-child { text-align:left; }
.row svg { justify-self:end; color:var(--text-secondary); }
.row:hover:not(.legend) { background:var(--color-gray-50); color:var(--color-primary-dark); }
.legend { color:var(--text-secondary); font-size:12px; }
dialog { margin:auto; border:0; border-radius:8px; background:#111; }
dialog::backdrop { background:#101815aa; }
dialog img { width:min(75vw,800px); max-height:82dvh; object-fit:contain; }
dialog button { position:absolute; top:10px; right:10px; background:white; width:32px; height:32px; border-radius:50%; display:grid; place-items:center; }
@media(max-width:980px) { .facts { gap:14px; } }
@media(max-width:650px) {
  .facts { grid-template-columns:minmax(0,1fr); }
  .row { font-size:12px; padding-inline:0; gap:4px; }
  h2 { font-size:18px; }
}
</style>
