<script setup>
import { History } from 'lucide-vue-next'
import { reviewAction } from './review'
import { visibleConclusion } from './observation'
import { verdictLabels } from './verdict'

const props = defineProps({
  modelVerdict: String,
  revisions: {
    type: Array,
    default: () => []
  }
})

// 时间线按倒序排列，每次改判的对照项是上一版，而非固定的模型原判。
const previousVerdict = index => verdictLabels[props.revisions[index + 1]?.document?.verdict] || props.modelVerdict

const fieldLabels = {
  verdict: '检测结论',
  conclusion: '结论说明',
  regulations: '法律法规',
  recommendations: '整改建议'
}

</script>

<template>
  <div class="revision-timeline">
    <div v-if="!revisions.length" class="revision-timeline__empty">暂无人工复核记录</div>
    <article v-for="(revision, index) in revisions" v-else :key="revision.id" class="revision-timeline__item">
      <div class="revision-timeline__marker">
        <History :size="15" />
      </div>
      <div class="revision-timeline__content">
        <div class="revision-timeline__meta">
          <strong>v{{ revision.version }} · {{ reviewAction(revision) }}</strong>
          <span>{{ revision.createdText }} · {{ revision.editor?.name || '当前用户' }}</span>
        </div>
        <p v-if="revision.changedFields?.includes('verdict') && previousVerdict(index)" class="revision-timeline__verdict">
          {{ previousVerdict(index) }} → {{ verdictLabels[revision.document?.verdict] }}
        </p>
        <p>{{ revision.reviewNote }}</p>
        <details v-if="revision.document && revision.changedFields?.length">
          <summary>本次修改：{{ revision.changedFields.map(field => fieldLabels[field]).join('、') }}</summary>
          <p v-for="field in revision.changedFields" :key="field">
            <b>{{ fieldLabels[field] }}：</b>{{ field === 'verdict' ? verdictLabels[revision.document.verdict] :
              field === 'conclusion' ? visibleConclusion(revision.document) : revision.document[field] }}
          </p>
        </details>
      </div>
    </article>
  </div>
</template>

<style scoped>
.revision-timeline {
  display: grid;
  gap: 0;
}

.revision-timeline__empty {
  padding: 14px 0;
  color: #8a8e95;
  font-size: 14px;
}

.revision-timeline__item {
  display: grid;
  grid-template-columns: 28px minmax(0, 1fr);
  gap: 10px;
  padding: 14px 0;
  border-top: 1px solid #ececef;
}

.revision-timeline__item:first-child {
  border-top: 0;
}

.revision-timeline__marker {
  display: grid;
  width: 28px;
  height: 28px;
  place-items: center;
  border-radius: 50%;
  background: #fff0f0;
  color: #d83735;
}

.revision-timeline__content {
  min-width: 0;
}

.revision-timeline__meta {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
}

.revision-timeline__meta strong {
  color: #33353a;
  font-size: 14px;
}

.revision-timeline__meta span {
  flex: 0 0 auto;
  color: #8a8e95;
  font-size: 12px;
}

.revision-timeline__content p {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  margin: 7px 0 0;
  color: #62666d;
  font-size: 14px;
  line-height: 1.65;
}
.revision-timeline__content summary {
  margin-top: 8px;
  cursor: pointer;
  color: #385877;
  font-size: 14px;
}
.revision-timeline__content .revision-timeline__verdict {
  color: var(--text-primary);
  font-weight: 600;
}

@media (max-width: 640px) {
  .revision-timeline__meta {
    display: grid;
    gap: 4px;
  }
}
</style>
