// 旧报告把判断依据作为单独一行拼进结论。仅处理显示副本，保留原始记录。
export function visibleConclusion({ conclusion = '', screening } = {}) {
  const basis = screening?.basis
  const suffix = basis && '\n判断依据：' + basis
  if (suffix && conclusion.endsWith(suffix)) return conclusion.slice(0, -suffix.length).trimEnd()
  return conclusion.replace(/(?:^|\r?\n)[ \t]*判断依据[ \t]*[：:][^\r\n]*/g, '').trim()
}
