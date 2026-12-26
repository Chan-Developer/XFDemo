<script setup>
import { computed } from 'vue'
import { RouterView, useRoute } from 'vue-router'
import AppHeader from '@/components/AppHeader.vue'
import AppFooter from '@/components/AppFooter.vue'

const route = useRoute()
const isInspect = computed(() => route.name === 'Inspect')
</script>

<template>
  <div class="app" :class="{ 'app--inspect': isInspect }">
    <AppHeader v-if="!route.meta.authLayout" class="app__header" />
    <main class="main" :class="{ 'main--auth': route.meta.authLayout }">
      <RouterView v-slot="{ Component }">
        <Transition name="page" mode="out-in">
          <component :is="Component" />
        </Transition>
      </RouterView>
    </main>
    <AppFooter v-if="!isInspect && route.path !== '/knowledge-graph' && !route.meta.authLayout" />
  </div>
</template>

<style scoped>
.app {
  min-height: 100vh;
  display: flex;
  flex-direction: column;
}

.main {
  flex: 1;
}

.main--auth {
  display: flex;
}

/* 仅检测页占满可视区，导航实际高度由布局扣除，不依赖固定偏移量。 */
.app--inspect {
  height: 100vh;
  height: 100dvh;
  min-height: 0;
  overflow: clip;
}

.app--inspect .app__header {
  position: relative;
  flex-shrink: 0;
}

.app--inspect .main {
  display: grid;
  grid-template: minmax(0, 1fr) / minmax(0, 1fr);
  min-height: 0;
  overflow: clip;
}
</style>
