import { createApp, h } from 'vue'
import DatasetWorkbench from '../src/components/dataset/DatasetWorkbench.vue'
import '../src/styles/main.css'

const { catalog, images } = JSON.parse(document.querySelector('#snapshot').textContent)
const imageUrl = id => 'data:image/webp;base64,' + images[id]
createApp({ render: () => h(DatasetWorkbench, { catalog, imageUrl }) }).mount('#offline')
