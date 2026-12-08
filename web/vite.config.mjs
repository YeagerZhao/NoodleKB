import { readdirSync, readFileSync, createReadStream } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { defineConfig } from 'vite'
const api = process.env.NOODLE_WEB_API_TARGET || 'http://127.0.0.1:8000'
const target = new URL(api)
if (target.protocol !== 'http:' || target.hostname !== '127.0.0.1' || target.origin !== api) {
  throw new Error('NOODLE_WEB_API_TARGET must be a loopback HTTP origin')
}

// Keep package-owned codec/font filenames intact for PDF.js / its worker.
// The map is constructed from these three fixed package directories, never from request paths.
const support = new Map()
for (const group of ['wasm', 'standard_fonts', 'cmaps']) {
  const root = new URL('./node_modules/pdfjs-dist/' + group + '/', import.meta.url)
  for (const file of readdirSync(root, {withFileTypes:true})) {
    if (file.isFile() && /^[A-Za-z0-9_.-]+$/.test(file.name)) {
      support.set('/pdfjs-support/' + group + '/' + file.name, fileURLToPath(new URL(file.name,root)))
    }
  }
}
const pdfSupport = {
  name:'noodle-pdfjs-support',
  configureServer(server) {
    server.middlewares.use((req,res,next)=>{
      const key = (req.url || '').split('?')[0], file = support.get(key)
      if (req.method !== 'GET' || !file) return next()
      res.setHeader('Content-Type', key.endsWith('.wasm') ? 'application/wasm'
        : key.endsWith('.js') ? 'text/javascript' : 'application/octet-stream')
      createReadStream(file).on('error',()=>{res.destroy()}).pipe(res)
    })
  },
  generateBundle() {
    for (const [key,file] of support) this.emitFile({type:'asset',fileName:key.slice(1),source:readFileSync(file)})
  },
}
export default defineConfig({
  plugins:[pdfSupport],
  server: {host:'127.0.0.1',strictPort:true,proxy:{'/v1':{target:api,changeOrigin:false}}},
})
