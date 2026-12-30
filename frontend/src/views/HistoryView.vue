<script setup>
import { fetchInspectionTask } from '@/api'
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { ChevronLeft, ChevronRight, ChevronsLeft, ChevronsRight, ImageOff, RotateCcw, Trash2, ChevronDown, ClipboardCheck, FileText, History, Workflow, X } from 'lucide-vue-next'
import {
  clearInspectionHistory,
  deleteInspectionHistory,
  fetchInspectionHistory
} from '@/api'
import ReportViewer from '@/components/report/ReportViewer.vue'
import { verdictLabels } from '@/components/report/verdict'
import { reviewKind, reviewLabel, reviewLabels, useReportReview } from '@/components/report/review'
import ReportRevisionDialog from '@/components/report/ReportRevisionDialog.vue'
import RevisionTimeline from '@/components/report/RevisionTimeline.vue'
import ComponentLegend from '@/components/history/ComponentLegend.vue'
import ComponentOverlay from '@/components/history/ComponentOverlay.vue'
import ReviewBadge from '@/components/history/ReviewBadge.vue'

const ui = {
  image: '检测图片',
  clearAll: '\u6e05\u7a7a\u5386\u53f2',
  clearConfirm: '\u786e\u5b9a\u6e05\u7a7a\u6240\u6709\u68c0\u6d4b\u5386\u53f2\u5417\uff1f',
  yoloPreview: '\u7ec4\u4ef6\u6807\u8bb0',
  loading: '\u6b63\u5728\u8bfb\u53d6\u68c0\u6d4b\u5386\u53f2...',
  empty: '\u6682\u65e0\u68c0\u6d4b\u5386\u53f2\uff0c\u5b8c\u6210\u4e00\u6b21\u667a\u80fd\u68c0\u6d4b\u540e\u4f1a\u81ea\u52a8\u51fa\u73b0\u5728\u8fd9\u91cc\u3002',
  compliant: '\u5408\u683c',
  nonCompliant: '\u4e0d\u5408\u683c',
  unknown: '\u672a\u77e5',
  scope: '\u68c0\u67e5\u8303\u56f4',
  labels: '\u9690\u60a3\u6807\u7b7e',
  noLabels: '\u65e0\u9690\u60a3\u6807\u7b7e',
  report: '\u5b8c\u6574\u62a5\u544a',
  query: '\u68c0\u6d4b\u4efb\u52a1',
  createdAt: '\u68c0\u6d4b\u65f6\u95f4',
  firstPage: '\u9996\u9875',
  previous: '\u4e0a\u4e00\u9875',
  next: '\u4e0b\u4e00\u9875',
  lastPage: '\u672b\u9875',
  deleteConfirm: '\u786e\u5b9a\u5220\u9664\u8fd9\u6761\u68c0\u6d4b\u5386\u53f2\u5417\uff1f',
  traceTitle: '\u5904\u7406\u8bb0\u5f55',
  traceEmpty: '\u6682\u65e0\u5904\u7406\u8bb0\u5f55',
}
const filters = ref({ verdict: '', review_status: '', q: '' })
const page = ref(1)
const pageSize = ref(0)
const payload = ref({ records: [], total: 0, page: 1, pages: 1 })
const loading = ref(false)
const error = ref('')
const selectedImage = ref(null)
const deletingId = ref('')
const clearingAll = ref(false)
const failedImages = ref(new Set())

const loadHistory = async () => {
  const ticket = ++requestId
  loading.value = true
  error.value = ''
  try {
    const result = await fetchInspectionHistory({
      ...filters.value,
      page: page.value,
      page_size: pageSize.value
    })
    if (ticket !== requestId) return
    if (page.value > (result.pages || 1)) {
      page.value = result.pages || 1
      return
    }
    payload.value = result
    if (activeId.value && !result.records.some(item => item.id === activeId.value)) activeId.value = ''
  } catch (err) {
    if (ticket === requestId) error.value = err.message || 'load history failed'
  } finally {
    if (ticket === requestId) loading.value = false
  }
}

const setPage = (target) => {
  activeId.value = ''
  revisionMessage.value = ''
  const pages = payload.value.pages || 1
  page.value = Math.max(1, Math.min(pages, target))
}

const goPage = (direction) => setPage(page.value + direction)

const resetFilters = () => {
  filters.value = { verdict: '', review_status: '', q: '' }
  page.value = 1
}

const labelsOf = (record) => {
  const labels = [...(record.labels || []), ...(record.suspectedLabels || []).map(label => '疑似：' + label)]
  return labels.length ? labels : [record.verdict === verdictLabels.suspected ? '疑似线索见报告' : ui.noLabels]
}
const traceStagesOf = (record) => record.trace?.stages || []
const traceIssuesOf = (record) => record.trace?.summary?.issues || []
const formatDuration = (value) => value == null ? '未记录' :
  (value >= 1000 ? `${(value / 1000).toFixed(1)} 秒` : `${value} ms`)
const totalDurationOf = (record) => {
  const durations = traceStagesOf(record).map(s => s.durationMs).filter(Number.isFinite)
  return formatDuration(record.trace?.summary?.totalDurationMs ??
    (durations.length ? durations.reduce((sum, n) => sum + n, 0) : null))
}
const stageStatusText = (stage) => {
  if (stage?.superseded) return '\u672a\u91c7\u7eb3'
  if (stage?.status === 'warn') return '\u63d0\u9192'
  if (stage?.status === 'error') return '\u5f02\u5e38'
  if (stage?.status === 'skipped') return '\u8df3\u8fc7'
  return '\u6b63\u5e38'
}
const stageTitleOf = (stage) => {
  if (stage.name === 'image_type_review') return '设施类型确认'
  const name = String(stage?.name || '').toLowerCase()
  const signal = `${name} ${String(stage?.title || '').toLowerCase()}`
  if (name === 'qwen_first') return 'A \u00b7 \u57fa\u7840\u5206\u6790'
  if (signal.includes('missing') || signal.includes('\u7f3a\u5931')) return 'R1 \u00b7 \u5b8c\u6574\u6027\u6821\u9a8c'
  if (signal.includes('kink') || signal.includes('hose') || signal.includes('\u6298\u5f2f') || signal.includes('\u5f2f\u6298')) return 'R2 \u00b7 \u72b6\u6001\u6821\u9a8c'
  if (signal.includes('direction') || signal.includes('outlet') || signal.includes('\u65b9\u5411')) return 'R3 \u00b7 \u5b89\u88c5\u6821\u9a8c'
  if (name.startsWith('yolo_')) return 'B \u00b7 \u7279\u5f81\u6838\u9a8c'
  if (name.includes('review') || name.includes('judge')) return 'C \u00b7 \u4e00\u81f4\u6027\u6821\u9a8c'
  return 'C \u00b7 \u7ed3\u679c\u6821\u9a8c'
}
const issueTitleOf = (issue) => {
  const text = `${issue?.type || ''} ${issue?.title || ''}`.toLowerCase()
  if (text.includes('qwen') || text.includes('\u521d\u68c0')) return '\u521d\u6b65\u7ed3\u8bba\u5df2\u6821\u6b63'
  if (text.includes('yolo') || text.includes('\u68c0\u51fa')) return '\u5019\u9009\u8bc1\u636e\u672a\u91c7\u7eb3'
  if (text.includes('\u7f6e\u4fe1') || text.includes('confidence')) return '\u6821\u9a8c\u7f6e\u4fe1\u4e0d\u8db3'
  if (text.includes('\u7f3a\u5931') || text.includes('missing')) return '\u5b8c\u6574\u6027\u7ed3\u679c\u5df2\u590d\u67e5'
  return '\u9636\u6bb5\u7ed3\u679c\u5df2\u8c03\u6574'
}
const traceIssueTextOf = (record) => traceIssuesOf(record).map(issueTitleOf).join('、')
const stageMainText = (stage, record) => {
  if (stage.name === 'image_type_review') {
    return record.identityNote?.reason || (stage.inspectionType === 'unknown' ? '未确认设施类型' : '已确认设施类型')
  }
  if (stage.name === 'qwen_first') {
    const output = stage.output || {}
    return `${output.verdict || '\u672a\u89e3\u6790\u7ed3\u8bba'} / ${(output.labels || []).join('\uff1b') || '\u65e0\u6807\u7b7e'}`
  }
  if (String(stage.name || '').startsWith('yolo_')) {
    const summary = `\u8bc6\u522b\u5230 ${stage.detectionCount || 0} \u9879\u7ec4\u4ef6\u8bc1\u636e / ${(stage.labels || []).join('\uff1b') || '\u65e0\u6807\u7b7e'}`
    return stage.superseded ? `\u8be5\u9636\u6bb5\u7ed3\u679c\u672a\u91c7\u7eb3\uff1a${summary}` : summary
  }
  const output = stage.output || {}
  return `${output.verdict || '\u672a\u89e3\u6790\u7ed3\u8bba'} / ${(output.labels || []).join('\uff1b') || '\u65e0\u6807\u7b7e'}`
}
const previewUrlOf = (record) => {
  const thumb = record?.previewImageUrl
  return thumb && !failedImages.value.has(thumb) ? thumb : record?.imageUrl || ''
}
const fullUrlOf = (record) => record.imageUrl && !failedImages.value.has(record.imageUrl)
  ? record.imageUrl : previewUrlOf(record)

const yoloBoxesOf = (record) => {
  const width = Number(record?.yolo?.imageWidth || 0)
  const height = Number(record?.yolo?.imageHeight || 0)
  return (record?.yolo?.detections || []).map((item, index) => {
    let coords = Array.isArray(item?.bboxNorm) ? item.bboxNorm : []
    if (coords.length !== 4 && width > 0 && height > 0 && Array.isArray(item?.bbox) && item.bbox.length === 4) {
      coords = [
        Number(item.bbox[0]) / width,
        Number(item.bbox[1]) / height,
        Number(item.bbox[2]) / width,
        Number(item.bbox[3]) / height
      ]
    }
    if (coords.length !== 4) return null
    if (!coords.every(value => value != null && Number.isFinite(Number(value)))) return null
    const [x1, y1, x2, y2] = coords.map((value) => Math.max(0, Math.min(1, Number(value))))
    if (x2 <= x1 || y2 <= y1) return null
    const raw = item?.confidence
    const confidence = typeof raw === 'string' && raw.trim() ? Number(raw) : raw
    const label = item?.className || item?.label || item?.component || ui.yoloPreview
    return {
      id: `${record?.id || 'record'}-${index}`,
      index: index + 1,
      label,
      score: Number.isFinite(confidence) && confidence >= 0 && confidence <= 1
        ? `${(confidence * 100).toFixed(1)}%` : '未记录',
      coords: [x1, y1, x2, y2],
      style: {
        left: `${x1 * 100}%`, top: `${y1 * 100}%`,
        width: `${(x2 - x1) * 100}%`, height: `${(y2 - y1) * 100}%`
      }
    }
  }).filter(Boolean)
}

const cards = computed(() => (payload.value.records || []).map(record => ({
  record, boxes: yoloBoxesOf(record)
})))
const imageStyleOf = (record) => {
  const width = Number(record?.yolo?.imageWidth || 0)
  const height = Number(record?.yolo?.imageHeight || 0)
  if (width > 0 && height > 0) {
    return { aspectRatio: `${width} / ${height}`, '--image-ratio': width / height }
  }
  return {}
}

const openImage = (record) => {
  if (previewUrlOf(record)) selectedImage.value = record
}
const closeImage = () => {
  selectedImage.value = null
}
const markImageFailed = (url) => {
  failedImages.value = new Set([...failedImages.value, url])
}
const canShowImage = (record) => {
  const url = previewUrlOf(record)
  return Boolean(url && !failedImages.value.has(url))
}

const reportRevisionCount = (record) => Number(record?.reportRevisionSummary?.count || 0)
const hasReportCorrection = (record) => Boolean(record?.reportRevisionSummary?.hasCorrection)
const modelVerdictOf = record => record.modelVerdict || verdictLabels[record.modelReportDocument?.verdict]
const reportSource = record => ({
  pending: '模型原稿',
  confirmed: '模型原稿 · 人工已确认',
  edited: '修订稿 · 与原判一致',
  rejudged: '人工改判稿',
  restored: '模型原稿 · 已恢复'
})[reviewKind(record.reportRevisionSummary)]
const findingsChanged = (record) => record.reportRevisionSummary?.findingsChanged ?? hasReportCorrection(record)
const latestReportRevision = (record) => record?.reportRevisionSummary?.latest || null
const reportRevisionsOf = (record) => record?.reportRevisions || []
const reviewNoteOf = (record) => latestReportRevision(record)?.reviewNote || ''

const {
  revisionRecord, revisionSaving, revisionError, revisionMessage, openReview, closeReview, saveReportRevision
} = useReportReview((id, state) => {
  const current = payload.value.records.find(record => record.id === id)
  if (current) Object.assign(current, state)
  // 修订后可能不再符合筛选条件，重新取本页的总数、标签和当前页码。
  loadHistory()
})
const deleteRecord = async (record) => {
  if (!record?.id || !window.confirm(ui.deleteConfirm)) return
  deletingId.value = record.id
  error.value = ''
  try {
    await deleteInspectionHistory(record.id)
    activeId.value = ''
    if (payload.value.records.length === 1 && page.value > 1) {
      page.value -= 1
    } else {
      await loadHistory()
    }
  } catch (err) {
    error.value = err.message || 'delete history failed'
  } finally {
    deletingId.value = ''
  }
}


const clearAllHistory = async () => {
  if (!payload.value.records.length || !window.confirm(ui.clearConfirm)) return
  clearingAll.value = true
  error.value = ''
  try {
    await clearInspectionHistory()
    selectedImage.value = null
    activeId.value = ''
    page.value = 1
    payload.value = { records: [], total: 0, page: 1, pages: 1 }
    failedImages.value = new Set()
    await loadHistory()
  } catch (err) {
    error.value = err.message || 'clear history failed'
  } finally {
    clearingAll.value = false
  }
}


const grid = ref(null)
const activeId = ref('')
const active = computed(() => cards.value.find(({ record }) => record.id === activeId.value))
// 详情和放大预览共用显示状态。相同名称的不同实例以框 ID 区分，不改检测数据。
const showAll = ref(false)
const selectedBox = ref('')
const overlayBoxes = computed(() => {
  const boxes = active.value?.boxes || []
  if (selectedBox.value) return boxes.filter(box => box.id === selectedBox.value)
  return showAll.value ? boxes : []
})
function toggleBoxes(show) {
  selectedBox.value = ''
  showAll.value = show
}
function selectBox(id) {
  selectedBox.value = selectedBox.value === id ? '' : id
}
watch(activeId, () => {
  toggleBoxes(false)
  closeImage()
})
const columns = ref(1)
const rows = ref(1)
let observer
let touchOrigin
let requestId = 0

// 以实际剩余高度分页，旋转或缩放后保留当前记录所在页。
function resizePage([{ contentRect: { width, height } }]) {
  if (!width || !height) return
  const offset = (page.value - 1) * pageSize.value + Math.max(0, cards.value.indexOf(active.value))
  columns.value = width >= 940 ? 3 : width >= 610 ? 2 : 1
  rows.value = height >= 760 ? 3 : height >= 464 ? 2 : 1
  pageSize.value = rows.value * columns.value
  page.value = Math.floor(offset / pageSize.value) + 1
}

function onKey(event) {
  if (revisionRecord.value) return
  if (event.key === 'Escape') {
    if (selectedImage.value) closeImage()
    else activeId.value = ''
    return
  }
  if (selectedImage.value || activeId.value || loading.value || event.altKey || event.metaKey ||
      event.ctrlKey || event.target.closest('input, select, textarea, [contenteditable]')) return
  if (event.key === 'ArrowLeft') goPage(-1)
  if (event.key === 'ArrowRight') goPage(1)
}

function startSwipe(event) {
  touchOrigin = event.touches.length === 1 ? event.touches[0] : null
}
function endSwipe(event) {
  if (!touchOrigin || loading.value || event.touches.length) return
  const dx = event.changedTouches[0].clientX - touchOrigin.clientX
  const dy = event.changedTouches[0].clientY - touchOrigin.clientY
  if (Math.abs(dx) > 64 && Math.abs(dx) > 2 * Math.abs(dy)) goPage(dx < 0 ? 1 : -1)
  touchOrigin = null
}

function badgeStyle(record) {
  if ([ui.compliant, verdictLabels.screened].includes(record.verdict)) return 'history-badge--ok'
  if (record.verdict === ui.nonCompliant) return 'history-badge--bad'
  return record.verdict === verdictLabels.suspected ? 'history-badge--suspected' : ''
}

watch(filters, () => {
  activeId.value = ''
  revisionMessage.value = ''
  page.value = 1
}, { deep: true })
watch([page, pageSize, () => filters.value.q, () => filters.value.verdict, () => filters.value.review_status], () => {
  if (pageSize.value) loadHistory()
})
const taskLabel = ref('')
let taskTimer
let watching = true
async function showCurrentTask() {
  try {
    const { task } = await fetchInspectionTask()
    if (!watching) return
    if (task && ['running', 'queued'].includes(task.status)) {
      taskLabel.value = task.status === 'queued' ? '排队中' : '检测中'
      taskTimer = setTimeout(showCurrentTask, 3500)
      return
    }
    if (taskLabel.value && task?.status === 'done') loadHistory()
    taskLabel.value = task?.status === 'failed' ? '检测失败' : ''
  } catch {
    if (watching && taskLabel.value) taskTimer = setTimeout(showCurrentTask, 5000)
  }
}
onMounted(() => {
  showCurrentTask()
  observer = new ResizeObserver(resizePage)
  observer.observe(grid.value)
  window.addEventListener('keydown', onKey)
})
onUnmounted(() => {
  watching = false
  clearTimeout(taskTimer)
  observer.disconnect()
  window.removeEventListener('keydown', onKey)
  requestId++
})
</script>

<template>
  <div class="history-page container">
    <header class="history-toolbar">
      <h1>检测历史 <RouterLink v-if="taskLabel" class="current-task" to="/inspect">{{ taskLabel }}</RouterLink><small v-else>{{ payload.total }} 条</small></h1>
      <select v-model="filters.verdict" aria-label="检测结论">
        <option value="">全部结论</option>
        <option v-for="label in verdictLabels" :key="label" :value="label">{{ label }}</option>
      </select>
      <select v-model="filters.review_status" aria-label="复核状态">
        <option value="">全部复核状态</option>
        <option v-for="(label, key) in reviewLabels" :key="key" :value="key">{{ label }}</option>
      </select>
      <input v-model.trim="filters.q" aria-label="搜索历史" type="search" placeholder="搜索 ID、图片、标签或报告" />
      <button type="button" class="tool" title="重置筛选" aria-label="重置筛选" @click="resetFilters"><RotateCcw :size="16"/></button>
      <button type="button" class="tool danger" :title="ui.clearAll" :aria-label="ui.clearAll"
              :disabled="!payload.total || clearingAll || loading" @click="clearAllHistory"><Trash2 :size="16"/></button>
    </header>
    <div class="sheet">
      <div ref="grid" class="history-grid" :inert="!!active || loading" :aria-busy="loading"
           :style="{ '--cols':columns, '--rows':rows }" @touchstart.passive="startSwipe" @touchend.passive="endSwipe">
        <button v-for="{ record, boxes } in cards" :key="record.id" class="ticket"
                :aria-label="['查看记录 ' + record.id, record.scope, record.verdict, reviewLabel(record.reportRevisionSummary)].join('，')"
                @click="revisionMessage=''; activeId=record.id">
          <span class="thumb">
            <span v-if="canShowImage(record)" class="fit" :style="imageStyleOf(record)">
              <img :src="previewUrlOf(record)" alt="" decoding="async" @error="markImageFailed(previewUrlOf(record))" />
            </span>
            <ImageOff v-else :size="28"/>
          </span>
          <span class="row-info">
            <strong>{{ record.scope || '设施类型待确认' }}</strong>
            <span class="history-badge" :class="badgeStyle(record)">{{ record.verdict || ui.unknown }}</span>
          </span>
          <span class="row-info meta">
            <ReviewBadge :summary="record.reportRevisionSummary" />
            <time :title="record.createdText">{{ record.createdText }}</time>
            <span class="marker-count">{{ boxes.length }} 个标记</span>
            <ChevronRight :size="15" />
          </span>
        </button>
      </div>
      <div v-if="error || loading || !cards.length" role="status" class="history-status">
        {{ error || (loading ? ui.loading : (filters.review_status || filters.q || filters.verdict) ? '没有符合筛选条件的记录' : ui.empty) }}
        <button v-if="error" type="button" @click="loadHistory">重试</button>
      </div>
      <article v-if="active" :key="active.record.id" class="reading">
        <template v-for="{record,boxes} in [active]" :key="record.id">
          <header class="reading-head">
            <button class="back" @click="activeId=''"><ChevronLeft :size="16"/>返回</button>
            <strong>{{ record.id }}</strong>
            <span class="history-badge" :class="badgeStyle(record)">{{ record.verdict || ui.unknown }}</span>
            <ReviewBadge :summary="record.reportRevisionSummary" />
            <button class="tool" :disabled="!record.effectiveReportDocument" title="人工复核" aria-label="人工复核" @click="openReview(record)"><ClipboardCheck :size="16"/></button>
            <button class="tool danger" :disabled="deletingId === record.id" title="删除本条记录" aria-label="删除本条记录" @click="deleteRecord(record)"><Trash2 :size="16"/></button>
          </header>
          <div class="reading-main">
            <div class="reading-left">
              <button class="history-card__image" :style="imageStyleOf(record)" :disabled="!canShowImage(record)" title="放大图片" @click="openImage(record)">
                <img v-if="canShowImage(record)" :src="fullUrlOf(record)" :alt="record.id" @error="markImageFailed(fullUrlOf(record))" />
                <ImageOff v-else :size="28"/>
                <ComponentOverlay v-if="overlayBoxes.length && canShowImage(record)" :boxes="overlayBoxes" />
              </button>
              <ComponentLegend :boxes="boxes" :show-all="showAll" :selected="selectedBox"
                               @toggle="toggleBoxes" @select="selectBox" />
            </div>
            <div class="history-card__body">
              <p v-if="error" class="danger">{{ error }}</p>
              <p v-if="revisionMessage" role="status" class="saved">{{ revisionMessage }}</p>
              <dl class="history-card__meta">
                <div>
                  <dt>{{ ui.createdAt }}</dt>
                  <dd>{{ record.createdText }}</dd>
                </div>
                <div>
                  <dt>{{ ui.scope }}</dt>
                  <dd>{{ record.scope || (record.identityNote ? '设施类型待确认' : ui.unknown) }}</dd>
                </div>
                <div v-if="reviewKind(record.reportRevisionSummary) === 'rejudged'" class="verdict-change">
                  <dt>结论变化</dt>
                  <dd>模型原判：{{ modelVerdictOf(record) }} → 人工改判：<strong>{{ record.verdict }}</strong></dd>
                </div>
                <div>
                  <dt>{{ ui.query }}</dt>
                  <dd>{{ record.query }}</dd>
                </div>
              </dl>
              <details class="history-report" open>
                <summary class="history-action">
                  <span class="history-action__icon"><FileText :size="16" :stroke-width="2" /></span>
                  <strong class="history-action__label">{{ ui.report }}</strong>
                  <span class="history-action__meta">{{ reportSource(record) }}</span>
                  <ChevronDown class="history-action__chevron" :size="16" :stroke-width="2" />
                </summary>
                <div class="history-report__content">
                  <ReportViewer
                    :image="previewUrlOf(record)"
                    :document="record.effectiveReportDocument"
                    :text="record.effectiveResponse || record.response"
                  />
                  <details v-if="hasReportCorrection(record)" class="history-report__original">
                    <summary>查看模型原始报告</summary>
                    <ReportViewer
                      :image="previewUrlOf(record)"
                      :document="record.modelReportDocument"
                      :text="record.modelResponse || record.response"
                    />
                  </details>
                </div>
              </details>
              <p v-if="record.identityNote && !findingsChanged(record)" class="history-conflict">
                {{ record.identityNote.reason }}{{ record.identityNote.advice }}
              </p>
              <div v-else-if="!findingsChanged(record)" class="history-labels">
                <span v-for="label in labelsOf(record)" :key="`${record.id}-${label}`">{{ label }}</span>
              </div>
              <p v-else class="history-card__manual-note">报告已人工修订，以完整报告为准。</p>
              <section :class="['history-review-note', { 'history-review-note--empty': !reviewNoteOf(record) }]">
                <div class="history-review-note__heading">
                  <span class="history-review-note__icon">
                    <ClipboardCheck :size="16" :stroke-width="2" />
                  </span>
                  <strong>复核说明</strong>
                  <span v-if="latestReportRevision(record)" class="history-review-note__meta">
                    {{ latestReportRevision(record).createdText }} ·
                    {{ latestReportRevision(record).editor?.name || '当前用户' }}
                  </span>
                </div>
                <p>{{ reviewNoteOf(record) || (reportRevisionCount(record) ? '未填写复核说明。' : '当前报告待复核。') }}</p>
                <details v-if="record.reviews?.length" class="legacy-reviews">
                  <summary>旧版复核意见（{{ record.reviews.length }}）</summary>
                  <p v-for="item in record.reviews" :key="item.id">
                    <strong>{{ item.reviewer }} · {{ item.createdText }}</strong>
                    <span v-if="item.acceptModelResult != null">{{ item.acceptModelResult ? '认可原结果' : '不认可原结果' }}</span>
                    <span v-if="item.correctedVerdict">建议结论：{{ verdictLabels[item.correctedVerdict] || item.correctedVerdict }}</span>
                    <span v-if="item.correctedLabels?.length">建议标签：{{ item.correctedLabels.join('、') }}</span>
                    <span v-if="item.errorSource">错误来源：{{ item.errorSource }}</span>
                    <span v-if="item.comment">{{ item.comment }}</span>
                  </p>
                </details>
              </section>
              <details v-if="reportRevisionCount(record)" class="history-revisions">
                <summary class="history-action">
                  <span class="history-action__icon"><History :size="16" :stroke-width="2" /></span>
                  <strong class="history-action__label">复核记录</strong>
                  <span class="history-action__meta">{{ reportRevisionCount(record) }} 次复核</span>
                  <ChevronDown class="history-action__chevron" :size="16" :stroke-width="2" />
                </summary>
                <div class="history-revisions__body">
                  <RevisionTimeline :revisions="reportRevisionsOf(record)" :model-verdict="modelVerdictOf(record)" />
                </div>
              </details>
              <details class="history-trace">
                <summary class="history-action">
                  <span class="history-action__icon"><Workflow :size="16" :stroke-width="2" /></span>
                  <strong class="history-action__label">{{ ui.traceTitle }}</strong>
                  <span class="history-action__meta">
                    {{ traceStagesOf(record).length }} 个阶段 ·
                    {{ totalDurationOf(record) }}
                  </span>
                  <ChevronDown class="history-action__chevron" :size="16" :stroke-width="2" />
                </summary>
                <div v-if="traceStagesOf(record).length" class="history-trace__body">
                  <div class="history-trace__summary">
                    <span>共 {{ traceStagesOf(record).length }} 个阶段</span>
                    <span>总耗时 {{ totalDurationOf(record) }}</span>
                    <span v-if="traceIssuesOf(record).length">{{ traceIssuesOf(record).length }} 项复核关注</span>
                  </div>
                  <ol class="history-trace__timeline">
                    <li
                      v-for="stage in traceStagesOf(record)"
                      :key="`${record.id}-${stage.name}`"
                      :class="['history-trace__stage', `history-trace__stage--${stage.status || 'ok'}`]"
                    >
                      <span class="history-trace__marker" aria-hidden="true"></span>
                      <div class="history-trace__stage-content">
                        <div class="history-trace__stage-heading">
                          <strong>{{ stageTitleOf(stage) }}</strong>
                          <span>{{ stageStatusText(stage) }} · {{ formatDuration(stage.durationMs) }}</span>
                        </div>
                        <p>{{ stageMainText(stage, record) }}</p>
                      </div>
                    </li>
                  </ol>
                  <p v-if="traceIssuesOf(record).length" class="history-trace__issues">
                    <strong>复核关注：</strong>
                    {{ traceIssueTextOf(record) }}
                  </p>
                </div>
                <p v-else class="history-trace__empty">{{ ui.traceEmpty }}</p>
              </details>
            </div>
          </div>
        </template>
      </article>
    </div>
    <nav class="history-pager" aria-label="历史翻页">
      <button class="tool" :disabled="page<=1 || loading" :aria-label="ui.firstPage" :title="ui.firstPage" @click="setPage(1)"><ChevronsLeft :size="17"/></button>
      <button class="tool" :disabled="page<=1 || loading" :aria-label="ui.previous" :title="ui.previous" @click="goPage(-1)"><ChevronLeft :size="17"/></button>
      <span aria-live="polite">{{ page }} / {{ payload.pages || 1 }}</span>
      <button class="tool" :disabled="page>=payload.pages || loading" :aria-label="ui.next" :title="ui.next" @click="goPage(1)"><ChevronRight :size="17"/></button>
      <button class="tool" :disabled="page>=payload.pages || loading" :aria-label="ui.lastPage" :title="ui.lastPage" @click="setPage(payload.pages)"><ChevronsRight :size="17"/></button>
    </nav>

    <Teleport to="body">
    <div v-if="selectedImage && active" class="history-preview" role="dialog" aria-label="图片预览" aria-modal="true" @click.self="closeImage">
      <div class="history-preview__dialog">
        <button class="history-preview__close" type="button" aria-label="关闭预览" @click="closeImage"><X :size="18" /></button>
        <button type="button" class="history-preview__image" :style="imageStyleOf(selectedImage)"
                :title="overlayBoxes.length ? '按住查看原图' : undefined" @keydown.esc="closeImage">
          <img v-if="previewUrlOf(selectedImage) !== fullUrlOf(selectedImage) && canShowImage(selectedImage)"
               class="history-preview__placeholder" :src="previewUrlOf(selectedImage)" alt="" />
          <img
            v-if="fullUrlOf(selectedImage) && !failedImages.has(fullUrlOf(selectedImage))"
            :src="fullUrlOf(selectedImage)"
            :draggable="false"
            :alt="selectedImage.id"
            @error="markImageFailed(fullUrlOf(selectedImage))"
          />
          <span v-else>{{ ui.image }}</span>
          <ComponentOverlay v-if="overlayBoxes.length" :boxes="overlayBoxes" />
        </button>
        <ComponentLegend :boxes="active.boxes" :show-all="showAll" :selected="selectedBox"
                         @toggle="toggleBoxes" @select="selectBox" />
        <div class="history-preview__meta">
          <strong>{{ selectedImage.id }}</strong>
          <ReviewBadge :summary="selectedImage.reportRevisionSummary" />
          <span>{{ selectedImage.createdText }}</span>
          <span>{{ selectedImage.verdict || ui.unknown }} / {{ selectedImage.scope || ui.unknown }}</span>
        </div>
      </div>
    </div>

    </Teleport>

    <ReportRevisionDialog
      v-if="revisionRecord"
      :record="revisionRecord"
      :saving="revisionSaving"
      :error="revisionError"
      @save="saveReportRevision"
      @cancel="closeReview"
    />
  </div>
</template>

<style scoped>
.history-page { min-height:0; display:grid; grid-template-rows:auto minmax(0,1fr) auto; gap:14px; padding-block:16px; }
.history-toolbar, .history-pager, .reading-head, .row-info, .back { display:flex; align-items:center; gap:10px; }
.history-toolbar h1 { font-size:22px; margin-right:auto; white-space:nowrap; }
h1 small { color:var(--text-secondary); font-size:13px; font-weight:400; }
.history-toolbar select, .history-toolbar input, .tool { height:35px; border-radius:6px; background:white; border:1px solid var(--color-gray-200); font-size:13px; color:var(--text-primary); }
.history-toolbar input { padding:0 10px; width:245px; min-width:0; }
.history-toolbar select { padding:0 6px; }
.tool { display:grid; place-items:center; flex:0 0 35px; }
.tool:hover:not(:disabled), .back:hover { color:var(--color-primary-dark); border-color:currentColor; }
button:disabled { opacity:.45; cursor:default; }
.danger { color:var(--color-primary-dark); }
.saved { color:var(--color-success); }
.sheet { position:relative; min-height:0; }
.history-grid, .reading, .history-status { position:absolute; inset:0; }
.history-grid { display:grid; grid-template-columns:repeat(var(--cols),minmax(0,1fr)); grid-template-rows:repeat(var(--rows),minmax(0,1fr)); gap:14px; touch-action:pan-y pinch-zoom; }
.history-status { display:flex; justify-content:center; align-items:center; gap:10px; background:#f4f6f5ed; color:var(--text-secondary); font-size:14px; }
.ticket { color:inherit; min-width:0; background:white; display:grid; grid-template-rows:minmax(0,1fr) auto auto; border:1px solid var(--color-gray-200); border-radius:8px; overflow:hidden; text-align:left; box-shadow:var(--shadow-sm); }
.ticket:hover { border-color:var(--color-primary); }
.thumb { display:grid; place-items:center; background:#e8edeb; container-type:size; overflow:hidden; }
.fit { position:relative; width:min(100cqw, calc(100cqh * var(--image-ratio,1.33333))); aspect-ratio:4/3; }
.fit img, .history-card__image img { width:100%; height:100%; object-fit:contain; }
.fit img { position:absolute; inset:0; }
.row-info { padding:9px 12px 0; justify-content:space-between; font-size:14px; }
.row-info strong { overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.ticket { container-type:inline-size; }
.row-info.meta { padding-block:5px 9px; color:var(--text-secondary); font-size:12px; gap:6px; }
.meta time { margin-right:auto; white-space:nowrap; font-variant-numeric:tabular-nums; }
.marker-count { white-space:nowrap; }
@container (width < 320px) {
  .meta .marker-count { display:none; }
}
.reading { display:grid; grid-template-rows:auto minmax(0,1fr); background:white; border:1px solid var(--color-gray-200); border-radius:8px; }
.reading-head { padding:10px 16px; font-size:14px; border-bottom:1px solid var(--color-gray-100); }
.reading-head strong { overflow-wrap:anywhere; }
.reading-head .review-badge { margin-right:auto; }
.back { gap:3px; color:var(--text-secondary); white-space:nowrap; }
.reading-main { display:grid; grid-template-columns:minmax(0,1fr) minmax(0,1.1fr); min-height:0; }
.reading-left, .history-card__body { min-width:0; overflow:auto; overscroll-behavior:contain; padding:18px; }
.reading-left { border-right:1px solid var(--color-gray-100); display:flex; flex-direction:column; }
.history-card__image { flex:none; display:grid; place-items:center; position:relative; width:min(100%,calc(44dvh * var(--image-ratio,1.33333))); aspect-ratio:4/3; margin:0 auto 12px; background:#edf0ef; cursor:zoom-in; }
.reading-left .component-legend { min-height:142px; }
.history-card__body { display:flex; flex-direction:column; gap:12px; }
.history-card__body > * { flex:none; }
.history-pager { justify-content:center; font-size:13px; font-variant-numeric:tabular-nums; }
.history-pager span { min-width:75px; text-align:center; }
.history-badge {
  background: #596d70;
  flex: 0 0 auto;
  padding: 2px var(--spacing-sm);
  border-radius: var(--radius-full);
  color: var(--text-inverse);
  font-size: var(--font-size-xs);
}

.history-badge--ok {
  background: var(--color-success);
}

.history-badge--bad {
  background: var(--color-primary);
}

.history-badge--suspected { background: #c33430; }
.current-task { font-size: 13px; color: #b12f2a; text-decoration: underline; white-space: nowrap; }

.history-card__meta {
  display: grid;
  gap: var(--spacing-xs);
  font-size: var(--font-size-sm);
}

.history-card__meta div {
  display: grid;
  grid-template-columns: 72px minmax(0, 1fr);
  gap: var(--spacing-sm);
}

.history-card__meta dt {
  color: var(--text-tertiary);
}

.history-card__meta dd {
  min-width: 0;
  overflow-wrap: anywhere;
}

.history-labels {
  display: flex;
  flex-wrap: wrap;
  gap: var(--spacing-xs);
}

.history-labels span {
  padding: 3px var(--spacing-sm);
  border-radius: var(--radius-full);
  background: var(--color-primary-subtle);
  color: var(--color-primary-dark);
  font-size: var(--font-size-xs);
  line-height: 1.35;
}

.history-card__manual-note {
  margin: 0;
  padding: 8px 10px;
  border-left: 3px solid #d79b2e;
  background: #fff8eb;
  color: #815b18;
  font-size: var(--font-size-xs);
  line-height: 1.55;
}




.history-revisions,
.history-trace,
.history-report {
  border-top: 1px solid var(--color-gray-100);
  padding-top: var(--spacing-sm);
}

.history-action {
  display: grid;
  grid-template-columns: 30px minmax(0, 1fr) auto 16px;
  align-items: center;
  gap: 10px;
  min-height: 48px;
  cursor: pointer;
  list-style: none;
  border: 1px solid transparent;
  border-radius: var(--radius-md);
  padding: 8px 10px;
  background: #fafafa;
  color: var(--text-primary);
  transition: border-color 0.18s ease, background 0.18s ease, box-shadow 0.18s ease;
}

.history-action:hover,
details[open] > .history-action {
  border-color: rgba(239, 68, 68, 0.14);
  background: #fff;
  box-shadow: 0 5px 16px rgba(15, 23, 42, 0.05);
}

.history-action::-webkit-details-marker {
  display: none;
}

.history-action__icon {
  display: grid;
  place-items: center;
  width: 30px;
  height: 30px;
  border: 1px solid rgba(239, 68, 68, 0.12);
  border-radius: 8px;
  background: #fff;
  color: var(--color-primary);
}

.history-action__label {
  min-width: 0;
  overflow: hidden;
  color: var(--text-primary);
  font-size: var(--font-size-sm);
  font-weight: 700;
  line-height: 1.25;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.history-action__meta {
  max-width: 150px;
  overflow: hidden;
  color: var(--text-tertiary);
  font-size: 11px;
  font-weight: 500;
  line-height: 1.25;
  text-align: right;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.history-action__chevron {
  color: var(--text-tertiary);
  transition: transform 0.18s ease, color 0.18s ease;
}

details[open] > .history-action .history-action__chevron {
  color: var(--color-primary);
  transform: rotate(180deg);
}

.history-review-note {
  display: grid;
  gap: 9px;
  margin-top: 2px;
  padding: 13px 14px;
  border: 1px solid #e4e5e8;
  border-radius: var(--radius-md);
  background: #fff;
}

.history-review-note__heading {
  display: flex;
  align-items: center;
  gap: 12px;
}

.history-review-note__icon {
  display: grid;
  width: 28px;
  height: 28px;
  place-items: center;
  flex: 0 0 auto;
  border-radius: 6px;
  background: var(--color-primary-subtle);
  color: var(--color-primary);
}

.history-review-note strong {
  color: var(--text-primary);
  font-size: var(--font-size-sm);
}

.history-review-note__meta {
  margin-left: auto;
  color: var(--text-secondary);
  font-size: var(--font-size-xs);
  text-align: right;
}

.history-review-note p {
  margin: 0;
  padding-left: 40px;
  color: var(--text-primary);
  font-size: var(--font-size-sm);
  line-height: 1.65;
  white-space: pre-wrap;
}

.legacy-reviews { margin-top:12px; font-size:13px; }
.legacy-reviews summary { cursor:pointer; }
.legacy-reviews span { display:block; }
.history-review-note--empty {
  background: #fafafa;
}

.history-review-note--empty p {
  color: var(--text-tertiary);
}

.history-revisions__body {
  margin-top: var(--spacing-sm);
  padding: 4px 10px;
}

.history-trace__body {
  display: grid;
  gap: 14px;
  margin-top: 12px;
  padding: 0 10px 4px;
}

.history-trace__summary {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 18px;
  padding-bottom: 10px;
  border-bottom: 1px solid var(--color-gray-100);
  color: var(--text-tertiary);
  font-size: var(--font-size-xs);
}

.history-trace__timeline {
  margin: 0;
  padding: 0;
  list-style: none;
}

.history-trace__stage {
  position: relative;
  display: grid;
  grid-template-columns: 14px minmax(0, 1fr);
  gap: 10px;
  padding: 0 0 17px;
}

.history-trace__stage:last-child {
  padding-bottom: 0;
}

.history-trace__stage:not(:last-child)::before {
  position: absolute;
  top: 13px;
  bottom: 0;
  left: 6px;
  width: 1px;
  background: #dedfe3;
  content: '';
}

.history-trace__marker {
  position: relative;
  z-index: 1;
  width: 9px;
  height: 9px;
  margin: 5px 0 0 2px;
  border: 2px solid #fff;
  border-radius: 50%;
  background: var(--color-success);
  box-shadow: 0 0 0 1px rgba(35, 122, 69, 0.28);
}

.history-trace__stage--warn .history-trace__marker {
  background: #d99316;
  box-shadow: 0 0 0 1px rgba(217, 147, 22, 0.3);
}

.history-trace__stage--error .history-trace__marker {
  background: var(--color-primary);
  box-shadow: 0 0 0 1px rgba(239, 59, 57, 0.3);
}

.history-trace__stage--skipped .history-trace__marker {
  background: var(--color-gray-400);
  box-shadow: 0 0 0 1px rgba(148, 151, 158, 0.3);
}

.history-trace__stage-content {
  min-width: 0;
}

.history-trace__stage-heading {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: var(--spacing-sm);
}

.history-trace__stage-heading strong {
  color: var(--text-primary);
  font-size: var(--font-size-sm);
}

.history-trace__stage-heading span,
.history-trace__stage p,
.history-trace__empty,
.history-trace__issues {
  color: var(--text-secondary);
  font-size: var(--font-size-xs);
}

.history-trace__stage p {
  margin: 4px 0 0;
  line-height: 1.55;
  overflow-wrap: anywhere;
}

.history-trace__issues {
  margin: 0;
  padding-top: 11px;
  border-top: 1px solid var(--color-gray-100);
  line-height: 1.6;
}

.history-report__content {
  margin-top: var(--spacing-sm);
  line-height: 1.75;
  font-size: var(--font-size-sm);
}

.history-report__original {
  margin-top: 18px;
  padding-top: 14px;
  border-top: 1px solid var(--color-gray-100);
}

.history-report__original > summary {
  color: var(--text-secondary);
  font-size: var(--font-size-xs);
  font-weight: 650;
  cursor: pointer;
}

.history-report__original[open] > summary {
  margin-bottom: 16px;
  color: var(--color-primary-dark);
}

.history-conflict {
  margin: 0;
  border-left: 3px solid #bd802a;
  padding: 7px 10px;
  background: #fff8ef;
  color: #764716;
  font-size: 13px;
  line-height: 1.65;
}

.history-preview {
  position: fixed;
  inset: 0;
  z-index: 1100;
  display: grid;
  place-items: center;
  padding: var(--spacing-xl);
  background: rgba(17, 24, 39, 0.78);
}

.history-preview__dialog {
  position: relative;
  display: flex;
  flex-direction: column;
  width: min(980px, 96vw);
  max-height: 94dvh;
  padding: var(--spacing-lg);
  border-radius: var(--radius-xl);
  background: var(--bg-primary);
  overflow: auto;
  box-shadow: var(--shadow-lg);
}

.history-preview__close {
  z-index: 1;
  display: grid;
  place-items: center;
  position: absolute;
  top: var(--spacing-sm);
  right: var(--spacing-sm);
  width: 36px;
  height: 36px;
  border-radius: var(--radius-full);
  border: 1px solid var(--color-gray-200);
  background: var(--bg-primary);
}

.history-preview__image {
  display: block;
  flex: none;
  padding: 0;
  border: none;
  background: #111;
  user-select: none;
  -webkit-touch-callout: none;
  position: relative;
  width: min(100%, calc(59dvh * var(--image-ratio, 2)));
  margin: 0 auto 12px;
  max-height: 59dvh;
}

.history-preview img {
  position: relative;
  display: block;
  width: 100%;
  max-height: 59dvh;
  object-fit: contain;
}

.history-preview img.history-preview__placeholder {
  position: absolute;
  inset: 0;
  height: 100%;
}

.history-preview__dialog .component-legend { min-height: 136px; }
.history-preview__image:active :deep(.component-overlay) {
  visibility: hidden;
}

.history-preview__meta {
  display: flex;
  flex-wrap: wrap;
  gap: var(--spacing-md);
  margin-top: var(--spacing-md);
  color: var(--text-secondary);
}

.history-preview__meta strong {
  color: var(--text-primary);
}

@media(max-width:780px) {
  .history-page { padding:10px 12px; gap:10px; }
  .history-grid { gap:10px; }
  .history-toolbar { display:grid; grid-template-columns:1fr 1fr 35px 35px; gap:6px; }
  .history-toolbar h1 { grid-column:1/3; font-size:18px; }
  .history-toolbar input { width:100%; grid-column:1/-1; grid-row:3; }
  .history-toolbar select { min-width:0; width:100%; grid-row:2; }
  .history-toolbar select:first-of-type { grid-column:1/2; }
  .history-toolbar select:last-of-type { grid-column:2/-1; }
  .reading-main { display:block; overflow:auto; }
  .reading-left, .history-card__body { overflow:visible; border:none; padding:12px; }
  .reading-left .component-legend { max-height: 24dvh; }
  .history-card__image { width:min(100%,calc(28dvh * var(--image-ratio,1.33333))); }
  .reading-head { padding:8px 6px; gap:5px; font-size:12px; }
  .history-preview { padding:10px; }
  .history-preview__dialog { width:100%; padding:14px; min-width:0; }
  .history-preview__meta { overflow-wrap:anywhere; gap:6px 12px; }
  .history-review-note__heading, .history-trace__stage-heading { align-items:flex-start; flex-wrap:wrap; }
  .history-review-note__meta { width:100%; margin-left:40px; text-align:left; }
  .history-review-note p { padding-left:0; }
}
@media(max-width:480px) {
  .reading-head { display:grid; grid-template-columns:auto 1fr 35px 35px; }
  .reading-head .history-badge { grid-row:2; grid-column:1/3; justify-self:start; }
  .reading-head .review-badge { grid-row:2; grid-column:2/-1; justify-self:end; margin-right:0; }
}
@media(max-height:500px) {
  .history-page { gap:5px; padding-block:6px; }
  .history-toolbar h1, .row-info.meta .marker-count { display:none; }
  .row-info.meta { padding:0 8px 4px; }
  .history-toolbar input { flex:1; }
  .row-info { padding:4px 8px; }
  .reading-left, .history-preview__dialog { display:grid; grid-template-columns: 1fr 1fr; align-items:start; gap:10px; padding:6px; }
  .history-preview__meta { grid-column:1/-1; }
  .reading-left .component-legend, .history-preview__dialog .component-legend { max-height: 44dvh; }
}
</style>
