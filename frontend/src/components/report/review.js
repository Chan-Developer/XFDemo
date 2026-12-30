import { ref } from 'vue'
import { createInspectionRevision, fetchInspectionRevisions } from '@/api'
import { verdictLabels } from './verdict'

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

export function reviewAction(revision) {
  if (revision.action === 'restore' || (revision.changedFields?.length && revision.changedFromModel?.length === 0)) return '恢复原稿'
  if (revision.action === 'confirm') return '确认当前报告'
  if (revision.changedFields?.includes('verdict')) return reviewLabels.rejudged
  return revision.changedFields?.length ? reviewLabels.edited : '人工复核'
}

export function useReportReview(onUpdate) {
  const revisionRecord = ref(null)
  const revisionSaving = ref(false)
  const revisionError = ref('')
  const revisionMessage = ref('')

  function openReview(record) {
    if (!record?.id || !record.effectiveReportDocument || revisionSaving.value) return
    revisionRecord.value = record
    revisionError.value = ''
    revisionMessage.value = ''
  }

  function closeReview() {
    if (revisionSaving.value) return
    revisionRecord.value = null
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
        saved = await createInspectionRevision(record.id, payload)
      } catch (err) {
        if (err.status !== 409 || !window.confirm('报告已更新，当前草稿尚未保存。放弃草稿并加载最新报告？')) throw err
        saved = await fetchInspectionRevisions(record.id)
      }
      const { revision, ...state } = saved
      revisionMessage.value = revision
        ? `${reviewAction(revision)} · v${revision.version} 已保存`
        : '已加载最新报告，本次未保存。'
      revisionRecord.value = null
      onUpdate(record.id, { ...state, verdict: verdictLabels[state.effectiveReportDocument.verdict] })
    } catch (err) {
      revisionError.value = err.message || '保存复核失败'
    } finally {
      revisionSaving.value = false
    }
  }

  return { revisionRecord, revisionSaving, revisionError, revisionMessage, openReview, closeReview, saveReportRevision }
}
