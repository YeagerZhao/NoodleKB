import { defineConfig } from 'vite'
const api = process.env.NOODLE_WEB_API_TARGET || 'http://127.0.0.1:8000'
const target = new URL(api)
if (target.protocol !== 'http:' || target.hostname !== '127.0.0.1' || target.origin !== api) {
  throw new Error('NOODLE_WEB_API_TARGET must be a loopback HTTP origin')
}
export default defineConfig({
  server: { host: '127.0.0.1', strictPort: true, proxy: { '/v1': { target: api, changeOrigin: false } } },
})
