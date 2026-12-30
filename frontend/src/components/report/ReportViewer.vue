<script setup>
import { computed } from 'vue'
import { BookOpen, ChevronDown, CircleCheck } from 'lucide-vue-next'
import ReportDetail from './ReportDetail.vue'
import { visibleConclusion } from './observation'
import { verdictLabels } from './verdict'

const props = defineProps({
  image: String,
  imageName: String,
  document: {
    type: Object,
    default: null
  },
  text: {
    type: String,
    default: ''
  },
  reviewStatus: String
})

const parseText = (text) => {
  const lines = String(text || '').split(/\r?\n/)
  const positions = {}
  let verdict = 'unknown'
  lines.forEach((line, index) => {
    const match = line.trim().match(/^([一二三])、(.+)$/)
    if (!match) return
    positions[match[1]] = index
    if (match[1] === '一') {
      const label = match[2].replace(/^检测结论\s*[：:]?\s*/, '').trim()
      verdict = Object.entries(verdictLabels).find(([, value]) => value === label)?.[0] || 'unknown'
    }
  })
  const first = positions['一'] ?? -1
  const second = positions['二'] ?? lines.length
  const third = positions['三'] ?? lines.length
  const body = (start, end) => lines.slice(start, end).join('\n').trim()
  return {
    schemaVersion: 1,
    verdict,
    conclusion: body(first + 1, second),
    regulations: body(second + 1, third),
    recommendations: body(third + 1, lines.length)
  }
}

const report = computed(() => props.document || parseText(props.text))
const screening = computed(() => report.value.screening)
const observation = computed(() => visibleConclusion(report.value))
const findings = computed(() => screening.value?.findings || [])
const clear = computed(() => ['screened', 'qualified'].includes(report.value.verdict))
const inconclusive = computed(() => ['unknown', 'partial', 'body_screened', 'not_assessed'].includes(report.value.verdict))
const status = computed(() => {
  const confirmed = findings.value.filter(item => item.level === 'confirmed').length
  if (confirmed) {
    const suspected = findings.value.length - confirmed
    return `明确关位 ${confirmed} 处` + (suspected ? ` · 疑似 ${suspected} 处` : '')
  }
  if (findings.value.length) return `发现 ${findings.value.length} 项疑似隐患`
  return verdictLabels[report.value.verdict] || '无法判断'
})
const title = computed(() => props.imageName || screening.value?.facility || '检测结论')
const regulations = computed(() => {
  const text = report.value.regulations?.trim()
  return ['未引用具体条款。', '该功能建设中'].includes(text) ? '' : text
})
// 编辑过正文的报告不再带逐项数据，严格展示人工填写的原文。
const advice = computed(() => {
  if (findings.value.length) return (screening.value.notes || []).join('\n')
  if (clear.value && report.value.recommendations === '本次未发现需整改的问题。') return ''
  return report.value.recommendations
})
</script>

<template>
  <div class="report-viewer">
    <header class="report-viewer__summary">
      <img v-if="image" :src="image" alt="" width="44" height="44" loading="lazy" decoding="async" />
      <div class="report-viewer__source">
        <strong :title="title">{{ title }}</strong>
        <small v-if="imageName && !findings.length && screening">{{ screening.facility }}</small>
        <small v-if="reviewStatus">{{ reviewStatus }}</small>
      </div>
      <span class="report-viewer__badge" :data-verdict="report.verdict">{{ status }}</span>
    </header>

    <ReportDetail v-if="findings.length && screening.scene" title="图片内容" :text="screening.scene" />
    <section v-for="(finding, i) in findings" :key="i" class="finding">
      <h3><span>{{ i + 1 }}</span>{{ screening.facility }}</h3>
      <div class="finding__type">{{ finding.category }}</div>
      <p class="finding__description">{{ finding.description }}</p>
      <ReportDetail v-if="finding.detail" title="图片内容" :text="finding.detail" />
      <ReportDetail :title="finding.level === 'suspected' ? '核验建议' : '整改建议'" :text="finding.action" action />
    </section>

    <template v-if="!findings.length && observation">
      <p v-if="clear" class="report-viewer__clear">
        <CircleCheck :size="18" />{{ observation }}
      </p>
      <ReportDetail v-else :title="report.verdict === 'unknown' ? '核验情况' : '图片内容'"
                    :text="observation" />
    </template>
    <ReportDetail v-if="advice" action :text="advice"
                  :title="findings.length || clear ? '维护建议' : inconclusive ? '核验建议' : '整改建议'" />
    <details v-if="regulations" class="report-viewer__law">
      <summary>
        <BookOpen :size="16" />法律法规详情<ChevronDown :size="16" />
      </summary>
      <p>{{ regulations }}</p>
    </details>
  </div>
</template>

<style scoped>
.report-viewer {
  color: #25312f;
  overflow-wrap: anywhere;
  container-type: inline-size;
}

.report-viewer__summary {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  padding: 0 0 14px;
  border-bottom: 1px solid #e6ebe9;
}
.report-viewer__summary img {
  width: 44px;
  height: 44px;
  object-fit: cover;
  border-radius: 7px;
}
.report-viewer__source {
  flex: 1 1 90px;
  min-width: 0;
}
.report-viewer__source strong {
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
  overflow: hidden;
  line-height: 1.45;
  font-size: 15px;
}
.report-viewer__source small {
  display: block;
  color: #626f6a;
  margin-top: 2px;
}
.report-viewer__badge {
  background: #eff2f4;
  color: #505f69;
  border-radius: 20px;
  font-size: 13px;
  line-height: 20px;
  font-weight: 650;
  padding: 4px 11px;
}
.report-viewer__badge[data-verdict="suspected"] {
  color: #fff;
  background: #c33430;
}
.report-viewer__badge[data-verdict="unqualified"] {
  color: #b12f2a;
  background: #fff0ef;
}
.report-viewer__badge[data-verdict="qualified"],
.report-viewer__badge[data-verdict="screened"] {
  color: #147153;
  background: #e5f6ee;
}
.report-viewer__badge[data-verdict="body_screened"],
.report-viewer__badge[data-verdict="partial"] {
  color: #375c87;
  background: #edf3fb;
}
.finding {
  padding-top: 16px;
}
.finding + .finding {
  margin-top: 20px;
  border-top: 1px solid #e6ebe9;
}
.finding h3 {
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 17px;
  line-height: 1.45;
  margin: 0;
}
.finding h3 span {
  min-width: 26px;
  text-align: center;
  line-height: 24px;
  font-size: 14px;
  color: #a8440c;
  background: #fff3e9;
  border: 1px solid #f7d5b9;
  border-radius: 6px;
}
.finding__type {
  display: inline-block;
  margin: 11px 0 6px;
  padding: 3px 10px;
  border-radius: 6px;
  background: #fff3e8;
  color: #a34512;
  font-size: 13px;
  font-weight: 600;
}
.finding__description, .report-viewer__clear, .report-viewer__law p {
  margin: 0;
  font-size: 15px;
  line-height: 1.7;
  white-space: pre-wrap;
}
.report-viewer__clear {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 24px 0 10px;
  color: #147153;
}
.report-viewer__clear svg {
  flex: none;
}
.report-viewer__law {
  margin-top: 14px;
  border-radius: 7px;
  background: #f0f5fb;
}
.report-viewer__law summary {
  cursor: pointer;
  list-style: none;
  color: #315777;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 12px 14px;
  font-weight: 600;
  font-size: 14px;
}
.report-viewer__law summary::-webkit-details-marker {
  display: none;
}
.report-viewer__law summary svg:last-child {
  margin-left: auto;
}
.report-viewer__law[open] summary svg:last-child {
  transform: rotate(180deg);
}
.report-viewer__law p {
  padding: 0 14px 14px;
}
@container (max-width: 380px) {
  .report-viewer__source strong {
    font-size: 14px;
    word-break: break-all;
  }
  .report-viewer__badge {
    font-size: 12px;
    padding-inline: 8px;
  }
}
@container (max-width: 300px) {
  .report-viewer__source {
    flex-basis: calc(100% - 54px);
  }
}
</style>
