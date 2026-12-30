<script setup>
import { computed, onMounted, ref } from 'vue'
import ReportEditor from '@/components/report/ReportEditor.vue'
import { answerSource } from './review'

const props = defineProps({
  record: {
    type: Object,
    required: true
  },
  saving: {
    type: Boolean,
    default: false
  },
  error: {
    type: String,
    default: ''
  }
})

const emit = defineEmits(['save', 'cancel'])

const effectiveDocument = computed(() => props.record?.effectiveReportDocument || null)
const modelDocument = computed(() => (
  props.record?.modelReportDocument || effectiveDocument.value
))
const baseRevisionId = computed(() => (
  props.record?.reportRevisionSummary?.latest?.id || ''
))

const cancel = () => {
  if (!props.saving) emit('cancel')
}

const dialog = ref(null)
const imageFailed = ref(false)
const imageUrl = computed(() => imageFailed.value ? '' : props.record.imageUrl || props.record.previewImageUrl)
onMounted(() => dialog.value.showModal())
</script>

<template>
  <Teleport to="body">
    <dialog ref="dialog" class="report-revision-dialog" aria-label="人工复核" @cancel.prevent="cancel">
      <div class="report-revision-dialog__panel" :class="{ 'with-image': imageUrl }">
        <a v-if="imageUrl" class="report-revision-dialog__image" :href="imageUrl" target="_blank"
           rel="noopener" title="在新窗口查看原图">
          <img :src="imageUrl" alt="检测原图" @error="imageFailed = true" />
        </a>
        <ReportEditor
          v-if="effectiveDocument && modelDocument"
          class="report-revision-dialog__editor"
          :model-value="effectiveDocument"
          :model-document="modelDocument"
          :base-revision-id="baseRevisionId"
          :source="answerSource(record)"
          :saving="saving"
          :error="error"
          @save="emit('save', $event)"
          @cancel="cancel"
        />
      </div>
    </dialog>
  </Teleport>
</template>

<style scoped>
.report-revision-dialog {
  margin: auto;
  padding: 0;
  border: 0;
  border-radius: 8px;
  max-width: calc(100vw - 48px);
  max-height: calc(100dvh - 48px);
  overscroll-behavior: contain;
  color: inherit;
}
.report-revision-dialog::backdrop {
  background: rgba(21, 23, 27, 0.58);
  backdrop-filter: blur(3px);
}

.report-revision-dialog__panel {
  width: min(860px, calc(100vw - 48px));
  padding: 26px;
  border: 1px solid rgba(255, 255, 255, 0.72);
  border-radius: 8px;
  background: #fff;
  box-shadow: 0 24px 70px rgba(15, 18, 24, 0.22);
}

.report-revision-dialog__panel.with-image {
  display: grid;
  width: min(1220px, calc(100vw - 48px));
  grid-template-columns: minmax(0, 1fr) minmax(0, 1.15fr);
  align-items: start;
  gap: 24px;
}
.report-revision-dialog__image {
  position: sticky;
  top: 24px;
  cursor: zoom-in;
}
.report-revision-dialog__image img {
  display: block;
  width: 100%;
  max-height: calc(100dvh - 110px);
  object-fit: contain;
  border-radius: 6px;
}

.report-revision-dialog__editor {
  margin: 0;
}

.report-revision-dialog__panel :deep(.report-editor) {
  margin: 0;
  padding: 0;
  border: 0;
  background: #fff;
}

@media (max-width: 840px) {
  .report-revision-dialog__panel.with-image {
    grid-template-columns: minmax(0, 1fr);
    gap: 12px;
  }
  .report-revision-dialog__image { position: static; }
  .report-revision-dialog__image img { max-height: 26vh; }
}
@media (max-width: 640px) {
  .report-revision-dialog {
    max-width: 100%;
    max-height: 94dvh;
    margin: auto auto 0;
    border-radius: 8px 8px 0 0;
  }

  .report-revision-dialog__panel,
  .report-revision-dialog__panel.with-image {
    width: 100vw;
    padding: 20px 16px;
  }
}
</style>
