<script setup>
import { Scan, ScanLine } from 'lucide-vue-next'

defineProps({
  boxes: { type: Array, required: true },
  selected: { type: String, default: '' },
  showAll: Boolean
})
defineEmits(['select', 'toggle'])
</script>

<template>
  <section v-if="boxes.length" class="component-legend" aria-label="组件标记">
    <header>
      <strong>组件标记 · {{ boxes.length }}</strong>
      <button v-if="selected" class="all" type="button" @click="$emit('toggle', true)">显示全部</button>
      <button class="switch" type="button" role="switch" :aria-checked="showAll || !!selected"
              @click="$emit('toggle', !showAll && !selected)">
        <component :is="showAll || selected ? ScanLine : Scan" :size="15" />
        检测框<span class="track"></span>
      </button>
    </header>
    <div class="columns"><span>组件名称</span><span>检测置信度</span></div>
    <ol>
      <li v-for="box in boxes" :key="box.id">
        <button type="button" class="component-row" :aria-pressed="selected === box.id"
                @click="$emit('select', box.id)">
          <span class="marker">{{ box.index }}</span>
          <span class="name">{{ box.label }}</span>
          <span class="score">{{ box.score }}</span>
        </button>
      </li>
    </ol>
  </section>
</template>

<style scoped>
.component-legend {
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
  padding-block: 6px 4px;
  border-top: 1px solid var(--color-gray-200);
}
header, .columns {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 12px;
  color: var(--text-secondary);
}
header { gap: 8px; flex-wrap: wrap; }
strong { color: var(--text-primary); font-size: 13px; margin-right: auto; }
.columns { padding: 6px; }
.switch, .all { min-height: 32px; display: inline-flex; gap: 5px; align-items: center; font-weight: 600; }
.all, .switch[aria-checked="true"] { color: var(--color-primary-dark); }
.track { width: 30px; height: 18px; border-radius: 10px; background: #8a9592; padding: 3px; }
.track::before { content: ''; display: block; background: white; height: 12px; width: 12px; border-radius: 50%; }
[aria-checked="true"] .track { background: var(--color-primary); }
[aria-checked="true"] .track::before { transform: translateX(12px); }
ol { margin: 0; padding: 0; list-style: none; overflow-y: auto; }
.component-row {
  width: 100%;
  text-align: left;
  display: grid;
  grid-template-columns: 22px minmax(0, 1fr) 62px;
  gap: 8px;
  align-items: start;
  padding: 7px 6px;
  border-radius: 5px;
  font-size: 13px;
  line-height: 21px;
}
.component-row:hover { background: #f4f6f5; }
.component-row[aria-pressed="true"] { background: var(--color-primary-subtle); }
.component-row[aria-pressed="true"] .marker { background: var(--color-primary); color: white; }
.component-row:focus-visible { outline: 2px solid var(--color-primary); outline-offset: -2px; }
.marker {
  text-align: center;
  border-radius: 6px;
  font-weight: 600;
  font-size: 12px;
  color: var(--color-primary-dark);
  background: var(--color-primary-subtle);
}
.name { overflow-wrap: anywhere; white-space: normal; color: var(--text-primary); }
.score { text-align: right; font-variant-numeric: tabular-nums; font-weight: 600; }
</style>
