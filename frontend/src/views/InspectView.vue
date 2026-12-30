<script setup>
import { ref, computed, onBeforeUnmount, onMounted } from 'vue'
import { ClipboardCheck } from 'lucide-vue-next'
import { submitInspection, fetchInspectionTask, dismissInspection, fileToBase64 } from '@/api'
import { useReportReview, reviewLabel } from '@/components/report/review'
import { createRequestId } from '@/api/requestId'
import ImageUploader from '@/components/ImageUploader.vue'
import ModelHeartbeat from '@/components/ModelHeartbeat.vue'
import LoadingSpinner from '@/components/LoadingSpinner.vue'
import ReportEditor from '@/components/report/ReportEditor.vue'
import ReportViewer from '@/components/report/ReportViewer.vue'

const imageBase64 = ref('')
const imageName = ref('')
const uploader = ref(null)
const activePane = ref('image')
const result = ref('')
const isLoading = ref(false)
const error = ref('')
const traceResult = ref(null)
const progressEvents = ref([])
const abortController = ref(null)
const historyRecord = ref(null)
const {
  revisionRecord: editingReport, revisionSaving, revisionError, revisionMessage, openReview, closeReview, saveReportRevision
} = useReportReview((id, state) => {
  if (historyRecord.value?.id !== id) return
  historyRecord.value = { ...historyRecord.value, ...state }
  result.value = state.effectiveResponse
})
const restoring = ref(true)
let taskId = ''
let retryTimer
let disposed = false

const heartbeat = ref(null)
const modelBlocked = ref(false)
const canSubmit = computed(() => {
  return imageBase64.value && !restoring.value && !isLoading.value && !modelBlocked.value && !editingReport.value
})

const traceStages = computed(() => traceResult.value?.stages || [])
const traceIssues = computed(() => traceResult.value?.summary?.issues || [])
const progressStages = [
  { id: 'prepare', label: '准备任务', hint: '校验图片与检测参数' },
  { id: 'route', label: '识别巡检对象', hint: '确定设施类型与检测分支' },
  { id: 'analysis', label: '执行专项分析', hint: '理解现场状态与可见组件' },
  { id: 'review', label: '复核检测证据', hint: '校验结论和图像证据' },
  { id: 'specialist', label: '核验关键隐患', hint: '按需执行针对性校验', optional: true },
  { id: 'report', label: '生成检测报告', hint: '汇总标签、证据与建议' }
]
const latestProgress = computed(() => progressEvents.value[progressEvents.value.length - 1] || {
  stage: 'prepare',
  status: 'running',
  label: '正在建立检测任务',
  detail: '图片上传完成后将按步骤执行'
})
const progressByStage = computed(() => {
  const grouped = {}
  progressEvents.value.forEach((event) => {
    grouped[event.stage] = event
  })
  return grouped
})
const visibleProgressStages = computed(() => progressStages.filter((stage) => {
  if (!stage.optional) return true
  return progressEvents.value.some((event) => event.stage === stage.id)
}))
const progressStatus = (stage) => {
  const event = progressByStage.value[stage.id]
  if (event?.status === 'complete') return 'complete'
  if (latestProgress.value.stage === stage.id) return 'running'
  return 'pending'
}
const tokenSnapshot = computed(() => {
  const finalUsage = traceResult.value?.summary?.usage
  if (finalUsage) return finalUsage
  const event = [...progressEvents.value].reverse().find((item) => item.throughput)
  return event?.throughput || {}
})
const formatDuration = (value) => `${Number(value || 0)}ms`
const stageStatusText = (stage) => {
  if (stage?.superseded) return '\u5df2\u4f5c\u5e9f'
  if (stage?.status === 'warn') return '\u63d0\u9192'
  if (stage?.status === 'error') return '\u5f02\u5e38'
  if (stage?.status === 'skipped') return '\u8df3\u8fc7'
  return '\u6b63\u5e38'
}
const stageMainText = (stage) => {
  if (stage.name === 'qwen_first') {
    const output = stage.output || {}
    return `${output.verdict || '\u672a\u89e3\u6790\u7ed3\u8bba'} / ${(output.labels || []).join('\uff1b') || '\u65e0\u6807\u7b7e'}`
  }
  if (String(stage.name || '').startsWith('yolo_')) {
    const summary = `\u5019\u9009\u6846 ${stage.detectionCount || 0} \u4e2a / ${(stage.labels || []).join('\uff1b') || '\u65e0\u6807\u7b7e'}`
    return stage.superseded ? `\u65e7\u8303\u56f4\u7ed3\u679c\uff1a${summary}\uff1b\u4e0d\u53c2\u4e0e\u6700\u7ec8\u7ed3\u8bba` : summary
  }
  const output = stage.output || {}
  return `${output.verdict || '\u672a\u89e3\u6790\u7ed3\u8bba'} / ${(output.labels || []).join('\uff1b') || '\u65e0\u6807\u7b7e'}`
}

const handleImageUpload = (base64, fileName) => {
  forgetTask()
  imageBase64.value = base64
  imageName.value = fileName
  // 清除之前的结果
  result.value = ''
  error.value = ''
  traceResult.value = null
  progressEvents.value = []
  historyRecord.value = null
  revisionMessage.value = ''
}

const handleImageRemove = () => {
  forgetTask()
  activePane.value = 'image'
  imageBase64.value = ''
  imageName.value = ''
  result.value = ''
  error.value = ''
  traceResult.value = null
  progressEvents.value = []
  historyRecord.value = null
  revisionMessage.value = ''
}

function forgetTask() {
  if (taskId) dismissInspection(taskId).catch(() => {})
  taskId = ''
  clearTimeout(retryTimer)
  abortController.value?.abort()
}

function failed(message) {
  restoring.value = false
  isLoading.value = false
  error.value = message
  heartbeat.value?.refresh()
}

// 页面只恢复自己的任务。刷新和离开只停止订阅，不取消服务端的检测。
async function resumeTask(key = 'current', attempt = 0) {
  if (disposed) return
  const controller = new AbortController()
  abortController.value = controller
  try {
    const { task } = await fetchInspectionTask(key, !imageBase64.value, controller.signal)
    if (disposed || controller.signal.aborted) return
    restoring.value = false
    if (!task) {
      isLoading.value = false
      return
    }
    taskId = task.id
    imageName.value = task.imageName
    progressEvents.value = task.progress.map(item => ({
      ...item, stage: item.stage === 'route_review' ? 'route' : item.stage
    }))
    if (task.image) {
      imageBase64.value = task.image
      uploader.value?.restore(task.image)
    }
    if (task.status === 'failed') {
      activePane.value = 'report'
      return failed(task.error || '检测失败，请重试')
    }
    if (task.status === 'done') {
      const record = task.history
      historyRecord.value = record
      result.value = record.effectiveResponse || record.response
      traceResult.value = record.trace
      activePane.value = 'report'
      isLoading.value = false
      if (!imageBase64.value && record.imageUrl) {
        uploader.value?.restore(record.imageUrl)
        // 回看使用原图地址，仅在用户再次检测时读取完整图片。
        imageBase64.value = record.imageUrl
      }
      return
    }
    if (!isLoading.value) activePane.value = 'report'
    isLoading.value = true
    if (task.status === 'queued') progressEvents.value = [{ stage: 'prepare', status: 'running', label: '排队中' }]
    retryTimer = setTimeout(() => resumeTask(task.id), 1600)
  } catch (err) {
    if (disposed || controller.signal.aborted) return
    if (attempt >= 4 || [401, 403, 404].includes(err.status)) {
      return failed(err.status === 404 ? '该记录已删除或过期' : '任务连接中断，请刷新查看进度')
    }
    if (key !== 'current') progressEvents.value.push({ stage: 'prepare', label: '正在重新连接任务' })
    retryTimer = setTimeout(() => resumeTask(key, attempt + 1), 2500)
  }
}

onMounted(() => resumeTask())

const handleSubmit = async () => {
  if (!canSubmit.value) return
  isLoading.value = true
  activePane.value = 'report'
  error.value = ''
  result.value = ''
  traceResult.value = null
  progressEvents.value = []
  historyRecord.value = null
  revisionMessage.value = ''
  try {
    let image = imageBase64.value
    if (!image.startsWith('data:')) {
      const url = new URL(image, window.location.origin)
      if (url.origin !== window.location.origin) throw new Error('图片地址不可用')
      const response = await fetch(url, { credentials: 'same-origin' })
      if (!response.ok) throw new Error('原图已不可用，请重新上传')
      image = await fileToBase64(await response.blob())
    }
    const { id } = await submitInspection(image, imageName.value, createRequestId())
    if (!disposed) await resumeTask(id)
  } catch (err) {
    if (disposed) return
    if (err.status === 409) {
      imageBase64.value = ''
      return resumeTask()
    }
    failed(err.message || '检测失败，请重试')
  }
}

const currentReportDocument = computed(() => (
  historyRecord.value?.effectiveReportDocument || null
))
const modelReportDocument = computed(() => (
  historyRecord.value?.modelReportDocument || currentReportDocument.value
))
const latestRevisionId = computed(() => (
  historyRecord.value?.reportRevisionSummary?.latest?.id || ''
))

onBeforeUnmount(() => {
  disposed = true
  clearTimeout(retryTimer)
  abortController.value?.abort()
})
</script>

<template>
  <div class="inspect">
    <div class="inspect__container container">
      <!-- Header -->
      <header class="inspect__header">
        <div>
          <h1 class="inspect__title">智能检测</h1>
          <p class="inspect__subtitle">消防设施识别与隐患核验</p>
        </div>
        <div class="inspect__switch" role="group" aria-label="检测视图">
          <button :aria-pressed="activePane === 'image'" @click="activePane = 'image'">图片</button>
          <button :aria-pressed="activePane === 'report'" @click="activePane = 'report'">报告</button>
        </div>
        <ModelHeartbeat ref="heartbeat" @blocked="modelBlocked = $event" />
      </header>

      <!-- Main Content -->
      <div class="inspect__content" :data-pane="activePane">
        <!-- Input Section -->
        <div class="inspect__input-section inspect__card card">
            <h2 class="inspect__card-title">
              <svg width="20" height="20" viewBox="0 0 24 24" fill="none">
                <path d="M4 16l4.586-4.586a2 2 0 012.828 0L16 16m-2-2l1.586-1.586a2 2 0 012.828 0L20 14"
                      stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/>
                <path d="M14 8h.01" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>
                <rect x="3" y="4" width="18" height="16" rx="2" stroke="currentColor" stroke-width="1.5"/>
              </svg>
              上传消防设施图片
            </h2>
            <ImageUploader
              ref="uploader"
              :locked="restoring || isLoading || !!editingReport"
              fill
              @upload="handleImageUpload"
              @remove="handleImageRemove"
            />

          <div class="inspect__actions">
            <button
              class="btn btn-primary btn-lg inspect__submit"
              :disabled="!canSubmit"
              @click="handleSubmit"
            >
              <template v-if="isLoading">
                <LoadingSpinner size="sm" />
                <span>分析中...</span>
              </template>
              <template v-else>
                <svg width="20" height="20" viewBox="0 0 24 24" fill="none">
                  <path d="M21 21l-6-6m2-5a7 7 0 11-14 0 7 7 0 0114 0z"
                        stroke="currentColor" stroke-width="2"
                        stroke-linecap="round" stroke-linejoin="round"/>
                </svg>
                <span>开始检测</span>
              </template>
            </button>

            <button
              v-if="result || error"
              :disabled="!!editingReport"
              class="btn btn-secondary btn-lg"
              @click="uploader.clear()"
            >
              重新检测
            </button>
          </div>
        </div>

        <!-- Result Section -->
        <div class="inspect__result-section">
          <div class="inspect__card card inspect__result-card">
            <div class="inspect__report-heading">
              <h2 class="inspect__card-title">
                <svg width="20" height="20" viewBox="0 0 24 24" fill="none">
                  <path d="M9 12h6m-6 4h6m2 5H7a2 2 0 01-2-2V5a2 2 0 012-2h5.586a1 1 0 01.707.293l5.414 5.414a1 1 0 01.293.707V19a2 2 0 01-2 2z"
                        stroke="currentColor" stroke-width="1.5"
                        stroke-linecap="round" stroke-linejoin="round"/>
                </svg>
                检测报告
              </h2>
              <button
                v-if="result && historyRecord?.id && !isLoading && !editingReport"
                class="inspect__edit-report"
                type="button"
                @click="openReview(historyRecord)"
              >
                <ClipboardCheck :size="17" />
                人工复核
              </button>
            </div>

            <!-- Error State -->
            <div v-if="error" class="inspect__error">
              <svg width="48" height="48" viewBox="0 0 24 24" fill="none">
                <path d="M12 8v4m0 4h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z"
                      stroke="currentColor" stroke-width="1.5"
                      stroke-linecap="round" stroke-linejoin="round"/>
              </svg>
              <p>{{ error }}</p>
            </div>

            <!-- Result State -->
            <div v-else-if="result || isLoading" :key="editingReport ? 'edit' : 'view'" class="inspect__result">
              <div v-if="isLoading && result" class="inspect__streaming-status">
                <LoadingSpinner size="sm" />
                <span>AI 正在流式生成检测报告...</span>
              </div>
              <p v-if="revisionMessage && !editingReport" class="inspect__revision-message">{{ revisionMessage }}</p>
              <ReportEditor
                v-if="editingReport && currentReportDocument && modelReportDocument"
                class="inspect__editor"
                :model-value="currentReportDocument"
                :model-document="modelReportDocument"
                :base-revision-id="latestRevisionId"
                :saving="revisionSaving"
                :error="revisionError"
                @save="saveReportRevision"
                @cancel="closeReview"
              />
              <ReportViewer
                v-else-if="result"
                class="inspect__result-content"
                :image="imageBase64"
                :image-name="imageName"
                :document="currentReportDocument"
                :text="result"
                :review-status="reviewLabel(historyRecord?.reportRevisionSummary)"
              />
              <div v-if="false && traceResult" class="inspect__trace-card">
                <div class="inspect__trace-head">
                  <strong>&#x672c;&#x6b21;&#x94fe;&#x8def;&#x8ffd;&#x8e2a;</strong>
                  <span>&#x603b;&#x8017;&#x65f6; {{ formatDuration(traceResult.summary?.totalDurationMs) }}</span>
                </div>
                <div class="inspect__trace-stages">
                  <div
                    v-for="stage in traceStages"
                    :key="stage.name"
                    :class="['inspect__trace-stage', `inspect__trace-stage--${stage.status || 'ok'}`]"
                  >
                    <div>
                      <strong>{{ stage.title }}</strong>
                      <span>{{ stageStatusText(stage) }} &middot; {{ formatDuration(stage.durationMs) }}</span>
                    </div>
                    <p>{{ stageMainText(stage) }}</p>
                  </div>
                </div>
                <div v-if="traceIssues.length" class="inspect__trace-issues">
                  <strong>&#x9700;&#x8981;&#x5173;&#x6ce8;</strong>
                  <span v-for="issue in traceIssues" :key="issue.type">{{ issue.title }}</span>
                </div>
              </div>
              <div v-if="isLoading && !result" class="inspect__loading">
                <div class="inspect-progress">
                  <div class="inspect-progress__head">
                    <div class="inspect-progress__pulse" aria-hidden="true">
                      <span></span>
                    </div>
                    <div>
                      <span>检测进行中</span>
                      <strong>{{ latestProgress.label }}</strong>
                      <p>{{ latestProgress.detail }}</p>
                    </div>
                  </div>

                  <ol class="inspect-progress__steps">
                    <li
                      v-for="(stage, index) in visibleProgressStages"
                      :key="stage.id"
                      :class="`is-${progressStatus(stage)}`"
                    >
                      <span class="inspect-progress__index">
                        <svg v-if="progressStatus(stage) === 'complete'" width="14" height="14" viewBox="0 0 24 24" fill="none">
                          <path d="M5 12.5l4 4L19 7" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>
                        </svg>
                        <template v-else>{{ String(index + 1).padStart(2, '0') }}</template>
                      </span>
                      <span>
                        <strong>{{ stage.label }}</strong>
                        <small>{{ stage.hint }}</small>
                      </span>
                    </li>
                  </ol>

                  <div v-if="tokenSnapshot.totalTokens" class="inspect-progress__metrics">
                    <span>
                      <small>输入 Token</small>
                      <strong>{{ tokenSnapshot.inputTokens || 0 }}</strong>
                    </span>
                    <span>
                      <small>输出 Token</small>
                      <strong>{{ tokenSnapshot.outputTokens || 0 }}</strong>
                    </span>
                    <span>
                      <small>输出速率</small>
                      <strong>{{ tokenSnapshot.outputTokensPerSecond || 0 }} t/s</strong>
                    </span>
                  </div>
                </div>
              </div>
            </div>

            <!-- Empty State -->
            <div v-else class="inspect__empty">
              <svg width="64" height="64" viewBox="0 0 24 24" fill="none">
                <path d="M9 5H7a2 2 0 00-2 2v12a2 2 0 002 2h10a2 2 0 002-2V7a2 2 0 00-2-2h-2M9 5a2 2 0 002 2h2a2 2 0 002-2M9 5a2 2 0 012-2h2a2 2 0 012 2"
                      stroke="currentColor" stroke-width="1.5"
                      stroke-linecap="round" stroke-linejoin="round"/>
              </svg>
              <p>暂无检测报告</p>
            </div>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.inspect {
  --panel-gap: clamp(12px, 2.3dvh, 20px);
  padding: var(--panel-gap) 0 max(var(--panel-gap), env(safe-area-inset-bottom));
  background: var(--bg-secondary);
}

.inspect__container {
  height: 100%;
  display: grid;
  grid-template-rows: auto minmax(0, 1fr);
  gap: var(--panel-gap);
}

.inspect__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 16px;
  text-align: left;
}

.inspect__title {
  font-size: var(--font-size-2xl);
  line-height: 1.3;
  font-weight: 700;
  color: var(--text-primary);
}

.inspect__subtitle {
  margin-top: 4px;
  font-size: var(--font-size-sm);
  color: var(--text-secondary);
}

.inspect__switch {
  display: none;
}

.inspect__content {
  display: grid;
  grid-template: minmax(0, 1fr) / repeat(2, minmax(0, 1fr));
  gap: var(--panel-gap);
}

.inspect__input-section {
  display: grid;
  grid-template-rows: auto minmax(0, 1fr) auto;
  gap: var(--panel-gap);
}

.inspect__card {
  padding: var(--panel-gap);
}

.inspect__card-title {
  display: flex;
  align-items: center;
  gap: var(--spacing-sm);
  font-size: var(--font-size-lg);
  font-weight: 600;
  color: var(--text-primary);
  min-height: 32px;
}

.inspect__card-title svg {
  color: var(--color-primary);
}

.inspect__actions {
  display: flex;
  gap: 12px;
}

.inspect__submit {
  flex: 1;
}

.inspect__submit:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.inspect__result-card {
  height: 100%;
  display: flex;
  flex-direction: column;
  gap: var(--panel-gap);
}

.inspect__loading,
.inspect__error,
.inspect__empty {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  text-align: center;
  min-height: 0;
  padding: 0;
  overflow-wrap: anywhere;
}

.inspect__loading {
  min-height: 100%;
  align-items: stretch;
  justify-content: flex-start;
  text-align: left;
}

.inspect-progress {
  flex: 1;
  display: flex;
  flex-direction: column;
  width: 100%;
  padding: var(--panel-gap);
  border: 1px solid #eadfdd;
  border-radius: var(--radius-lg);
  background: #fcfbfa;
}

.inspect-progress__head {
  display: grid;
  grid-template-columns: 40px minmax(0, 1fr);
  gap: 14px;
  align-items: start;
  padding-bottom: 18px;
  border-bottom: 1px solid #ebe4e2;
}

.inspect-progress__pulse {
  display: grid;
  width: 38px;
  height: 38px;
  place-items: center;
  border-radius: 50%;
  background: #f8e8e6;
}

.inspect-progress__pulse span {
  width: 10px;
  height: 10px;
  border-radius: 50%;
  background: var(--color-primary);
  box-shadow: 0 0 0 0 rgba(204, 70, 61, .28);
  animation: progress-pulse 1.8s ease-out infinite;
}

.inspect-progress__head > div:last-child > span {
  color: var(--color-primary);
  font-size: 11px;
  font-weight: 700;
}

.inspect-progress__head strong {
  display: block;
  margin-top: 3px;
  color: var(--text-primary);
  font-size: 17px;
}

.inspect-progress__head p {
  margin-top: 5px;
  color: var(--text-secondary);
  font-size: 13px;
  line-height: 1.6;
}

.inspect-progress__steps {
  display: grid;
  flex: 1;
  grid-auto-rows: minmax(min-content, 1fr);
  gap: 0;
  margin: 18px 0 0;
  padding: 0;
  list-style: none;
}

.inspect-progress__steps li {
  position: relative;
  display: grid;
  grid-template-columns: 28px minmax(0, 1fr);
  gap: 12px;
  min-height: 50px;
  color: var(--text-tertiary);
}

.inspect-progress__steps li:not(:last-child)::after {
  content: '';
  position: absolute;
  top: 27px;
  bottom: 2px;
  left: 13px;
  width: 1px;
  background: #e5dddb;
}

.inspect-progress__index {
  z-index: 1;
  display: grid;
  width: 28px;
  height: 28px;
  place-items: center;
  border: 1px solid #ded7d5;
  border-radius: 50%;
  background: #fff;
  color: #a39b99;
  font-size: 10px;
  font-weight: 700;
}

.inspect-progress__steps strong,
.inspect-progress__steps small {
  display: block;
}

.inspect-progress__steps strong {
  padding-top: 2px;
  color: inherit;
  font-size: 14px;
}

.inspect-progress__steps small {
  margin-top: 3px;
  color: var(--text-tertiary);
  font-size: 11px;
}

.inspect-progress__steps .is-running {
  color: var(--text-primary);
}

.inspect-progress__steps .is-running .inspect-progress__index {
  border-color: var(--color-primary);
  background: var(--color-primary);
  color: #fff;
  box-shadow: 0 0 0 4px #f8e8e6;
}

.inspect-progress__steps .is-complete {
  color: #4e665d;
}

.inspect-progress__steps .is-complete .inspect-progress__index {
  border-color: #cfe1d8;
  background: #e7f2ec;
  color: #36765b;
}

.inspect-progress__metrics {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 1px;
  overflow: hidden;
  margin-top: 2px;
  border: 1px solid #e8e0de;
  border-radius: var(--radius-md);
  background: #e8e0de;
}

.inspect-progress__metrics span {
  padding: 10px 12px;
  background: #fff;
}

.inspect-progress__metrics small,
.inspect-progress__metrics strong {
  display: block;
}

.inspect-progress__metrics small {
  color: var(--text-tertiary);
  font-size: 10px;
}

.inspect-progress__metrics strong {
  margin-top: 2px;
  color: var(--text-primary);
  font-size: 13px;
}

@keyframes progress-pulse {
  70% { box-shadow: 0 0 0 9px rgba(204, 70, 61, 0); }
  100% { box-shadow: 0 0 0 0 rgba(204, 70, 61, 0); }
}

.inspect__empty svg,
.inspect__error svg {
  color: var(--color-gray-300);
  margin-bottom: var(--spacing-md);
}

.inspect__empty p {
  color: var(--text-tertiary);
  line-height: 1.8;
}

.inspect__error svg {
  color: var(--color-error);
}

.inspect__error p {
  color: var(--color-error);
  font-weight: 500;
  max-height: 100%;
  overflow: auto;
}

.inspect__result {
  flex: 1;
  min-height: 0;
  overflow: auto;
  overscroll-behavior: contain;
  overflow-wrap: anywhere;
  container: report / size;
}

.inspect__editor {
  margin: 0;
  padding: 0;
  border: none;
  background: transparent;
}

.inspect__editor :deep(.report-editor__fields .report-editor__segments) {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
}

.inspect__editor :deep(.report-editor__segments span) {
  padding: 0 4px;
}

@container report (width < 480px) {
  .inspect__editor :deep(.report-editor__fields .report-editor__segments) {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .inspect__editor :deep(.report-editor__button) {
    padding-inline: 8px;
    font-size: var(--font-size-sm);
  }
}

.inspect__streaming-status {
  display: flex;
  align-items: center;
  gap: var(--spacing-sm);
  margin-bottom: var(--spacing-md);
  padding: var(--spacing-sm) var(--spacing-md);
  background: var(--color-primary-subtle);
  border-radius: var(--radius-md);
  color: var(--color-primary-dark);
  font-size: var(--font-size-sm);
  position: sticky;
  top: 0;
}

.inspect__report-heading {
  display: flex;
  flex: none;
  align-items: center;
  justify-content: space-between;
  gap: var(--spacing-md);
}

.inspect__edit-report {
  display: inline-flex;
  min-height: 38px;
  align-items: center;
  gap: 7px;
  padding: 0 13px;
  border: 1px solid var(--color-gray-200);
  border-radius: 6px;
  background: #fff;
  color: var(--text-secondary);
  font: inherit;
  font-size: 14px;
  font-weight: 650;
  cursor: pointer;
  transition: border-color 150ms ease, color 150ms ease, background 150ms ease;
}

.inspect__edit-report:hover {
  border-color: var(--color-primary);
  background: var(--color-primary-subtle);
  color: var(--color-primary-dark);
}

.inspect__revision-message {
  margin-bottom: var(--panel-gap);
  padding: 10px 12px;
  border-left: 3px solid #d79b2e;
  background: #fff8eb;
  color: #815b18;
  font-size: 14px;
}


.inspect__trace-card {
  margin-top: var(--spacing-md);
  padding: var(--spacing-md);
  border: 1px solid var(--color-gray-200);
  border-radius: var(--radius-lg);
  background: var(--bg-secondary);
}

.inspect__trace-head,
.inspect__trace-stage > div {
  display: flex;
  justify-content: space-between;
  gap: var(--spacing-md);
  align-items: center;
}

.inspect__trace-head span,
.inspect__trace-stage span,
.inspect__trace-stage p {
  color: var(--text-secondary);
  font-size: var(--font-size-sm);
}

.inspect__trace-stages {
  display: grid;
  gap: var(--spacing-sm);
  margin-top: var(--spacing-md);
}

.inspect__trace-stage {
  padding: var(--spacing-sm) var(--spacing-md);
  border-left: 4px solid var(--color-success);
  background: var(--bg-primary);
  border-radius: var(--radius-md);
}

.inspect__trace-stage--warn {
  border-left-color: #f59e0b;
}

.inspect__trace-stage--error {
  border-left-color: var(--color-primary);
}

.inspect__trace-stage--skipped {
  border-left-color: var(--color-gray-400);
  background: var(--bg-tertiary);
}

.inspect__trace-stage p {
  margin: var(--spacing-xs) 0 0;
  overflow-wrap: anywhere;
}

.inspect__trace-issues {
  display: flex;
  flex-wrap: wrap;
  gap: var(--spacing-xs);
  margin-top: var(--spacing-md);
  align-items: center;
}

.inspect__trace-issues span {
  padding: 3px var(--spacing-sm);
  border-radius: var(--radius-full);
  background: #fff1f2;
  color: var(--color-primary-dark);
  font-size: var(--font-size-xs);
}

/* 按面板可用高度收紧进度，不受浏览器工具栏、模型提示换行影响。 */
@container report (height < 580px) {
  .inspect-progress {
    padding: 14px;
  }
  .inspect-progress__head {
    padding-bottom: 12px;
  }
  .inspect-progress__steps {
    margin-top: 12px;
  }
  .inspect-progress__metrics span {
    padding: 6px 8px;
  }
}

@container report (height < 510px) {
  .inspect-progress__steps li {
    min-height: 36px;
  }
  .inspect-progress__steps small {
    display: none;
  }
}

@container report (height < 410px) {
  .inspect-progress {
    padding: 10px;
  }
  .inspect-progress__head > div:last-child > span,
  .inspect-progress__head p {
    display: none;
  }
  .inspect-progress__head {
    align-items: center;
    padding-bottom: 6px;
  }
}

@container report (height < 360px) {
  .inspect-progress__steps {
    display: flex;
    align-items: center;
    margin: 10px 0;
  }
  .inspect-progress__steps li {
    display: flex;
    align-items: center;
    flex: 1;
  }
  .inspect-progress__steps li:last-child {
    flex: none;
  }
  .inspect-progress__steps li:not(:last-child)::after {
    inset: 50% 0 auto 28px;
    width: auto;
    height: 1px;
  }
  .inspect-progress__steps li > span:last-child {
    position: absolute;
    clip-path: inset(50%);
    width: 1px;
    height: 1px;
    overflow: hidden;
  }
}

@container report (height < 185px) {
  .inspect-progress__metrics {
    display: none;
  }
  .inspect-progress__steps {
    margin: 5px 0 0;
  }
}

@media (max-width: 800px) {
  .inspect {
    --panel-gap: 12px;
  }
  .inspect__title {
    font-size: var(--font-size-xl);
  }
  .inspect__subtitle {
    display: none;
  }
  .inspect__switch {
    display: flex;
    background: var(--bg-tertiary);
    padding: 3px;
    border-radius: var(--radius-lg);
  }
  .inspect__switch button {
    width: 64px;
    height: 32px;
    font-size: var(--font-size-sm);
    color: var(--text-secondary);
    border-radius: var(--radius-md);
  }
  .inspect__switch button[aria-pressed="true"] {
    color: var(--color-primary-dark);
    font-weight: 600;
    background: var(--bg-primary);
    box-shadow: var(--shadow-sm);
  }
  .inspect__content {
    grid-template-columns: minmax(0, 1fr);
  }
  .inspect__content[data-pane="image"] .inspect__result-section,
  .inspect__content[data-pane="report"] .inspect__input-section {
    display: none;
  }
  .inspect__actions .btn {
    padding-inline: 12px;
    font-size: var(--font-size-sm);
  }
}

@media (max-height: 540px) {
  .inspect {
    --panel-gap: 8px;
  }
  .inspect__subtitle,
  .inspect__input-section .inspect__card-title {
    display: none;
  }
  .inspect__input-section {
    grid-template-rows: minmax(0, 1fr) auto;
  }
  .inspect__actions .btn {
    min-height: 38px;
  }
}

@media (min-width: 570px) and (max-width: 800px) and (max-height: 480px) {
  .inspect__header > div:first-child {
    display: none;
  }
  .inspect__header :deep(.pulse) {
    flex: 1;
  }
}

@media (max-width: 640px) {
  .inspect__report-heading {
    align-items: flex-start;
  }

  .inspect__edit-report {
    flex: 0 0 auto;
    padding: 0 10px;
  }
}
</style>
