<script setup>
import { computed } from 'vue'
import { RouterView, useRoute } from 'vue-router'
import AppHeader from '@/components/AppHeader.vue'
import AppFooter from '@/components/AppFooter.vue'

const route = useRoute()
const isWorkspace = computed(() => ['Inspect', 'History', 'Dataset'].includes(route.name))
</script>

<template>
  <div class="app" :class="{ 'app--workspace': isWorkspace }">
    <AppHeader v-if="!route.meta.authLayout" class="app__header" />
    <main class="main" :class="{ 'main--auth': route.meta.authLayout }">
      <RouterView v-slot="{ Component }">
        <Transition name="page" mode="out-in">
          <component :is="Component" />
        </Transition>
      </RouterView>
    </main>
    <AppFooter v-if="!isWorkspace && route.path !== '/knowledge-graph' && !route.meta.authLayout" />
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

/* 工作区由导航和剩余视口组成，不依赖固定偏移量。 */
.app--workspace {
  height: 100vh;
  height: 100dvh;
  min-height: 0;
  overflow: clip;
}

.app--workspace .app__header {
  position: relative;
  flex-shrink: 0;
}

.app--workspace .main {
  display: grid;
  grid-template: minmax(0, 1fr) / minmax(0, 1fr);
  min-height: 0;
  overflow: clip;
}
</style>
