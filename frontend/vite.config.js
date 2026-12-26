import { defineConfig } from 'vite'
import { createRequire } from 'node:module'
import { createHash } from 'node:crypto'
import { readFileSync, writeFileSync, readdirSync } from 'node:fs'
import { resolve, relative } from 'node:path'

const digest = file => createHash('sha256').update(readFileSync(file)).digest('hex')

// Vite can name shared chunks by hash and omit their original source IDs.
// Record Rollup's actual module ownership, even when several sources share a chunk.
function releaseInventory() {
  let root
  return {
    name: 'markush-release-inventory',
    apply: 'build',
    configResolved(config) { root = config.root },
    writeBundle({ dir }, bundle) {
      const modules = {}
      const sources = {}
      const files = {}
      for (const [file, item] of Object.entries(bundle)) {
        if (file === 'index.html' || file.startsWith('assets/')) files[file] = digest(resolve(dir, file))
        if (item.type !== 'chunk') continue
        for (const id of Object.keys(item.modules)) {
          const name = relative(root, id.split('?')[0]).replaceAll('\\', '/')
          if (name === 'node_modules/ketcher-standalone/dist/main.js' && item.modules[id].renderedLength > 0) {
            modules[name] = file
          }
          if (name.startsWith('src/') && /\.(js|jsx|css|xlsx)$/.test(name)) {
            modules[name] = file
            sources[name] = digest(resolve(root, name))
          }
        }
      }
      for (const name of ['index.html', 'package-lock.json', 'vite.config.js', 'prepare-ketcher.mjs']) {
        sources[name] = digest(resolve(root, name))
      }
      // Only package public resources that actually originate in the pinned libraries.
      for (const pkg of ['ketcher-react', 'ketcher-standalone']) {
        const dist = resolve(root, 'node_modules', pkg, 'dist')
        for (const path of readdirSync(dist, { recursive: true, withFileTypes: true })) {
          const full = resolve(path.parentPath, path.name)
          const name = relative(dist, full).replaceAll('\\', '/')
          if (path.isFile() && (/^(assets|fonts|static|indigo)\//.test(name) ||
            /^[^/]+\.(wasm|woff2?|ttf|json|svg|png|data)$/i.test(name))) {
            files['ketcher/' + name] = digest(full)
          }
        }
      }
      writeFileSync(resolve(dir, '.vite/markush.json'), JSON.stringify({ modules, sources, files }))
    },
  }
}
const require = createRequire(import.meta.url)
export default defineConfig({
  define: { global: 'globalThis' },
  plugins: [releaseInventory(), {
    name: 'ketcher-browser-raphael',
    enforce: 'pre',
    transform(code, id) {
      if (!/raphael-ext(?:\.modern)?\.js$/.test(id) || !code.includes("require('raphael')")) return
      return "import browserRaphael from 'raphael';\n" + code.replace("require('raphael')", 'browserRaphael')
    },
  }],
  resolve: { dedupe: ['react', 'react-dom'], alias: { events: require.resolve('events/') } },
  server: { proxy: { '/api': 'http://127.0.0.1:8765' } },
  build: { manifest: true, chunkSizeWarningLimit: 1200, rollupOptions: { onwarn(warning, warn) {
    if (warning.code !== 'MODULE_LEVEL_DIRECTIVE') warn(warning)
  } } }
})
