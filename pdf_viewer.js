import { TextLayer } from '/vendor/pdf.mjs'

// Each page shares one viewport for its canvas, text selection and SyncTeX.
export function pdfViewer(area, pages, onPage, onSource, onError, actions) {
  let document, first, entries = [], scale = 1, zoom = 'fit', current = 1, generation = 0
  let marker
  let menuLocation, menuClipboard
  const { menu, copy, locate, status, unavailable } = actions
  const observer = new IntersectionObserver(records => {
    for (const { target, isIntersecting } of records) {
      const entry = entries[Number(target.dataset.page) - 1]
      if (!entry || entry.element !== target) continue
      if (isIntersecting) void render(entry).catch(onError)
      else if (Math.abs(entry.number - current) > 6 && !selected(entry)) discard(entry)
    }
  }, { root: area, rootMargin: '450px 0px' })

  function discard(entry) {
    entry.task?.cancel()
    entry.task = null
    entry.textTask?.cancel()
    entry.textTask = null
    entry.text?.remove()
    entry.text = null
    if (entry.canvas) entry.canvas.remove()
    entry.canvas = null
  }

  function selected(entry) {
    const selection = window.getSelection()
    return !!entry.text && selection?.type === 'Range' && selection.rangeCount > 0 &&
      selection.getRangeAt(0).intersectsNode(entry.text)
  }

  function reset() {
    closeMenu()
    generation++
    observer.disconnect()
    entries.forEach(discard)
    entries = []
    pages.replaceChildren()
    document = first = marker = null
    current = 1
  }

  function size(entry, page = first) {
    const viewport = page.getViewport({ scale })
    entry.element.style.width = viewport.width + 'px'
    entry.element.style.height = viewport.height + 'px'
    entry.element.style.setProperty('--total-scale-factor', viewport.scale * viewport.userUnit)
    return viewport
  }

  async function render(entry) {
    if (entry.canvas || !document) return
    const version = generation
    const canvas = window.document.createElement('canvas')
    if (entry.number === 1) canvas.id = 'pdf-canvas'
    entry.canvas = canvas
    const page = await document.getPage(entry.number)
    if (version !== generation || entry.canvas !== canvas) return
    entry.page = page
    entry.viewport = size(entry, page)
    const viewport = entry.viewport
    const ratio = Math.min(window.devicePixelRatio || 1, 2)
    canvas.width = Math.ceil(viewport.width * ratio)
    canvas.height = Math.ceil(viewport.height * ratio)
    canvas.style.width = viewport.width + 'px'
    canvas.style.height = viewport.height + 'px'
    const text = window.document.createElement('div')
    text.className = 'textLayer'
    const textTask = new TextLayer({
      textContentSource: page.streamTextContent({ includeMarkedContent: true, disableNormalization: false }),
      container: text, viewport,
    })
    entry.text = text
    entry.textTask = textTask
    entry.element.prepend(canvas, text)
    const task = page.render({ canvas, viewport, transform: ratio === 1 ? null : [ratio, 0, 0, ratio, 0, 0] })
    entry.task = task
    const layers = await Promise.allSettled([task.promise, textTask.render()])
    if (entry.task === task) entry.task = null
    if (entry.textTask === textTask) entry.textTask = null
    if (version !== generation || entry.canvas !== canvas) return
    for (const layer of layers) {
      if (layer.status === 'rejected' && !['RenderingCancelledException', 'AbortException'].includes(layer.reason.name)) {
        onError(layer.reason)
      }
    }
  }

  async function open(value, lead, nextZoom, anchor) {
    reset()
    document = value
    first = lead
    entries = Array.from({ length: document.numPages }, (_, index) => {
      const element = window.document.createElement('div')
      element.className = 'pdf-page'
      element.dataset.page = index + 1
      return { element, number: index + 1 }
    })
    pages.replaceChildren(...entries.map(entry => entry.element))
    await resize(nextZoom, anchor)
  }

  function go(number) {
    if (!entries.length) return
    const entry = entries[Math.max(0, Math.min(entries.length - 1, number - 1))]
    current = entry.number
    area.scrollTop = entry.element.offsetTop - 12
    onPage(current, entries.length)
  }

  function visiblePage() {
    const position = area.scrollTop + Math.min(area.clientHeight / 3, 150)
    let low = 0, high = entries.length - 1
    while (low < high) {
      const middle = Math.ceil((low + high) / 2)
      if (entries[middle].element.offsetTop <= position) low = middle
      else high = middle - 1
    }
    return low + 1
  }

  function capture() {
    if (!entries.length || !area.clientWidth) return null
    const entry = entries[visiblePage() - 1]
    const element = entry.element
    const inset = Math.min(area.clientHeight / 3, 150)
    return {
      page: entry.number,
      y: (area.scrollTop + inset - element.offsetTop) / element.offsetHeight,
      x: (area.scrollLeft + area.clientWidth / 2 - element.offsetLeft) / element.offsetWidth,
    }
  }

  function restore(anchor) {
    if (!entries.length) return
    if (!anchor) { go(1); area.scrollLeft = 0; return }
    current = Math.min(anchor.page, entries.length)
    const element = entries[current - 1].element
    area.scrollTop = element.offsetTop + element.offsetHeight * anchor.y - Math.min(area.clientHeight / 3, 150)
    area.scrollLeft = element.offsetLeft + element.offsetWidth * anchor.x - area.clientWidth / 2
    current = visiblePage()
    onPage(current, entries.length)
  }

  async function resize(nextZoom = zoom, anchor) {
    zoom = nextZoom
    if (!document || !first || !area.clientWidth) return
    const nextScale = zoom === 'fit' ? Math.max(.2, (area.clientWidth - 26) / first.getViewport({ scale: 1 }).width) : Number(zoom)
    if (anchor === undefined && nextScale === scale && entries[current - 1]?.canvas?.isConnected) return
    if (anchor === undefined) anchor = capture()
    closeMenu()
    const version = ++generation
    scale = nextScale
    observer.disconnect()
    marker?.remove()
    marker = null
    for (const entry of entries) {
      discard(entry)
      size(entry, entry.page ?? first)
      observer.observe(entry.element)
    }
    restore(anchor)
    area.setAttribute('aria-busy', 'true')
    // Render the current page immediately. The observer renders nearby pages as they enter view.
    try { await render(entries[current - 1]) }
    finally { if (version === generation) area.setAttribute('aria-busy', 'false') }
  }

  area.addEventListener('scroll', () => {
    closeMenu()
    if (!entries.length) return
    current = visiblePage()
    onPage(current, entries.length)
    for (const entry of entries) {
      if (entry.canvas && Math.abs(entry.number - current) > 6 && !selected(entry)) discard(entry)
    }
  }, { passive: true })

  function sourcePoint(event) {
    const element = event.target.closest('.pdf-page')
    const entry = entries[Number(element?.dataset.page) - 1]
    if (!entry?.page || !entry.viewport) return null
    const box = element.getBoundingClientRect()
    if (!box.width || !box.height) return null
    const viewport = entry.page.getViewport({ scale })
    const [x, y] = viewport.convertToPdfPoint((event.clientX - box.left) * viewport.width / box.width,
      (event.clientY - box.top) * viewport.height / box.height)
    return { page: entry.number, x: x - entry.page.view[0], y: entry.page.view[3] - y }
  }

  area.addEventListener('dblclick', event => {
    // Preserve the browser's normal double-click word selection.
    if (!event.altKey && event.target.closest('.textLayer span')) return
    const position = sourcePoint(event)
    if (!position) return
    if (event.altKey) event.preventDefault()
    const problem = unavailable()
    if (problem) { if (event.altKey) onError(new Error(problem)); return }
    if (event.altKey) window.getSelection()?.removeAllRanges()
    closeMenu()
    onSource(position)
  })

  function textSelection() {
    const selection = window.getSelection()
    const inText = node => area.contains(node) && (node instanceof Element ? node : node?.parentElement)?.closest('.textLayer')
    return inText(selection?.anchorNode ?? null) && inText(selection?.focusNode ?? null) ? selection : null
  }

  function closeMenu(focus = false) {
    if (menu.hidden) return
    menu.hidden = true
    menuLocation = menuClipboard = null
    if (focus) area.focus({ preventScroll: true })
  }

  area.addEventListener('contextmenu', event => {
    if (event.shiftKey) return
    const position = sourcePoint(event)
    if (!position) return
    event.preventDefault()
    menuLocation = position
    menuClipboard = textSelection()?.toString() || ''
    const problem = unavailable()
    copy.disabled = !menuClipboard
    locate.disabled = !!problem
    status.textContent = problem
    status.hidden = !problem
    menu.hidden = false
    menu.style.left = Math.max(4, Math.min(event.clientX, window.innerWidth - menu.offsetWidth - 4)) + 'px'
    menu.style.top = Math.max(4, Math.min(event.clientY, window.innerHeight - menu.offsetHeight - 4)) + 'px'
    if (!copy.disabled) copy.focus({ preventScroll: true })
    else if (!locate.disabled) locate.focus({ preventScroll: true })
    else menu.focus({ preventScroll: true })
  })
  menu.tabIndex = -1
  menu.addEventListener('keydown', event => {
    if (event.key === 'Escape') { event.stopPropagation(); closeMenu(true) }
    if (event.key === 'ArrowUp' || event.key === 'ArrowDown') {
      event.preventDefault()
      const buttons = [copy, locate].filter(button => !button.disabled)
      const index = buttons.indexOf(window.document.activeElement)
      const step = event.key === 'ArrowDown' ? 1 : -1
      if (buttons.length) buttons[(index + step + buttons.length) % buttons.length].focus({ preventScroll: true })
    }
  })
  menu.addEventListener('focusout', event => {
    if (event.relatedTarget && !menu.contains(event.relatedTarget)) closeMenu()
  })
  window.document.addEventListener('pointerdown', event => {
    if (!menu.contains(event.target)) closeMenu()
  })
  window.addEventListener('resize', () => closeMenu())
  copy.addEventListener('click', async () => {
    const text = menuClipboard
    closeMenu(true)
    if (text) {
      try { await navigator.clipboard.writeText(text) }
      catch (error) { onError(new Error('无法写入剪贴板，请选中文字后按 Ctrl+C。', { cause: error })) }
    }
  })
  locate.addEventListener('click', () => {
    const position = menuLocation
    closeMenu()
    if (position) onSource(position)
  })

  area.ownerDocument.addEventListener('copy', event => {
    const selection = textSelection()
    if (!event.clipboardData || !selection || selection.isCollapsed ||
        event.target instanceof Element && event.target.closest('input, textarea, [contenteditable=true]')) return
    event.clipboardData.setData('text/plain', selection.toString())
    event.preventDefault()
  })

  area.addEventListener('keydown', event => {
    if (!event.shiftKey || event.ctrlKey || event.metaKey || event.altKey) return
    const movement = {
      ArrowLeft: ['left', 'character'], ArrowRight: ['right', 'character'],
      ArrowUp: ['backward', 'line'], ArrowDown: ['forward', 'line'],
    }[event.key]
    const selection = movement && textSelection()
    if (!selection?.modify) return
    event.preventDefault()
    selection.modify('extend', ...movement)
  })

  async function point(number, x, y, valid) {
    const entry = entries[number - 1]
    if (!entry) return false
    const active = document
    const page = entry.page ?? await document.getPage(number)
    if (active !== document || !valid()) return false
    entry.page = page
    size(entry, page)
    const viewport = page.getViewport({ scale })
    const [left, top] = viewport.convertToViewportPoint(page.view[0] + x, page.view[3] - y)
    marker?.remove()
    marker = window.document.createElement('span')
    marker.className = 'pdf-location'
    marker.style.left = left + 'px'
    marker.style.top = top + 'px'
    entry.element.append(marker)
    area.scrollTop = entry.element.offsetTop + top - area.clientHeight / 3
    area.scrollLeft = entry.element.offsetLeft + left - area.clientWidth / 2
    const location = marker
    setTimeout(() => location.remove(), 2200)
    return true
  }

  return { open, reset, resize, go, point, capture, get scale() { return scale } }
}
