<script setup>
import { Search, PencilLine } from 'lucide-vue-next'

defineProps({
  title: { type: String, required: true },
  text: { type: String, required: true },
  action: Boolean
})
</script>

<template>
  <div class="report-detail" :class="{ 'report-detail--action': action }">
    <h4>
      <component :is="action ? PencilLine : Search" :size="16" aria-hidden="true" />
      {{ title }}
    </h4>
    <p>{{ text }}</p>
  </div>
</template>

<style scoped>
.report-detail {
  --accent: #9cb8d9;
  --surface: #f3f7fd;
  --ink: #334c66;
  margin-top: 14px;
}
.report-detail--action {
  --accent: #df792f;
  --surface: #fff5eb;
  --ink: #78411e;
}
h4 {
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: 14px;
  line-height: 1.5;
  font-weight: 600;
  color: #566476;
  margin: 0 0 7px;
}
svg {
  color: #356faa;
}
p {
  margin: 0;
  padding: 11px 14px;
  border-radius: 3px 7px 7px 3px;
  border-left: 3px solid var(--accent);
  background: var(--surface);
  color: var(--ink);
  font-size: 15px;
  line-height: 1.75;
  white-space: pre-wrap;
}
</style>
