<script setup>
import { defineAsyncComponent, ref, shallowRef, watch } from 'vue'
import { fetchDatasetCatalog, fetchLegacyOverview } from '@/api'
import DatasetWorkbench from '@/components/dataset/DatasetWorkbench.vue'

const LegacyDatasetView = defineAsyncComponent(() => import('./LegacyDatasetView.vue'))
const props = defineProps({ legacy: Boolean })
const catalog = shallowRef(null)
const error = ref('')
let request = 0
async function load() {
  const ticket = ++request
  catalog.value = null
  error.value = ''
  try {
    const result = await (props.legacy ? fetchLegacyOverview() : fetchDatasetCatalog())
    if (ticket === request) catalog.value = result
  } catch (err) {
    if (ticket === request) error.value = err.message || '读取失败'
  }
}
watch(() => props.legacy, load, { immediate: true })
</script>

<template>
  <LegacyDatasetView v-if="legacy && catalog" :ultra-strict-dataset="catalog" />
  <DatasetWorkbench v-else-if="catalog" :catalog="catalog">
    <router-link to="/dataset/legacy">旧版 V5</router-link>
  </DatasetWorkbench>
  <div v-else role="status" class="loading">
    {{ error || '正在读取数据集' }}
    <button v-if="error" type="button" @click="load">重新加载</button>
  </div>
</template>

<style scoped>
.loading { margin: auto; color: var(--text-secondary); }
button { color: var(--color-primary-dark); padding: 12px; }
</style>
