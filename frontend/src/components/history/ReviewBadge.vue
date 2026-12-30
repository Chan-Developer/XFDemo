<script setup>
import { computed } from 'vue'
import { ArrowLeftRight, ClipboardCheck, Clock3, FilePenLine, RotateCcw } from 'lucide-vue-next'
import { reviewKind, reviewLabels } from '@/components/report/review'

const props = defineProps({ summary: Object })
const kind = computed(() => reviewKind(props.summary))
const icons = { pending: Clock3, confirmed: ClipboardCheck, edited: FilePenLine, rejudged: ArrowLeftRight, restored: RotateCcw }
</script>

<template>
  <span class="review-badge" :data-review="kind">
    <component :is="icons[kind]" :size="13" aria-hidden="true" />
    {{ reviewLabels[kind] }}
  </span>
</template>

<style scoped>
.review-badge {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  flex: none;
  padding: 2px 7px;
  white-space: nowrap;
  font-size: 12px;
  font-weight: 600;
  line-height: 17px;
  border-radius: 4px;
  background: #f0f2f3;
  color: #536166;
}
[data-review="confirmed"] { background: #e6f5ef; color: #196a55; }
[data-review="edited"] { background: #eaf2fc; color: #315d91; }
[data-review="rejudged"] { background: #fff0df; color: #954307; }
[data-review="restored"] { background: #f0edf8; color: #624a8e; }
</style>
