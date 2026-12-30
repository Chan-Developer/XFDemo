export const pct = n => Number.isFinite(n) ? (n * 100).toFixed(1) + '%' : '—'
export const count = n => n.toLocaleString('zh-CN')
export const sum = values => values.reduce((x, y) => x + y, 0)

export function counts({ counts: [positive, negative, hardPos, hardNeg, pending] }) {
  return [positive + hardPos, negative + hardNeg, hardPos + hardNeg, pending]
}

// 没有真值的类不能把“未测”算成 0 分；误检框仍进入总计。
export function scores({ tp, fp, fn }) {
  if (!tp && !fn) return [null, null, null]
  return [tp + fp ? tp / (tp + fp) : null, tp / (tp + fn), 2 * tp / (2 * tp + fp + fn)]
}

export function coverage(item) {
  const [p, n] = counts(item)
  if (!p && !n) return '仅待核'
  if (!p) return '缺正例'
  if (!n) return '缺反例'
  return '正反齐备'
}
