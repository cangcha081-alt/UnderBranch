const palette = {
  Iris: ['#6253e8', '#5444d4', '#a99eff'],
  Ocean: ['#4389e8', '#1a5cb7', '#82b5ff'],
  Mint: ['#16a68d', '#0b705e', '#6bdfc5'],
  Coral: ['#e16c55', '#9f412e', '#ffa189'],
  Sakura: ['#d85899', '#a73371', '#f68dbd'],
  Amber: ['#d69a34', '#825500', '#f5bc60'],
}
const candidates = ['Consolas', 'Cascadia Code', 'Cascadia Mono', 'JetBrains Mono', 'Fira Code', 'Source Code Pro']
const $ = id => document.getElementById(id)

function brandColor(base, strength) {
  const [r, g, b] = base.slice(1).match(/../g).map(channel =>
    Math.round(parseInt(channel, 16) * strength + 255 * (1 - strength)))
  return 'rgb(' + [r, g, b].join(', ') + ')'
}

export function preferences() {
  const root = document.documentElement
  const system = matchMedia('(prefers-color-scheme: dark)')
  let stored
  try { stored = JSON.parse(localStorage.getItem('ub.preferences')) } catch {}
  const settings = {
    theme: ['light', 'dark', 'system'].includes(stored?.theme) ? stored.theme : 'system',
    accent: Object.hasOwn(palette, stored?.accent) ? stored.accent : 'Iris',
    font: candidates.includes(stored?.font) ? stored.font : 'Consolas',
    size: Number.isInteger(stored?.size) && stored.size >= 10 && stored.size <= 32 ? stored.size : 14,
    motion: stored?.motion !== false, glass: stored?.glass === true,
  }
  const context = document.createElement('canvas').getContext('2d')
  const icon = new Image()
  const iconCanvas = document.createElement('canvas')
  iconCanvas.width = iconCanvas.height = 32
  const ink = iconCanvas.getContext('2d')
  let logoBackground
  function favicon() {
    if (!icon.naturalWidth || !logoBackground) return
    ink.clearRect(0, 0, 32, 32)
    ink.fillStyle = logoBackground
    ink.beginPath()
    ink.roundRect(0, 0, 32, 32, 7)
    ink.fill()
    ink.drawImage(icon, 0, 0, 32, 32)
    const link = $('brand-favicon')
    link.type = 'image/png'
    link.sizes = '32x32'
    link.href = iconCanvas.toDataURL('image/png')
  }
  icon.onload = favicon
  icon.src = '/brand/silhouette-32.png'
  function installed(name) {
    const sample = 'Underline mmmWW §§ → {}'
    return ['serif', 'sans-serif'].some(fallback => {
      context.font = '27px ' + fallback
      const plain = context.measureText(sample).width
      context.font = '27px "' + name + '", ' + fallback
      return context.measureText(sample).width !== plain
    })
  }
  const font = $('code-font')
  font.replaceChildren(...candidates.map(name => {
    const option = new Option(name + (installed(name) ? '' : '（使用系统等宽回退）'), name)
    return option
  }))
  const buttons = Object.entries(palette).map(([name, [swatch]]) => {
    const button = document.createElement('button')
    button.textContent = name
    button.type = 'button'
    button.style.setProperty('--swatch', swatch)
    button.onclick = () => { settings.accent = name; render() }
    return button
  })
  $('accent-options').append(...buttons)
  function render() {
    const dark = settings.theme === 'dark' || settings.theme === 'system' && system.matches
    const [swatch, lightAccent, darkAccent] = palette[settings.accent]
    root.dataset.theme = dark ? 'dark' : 'light'
    root.dataset.motion = settings.motion ? 'on' : 'off'
    root.dataset.glass = settings.glass ? 'on' : 'off'
    root.style.setProperty('--accent', dark ? darkAccent : lightAccent)
    root.style.setProperty('--accent-fill', dark ? darkAccent : (settings.accent === 'Iris' ? swatch : lightAccent))
    root.style.setProperty('--accent-contrast', dark ? '#14141e' : '#ffffff')
    logoBackground = brandColor(dark ? darkAccent : swatch, dark ? .8 : .64)
    root.style.setProperty('--brand-background', logoBackground)
    favicon()
    root.style.setProperty('--editor-font', '"' + settings.font + '", Consolas, monospace')
    root.style.setProperty('--editor-size', settings.size + 'px')
    $('editor-size').textContent = settings.size + ' px'
    $('theme-mode').value = settings.theme
    font.value = settings.font
    $('code-size').value = settings.size
    $('setting-motion').checked = settings.motion
    $('setting-glass').checked = settings.glass
    for (const button of buttons) button.setAttribute('aria-pressed', String(button.textContent === settings.accent))
    try { localStorage.setItem('ub.preferences', JSON.stringify(settings)) } catch {}
  }
  system.addEventListener('change', render)
  $('theme-mode').onchange = event => { settings.theme = event.target.value; render() }
  font.onchange = event => { settings.font = event.target.value; render() }
  $('code-size').onchange = event => {
    if (event.target.validity.valid && Number.isInteger(event.target.valueAsNumber)) settings.size = event.target.valueAsNumber
    render()
  }
  $('setting-motion').onchange = event => { settings.motion = event.target.checked; render() }
  $('setting-glass').onchange = event => { settings.glass = event.target.checked; render() }
  $('editor').addEventListener('wheel', event => {
    if ((!event.ctrlKey && !event.metaKey) || !event.deltaY) return
    event.preventDefault()
    settings.size = Math.max(10, Math.min(32, settings.size + (event.deltaY < 0 ? 1 : -1)))
    render()
  }, { passive: false })
  render()
}

const outlines = {
  layout: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M11 4v16"/>',
  history: '<path d="M4 11a8 8 0 1 1 2 7m-2-5V6m0 7h6m2-6v5l4 2"/>',
  edit: '<path d="m14 7 3 3m-9 2L17 3l4 4-9 9-5 1z"/>',
  folder: '<path d="M3 7a2 2 0 0 1 2-2h5l2 2h7a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
  files: '<path d="M6 17V3h9l4 4v14H6m9-18v5h4m-10 4h7m-7 4h7"/>',
  outline: '<path d="M9 5h12M9 12h12M9 19h12"/><circle cx="4" cy="5" r="1"/><circle cx="4" cy="12" r="1"/><circle cx="4" cy="19" r="1"/>',
  image: '<rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="8" cy="9" r="1.4"/><path d="m4 17 5-5 4 3 3-4 5 6"/>',
  download: '<path d="M12 3v12m-5-5 5 5 5-5M4 16v4h16v-4"/>',
  upload: '<path d="M12 16V4m-5 5 5-5 5 5M4 16v4h16v-4"/>',
  settings: '<circle cx="12" cy="12" r="6"/><circle cx="12" cy="12" r="2.2"/><path d="M12 2v4m0 12v4M2 12h4m12 0h4"/>',
  plus: '<path d="M12 4v16M4 12h16"/>',
  search: '<circle cx="10" cy="10" r="6"/><path d="m15 15 5 5"/>',
  spark: '<path d="M12 2c0 6-4 10-10 10 6 0 10 4 10 10 0-6 4-10 10-10C16 12 12 8 12 2z"/>',
  play: '<path d="m8 4 12 8-12 8z" fill="currentColor"/>',
  save: '<path d="M4 4h13l3 3v13H4zM8 4v6h8V4M8 20v-6h8v6"/>',
  check: '<path d="m4 12 5 5L20 6"/>',
}

export function icons(root = document) {
  for (const node of root.querySelectorAll('[data-icon]')) {
    const paths = outlines[node.dataset.icon]
    if (paths) node.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + paths + '</svg>'
  }
}
