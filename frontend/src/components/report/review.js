import { onBeforeUnmount, ref } from 'vue'
import { createInspectionRevision, fetchInspectionRevisions } from '@/api'
import { createRequestId } from '@/api/requestId'

export const reviewLabels = {
  pending: '待复核',
  confirmed: '人工确认',
  edited: '文字修订',
  rejudged: '人工改判',
  restored: '已恢复原稿'
}

export function reviewKind(summary) {
  if (summary?.kind) return summary.kind
  if (summary?.latest?.action === 'restore') return 'restored'
  if (summary?.hasCorrection) return summary.latest?.changedFromModel?.includes('verdict') ? 'rejudged' : 'edited'
  return summary?.hasReview ? 'confirmed' : 'pending'
}

export function reviewLabel(summary) {
  return reviewLabels[reviewKind(summary)]
}

export function isRestore(revision) {
  return revision.action === 'restore' || (revision.changedFields?.length && revision.changedFromModel?.length === 0)
}

export function reviewAction(revision) {
  if (isRestore(revision)) return '恢复原稿'
  if (revision.action === 'confirm') return '确认当前报告'
  if (revision.changedFields?.includes('verdict')) return reviewLabels.rejudged
  return revision.changedFields?.length ? reviewLabels.edited : '人工复核'
}

export function answerSource(record) {
  const summary = record.reportRevisionSummary
  return summary?.effectiveSource || (['pending', 'restored'].includes(reviewKind(summary)) ? 'model' : 'review')
}

export function useReviewUpdates(onRemoteSave) {
  // 跨页只通知记录 ID，答案仍从带登录校验的接口读取。
  const channel = typeof BroadcastChannel === 'function' ? new BroadcastChannel('xf-report-review') : null
  if (channel) channel.onmessage = ({ data }) => onRemoteSave(data)
  onBeforeUnmount(() => channel?.close())
  return channel
}

export function useReportReview(onUpdate, onRemoteSave) {
  const revisionRecord = ref(null)
  const revisionSaving = ref(false)
  const revisionError = ref('')
  const revisionMessage = ref('')
  let attempt
  const channel = useReviewUpdates(id => {
    revisionMessage.value = ''
    onRemoteSave(id)
  })

  function openReview(record) {
    if (!record?.id || !record.effectiveReportDocument || revisionSaving.value) return
    // 其他窗口更新展示中的记录时，不得顺带更新已打开草稿的基线。
    revisionRecord.value = { ...record }
    attempt = null
    revisionError.value = ''
    revisionMessage.value = ''
  }

  function closeReview() {
    if (revisionSaving.value) return
    revisionRecord.value = null
    attempt = null
    revisionError.value = ''
  }

  async function saveReportRevision(payload) {
    const record = revisionRecord.value
    if (!record || revisionSaving.value) return
    revisionSaving.value = true
    revisionError.value = ''
    try {
      let saved
      try {
        const body = JSON.stringify(payload)
        if (attempt?.body !== body) attempt = { body, requestId: createRequestId() }
        saved = await createInspectionRevision(record.id, { ...payload, requestId: attempt.requestId })
      } catch (err) {
        if (err.status !== 409 || !window.confirm('报告已更新，当前草稿尚未保存。放弃草稿并加载最新报告？')) throw err
        saved = await fetchInspectionRevisions(record.id)
      }
      const { revision, replayed, ...state } = saved
      if (!revision) revisionMessage.value = '已加载最新报告，本次未保存。'
      else if (replayed) revisionMessage.value = `v${revision.version} 已保存，未重复提交。`
      else revisionMessage.value = `${reviewAction(revision)} · v${revision.version} 已保存`
      revisionRecord.value = null
      attempt = null
      onUpdate(record.id, state)
      if (revision) channel?.postMessage(record.id)
    } catch (err) {
      revisionError.value = err.message || '保存复核失败'
    } finally {
      revisionSaving.value = false
    }
  }

  return { revisionRecord, revisionSaving, revisionError, revisionMessage, openReview, closeReview, saveReportRevision }
}
