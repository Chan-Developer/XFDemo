<script setup>
import { computed, ref } from 'vue'
import { Check, RotateCcw, Save, X } from 'lucide-vue-next'
import { visibleConclusion } from './observation'
import { reviewLabels } from './review'
import { verdictLabels } from './verdict'
import ReportViewer from './ReportViewer.vue'

const props = defineProps({
  modelValue: { type: Object, required: true },
  modelDocument: { type: Object, required: true },
  baseRevisionId: { type: String, default: '' },
  source: { type: String, default: 'model' },
  saving: Boolean,
  error: { type: String, default: '' }
})
const emit = defineEmits(['save', 'cancel'])
const fieldLabels = {
  verdict: '检测结论', conclusion: '结论说明', regulations: '涉及法律法规', recommendations: '整改建议'
}
const fields = Object.keys(fieldLabels)
const editable = doc => Object.fromEntries(fields.map(key => [key, doc[key]]))
const mode = ref('confirm')
const draft = ref({ ...editable(props.modelValue), conclusion: visibleConclusion(props.modelValue) })
const notes = ref({ confirm: '', correct: '', restore: '' })
const restoring = computed(() => mode.value === 'restore')
const corrected = computed(() => fields.some(key => props.modelValue[key] !== props.modelDocument[key]))
const sourceLabel = computed(() => {
  if (restoring.value) return '模型原稿'
  if (!corrected.value) return ''
  return props.modelValue.verdict === props.modelDocument.verdict ? reviewLabels.edited : reviewLabels.rejudged
})
const selected = computed(() => {
  if (restoring.value) return editable(props.modelDocument)
  if (mode.value === 'confirm') return editable(props.modelValue)
  const doc = Object.fromEntries(fields.map(key => [key, draft.value[key].trim()]))
  // 没有编辑正文时保留隐藏的原始依据；正文改回原稿时也还原对应的完整字段。
  for (const source of [props.modelValue, props.modelDocument]) {
    if (doc.conclusion === visibleConclusion(source)) {
      doc.conclusion = source.conclusion
      break
    }
  }
  return doc
})
const changes = computed(() => fields.filter(key => selected.value[key] !== props.modelValue[key]))
const verdictChanged = computed(() => mode.value === 'correct' && changes.value.includes('verdict'))
const checkedText = ref(false)
const canSave = computed(() => {
  if (props.saving) return false
  if (mode.value === 'confirm') return true
  if (restoring.value) return corrected.value
  return changes.value.length > 0 && fields.every(key => draft.value[key].trim()) &&
    (!verdictChanged.value || checkedText.value)
})
const summary = computed(() => {
  if (mode.value === 'confirm') return '已复核，确认当前报告无误。'
  if (restoring.value) return '已恢复模型原始报告。'
  return changes.value.map(key => key === 'verdict'
    ? '检测结论：' + verdictLabels[props.modelValue.verdict] + ' → ' + verdictLabels[selected.value.verdict]
    : '修改' + fieldLabels[key]).join('；')
})

const save = () => {
  if (!canSave.value) return
  emit('save', {
    baseRevisionId: props.baseRevisionId,
    action: mode.value,
    document: selected.value,
    reviewNote: notes.value[mode.value].trim()
  })
}
</script>

<template>
  <form class="report-editor" @submit.prevent="save">
    <div class="report-editor__topline">
      <h3>人工复核 <small>当前生效：{{ source === 'review' ? '复核答案' : 'AI 原答' }}</small></h3>
      <button class="report-editor__icon" type="button" title="取消复核" aria-label="取消复核"
              :disabled="saving" @click="emit('cancel')">
        <X :size="20" />
      </button>
    </div>
    <fieldset class="report-editor__field" :disabled="saving">
      <legend>复核操作</legend>
      <div class="report-editor__segments report-editor__modes">
        <label><input v-model="mode" name="action" type="radio" value="confirm" /><span>确认当前报告</span></label>
        <label><input v-model="mode" name="action" type="radio" value="correct" /><span>修订报告</span></label>
        <label v-if="corrected"><input v-model="mode" name="action" type="radio" value="restore" /><span>恢复原稿</span></label>
      </div>
    </fieldset>
    <details v-if="corrected && !restoring" class="report-editor__original">
      <summary>查看 AI 原答</summary>
      <ReportViewer :document="modelDocument" />
    </details>
    <ReportViewer v-if="mode !== 'correct'" class="report-editor__preview"
                  :document="restoring ? modelDocument : modelValue" :review-status="sourceLabel" />
    <fieldset v-else class="report-editor__fields" :disabled="saving" @input="checkedText = false">
      <fieldset class="report-editor__field">
        <legend>检测结论</legend>
        <div class="report-editor__segments">
          <label v-for="(label, value) in verdictLabels" :key="value">
            <input v-model="draft.verdict" type="radio" name="verdict" :value="value" />
            <span>{{ label }}</span>
          </label>
        </div>
      </fieldset>

      <label class="report-editor__field">
        <span>结论说明</span>
        <textarea v-model="draft.conclusion" rows="7" maxlength="6000"></textarea>
      </label>

      <label class="report-editor__field">
        <span>涉及法律法规</span>
        <textarea v-model="draft.regulations" rows="5" maxlength="6000"></textarea>
      </label>

      <label class="report-editor__field">
        <span>整改建议</span>
        <textarea v-model="draft.recommendations" rows="5" maxlength="6000"></textarea>
      </label>
    </fieldset>
    <label v-if="verdictChanged" class="report-editor__check">
      <input v-model="checkedText" type="checkbox" :disabled="saving" />
      已核对说明和建议与新结论一致
    </label>
    <label class="report-editor__field report-editor__field--review">
      <span>复核说明（选填）</span>
      <textarea
        v-model="notes[mode]"
        rows="2"
        :disabled="saving"
        maxlength="2000"
        :placeholder="summary || '补充复核说明'"
      ></textarea>
    </label>

    <p v-if="error" role="alert" class="report-editor__error">{{ error }}</p>

    <div class="report-editor__actions">
      <button type="button" class="report-editor__button report-editor__button--secondary" :disabled="saving" @click="emit('cancel')">
        取消
      </button>
      <button type="submit" class="report-editor__button report-editor__button--primary" :disabled="!canSave">
        <component :is="mode === 'confirm' ? Check : restoring ? RotateCcw : Save" :size="18" />
        {{ saving ? '保存中...' : mode === 'confirm' ? '确认无误' : restoring ? '确认恢复' : '保存修订' }}
      </button>
    </div>
  </form>
</template>

<style scoped>
.report-editor {
  margin-top: 18px;
  padding: 24px;
  border: 1px solid #e2e3e6;
  border-radius: 8px;
  background: #fafafa;
}

.report-editor__topline {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 20px;
  margin-bottom: 24px;
}

.report-editor__topline h3 {
  margin: 0;
  font-size: 20px;
  letter-spacing: 0;
}

.report-editor__topline small {
  display: inline-block;
  color: var(--text-secondary);
  font-size: 13px;
  font-weight: 500;
}
.report-editor__original summary {
  cursor: pointer;
  font-size: 14px;
  color: #385877;
}
.report-editor__original,
.report-editor__preview,
.report-editor__check {
  margin-bottom: 18px;
}
.report-editor__check {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 14px;
}
.report-editor__fields {
  min-width: 0;
  border: 0;
  padding: 0;
  margin: 0;
}

.report-editor__icon {
  display: inline-grid;
  width: 38px;
  height: 38px;
  place-items: center;
  flex: 0 0 auto;
  border: 1px solid #dedfe2;
  border-radius: 6px;
  background: #fff;
  color: #555960;
  cursor: pointer;
}

.report-editor__field {
  display: block;
  min-width: 0;
  margin: 0 0 20px;
  padding: 0;
  border: 0;
}

.report-editor__field > span,
.report-editor__field legend {
  display: block;
  margin-bottom: 9px;
  color: #34363a;
  font-size: 14px;
  font-weight: 650;
}

.report-editor__field textarea {
  box-sizing: border-box;
  width: 100%;
  resize: vertical;
  padding: 12px 14px;
  border: 1px solid #d9dade;
  border-radius: 6px;
  outline: none;
  background: #fff;
  color: #242424;
  font: inherit;
  font-size: 15px;
  line-height: 1.7;
  transition: border-color 150ms ease, box-shadow 150ms ease;
}

.report-editor__field textarea:focus {
  border-color: #ef3b39;
  box-shadow: 0 0 0 3px rgba(239, 59, 57, 0.1);
}

.report-editor__segments {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 132px), 1fr));
  padding: 3px;
  border: 1px solid #dedfe2;
  border-radius: 7px;
  background: #fff;
}

.report-editor__segments label {
  position: relative;
}

.report-editor__segments input {
  position: absolute;
  opacity: 0;
  pointer-events: none;
}

.report-editor__segments span {
  display: grid;
  min-height: 38px;
  place-items: center;
  padding: 0 14px;
  border-radius: 5px;
  color: #656971;
  font-size: 14px;
  cursor: pointer;
}

.report-editor__segments input:checked + span {
  background: #b53430;
  color: #fff;
  font-weight: 650;
}
.report-editor__segments input:focus-visible + span {
  outline: 2px solid #325579;
}
.report-editor__segments.report-editor__modes {
  grid-template-columns: repeat(auto-fit, minmax(90px, 1fr));
}
.report-editor__modes span {
  padding: 0 3px;
  text-align: center;
}

.report-editor__field--review {
  padding-top: 20px;
  border-top: 1px solid #e2e3e6;
}

.report-editor__error {
  margin: -4px 0 18px;
  color: #c92f2d;
  font-size: 14px;
}

.report-editor__actions {
  display: flex;
  justify-content: flex-end;
  gap: 10px;
}

.report-editor__button {
  display: inline-flex;
  min-height: 42px;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 0 18px;
  border: 1px solid transparent;
  border-radius: 6px;
  font: inherit;
  font-weight: 650;
  cursor: pointer;
}

.report-editor__button--secondary {
  border-color: #d9dade;
  background: #fff;
  color: #4e5157;
}

.report-editor__button--primary {
  background: #ef3b39;
  color: #fff;
}

.report-editor__button:disabled {
  cursor: not-allowed;
  opacity: 0.55;
}

@media (max-width: 640px) {
  .report-editor {
    padding: 18px;
  }

  .report-editor__segments {
    display: grid;
    width: 100%;
  }

  .report-editor__actions {
    display: grid;
    grid-template-columns: 1fr 1fr;
  }
}
</style>
