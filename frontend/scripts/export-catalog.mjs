// 单文件归档复用网页本身，不再维护第二套指标代码或引用服务器路径。
import { readFile, writeFile } from 'node:fs/promises'
import { createHash } from 'node:crypto'
import { fileURLToPath } from 'node:url'
import { build } from 'vite'
import vue from '@vitejs/plugin-vue'

const output = process.argv[2]
if (!output?.endsWith('.html')) throw Error('需要输出 HTML 路径')
const root = new URL('../../resources/catalog/', import.meta.url)
const snapshot = await readFile(new URL('snapshot.json', root))
const digest = bytes => createHash('sha256').update(bytes).digest('hex')
const catalog = JSON.parse(snapshot)
if (catalog.preview && !process.argv.includes('--preview')) throw Error('预览快照不能用于正式归档')
const images = {}
const samples = [...catalog.components, ...catalog.hazards.flatMap(node => node.examples)]
for (const { image } of samples) {
  if (!/^[0-9a-f]{64}$/.test(image)) throw Error('样例编号错误')
  if (images[image]) continue
  const bytes = await readFile(new URL('examples/' + image + '.webp', root))
  if (digest(bytes) !== image) throw Error('样图摘要不匹配：' + image)
  images[image] = bytes.toString('base64')
}
const result = await build({
  configFile:false, publicDir:false, plugins:[vue()],
  define:{ 'process.env.NODE_ENV': JSON.stringify('production') },
  build:{
    write:false, cssCodeSplit:false,
    lib:{entry:fileURLToPath(new URL('offline-entry.js', import.meta.url)), name:'XFCatalog', formats:['iife']}
  }
})
const files = result.flatMap(r => r.output)
const js = files.find(f=>f.type === 'chunk').code
const css = files.find(f=>f.fileName.endsWith('.css')).source
const json = JSON.stringify({catalog, images}).replaceAll('<','\\u003c')
const html = `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="catalog-sha256" content="${digest(snapshot)}">
<title>消防智检 · 数据集与分类指标 ${catalog.version}</title>
<style>${css} #offline{height:100vh;height:100dvh;display:grid;grid-template:minmax(0,1fr)/minmax(0,1fr)}</style>
</head><body><div id="offline"></div>
<script type="application/json" id="snapshot">${json}</script>
<script>${js.replace(/<\/script/gi, '<\\/script')}</script></body></html>`
await writeFile(output, html, {mode:0o600})
console.log(Object.keys(images).length, '张样例 ·', Buffer.byteLength(html), 'bytes')
