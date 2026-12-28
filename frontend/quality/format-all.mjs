import fs from 'node:fs/promises'
import path from 'node:path'
import prettier from 'prettier'

const root = process.argv[2]
const result = {}
async function visit(dir) {
  for (const entry of await fs.readdir(dir, { withFileTypes: true })) {
    const file = path.join(dir, entry.name)
    if (entry.isDirectory()) await visit(file)
    else if (/\.jsx?$/.test(entry.name)) {
      const source = await fs.readFile(file, 'utf8')
      const options = await prettier.resolveConfig(file)
      const formatted = await prettier.format(source, { ...options, filepath: file })
      result[path.relative(root, file).replaceAll('\\', '/')] = formatted
    }
  }
}
await visit(path.join(root, 'src'))
process.stdout.write(JSON.stringify(result))
