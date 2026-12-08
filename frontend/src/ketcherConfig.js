import { CREATE_MONOMER_TOOL_NAME, IMAGE_KEY, MULTITAIL_ARROW_TOOL_NAME } from 'ketcher-core'

const HIDE = { hidden: true }

// Keep only ChemDraw / SciFinder-style small-molecule & Markush drawing tools.
export const KETCHER_SIMPLIFIED_BUTTONS = {
  // Top bar: remove reaction/analysis/3D/Ketcher-meta clutter
  arom: HIDE,
  dearom: HIDE,
  cip: HIDE,
  check: HIDE,
  analyse: HIDE,
  recognize: HIDE,
  miew: HIDE,
  clean: HIDE,
  fullscreen: HIDE,
  help: HIDE,
  about: HIDE,
  settings: HIDE,

  // Left bar: remove reaction arrows, atom mapping, polymers, shapes, free text, monomer wizard
  'select-fragment': HIDE,
  'select-structure': HIDE,
  'enhanced-stereo': HIDE,
  sgroup: HIDE,
  'reaction-plus': HIDE,
  arrows: HIDE,
  'reaction-arrow-open-angle': HIDE,
  'reaction-arrow-filled-triangle': HIDE,
  'reaction-arrow-filled-bow': HIDE,
  'reaction-arrow-dashed-open-angle': HIDE,
  'reaction-arrow-failed': HIDE,
  'reaction-arrow-retrosynthetic': HIDE,
  'reaction-arrow-both-ends-filled-triangle': HIDE,
  'reaction-arrow-equilibrium-filled-half-bow': HIDE,
  'reaction-arrow-equilibrium-filled-triangle': HIDE,
  'reaction-arrow-equilibrium-open-angle': HIDE,
  'reaction-arrow-unbalanced-equilibrium-filled-half-bow': HIDE,
  'reaction-arrow-unbalanced-equilibrium-open-half-angle': HIDE,
  'reaction-arrow-unbalanced-equilibrium-large-filled-half-bow': HIDE,
  'reaction-arrow-unbalanced-equilibrium-filled-half-triangle': HIDE,
  'reaction-arrow-elliptical-arc-arrow-filled-bow': HIDE,
  'reaction-arrow-elliptical-arc-arrow-filled-triangle': HIDE,
  'reaction-arrow-elliptical-arc-arrow-open-angle': HIDE,
  'reaction-arrow-elliptical-arc-arrow-open-half-angle': HIDE,
  [MULTITAIL_ARROW_TOOL_NAME]: HIDE,
  'reaction-mapping-tools': HIDE,
  'reaction-map': HIDE,
  'reaction-unmap': HIDE,
  'reaction-automap': HIDE,
  // R-Group: keep only R-Group Label (R1/R2…); hide Ketcher's confusing fragment/attachment sub-tools
  'rgroup-fragment': HIDE,
  'rgroup-attpoints': HIDE,
  shapes: HIDE,
  'shape-ellipse': HIDE,
  'shape-rectangle': HIDE,
  'shape-line': HIDE,
  text: HIDE,
  [IMAGE_KEY]: HIDE,
  [CREATE_MONOMER_TOOL_NAME]: HIDE,

  // Bonds dropdown: keep standard ChemDraw bonds (single/double/triple + stereo)
  'bond-any': HIDE,
  'bond-aromatic': HIDE,
  'bond-singledouble': HIDE,
  'bond-singlearomatic': HIDE,
  'bond-doublearomatic': HIDE,
  'bond-dative': HIDE,
  'bond-hydrogen': HIDE,

  // Right bar: hide query-only atom tables unsupported by standard patent drawing
  'any-atom': HIDE,
  'extended-table': HIDE,
}

// Monochrome ChemDraw-like canvas rendering applied in-place on Ketcher's render options.
export const CHEMDRAW_CANVAS_SETTINGS = {
  atomColoring: false,
}

// Exact base title -> { label, tip }
const TITLE_MAP = {
  // Top bar
  'Clear Canvas': { label: '清空画布', tip: '清空整个画布（可用撤销恢复）' },
  'Open…': { label: '打开结构文件', tip: '导入本地 .mol / .sdf / .cdxml 或粘贴结构' },
  'Open...': { label: '打开结构文件', tip: '导入本地 .mol / .sdf / .cdxml 或粘贴结构' },
  'Save As…': { label: '另存为结构文件', tip: '导出当前画布结构为 MOL / SMILES 等文件' },
  'Save As...': { label: '另存为结构文件', tip: '导出当前画布结构为 MOL / SMILES 等文件' },
  'Save as…': { label: '另存为结构文件', tip: '导出当前画布结构为 MOL / SMILES 等文件' },
  'Save as...': { label: '另存为结构文件', tip: '导出当前画布结构为 MOL / SMILES 等文件' },
  'Undo': { label: '撤销', tip: '撤销上一步绘制操作' },
  'Redo': { label: '重做', tip: '恢复刚撤销的操作' },
  'Cut': { label: '剪切', tip: '剪切选中的结构片段' },
  'Copy': { label: '复制', tip: '复制选中的结构片段' },
  'Copy as MOL': { label: '复制为 MOL', tip: '将选中结构以 MOL 格式复制到剪贴板' },
  'Copy as KET': { label: '复制为 KET', tip: '将选中结构以 KET 格式复制到剪贴板' },
  'Copy Image': { label: '复制为图片', tip: '将当前结构作为图片复制到剪贴板' },
  'Paste': { label: '粘贴', tip: '从剪贴板粘贴结构（支持 SMILES / MOL）' },
  'Layout': { label: '整理结构', tip: '自动规范键长、键角并重新排布（类似 ChemDraw Clean Up）' },
  'Add/Remove explicit hydrogens': { label: '显示/隐藏显式氢', tip: '补全或隐藏结构中的显式氢原子（H）' },
  'Zoom In': { label: '放大画布', tip: '放大视图' },
  'Zoom Out': { label: '缩小画布', tip: '缩小视图' },
  'Zoom 100%': { label: '还原 100%', tip: '将缩放比例重置为 100%' },

  // Left bar: selection, edit, bonds, chain, transform, charge, R-group
  'Hand tool': { label: '平移画布', tip: '按住拖动可平移画布视野' },
  'Rectangle Selection': { label: '框选', tip: '点击或拖框选中原子/基团，选中后可拖动、删除或设变量名' },
  'Lasso Selection': { label: '套索选择', tip: '自由圈选不规则区域内的原子和键' },
  'Structure Selection': { label: '整分子选择', tip: '点击选中整个连通分子' },
  'Fragment Selection': { label: '片段选择', tip: '选中一个连通片段' },
  'Erase': { label: '橡皮擦', tip: '点击任意原子或化学键即可删除' },
  'Single Bond': { label: '单键', tip: '点击原子拖出单键；点击已有单键可循环切换双/三键' },
  'Double Bond': { label: '双键', tip: '绘制双键，或点击已有化学键改为双键' },
  'Triple Bond': { label: '三键', tip: '绘制三键，或点击已有化学键改为三键' },
  'Single Up Bond': { label: '实楔键（朝上）', tip: '绘制楔形实键，表示指向纸面外的立体构型' },
  'Single Down Bond': { label: '虚楔键（朝下）', tip: '绘制楔形虚键，表示指向纸面内的立体构型' },
  'Single Up/Down Bond': { label: '波浪立体键', tip: '表示手性构型未指定的立体键' },
  'Double Cis/Trans Bond': { label: '交叉双键（顺反不定）', tip: '表示 E/Z 顺反构型未指定的双键' },
  'Chain': { label: '碳链工具', tip: '按住拖动可一次画出连续锯齿状碳链' },
  'Rotate Tool': { label: '旋转', tip: '拖动旋转选中的结构' },
  'Horizontal Flip': { label: '水平翻转', tip: '将结构左右镜像翻转' },
  'Vertical Flip': { label: '垂直翻转', tip: '将结构上下镜像翻转' },
  'Charge Plus': { label: '正电荷 (+)', tip: '点击原子增加一个正电荷' },
  'Charge Minus': { label: '负电荷 (-)', tip: '点击原子增加一个负电荷' },
  'R-Group Label Tool': { label: '标记 R 位 (R1/R2…)', tip: '点击原子弹出 R1/R2/R3… 选择框；也可先框选原子再在右侧「变量」设任意名称' },

  // Bottom bar: rings & libraries
  'Benzene': { label: '苯环', tip: '点击画布放置苯环，或点击已有键/原子并环' },
  'Cyclopentane': { label: '环戊烷', tip: '点击画布放置五元环，或点击已有键并环' },
  'Cyclohexane': { label: '环己烷', tip: '点击画布放置六元环，或点击已有键并环' },
  'Cyclobutane': { label: '环丁烷', tip: '点击画布放置四元环，或点击已有键并环' },
  'Cyclopropane': { label: '环丙烷', tip: '点击画布放置三元环，或点击已有键并环' },
  'Cycloheptane': { label: '环庚烷', tip: '点击画布放置七元环，或点击已有键并环' },
  'Cyclooctane': { label: '环辛烷', tip: '点击画布放置八元环，或点击已有键并环' },
  'Cyclopentadiene': { label: '环戊二烯', tip: '点击画布放置环戊二烯环' },
  'Structure Library': { label: '结构模板库', tip: '选择常见稠环、杂环等预设骨架' },
  'Functional Groups': { label: '常见官能团', tip: '插入 Boc、Ph、CF3、Ts 等常用官能团缩写' },

  // Right bar: atoms & periodic table
  'Periodic table': { label: '元素周期表', tip: '从元素周期表中选择任意化学元素' },
  'Periodic Table': { label: '元素周期表', tip: '从元素周期表中选择任意化学元素' },
}

const ELEMENT_MAP = {
  H: '氢原子 H',
  C: '碳原子 C',
  N: '氮原子 N',
  O: '氧原子 O',
  S: '硫原子 S',
  P: '磷原子 P',
  F: '氟原子 F',
  Cl: '氯原子 Cl',
  Br: '溴原子 Br',
  I: '碘原子 I',
  B: '硼原子 B',
  Si: '硅原子 Si',
  Hydrogen: '氢原子 H',
  Carbon: '碳原子 C',
  Nitrogen: '氮原子 N',
  Oxygen: '氧原子 O',
  Sulfur: '硫原子 S',
  Phosphorus: '磷原子 P',
  Fluorine: '氟原子 F',
  Chlorine: '氯原子 Cl',
  Bromine: '溴原子 Br',
  Iodine: '碘原子 I',
}

export function translateKetcherTitle(rawTitle) {
  if (!rawTitle || typeof rawTitle !== 'string') return null
  const trimmed = rawTitle.trim()
  if (!trimmed) return null

  // Ketcher formats titles as "Single Bond (1)" or "Undo (Ctrl+Z)" or "Benzene (T)" or "Nitrogen (N)"
  const match = trimmed.match(/^(.*?)\s*(\([^()]+\))$/)
  const base = (match ? match[1] : trimmed).trim()
  const shortcut = match ? match[2] : ''

  const mapped = TITLE_MAP[base]
  if (mapped) {
    return {
      title: shortcut ? `${mapped.label} ${shortcut}` : mapped.label,
      label: mapped.label,
      tip: mapped.tip,
    }
  }

  const elem = ELEMENT_MAP[base]
  if (elem) {
    return {
      title: shortcut ? `${elem} ${shortcut}` : elem,
      label: elem,
      tip: `点击画布放置 ${elem}，或点击已有原子替换`,
    }
  }

  // Matches Ketcher's "H atom (H)" or "C atom (C)" style if present
  const atomSuffix = base.match(/^([A-Z][a-z]?)\s+atom$/i)
  if (atomSuffix && ELEMENT_MAP[atomSuffix[1]]) {
    const label = ELEMENT_MAP[atomSuffix[1]]
    return {
      title: shortcut ? `${label} ${shortcut}` : label,
      label,
      tip: `点击画布放置 ${label}，或点击已有原子替换`,
    }
  }

  return null
}

function localizeNode(el) {
  if (!(el instanceof Element)) return
  const rawTitle = el.getAttribute('title')
  if (rawTitle) {
    const translated = translateKetcherTitle(rawTitle)
    if (translated) {
      if (translated.title !== rawTitle) el.setAttribute('title', translated.title)
      el.dataset.markushLabel = translated.label
      el.dataset.markushTip = translated.tip
    }
  } else if (el.tagName === 'BUTTON') {
    const text = (el.textContent || '').trim()
    if (text && ELEMENT_MAP[text]) {
      const label = ELEMENT_MAP[text]
      el.setAttribute('title', label)
      el.dataset.markushLabel = label
      el.dataset.markushTip = `点击画布放置 ${label}，或点击已有原子替换`
    }
  }
  // Zoom selector button shows percentage without a title by default
  if (el.getAttribute('data-testid') === 'zoom-selector' && !el.getAttribute('title')) {
    el.setAttribute('title', '缩放比例')
    el.dataset.markushLabel = '缩放比例'
    el.dataset.markushTip = '调整画布缩放比例'
  }
}

function localizeSubtree(root) {
  if (!(root instanceof Element)) return
  localizeNode(root)
  root.querySelectorAll('button, [role="button"], [role="menuitem"], [title]').forEach(localizeNode)
}

function isKetcherControl(el) {
  if (!(el instanceof Element)) return false
  return Boolean(el.closest('.Ketcher-root, .ketcher-shell, [data-testid="ketcher-toolbar"], .MuiPopover-root, .MuiPopper-root'))
}

export function installKetcherLocalization(shell, onToolHint) {
  if (!shell) return () => {}

  const localizeAll = () => {
    localizeSubtree(shell)
    document.querySelectorAll('.MuiPopover-root, .MuiPopper-root, .Ketcher-root').forEach(localizeSubtree)
  }
  localizeAll()

  const shellObserver = new MutationObserver(records => {
    for (const record of records) {
      if (record.type === 'attributes') {
        localizeNode(record.target)
      } else {
        for (const node of record.addedNodes) {
          if (node instanceof Element) localizeSubtree(node)
        }
      }
    }
  })
  shellObserver.observe(shell, {
    subtree: true,
    childList: true,
    attributes: true,
    attributeFilter: ['title'],
  })

  // Also observe portal menus (bond/selection/zoom dropdowns) appended to document.body
  const bodyObserver = new MutationObserver(records => {
    for (const record of records) {
      for (const node of record.addedNodes) {
        if (node instanceof Element && isKetcherControl(node)) localizeSubtree(node)
      }
    }
  })
  bodyObserver.observe(document.body, { childList: true })

  let pinnedHint = null
  const extractHint = target => {
    const button = target instanceof Element ? target.closest('button, [role="button"], [role="menuitem"]') : null
    if (!button || !isKetcherControl(button)) return null
    localizeNode(button)
    if (button.dataset.markushLabel) {
      return { label: button.dataset.markushLabel, tip: button.dataset.markushTip || '' }
    }
    const text = (button.textContent || '').trim()
    if (text && ELEMENT_MAP[text]) {
      return { label: ELEMENT_MAP[text], tip: `点击画布放置 ${ELEMENT_MAP[text]}，或点击已有原子替换` }
    }
    return null
  }

  const onPointerOver = event => {
    const hint = extractHint(event.target)
    if (hint) onToolHint(hint)
  }
  const onPointerOut = event => {
    const related = event.relatedTarget
    if (!(related instanceof Element) || !extractHint(related)) {
      onToolHint(pinnedHint)
    }
  }
  const onClick = event => {
    const hint = extractHint(event.target)
    if (hint) {
      pinnedHint = hint
      onToolHint(hint)
    }
  }

  document.addEventListener('pointerover', onPointerOver, true)
  document.addEventListener('pointerout', onPointerOut, true)
  document.addEventListener('click', onClick, true)

  return () => {
    shellObserver.disconnect()
    bodyObserver.disconnect()
    document.removeEventListener('pointerover', onPointerOver, true)
    document.removeEventListener('pointerout', onPointerOut, true)
    document.removeEventListener('click', onClick, true)
  }
}
