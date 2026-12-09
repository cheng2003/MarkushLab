import { defineConfig } from 'vite'
import { createRequire } from 'node:module'
const require = createRequire(import.meta.url)
export default defineConfig({
  define: { global: 'globalThis' },
  plugins: [{
    name: 'ketcher-browser-raphael',
    enforce: 'pre',
    transform(code, id) {
      if (!/raphael-ext(?:\.modern)?\.js$/.test(id) || !code.includes("require('raphael')")) return
      return "import browserRaphael from 'raphael';\n" + code.replace("require('raphael')", 'browserRaphael')
    },
  }],
  resolve: { dedupe: ['react', 'react-dom'], alias: { events: require.resolve('events/') } },
  server: { proxy: { '/api': 'http://127.0.0.1:8765' } },
  build: { chunkSizeWarningLimit: 1200, rollupOptions: { onwarn(warning, warn) {
    if (warning.code !== 'MODULE_LEVEL_DIRECTIVE') warn(warning)
  } } }
})
