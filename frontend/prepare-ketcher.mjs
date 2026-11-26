import { cp, mkdir, readdir } from 'node:fs/promises'
const target = new URL('./public/ketcher/', import.meta.url)
await mkdir(target, { recursive: true })
for (const pkg of ['ketcher-react', 'ketcher-standalone']) {
  const source = new URL('./node_modules/' + pkg + '/dist/', import.meta.url)
  for (const item of await readdir(source, { withFileTypes: true })) {
    if (item.isDirectory() && ['assets', 'fonts', 'static', 'indigo'].includes(item.name) ||
        item.isFile() && /\.(wasm|woff2?|ttf|json|svg|png|data)$/i.test(item.name)) {
      await cp(new URL(item.name, source), new URL(item.name, target), { recursive: true })
    }
  }
}
