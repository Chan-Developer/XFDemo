<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'

const props = defineProps({ boxes: { type: Array, required: true } })
const layer = ref(null)
const size = ref({ width: 0, height: 0 })
const badge = 21
const observer = new ResizeObserver(([entry]) => { size.value = entry.contentRect })
onMounted(() => observer.observe(layer.value))
onUnmounted(() => observer.disconnect())

// 以实际显示像素避让，框的位置始终由原图归一化坐标决定。
const markers = computed(() => {
  const { width, height } = size.value
  if (!width || !height) return []
  const taken = []
  return props.boxes.map(({ index, coords: [x1, y1, x2, y2] }) => {
    const x = x1 * width, y = y1 * height, right = x2 * width, bottom = y2 * height
    const choices = [
      [x, y - badge], [x - badge, y], [right, y], [x, bottom],
      [right - badge, y - badge], [right, bottom - badge], [x - badge, bottom - badge],
      [right - badge, bottom], [x, y], [right - badge, bottom - badge]
    ]
    const free = ([left, top]) => left >= 0 && top >= 0 && left + badge <= width &&
      top + badge <= height && !taken.some(([a, b]) => Math.abs(a - left) < badge && Math.abs(b - top) < badge)
    const pos = choices.find(free) || [Math.min(x, width - badge), Math.min(y, height - badge)]
    taken.push(pos)
    return { index, style: { left: pos[0] + 'px', top: pos[1] + 'px' } }
  })
})
</script>

<template>
  <div ref="layer" class="component-overlay" aria-hidden="true">
    <span v-for="box in boxes" :key="box.id" class="box" :style="box.style" />
    <span v-for="marker in markers" :key="marker.index" class="badge" :style="marker.style">
      {{ marker.index }}
    </span>
  </div>
</template>

<style scoped>
.component-overlay { position: absolute; inset: 0; pointer-events: none; }
.box { position: absolute; border: 2px solid #dc2626; }
.badge {
  position: absolute;
  width: v-bind("badge + 'px'");
  height: v-bind("badge + 'px'");
  display: grid;
  place-items: center;
  border-radius: 50%;
  border: 1px solid white;
  background: #c5302e;
  color: white;
  font: 600 12px/1 var(--font-family, sans-serif);
}
</style>
