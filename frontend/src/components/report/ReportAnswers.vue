<script setup>
import { computed, ref, watch } from 'vue'
import { ClipboardCheck, History, ScanSearch } from 'lucide-vue-next'
import { answerSource, isRestore, reviewLabel } from './review'
import { verdictLabels } from './verdict'
import ReportViewer from './ReportViewer.vue'
import RevisionTimeline from './RevisionTimeline.vue'

const props = defineProps({
  record: { type: Object, required: true },
  image: String,
  imageName: String
})

const summary = computed(() => props.record.reportRevisionSummary || {})
const revisions = computed(() => props.record.reportRevisions || [])
const source = computed(() => answerSource(props.record))
const selected = ref('model')
watch([() => props.record.id, () => summary.value.latest?.id], () => {
  selected.value = source.value
}, { immediate: true })
const isAI = computed(() => selected.value === 'model')
const review = computed(() => revisions.value.find(item => item.id === summary.value.reviewRevisionId)
  || revisions.value.find(item => !isRestore(item)))
const modelDoc = computed(() => props.record.modelReportDocument)
const reviewDoc = computed(() => props.record.reviewReportDocument ||
  (source.value === 'review' ? props.record.effectiveReportDocument : review.value?.document))
const doc = computed(() => isAI.value ? modelDoc.value : reviewDoc.value)
const text = computed(() => isAI.value
  ? props.record.modelResponse || props.record.response
  : props.record.reviewResponse || props.record.effectiveResponse)
const modelVerdict = computed(() => props.record.modelVerdict || verdictLabels[modelDoc.value?.verdict])
const reviewVerdict = computed(() => props.record.reviewVerdict || verdictLabels[reviewDoc.value?.verdict])
const identity = computed(() => isAI.value ? props.record.modelIdentityNote || props.record.identityNote
  : source.value === 'review' && props.record.identityNote)
const labels = computed(() => {
  const r = props.record
  if (!isAI.value && (source.value !== 'review' || summary.value.findingsChanged)) return []
  const confirmed = (isAI.value ? r.modelLabels : null) || r.labels || []
  const suspected = (isAI.value ? r.modelSuspectedLabels : null) || r.suspectedLabels || []
  return [...confirmed, ...suspected.map(label => '疑似：' + label)]
})
</script>

<template>
  <div class="report-answers">
    <div class="answers-switch" role="group" aria-label="报告版本">
      <button type="button" :aria-pressed="isAI" @click="selected = 'model'">
        <ScanSearch :size="16" />AI 原答<small v-if="source === 'model'">生效</small>
      </button>
      <button type="button" :aria-pressed="!isAI" :disabled="!reviewDoc" @click="selected = 'review'">
        <ClipboardCheck :size="16" />复核答案<small v-if="source === 'review'">生效</small>
      </button>
    </div>
    <div class="answers-meta">
      <strong>{{ reviewLabel(summary) }}</strong>
      <span v-if="reviewDoc && modelVerdict !== reviewVerdict">AI：{{ modelVerdict }} · 人工：{{ reviewVerdict }}</span>
      <span v-if="!isAI && review">v{{ review.version }} · {{ review.editor?.name }} · {{ review.createdText }}</span>
      <span v-if="selected !== source">非生效版本</span>
    </div>
    <ReportViewer :key="selected" :image="image" :image-name="imageName" :document="doc" :text="text" />
    <p v-if="identity" class="answers-identity">{{ identity.reason }}{{ identity.advice }}</p>
    <div v-else-if="labels.length" class="answers-labels">
      <span v-for="label in labels" :key="label">{{ label }}</span>
    </div>
    <p v-if="!isAI && review?.reviewNote" class="answers-note"><strong>复核说明</strong>{{ review.reviewNote }}</p>
    <p v-else-if="isAI && source === 'model' && summary.latest" class="answers-note">
      <strong>{{ summary.latest.editor?.name }} · {{ summary.latest.createdText }}</strong>{{ summary.latest.reviewNote }}
    </p>
    <details v-if="revisions.length" class="answers-history">
      <summary><History :size="16" />复核记录 · {{ revisions.length }} 次</summary>
      <RevisionTimeline :revisions="revisions" :model-verdict="modelVerdict" />
    </details>
    <details v-if="record.reviews?.length" class="answers-history">
      <summary>旧版复核意见 · {{ record.reviews.length }} 条</summary>
      <p v-for="item in record.reviews" :key="item.id" class="answers-note">
        <strong>{{ item.reviewer }} · {{ item.createdText }}</strong>
        <span v-if="item.acceptModelResult != null">{{ item.acceptModelResult ? '认可原结果' : '不认可原结果' }}</span>
        <span v-if="item.correctedVerdict">建议结论：{{ verdictLabels[item.correctedVerdict] || item.correctedVerdict }}</span>
        <span v-if="item.correctedLabels?.length">建议标签：{{ item.correctedLabels.join('、') }}</span>
        <span v-if="item.errorSource">错误来源：{{ item.errorSource }}</span>
        <span v-if="item.comment">{{ item.comment }}</span>
      </p>
    </details>
  </div>
</template>

<style scoped>
.report-answers { min-width: 0; overflow-wrap: anywhere; container-type: inline-size; }
.answers-switch {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 3px;
  padding: 3px;
  border-radius: 7px;
  background: #f0f3f2;
}
.answers-switch button, .answers-history summary {
  display: flex;
  align-items: center;
  gap: 6px;
  font: inherit;
  font-size: 14px;
  font-weight: 600;
  cursor: pointer;
  color: #53635e;
}
.answers-switch button {
  border: 0;
  border-radius: 5px;
  background: transparent;
  min-height: 36px;
  justify-content: center;
  flex-wrap: wrap;
  padding: 5px 3px;
}
.answers-switch button[aria-pressed="true"] {
  background: white;
  box-shadow: 0 1px 3px #142c2117;
  color: var(--text-primary);
}
.answers-switch button:disabled { color: #75827d; cursor: default; }
.answers-switch small {
  padding: 1px 4px;
  border-radius: 3px;
  color: #196a55;
  background: #e5f5ee;
  font-size: 11px;
}
.answers-meta, .answers-labels {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px 10px;
  margin: 10px 0 14px;
  font-size: 12px;
  line-height: 1.6;
  color: #596a65;
}
.answers-labels span { padding: 3px 8px; color: var(--color-primary-dark); background: var(--color-primary-subtle); border-radius: 4px; }
.answers-identity, .answers-note {
  margin: 12px 0;
  padding: 9px 12px;
  background: #f5f7f6;
  color: #45534f;
  line-height: 1.65;
  font-size: 13px;
  white-space: pre-wrap;
}
.answers-note > * { display: block; }
.answers-identity { border-left: 3px solid #bd802a; background: #fff8ef; color: #764716; }
.answers-history { margin-top: 12px; border-top: 1px solid #e6ebe9; }
.answers-history summary { padding-block: 12px; }
.answers-history summary::after { content: '+'; margin-left: auto; }
.answers-history[open] > summary::after { content: '-'; }
@container (width < 295px) {
  .answers-switch svg { display: none; }
  .answers-switch button { font-size: 13px; gap: 3px; }
}
</style>
