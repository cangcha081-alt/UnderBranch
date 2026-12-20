export function panels(repaint) {
  const workspace = document.getElementById('workspace')
  const dialog = document.getElementById('layout-dialog')
  const panes = ['files', 'source', 'preview'].map(name => workspace.querySelector('.' + name))
  const options = ['files', 'source', 'preview'].map(name => document.getElementById('show-' + name))
  const dividers = ['one', 'two'].map(id => document.getElementById('divider-' + id))
  const presets = { all: [true, true, true], pdf: [false, false, true], editor: [false, true, false] }
  let saved
  try { saved = JSON.parse(localStorage.getItem('ub.layout')) } catch {}
  const share = Array.isArray(saved?.share) && saved.share.length === 3 &&
    saved.share.every(value => Number.isFinite(value) && value >= 8 && value <= 84) ? saved.share : [16, 43, 41]
  let shown = Array.isArray(saved?.shown) && saved.shown.length === 3 &&
    saved.shown.every(value => typeof value === 'boolean') && saved.shown.some(Boolean) ? saved.shown : [...presets.all]
  let swapped = saved?.swapped === true
  const defaultLayout = document.getElementById('default-layout')
  const layoutOrder = document.getElementById('layout-order')

  function persist() {
    try { localStorage.setItem('ub.layout', JSON.stringify({ share, shown, swapped })) } catch {}
  }

  function arrange(save = true) {
    const visible = (swapped ? [0, 2, 1] : [0, 1, 2]).filter(index => shown[index])
    panes.forEach((pane, index) => {
      pane.hidden = !shown[index]
      pane.style.order = String(visible.indexOf(index) * 2)
      pane.style.flexGrow = share[index]
      options[index].checked = shown[index]
    })
    dividers.forEach((divider, index) => {
      divider.hidden = visible.length < index + 2
      divider.style.order = String(index * 2 + 1)
      divider.dataset.left = visible[index]
      divider.dataset.right = visible[index + 1]
    })
    defaultLayout.value = Object.keys(presets).find(name => presets[name].every((value, index) => value === shown[index])) ?? 'all'
    layoutOrder.value = swapped ? 'swapped' : 'standard'
    if (save) persist()
    repaint()
  }

  function move(left, right, first, second, amount) {
    const total = first + second
    share[left] = Math.max(8, Math.min(total - 8, first + amount))
    share[right] = total - share[left]
    arrange(false)
  }

  for (const divider of dividers) {
    divider.addEventListener('pointerdown', event => {
      if (event.button !== 0 || !event.isPrimary || event.target !== divider) return
      event.preventDefault()
      const { left, right } = divider.dataset
      const start = event.clientX
      const [first, second] = [share[left], share[right]]
      const scale = share.reduce((sum, value, index) => sum + (shown[index] ? value : 0), 0) / workspace.clientWidth
      divider.setPointerCapture(event.pointerId)
      const drag = next => move(left, right, first, second, (next.clientX - start) * scale)
      divider.addEventListener('pointermove', drag)
      divider.addEventListener('lostpointercapture', () => {
        divider.removeEventListener('pointermove', drag)
        persist()
      }, { once: true })
    })
    divider.addEventListener('keydown', event => {
      if (!['ArrowLeft', 'ArrowRight'].includes(event.key)) return
      event.preventDefault()
      const { left, right } = divider.dataset
      move(left, right, share[left], share[right], event.key === 'ArrowRight' ? 2 : -2)
      persist()
    })
  }
  options.forEach((input, index) => input.addEventListener('change', () => {
    shown[index] = input.checked
    if (!shown.some(Boolean)) shown[index] = true
    arrange()
  }))
  for (const button of dialog.querySelectorAll('[data-layout]')) {
    button.addEventListener('click', () => {
      shown = [...presets[button.dataset.layout]]
      arrange()
      dialog.close()
    })
  }
  document.getElementById('swap-panels').addEventListener('click', () => { swapped = !swapped; arrange(); dialog.close() })
  document.getElementById('layout-button').addEventListener('click', () => dialog.open ? dialog.close() : dialog.show())
  defaultLayout.onchange = () => { shown = [...presets[defaultLayout.value]]; arrange() }
  layoutOrder.onchange = () => { swapped = layoutOrder.value === 'swapped'; arrange() }
  arrange()
  return (index, toggle = true) => {
    if (!shown[index] && toggle) {
      shown[index] = true
      arrange()
    }
  }
}
