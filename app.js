import { editor, highlight, locate, locateOffset, openSearchPanel } from '/vendor/editor.js'
import { panels } from '/panels.js'
import { pdfViewer } from '/pdf_viewer.js'
import { renderStructure, richStructure } from '/insertion_preview.js'
import { sourceDocuments } from '/documents.js'
import { icons, preferences } from '/preferences.js'
import { homeQuotes } from '/home_quotes.js'
import { getDocument, GlobalWorkerOptions } from '/vendor/pdf.mjs'

GlobalWorkerOptions.workerSrc = '/vendor/pdf.worker.mjs'
const $ = id => document.getElementById(id)
const session = document.querySelector('meta[name="underbranch-session"]').content
let project, file, view, saveTimer, saveInFlight, switching = false
let documents = sourceDocuments()
let fileRequest = 0
let build, pdfLoading, pdfBytes, pdfId, pageNumber = 1, pdfGeneration = 0
let requestedPdf, navigation = 0, followBuild, syncTimer
let autoTimer, autoPending, bibPlan, syncLocation
let selection, preview, images = [], noticeTimer, building = false
let conversionVersion = 0, conversionTimer, sourceRequest = 0, applyingInsertion = false
let originalFile, attachments = [], selectedAttachment, attachmentUrl, embeddedInsertion = false
let importToken
let attachmentListError = '', attachmentRequest = 0
let fileAction = null
let resizeTimer
let activity = 'files', recentProjects = [], homeAnchor
const closedFolders = new Set()
const attachmentType = 'application/x-underbranch-attachment'
const viewer = pdfViewer($('pdf-area'), $('pdf-pages'), (page, total) => {
  pageNumber = page
  $('page-number').textContent = page + ' / ' + total
  $('page-total').textContent = '/ ' + total
  $('jump-page').max = total
  if (document.activeElement !== $('jump-page')) $('jump-page').value = page
}, position => {
  dismissPdfTip()
  void task(() => syncPdf({ direction: 'reverse', ...position }), dialogError('sync-status'))()
}, error => notify(error.message), {
  menu: $('pdf-context-menu'), copy: $('pdf-context-copy'), locate: $('pdf-context-locate'),
  status: $('pdf-context-status'), unavailable: reverseUnavailable,
})
const showPane = panels(() => {
  clearTimeout(resizeTimer)
  resizeTimer = setTimeout(() => {
    if ($('zoom').value === 'fit' && document.querySelector('.preview').clientWidth) void task(() => viewer.resize())()
  }, 100)
})
icons()
preferences()
homeQuotes()

function enableAttachmentDrag(button, path) {
  button.draggable = true
  button.addEventListener('dragstart', event => {
    event.dataTransfer.setData(attachmentType, project.id + ':' + path)
    event.dataTransfer.effectAllowed = 'copy'
  })
}

async function api(path, method = 'GET', body) {
  const headers = { 'X-UnderBranch-Session': session }
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  let response, result
  try {
    response = await fetch('/api' + path, { method, headers, cache: 'no-store',
      body: body === undefined ? undefined : JSON.stringify(body) })
    const isJson = response.headers.get('Content-Type')?.startsWith('application/json')
    if (isJson) result = await response.json()
    else if (response.ok) result = new Uint8Array(await response.arrayBuffer())
  } catch (error) {
    const message = error instanceof SyntaxError ? '本地服务返回了不完整的数据。请重新连接后重试。'
      : '无法连接本地工作台。请保持 UnderBranch 启动窗口开启，再重新连接。'
    showConnectionError(message)
    throw new Error(message, { cause: error })
  }
  if (!response.ok) {
    const error = new Error(result?.error || '本地服务返回错误（' + response.status + '）。')
    error.status = response.status
    if (response.status === 403) showConnectionError(error.message)
    throw error
  }
  $('connection-status').hidden = true
  return result
}

function showConnectionError(message) {
  $('connection-message').textContent = message
  $('connection-status').hidden = false
}

function projectApi(suffix = '') {
  return '/projects/' + project.id + suffix
}

function notify(message) {
  clearTimeout(noticeTimer)
  const notice = $('notice')
  notice.textContent = message
  notice.hidden = false
  noticeTimer = setTimeout(() => { notice.hidden = true }, 8000)
}

function task(handler, report = error => notify(error.message)) {
  return async event => {
    event?.preventDefault()
    try { await handler(event) } catch (error) { report(error) }
  }
}

function editList(changes) {
  const list = []
  changes.iterChanges((from, to, _start, _end, insert) => list.push({ from, to, insert: insert.toString() }))
  return list
}

function activeSource(range = view?.state.selection.main) {
  if (!range) return null
  return documents.target(range.from, range.to)
}

function changed(update) {
  if (update.docChanged) {
    navigation++
    const edits = documents.plan(editList(update.changes))
    if (edits) {
      documents.apply(edits, true, update.transactions.some(item => item.isUserEvent('input.type')))
      documents.text()
      scheduleSave()
      if (activity === 'outline') drawOutline()
    }
  }
  const current = activeSource()
  file = current ? documents.files.get(current.path) : null
  if (current) {
    const { line, column } = sourceLine(current.path, current.from)
    $('editor-position').textContent = 'UTF-8 · 第 ' + line + ' 行，第 ' + column + ' 列'
  }
  fileButtons()
}

function scheduleSave() {
  clearTimeout(saveTimer)
  updateSaveStatus(documents.pending().length ? '待保存' : '已保存')
  if (!documents.pending().length && !saveInFlight) return
  $('sync-status').textContent = build?.artifact ? '源文件已改动，定位前请重新编译。' : ''
  saveTimer = setTimeout(() => { void task(flush)() }, 650)
}

function updateSaveStatus(text) {
  $('save-status').textContent = text
  $('save-status').dataset.status = { 已保存: 'saved', 保存失败: 'failed' }[text] || 'pending'
}

function fileButtons() {
  $('save').disabled = !view
  $('show-smartdrop').disabled = !file
  $('search-file').disabled = !view
  $('sync-forward').disabled = !file || !pdfId
  $('compile').disabled = !project?.entry || building || build?.state === 'running'
}

function rememberEditor() {
  if (!view || !documents.mode) return
  const selection = view.state.selection.main
  documents.positions.set(documents.mode, { offset: selection.head, top: view.scrollDOM.scrollTop,
    origin: documents.target(selection.head, selection.head, true) })
  if (project) try {
    localStorage.setItem('ub.session.' + project.id, JSON.stringify({
      mode: documents.mode, positions: [...documents.positions], tabs: documents.tabs,
    }))
  } catch {}
}

function mountEditor(mode, focus = false, position = null) {
  view?.destroy()
  const text = documents.start(mode)
  const stored = documents.positions.get(mode)
  const anchor = position ?? (stored?.origin && documents.position(stored.origin.path, stored.origin.from))
    ?? stored?.offset ?? 0
  view = editor($('editor'), text, Math.max(0, Math.min(text.length, anchor)), changed, editorPaste, editorDrop, {
    copy: copyAcrossFiles,
    cut: cutAcrossFiles,
    filter: transaction => {
      if (documents.plan(editList(transaction.changes))) return true
      notify('此操作跨越了源文件边界。请在单个区块编辑，或打开对应文件。')
      return false
    },
    undo: redo => {
      rememberEditor()
      if (!documents.history(redo)) return
      navigation++
      const source = documents.lastEdit
      const projection = documents.text()
      const cursor = source && documents.position(source.path, source.offset)
      if (!projection && !source) return
      mountEditor(mode, true, cursor)
      scheduleSave()
    },
  })
  if (stored?.top) {
    const mounted = view
    mounted.requestMeasure({ read: () => stored.top, write: top => { mounted.scrollDOM.scrollTop = top } })
  }
  const target = activeSource()
  file = target ? documents.files.get(target.path) : null
  if (focus) view.focus()
  updateHighlights()
  $('file-title').textContent = mode === '@full' ? '全文 TeX · ' + $('entry').value : mode
  updateSaveStatus(documents.pending().length ? '待保存' : '已保存')
  drawTabs()
  drawTree()
  if (activity === 'outline') drawOutline()
  fileButtons()
}

function showFile(contents) {
  rememberEditor()
  documents.receive(contents)
  mountEditor(contents.path)
}

function drawTabs() {
  const container = $('editor-tabs')
  const names = [ ...(project?.entry ? ['@full'] : []), ...documents.tabs ]
  container.replaceChildren(...names.map(path => {
    const tab = document.createElement('div')
    tab.className = 'editor-tab'
    const button = document.createElement('button')
    button.textContent = path === '@full' ? '全文 TeX' : path.split('/').at(-1)
    button.title = path === '@full' ? '全文 TeX' : path
    if (documents.mode === path) button.setAttribute('aria-current', 'true')
    button.addEventListener('click', task(() => path === '@full' ? openFull() : loadFile(path)))
    tab.append(button)
    if (path !== '@full') {
      const close = document.createElement('button')
      close.textContent = '×'
      close.setAttribute('aria-label', '关闭 ' + path)
      close.addEventListener('click', task(async () => {
        await flush()
        documents.tabs.splice(documents.tabs.indexOf(path), 1)
        if (documents.mode === path) await openFull()
        drawTabs()
      }))
      tab.append(close)
    }
    return tab
  }))
}

async function openFull(reveal = true) {
  if (!project?.entry) return
  navigation++
  const id = ++fileRequest
  const store = documents
  rememberEditor()
  const entry = $('entry').value || project.entry
  try {
    if (documents.needsLayout || $('editor').dataset.entry !== entry) {
      await flush()
      if (documents !== store || id !== fileRequest) return
      const layout = await api(projectApi('/documents?entry=' + encodeURIComponent(entry)))
      if (documents !== store || id !== fileRequest) return
      store.setLayout(layout)
      $('editor').dataset.entry = entry
    }
    $('source-warning').hidden = true
    if (reveal) showPane(1)
    mountEditor('@full')
  } catch (error) {
    if (documents !== store || id !== fileRequest) return
    $('source-warning').textContent = error.message
    $('source-warning').hidden = false
    if (!view || documents.mode === '@full') await loadFile(entry)
  }
}

async function flush() {
  clearTimeout(saveTimer)
  while (saveInFlight) await saveInFlight
  const changes = documents.pending()
  if (!changes.length) return
  const store = documents
  updateSaveStatus('保存中')
  saveInFlight = changes.length === 1
    ? api(projectApi('/file'), 'PUT', changes[0]).then(result => [result])
    : api(projectApi('/documents'), 'PUT', { files: changes })
  try {
    store.acknowledge(await saveInFlight)
    if (documents !== store) return
    changes.forEach(change => scheduleAuto(change.path))
    updateSaveStatus(store.pending().length ? '待保存' : '已保存')
    if (store.pending().length) scheduleSave()
  } catch (error) {
    updateSaveStatus('保存失败')
    throw error
  } finally { saveInFlight = null }
}

function attachmentButton(item) {
  const button = document.createElement('button')
  button.textContent = item.name
  button.className = 'asset-file'
  button.title = item.name
  button.addEventListener('click', task(() => viewAttachment(item.path), dialogError('attachment-status')))
  enableAttachmentDrag(button, item.path)
  return button
}

function drawTree() {
  if (!project) return
  const root = new Map()
  for (const item of project.files) {
    if (/^attachments\/[0-9a-f]{32}\//.test(item.path)) continue
    const path = item.path.split('/')
    let group = root
    for (const directory of path.slice(0, -1)) {
      if (!group.has(directory)) group.set(directory, new Map())
      group = group.get(directory)
    }
    group.set(path.at(-1), item)
  }
  function elements(items, parent = '') {
    const list = document.createElement('ul')
    const entries = [...items].sort((a, b) => Number(b[1] instanceof Map) - Number(a[1] instanceof Map)
      || a[0].localeCompare(b[0], 'zh-CN', { numeric: true }))
    for (const [name, item] of entries) {
      const row = document.createElement('li')
      if (item instanceof Map) {
        const group = document.createElement('details')
        const path = parent + name + '/'
        group.open = !closedFolders.has(path)
        group.addEventListener('toggle', () => {
          if (group.open) closedFolders.delete(path)
          else closedFolders.add(path)
        })
        const label = document.createElement('summary')
        label.textContent = name
        group.append(label, elements(item, path))
        row.append(group)
      } else {
        row.className = 'file-row'
        const label = document.createElement(item.editable || item.image ? 'button' : 'span')
        label.textContent = name
        label.title = item.path
        if (item.editable) {
          if (item.path === documents.mode) label.setAttribute('aria-current', 'true')
          label.addEventListener('click', task(() => loadFile(item.path)))
          if (build?.diagnostics?.some(issue => issue.path === item.path)) {
            label.classList.add('file-error')
            label.title += ' · 有编译诊断'
          }
        } else if (item.image) {
          label.classList.add('asset-file')
          label.addEventListener('click', task(() => viewAttachment(item.path), dialogError('attachment-status')))
          enableAttachmentDrag(label, item.path)
        }
        row.append(label)
        if (item.editable || item.image || /\.(pdf|bst)$/i.test(item.path)) {
          const actions = document.createElement('button')
          actions.className = 'file-actions'
          actions.textContent = '⋯'
          actions.title = '文件操作'
          actions.setAttribute('aria-label', name + ' 文件操作')
          actions.addEventListener('click', () => openFileActions(item.path))
          row.append(actions)
        }
      }
      list.append(row)
    }
    return list
  }
  const legacy = root.get('assets')
  if (legacy instanceof Map) root.delete('assets')
  const tree = elements(root)
  const topLink = document.createElement('button')
  topLink.textContent = '全文 TeX'
  if (documents.mode === '@full') topLink.setAttribute('aria-current', 'true')
  topLink.disabled = !project.entry
  topLink.addEventListener('click', task(openFull))
  const items = document.createElement('details')
  items.open = true
  const summary = document.createElement('summary')
  summary.textContent = '附件' + (attachments.length ? ' · ' + attachments.length : '')
  items.append(summary)
  items.append(...attachments.map(attachmentButton))
  if (legacy instanceof Map) items.append(elements(legacy))
  if (attachmentListError) {
    const retry = document.createElement('button')
    retry.textContent = '重新加载附件'
    retry.title = attachmentListError
    retry.addEventListener('click', task(refreshAttachments))
    items.append(retry)
  } else if (!attachments.length && !(legacy instanceof Map)) {
    const empty = document.createElement('span')
    empty.textContent = '尚无附件'
    items.append(empty)
  }
  $('tree').replaceChildren(topLink, tree, items)
  const attached = $('attachments-panel')
  attached.replaceChildren(...attachments.map(attachmentButton))
  if (legacy instanceof Map) attached.append(elements(legacy))
  if (attachmentListError) {
    const retry = document.createElement('button')
    retry.textContent = '重新加载附件'
    retry.addEventListener('click', task(refreshAttachments))
    attached.append(retry)
  }
  if (!attached.childElementCount) attached.textContent = '尚无附件'
}

function drawOutline() {
  const list = $('outline-panel')
  const headings = []
  const entries = documents.mode === '@full' ? documents.spans : [...documents.files.values()].map(item => ({
    path: item.path, from: 0, to: item.text.length,
  }))
  const pattern = /(?:^|[^\\])\\(part|chapter|section|subsection|subsubsection|paragraph)\*?(?:\[[^\]\n]*\])?\s*\{([^{}\n]+)\}/g
  const levels = ['part', 'chapter', 'section', 'subsection', 'subsubsection', 'paragraph']
  for (const span of entries) {
    if (!span.path.endsWith('.tex')) continue
    const body = documents.files.get(span.path).text.slice(span.from, span.to)
    const source = body.replace(/(^|[^\\])%[^\n]*/g, match => ' '.repeat(match.length))
    for (const heading of source.matchAll(pattern)) {
      const button = document.createElement('button')
      button.textContent = heading[2]
      button.dataset.depth = Math.max(0, levels.indexOf(heading[1]) - 2)
      const position = sourceLine(span.path, span.from + heading.index + (heading[0][0] === '\\' ? 0 : 1))
      button.title = position.path + ':' + position.line
      button.addEventListener('click', task(() => locateSource(position.path, position.line)))
      headings.push(button)
    }
  }
  list.replaceChildren(...headings)
  if (!headings.length) list.textContent = '暂无可识别的章节。'
}

function selectActivity(name) {
  activity = name
  showPane(0)
  $('activity-heading').textContent = { files: '项目文件', outline: '文档大纲', attachments: '附件' }[name]
  $('tree').hidden = $('file-tools').hidden = name !== 'files'
  $('outline-panel').hidden = name !== 'outline'
  $('attachments-panel').hidden = name !== 'attachments'
  for (const button of document.querySelectorAll('[data-activity]')) {
    button.setAttribute('aria-pressed', String(button.dataset.activity === name))
  }
  if (name === 'outline') drawOutline()
}

async function refreshAttachments() {
  const ticket = ++attachmentRequest
  const pid = project.id
  attachmentListError = ''
  try {
    const items = await api(projectApi('/attachments'))
    if (pid !== project?.id || ticket !== attachmentRequest) return
    attachments = items
  } catch (error) {
    if (pid !== project?.id || ticket !== attachmentRequest) return
    attachmentListError = error.message
  }
  drawTree()
}

async function loadFile(path, valid = null, reveal = true) {
  if (!valid) navigation++
  const id = ++fileRequest
  if (path === documents.mode) return
  const store = documents
  if (reveal) showPane(1)
  const cached = documents.files.get(path)
  const records = cached && cached.text !== cached.saved ? cached : await api(projectApi('/file?path=' + encodeURIComponent(path)))
  if (documents === store && id === fileRequest && (!valid || valid())) showFile(records)
}

function openFileActions(path = null) {
  fileAction = { path, operation: path ? 'rename' : 'create' }
  $('file-actions-heading').textContent = path ? '文件操作' : '新建文件'
  $('file-action-path').textContent = path || ''
  $('file-action-name').hidden = false
  $('file-action-input').required = true
  $('file-action-input').value = path || ''
  $('file-action-submit').textContent = path ? '重命名' : '新建文件'
  $('file-action-delete').hidden = !path
  $('file-action-status').textContent = ''
  $('file-actions-dialog').showModal()
  $('file-action-input').focus()
}

async function changeProjectFile() {
  if (!fileAction || switching) return
  switching = true
  try {
    await flush()
    const { path, operation } = fileAction
    const name = $('file-action-input').value.trim()
    const prior = documents.mode
    const entry = $('entry').value
    if (operation === 'rename' && path === name) { $('file-actions-dialog').close(); return }
    project = await api(projectApi('/file-action'), 'POST', {
      operation, path: operation === 'create' ? name : path, destination: name,
    })
    if (path) documents.moved(path, operation === 'rename' ? name : null)
    fillEntries(project.entries.includes(entry) ? entry : project.entry)
    $('file-actions-dialog').close()
    if (operation === 'create' || (operation === 'rename' && prior === path)) {
      await loadFile(name)
      view?.focus()
    }
    else if (prior === '@full' || (operation === 'delete' && prior === path)) {
      if (project.entry) await openFull()
      else if (project.files.some(item => item.editable)) await loadFile(project.files.find(item => item.editable).path)
      else {
        view?.destroy()
        documents = sourceDocuments()
        view = file = null
        $('file-title').textContent = '选择源文件'
        $('save-status').textContent = ''
      }
    }
    await refreshAttachments()
    drawTabs()
    fileButtons()
  } finally { switching = false }
}

async function displayProject(record, resume = false) {
  navigation++
  followBuild = null
  if (project?.id !== record.id) closedFolders.clear()
  documents = sourceDocuments()
  delete $('editor').dataset.entry
  $('source-warning').hidden = true
  file = null
  view?.destroy()
  view = null
  project = record
  clearTimeout(autoTimer)
  autoPending = syncLocation = null
  $('auto-compile').checked = false
  $('sync-status').textContent = ''
  attachments = []
  attachmentListError = ''
  homeAnchor = null
  showSurface('workspace')
  updateProjectHeading()
  $('file-title').textContent = '选择源文件'
  $('save-status').textContent = ''
  fillEntries(project.entry)
  $('engine').value = 'xelatex'
  $('bib').value = project.bibliography ?? 'none'
  updateCompileLabel()
  await clearPdf()
  pollVersion++
  displayBuild(await api(projectApi('/build')))
  let previous
  if (resume) try { previous = JSON.parse(localStorage.getItem('ub.session.' + project.id)) } catch {}
  if (Array.isArray(previous?.positions)) for (const [key, value] of previous.positions) documents.positions.set(key, value)
  if (Array.isArray(previous?.tabs)) documents.tabs.push(...previous.tabs.filter(path => project.files.some(item => item.path === path && item.editable)))
  if (previous?.mode && documents.tabs.includes(previous.mode)) await loadFile(previous.mode, null, false)
  else if (project.entry) await openFull(false)
  else if (project.files.find(item => item.editable)) await loadFile(project.files.find(item => item.editable).path)
  await refreshAttachments()
  fileButtons()
  if (build.state === 'running') poll(project.id, ++pollVersion)
}

function fillEntries(active) {
  $('entry').replaceChildren(...project.entries.map(path => new Option(path, path, false, path === active)))
}

function updateProjectHeading() {
  $('project-title').textContent = project.name
  $('project-rename').title = project.name + ' · 重命名'
  $('project-folder').textContent = project.folder
  $('project-folder').title = project.folder + ' · 点击复制'
}

function updateCompileLabel() {
  const engine = $('engine').selectedOptions[0]?.textContent
  const bib = $('bib').value === 'none' ? '' : ' · ' + $('bib').selectedOptions[0]?.textContent
  $('compile-config').textContent = engine + bib
}

function showSurface(surface) {
  const working = surface === 'workspace'
  $('workspace').hidden = !working
  $('welcome').hidden = surface !== 'home'
  $('settings-page').hidden = surface !== 'settings'
  for (const id of ['project-heading', 'layout-button', 'project-history', 'export-menu', 'compile-config']) $(id).hidden = !working
  $('return-workspace').hidden = working || !project
  if (!working) for (const id of ['layout-dialog', 'compile-dialog', 'history-dialog']) $(id).close()
}

function projectForm(kind) {
  $('project-forms').hidden = !kind
  if (!kind) return
  $('project-form-title').textContent = { create: '新建论文', open: '打开已有项目', import: '导入 TeX 或 ZIP' }[kind]
  for (const name of ['create', 'open', 'import']) $(name + '-project').hidden = name !== kind
  $('project-inspection').hidden = true
  $('project-error').textContent = ''
  const target = { create: 'project-name', open: 'folder-path', import: 'project-upload' }[kind]
  $(target).focus()
}

function librarySection(section) {
  $('library-hero').hidden = section !== 'home'
  $('library-recent').hidden = !['home', 'recent'].includes(section)
  $('template-center').hidden = section !== 'templates'
  $('library-runtime').hidden = section !== 'runtime'
  if (section === 'runtime') inspectRuntime()
  for (const button of document.querySelectorAll('[data-library]')) {
    if (button.dataset.library === section) button.setAttribute('aria-current', 'page')
    else button.removeAttribute('aria-current')
  }
  projectForm()
}

const thumbnails = new Map()
const thumbnailObserver = new IntersectionObserver(entries => {
  for (const entry of entries) {
    if (!entry.isIntersecting) continue
    thumbnailObserver.unobserve(entry.target)
    void projectThumbnail(entry.target)
  }
})

async function projectThumbnail(frame) {
  const id = frame.dataset.project
  let loading
  try {
    const state = await api('/projects/' + id + '/build')
    if (!state.artifact || !frame.isConnected) return
    const key = id + ':' + state.artifact
    if (!thumbnails.has(key)) {
      const data = await api('/projects/' + id + '/pdf?id=' + state.artifact)
      if (!frame.isConnected) return
      loading = getDocument({ data, useWasm: false, isEvalSupported: false, cMapPacked: true,
        cMapUrl: '/vendor/cmaps/', standardFontDataUrl: '/vendor/standard_fonts/' })
      const pdf = await loading.promise
      const page = await pdf.getPage(1)
      const viewport = page.getViewport({ scale: 220 / page.getViewport({ scale: 1 }).width })
      const canvas = document.createElement('canvas')
      canvas.width = Math.ceil(viewport.width)
      canvas.height = Math.ceil(viewport.height)
      await page.render({ canvas, viewport }).promise
      if (thumbnails.size >= 32) thumbnails.delete(thumbnails.keys().next().value)
      thumbnails.set(key, canvas.toDataURL())
    }
    if (!frame.isConnected) return
    const image = document.createElement('img')
    image.src = thumbnails.get(key)
    image.alt = '最近成功编译的 PDF 首页'
    frame.replaceChildren(image)
  } catch { /* Unavailable projects keep their document placeholder. */ }
  finally { if (loading) void loading.destroy().catch(() => {}) }
}

function drawRecent() {
  thumbnailObserver.disconnect()
  const search = $('project-search').value.trim().toLocaleLowerCase()
  const list = $('recent-projects')
  const cards = recentProjects.filter(item => (item.name + ' ' + item.folder).toLocaleLowerCase().includes(search)).map(item => {
    const card = document.createElement('article')
    card.className = 'project-card'
    const open = document.createElement('button')
    open.className = 'project-card-open'
    open.title = item.folder
    open.addEventListener('click', task(() => chooseProject(() => api('/projects/' + item.id + '/activate', 'POST')), projectError))
    const frame = document.createElement('span')
    frame.className = 'project-thumbnail'
    frame.dataset.project = item.id
    const placeholder = document.createElement('span')
    placeholder.className = 'document-placeholder'
    placeholder.dataset.icon = 'files'
    frame.append(placeholder)
    const name = document.createElement('strong')
    name.textContent = item.name
    const meta = document.createElement('small')
    meta.textContent = [...$('new-template').options].find(option => option.value === item.template)?.textContent || '本地 LaTeX 项目'
    const time = document.createElement('time')
    time.textContent = item.last_opened_at ? new Date(item.last_opened_at).toLocaleString() : ''
    open.append(frame, name, meta, time)
    const menu = document.createElement('details')
    menu.className = 'project-card-actions'
    const toggle = document.createElement('summary')
    toggle.textContent = '⋯'
    toggle.setAttribute('aria-label', item.name + ' 项目操作')
    const copy = document.createElement('button')
    copy.textContent = '复制路径'
    copy.addEventListener('click', task(async () => {
      await navigator.clipboard.writeText(item.folder)
      menu.open = false
    }))
    const reveal = document.createElement('button')
    reveal.textContent = '打开文件夹'
    reveal.addEventListener('click', task(async () => {
      await api('/projects/' + item.id + '/reveal', 'POST', {})
      menu.open = false
    }))
    menu.append(toggle, copy, reveal)
    card.append(open, menu)
    icons(card)
    thumbnailObserver.observe(frame)
    return card
  })
  list.replaceChildren(...cards)
  if (!cards.length) list.textContent = search ? '没有匹配的项目。' : '尚未打开本地项目。'
}

async function inspectRuntime(deep = false) {
  const dialog = $('runtime-dialog')
  if (!dialog.open) dialog.showModal()
  if ($('runtime-refresh').disabled) return
  $('runtime-refresh').disabled = $('runtime-verify').disabled = true
  const summary = $('runtime-summary')
  summary.textContent = deep ? '正在逐文件校验 SHA-256，请稍候…' : '正在检测工具版本，Biber 首次解包可能需要约一分钟…'
  $('runtime-tools').replaceChildren()
  try {
    const report = await api(deep ? '/runtime/verify' : '/runtime', 'POST')
    summary.textContent = [report.mode, report.integrity, ...report.issues].join(' · ')
    const labels = {xelatex: 'XeLaTeX', pdflatex: 'pdfLaTeX', bibtex: 'BibTeX', biber: 'Biber', synctex: 'SyncTeX', pandoc: 'Pandoc'}
    for (const [key, tool] of Object.entries(report.tools)) {
      const row = document.createElement('div')
      const title = document.createElement('strong')
      title.textContent = labels[key] || key
      const detail = document.createElement('span')
      detail.textContent = tool.version
      const path = document.createElement('small')
      path.textContent = tool.path
      row.append(title, detail, path)
      $('runtime-tools').append(row)
    }
  } catch (error) {
    summary.textContent = error.message
  } finally {
    $('runtime-refresh').disabled = $('runtime-verify').disabled = false
  }
}
$('runtime-open').onclick = $('runtime-refresh').onclick = () => inspectRuntime()
$('runtime-verify').onclick = () => inspectRuntime(true)

async function refreshProjects() {
  const state = await api('/state')
  $('runtime').textContent = state.runtime.programs.length
    ? '编译环境 · ' + state.runtime.mode + ' · ' + state.runtime.programs.join(' / ')
    : state.runtime.mode + ' · 暂未检测到 TeX 编译器'
  $('runtime-path').textContent = state.runtime.directory || ''
  $('settings-runtime').textContent = $('runtime').textContent
  recentProjects = [...state.projects].sort((a, b) => (b.last_opened_at || '').localeCompare(a.last_opened_at || ''))
  drawRecent()
  return state
}

const dialogError = id => error => { $(id).textContent = error.message }
const projectError = error => {
  if ($('project-forms').hidden) notify(error.message)
  else dialogError('project-error')(error)
}

async function openProjectManager() {
  if (project) {
    navigation++
    rememberEditor()
    await flush()
    homeAnchor = viewer.capture()
  }
  showSurface('home')
  librarySection('home')
  $('project-error').textContent = ''
  await refreshProjects()
}

async function chooseProject(select) {
  if (switching) return
  switching = true
  navigation++
  try {
    $('project-error').textContent = ''
    await flush()
    await displayProject(await select())
    projectForm()
  } finally { switching = false }
}

async function clearPdf() {
  ++pdfGeneration
  requestedPdf = null
  viewer.reset()
  const previous = pdfLoading
  pdfLoading = null
  pdfBytes = pdfId = null
  $('pdf-controls').hidden = true
  $('pdf-placeholder').hidden = false
  $('pdf-placeholder').textContent = '编译成功后在此查看 PDF。'
  document.querySelector('[data-export="pdf"]').disabled = true
  $('sync-forward').disabled = true
  $('pdf-area').setAttribute('aria-busy', 'false')
  $('pdf-sync-tip').hidden = true
  if (previous) await previous.destroy()
}

async function loadPdf(artifact, follow) {
  if (pdfId === artifact || requestedPdf === artifact) return
  const generation = ++pdfGeneration
  requestedPdf = artifact
  $('pdf-area').setAttribute('aria-busy', 'true')
  let loading
  try {
    const bytes = await api(projectApi('/pdf?id=' + artifact))
    if (generation !== pdfGeneration) return
    loading = getDocument({
      data: bytes.slice(), useWasm: false, isEvalSupported: false,
      cMapUrl: '/vendor/cmaps/', cMapPacked: true, standardFontDataUrl: '/vendor/standard_fonts/',
    })
    const documentPdf = await loading.promise
    const lead = await documentPdf.getPage(1)
    if (generation !== pdfGeneration) return
    const previous = pdfLoading
    const anchor = viewer.capture()
    pdfLoading = loading
    pdfBytes = bytes
    pdfId = artifact
    $('pdf-placeholder').hidden = true
    $('pdf-controls').hidden = false
    document.querySelector('[data-export="pdf"]').disabled = false
    const opened = viewer.open(documentPdf, lead, $('zoom').value, anchor)
    if (previous) void previous.destroy().catch(() => {})
    await opened
    if (generation !== pdfGeneration) return
    if (!reverseUnavailable() && localStorage.getItem('ub.pdf-reverse-tip') !== 'seen') $('pdf-sync-tip').hidden = false
    fileButtons()
    await followPdf(follow, artifact)
  } catch (error) {
    if (generation !== pdfGeneration) return
    if (pdfId) notify('PDF 预览更新失败 · ' + error.message)
    else {
      $('pdf-placeholder').textContent = 'PDF 渲染失败 · ' + error.message
      $('pdf-placeholder').hidden = false
    }
  } finally {
    if (loading && pdfLoading !== loading) void loading.destroy().catch(() => {})
    if (generation === pdfGeneration) {
      requestedPdf = null
      $('pdf-area').setAttribute('aria-busy', 'false')
    }
  }
}

async function followPdf(follow, artifact) {
  if (!follow || !artifact || !follow.source || !follow.valid() || !$('pdf-area').clientWidth) return
  try { await syncPdf({ direction: 'forward', ...follow.source }, follow.valid, true) }
  catch { /* The reading anchor already covers unmapped or changed source. */ }
}

function reverseUnavailable() {
  if (building || build?.state === 'running') return '请等待本次编译完成。'
  if (build?.state === 'failed') return '编译失败。当前为上次成功的 PDF，请重新编译后定位。'
  if (!pdfId || build?.artifact !== pdfId) return '请等待最新 PDF 加载，再定位源码。'
  if (!build.sync_available) return '此 PDF 缺少 SyncTeX 数据或查询工具。请检查编译环境并强制重新编译。'
  if (documents.pending().length) return '源文件有未编译的改动，请重新编译。'
  return ''
}

function dismissPdfTip() {
  $('pdf-sync-tip').hidden = true
  localStorage.setItem('ub.pdf-reverse-tip', 'seen')
}
$('dismiss-pdf-tip').addEventListener('click', dismissPdfTip)

async function syncPdf(position, followValid = null, quiet = false) {
  if (!project) return
  if (!pdfId) throw new Error('请等待最新 PDF 加载，再使用同步定位。')
  const artifact = pdfId
  const pid = project.id
  const operation = followValid ? navigation : ++navigation
  const valid = () => project?.id === pid && artifact === pdfId && operation === navigation &&
    (!followValid || followValid())
  try {
    if (position.direction === 'reverse' && reverseUnavailable()) throw new Error(reverseUnavailable())
    if (!followValid) await flush()
    if (!valid()) return
    const result = await api('/projects/' + pid + '/synctex', 'POST', { artifact, ...position })
    if (!valid() || result.artifact !== artifact) return
    if (position.direction === 'forward') {
      if (!quiet) {
        showPane(2)
        clearTimeout(resizeTimer)
        await viewer.resize($('zoom').value)
      }
      if (!await viewer.point(result.page, result.x, result.y, valid)) return
      $('sync-status').textContent = '已定位到 PDF 第 ' + result.page + ' 页。'
    } else {
      showPane(1)
      let offset = projectedOffset(result.path, result.line, result.column)
      if (offset === null) {
        await loadFile(result.path, valid)
        offset = projectedOffset(result.path, result.line, result.column)
      }
      if (!valid()) return
      if (offset === null) throw new Error('无法在编辑器中映射此源文件位置。请检查文件后重新编译。')
      syncLocation = result
      updateHighlights()
      locateOffset(view, offset)
      clearTimeout(syncTimer)
      syncTimer = setTimeout(() => { syncLocation = null; updateHighlights() }, 2200)
      $('sync-status').textContent = '已定位到 ' + result.path + ' 第 ' + result.line + ' 行' +
        (result.column ? '，第 ' + result.column + ' 列。' : '。此构建只提供行号。')
    }
  } catch (error) {
    if (valid() && !quiet) throw error
  }
}

function displayBuild(state) {
  if (!build || build.state !== state.state || build.artifact !== state.artifact) $('raw-log').open = false
  build = state
  if (state.state !== 'running') {
    if (state.state === 'succeeded') {
      syncLocation = null
      $('sync-status').textContent = ''
    }
    if (autoPending) queueAuto()
  }
  const labels = {
    idle: '等待编译', running: '编译中，请稍候', succeeded: state.reused ? '编译成功' : '编译成功，已生成 PDF',
    failed: state.artifact ? '编译失败 · 当前为上次成功的 PDF' : '编译失败',
  }
  const detail = state.reused ? ' · 已复用 PDF' : state.passes ? ' · ' + state.passes + ' 轮' : ''
  $('build-status').textContent = labels[state.state] + detail + (state.seconds ? ' · ' + state.seconds + ' 秒' : '')
  $('log-panel').dataset.state = state.state
  $('build-log').textContent = state.log
  $('raw-log').hidden = !state.log
  renderDiagnostics()
  drawTree()
  fileButtons()
  const follow = state.state === 'succeeded' ? followBuild : null
  if (state.state !== 'running') followBuild = null
  if (state.artifact && pdfId !== state.artifact) void loadPdf(state.artifact, follow)
  else if (follow && state.reused) void followPdf(follow, state.artifact)
}

function updateHighlights() {
  if (!view) return
  const lines = (build?.diagnostics ?? []).map(item => ({ line: projectedLine(item.path, item.line), kind: 'error' }))
  if (syncLocation) lines.push({ line: projectedLine(syncLocation.path, syncLocation.line), kind: 'sync' })
  highlight(view, lines)
}

function projectedLine(path, line, column = 1) {
  const position = projectedOffset(path, line, column)
  return position === null ? null : view.state.doc.lineAt(position).number
}

function projectedOffset(path, line, column = 1) {
  const document = documents.files.get(path)
  if (!document || !Number.isInteger(line) || line < 1) return null
  const lines = document.text.split('\n')
  if (line > lines.length) return null
  const offset = lines.slice(0, line - 1).reduce((total, item) => total + item.length + 1, 0) +
    Array.from(lines[line - 1]).slice(0, Math.max(0, (column || 1) - 1)).join('').length
  return documents.position(path, offset)
}

async function locateSource(path, line, column = 1) {
  showPane(1)
  let number = projectedLine(path, line, column)
  if (!number) {
    await loadFile(path)
    number = projectedLine(path, line, column)
  }
  if (number) locate(view, number)
}

function sourceLine(path, offset) {
  const text = documents.files.get(path).text.slice(0, offset)
  return { path, line: text.split('\n').length, column: offset - text.lastIndexOf('\n') }
}

function renderDiagnostics() {
  const list = $('diagnostics')
  const entries = build?.diagnostics?.length ? build.diagnostics
    : build?.state === 'failed' ? [{ message: '本次未能生成 PDF。请展开原始过程，查看编译器或文件操作错误。' }] : []
  list.hidden = !entries.length
  list.replaceChildren(...entries.map(issue => {
    const item = document.createElement('li')
    if (issue.path && issue.line) {
      const button = document.createElement('button')
      button.textContent = issue.path + ':' + issue.line
      button.addEventListener('click', task(async () => {
        showPane(1)
        await locateSource(issue.path, issue.line)
      }))
      item.append(button, ' ')
    }
    item.append(issue.message)
    if (issue.detail) {
      const info = document.createElement('code')
      info.textContent = (issue.tool ? ' · ' + issue.tool : '') + (issue.log_line ? ' · 日志第 ' + issue.log_line + ' 行 · ' : ' · ') + issue.detail +
        (issue.related?.length ? ' · ' + issue.related.join('、') : '')
      item.append(info)
    }
    if (issue.context?.length) {
      const context = document.createElement('pre')
      context.textContent = issue.context.map(line => (line.line === issue.line ? '› ' : '  ') + line.line + '  ' + line.text).join('\n')
      item.append(context)
    }
    return item
  }))
  updateHighlights()
}

let pollVersion = 0
async function poll(projectId, version) {
  while (version === pollVersion && project?.id === projectId) {
    await new Promise(resolve => setTimeout(resolve, 350))
    if (version !== pollVersion || project?.id !== projectId) return
    try {
      const state = await api('/projects/' + projectId + '/build')
      if (version !== pollVersion || project?.id !== projectId) return
      displayBuild(state)
      if (state.state !== 'running') return
    } catch (error) { notify(error.message); return }
  }
}

function scheduleAuto(path) {
  if (!$('auto-compile').checked || !project || !/\.(tex|bib|sty|cls|bst)$/i.test(path)) return
  autoPending = project.id
  queueAuto()
}

function queueAuto() {
  clearTimeout(autoTimer)
  if (!autoPending || build?.state === 'running' || !$('auto-compile').checked) return
  autoTimer = setTimeout(() => void task(async () => {
    if (autoPending !== project?.id || !$('auto-compile').checked) return
    if (switching || building) { queueAuto(); return }
    try { await compile(false, true) }
    catch (error) {
      if (error.status === 409) { autoPending = project.id; queueAuto() }
      else throw error
    }
  })(), 1500)
}

async function compile(force = false, automatic = false) {
  if (!project || switching || building || build?.state === 'running') return
  building = true
  const pid = project.id
  const operation = navigation
  const modified = documents.lastEdit
  const origin = modified ?? activeSource()
  const source = origin && sourceLine(origin.path, modified
    ? documents.files.get(origin.path).text.slice(0, modified.offset).trimEnd().length : origin.from)
  fileButtons()
  try {
    await flush()
    if (project?.id !== pid) return
    autoPending = null
    clearTimeout(autoTimer)
    const state = await api('/projects/' + pid + '/build', 'POST', {
      entry: $('entry').value, engine: $('engine').value, bibliography: $('bib').value, force, automatic,
    })
    if (project?.id !== pid) return
    followBuild = { source, valid: () => project?.id === pid && navigation === operation && $('follow-edit').checked }
    displayBuild(state)
    void poll(project.id, ++pollVersion)
  } finally { building = false; fileButtons() }
}

async function previewBibliography() {
  if ($('bib').value === 'none') return
  if ($('bib').value === 'bibtex') {
    const summary = await api(projectApi('/analysis?entry=' + encodeURIComponent($('entry').value)))
    if (summary.bibliography === 'biber') {
      $('bib').value = 'biber'
      throw new Error('当前入口已使用 BibLaTeX/Biber。改用 BibTeX 前，请先在导言区调整文献配置。')
    }
    return
  }
  await flush()
  const request = { entry: $('entry').value, backend: 'biber' }
  $('bib-status').textContent = '正在分析文献配置…'
  $('bib-changes').replaceChildren()
  $('bib-apply').disabled = true
  bibPlan = null
  $('bib-dialog').showModal()
  const result = await api(projectApi('/bibliography'), 'POST', request)
  if (result.ready) {
    bibPlan = false
    $('bib-dialog').close()
    return
  }
  bibPlan = { ...request, approval: result.token }
  $('bib-status').textContent = [...result.warnings, '文献文件 · ' + result.bib.join('、')].join(' ')
  for (const change of result.files) {
    const details = document.createElement('details')
    const title = document.createElement('summary')
    title.textContent = change.path
    const code = document.createElement('pre')
    const before = change.before.split(/\r?\n/)
    const after = change.after.split(/\r?\n/)
    code.textContent = before.filter(line => !after.includes(line)).map(line => '− ' + line)
      .concat(after.filter(line => !before.includes(line)).map(line => '+ ' + line)).join('\n')
    details.open = true
    details.append(title, code)
    $('bib-changes').append(details)
  }
  $('bib-apply').disabled = false
}

const smartError = error => { $('smart-error').textContent = error.message }

function guess(text) {
  if (text.includes('\t')) return 'tsv'
  if (/^\s*(?:\$\$[\s\S]+\$\$|\\\[[\s\S]+\\\]|\\\([\s\S]+\\\))\s*$/.test(text)) return 'math'
  const rows = text.trim().split(/\r?\n/)
  const cells = line => line.match(/(?:^|,)(?:"(?:[^"]|"")*"|[^",]*)(?=,|$)/g)?.length
  const columns = cells(rows[0])
  if (rows.length > 1 && columns > 1 && rows.slice(1, 6).every(row => cells(row) === columns)) return 'csv'
  if (/^(?:#{1,6}\s|[-*+]\s|\d+\.\s|[>|])|\$\$|\*\*|~~~|\\\(|\x60/m.test(text)) return 'markdown'
  return null
}

function editorPaste(event) {
  const data = event.clipboardData
  if (!data) return false
  if (data.files.length || data.getData('text/markdown') || richStructure(data.getData('text/html'))) {
    openSmartDrop()
    void acceptTransfer(data).catch(smartError)
    return true
  }
  const range = view.state.selection.main
  if (range.empty || activeSource(range) || !data.types.includes('text/plain')) return false
  const text = data.getData('text/plain').replace(/\r\n?/g, '\n')
  return changeAcrossFiles(range, text)
}

function changeAcrossFiles(range, text, clipboard) {
  const changes = documents.splitSelection(range.from, range.to, text)
  if (!changes.length) {
    notify('所选范围只有来源标记或引用指令。可打开原文件修改引用。')
    return true
  }
  if (clipboard) {
    copyEditablePieces(changes, clipboard)
  }
  const first = changes[0]
  view.dispatch({ changes, selection: { anchor: first.from + text.length }, scrollIntoView: true })
  return true
}

function copyEditablePieces(changes, clipboard) {
  const text = changes.map(change => view.state.sliceDoc(change.from, change.to))
  clipboard.setData('text/plain', text.reduce((value, part) =>
    value + (value && !value.endsWith('\n') && !part.startsWith('\n') ? '\n' : '') + part, ''))
}

function copyAcrossFiles(event) {
  const range = view.state.selection.main
  if (!event.clipboardData || range.empty || activeSource(range)) return false
  const changes = documents.splitSelection(range.from, range.to)
  if (!changes.length) return false
  event.preventDefault()
  copyEditablePieces(changes, event.clipboardData)
  return true
}

function cutAcrossFiles(event) {
  const range = view.state.selection.main
  if (!event.clipboardData || range.empty || activeSource(range)) return false
  event.preventDefault()
  return changeAcrossFiles(range, '', event.clipboardData)
}

function editorDrop(event) {
  if (!event.dataTransfer || switching) return false
  const archived = event.dataTransfer.getData(attachmentType)
  const prefix = project.id + ':'
  if (!event.dataTransfer.files.length && !archived.startsWith(prefix)) return false
  event.preventDefault()
  const position = view.posAtCoords({ x: event.clientX, y: event.clientY })
  if (position !== null) view.dispatch({ selection: { anchor: position } })
  const files = [...event.dataTransfer.files]
  if (files.length) {
    openSmartDrop()
    void acceptFiles(files).catch(smartError)
    return true
  }
  const target = view
  switching = true
  target.dom.inert = true
  void task(async () => {
    try {
      await insertAttachment(archived.slice(prefix.length))
    } finally {
      target.dom.inert = false
      switching = false
      target.focus()
    }
  })()
  return true
}

function invalidatePreview(schedule = true, newSource = false) {
  const version = ++conversionVersion
  clearTimeout(conversionTimer)
  preview = null
  if (newSource) $('conversion-preview').hidden = true
  $('insert').disabled = $('keep-attachment').disabled = true
  $('smart-error').textContent = ''
  const kind = $('format').value
  const ready = kind === 'image' ? images.length : ['docx', 'xlsx'].includes(kind)
    ? originalFile?.data : $('smart-text').value.trim()
  const formatName = kind === 'image' && images.length
    ? [...new Set(images.map(item => item.content.startsWith('iVBOR') ? 'PNG' : 'JPEG'))].join(' / ')
    : $('format').selectedOptions[0]?.textContent
  $('conversion-state').textContent = formatName + ' · ' + (ready ? '正在解析…' : '等待内容')
  if (schedule && ready) conversionTimer = setTimeout(() => {
    void generatePreview(version).catch(error => {
      if (version !== conversionVersion) return
      $('conversion-state').textContent = formatName + ' · 转换失败'
      smartError(error)
    })
  }, 180)
}

function showFormat() {
  const format = $('format').value
  const isImage = format === 'image'
  const isOffice = format === 'docx' || format === 'xlsx'
  $('smart-text').hidden = isImage || isOffice
  $('image-controls').hidden = !isImage
  $('batch-images').hidden = !isImage
  $('sheet-controls').hidden = format !== 'xlsx'
  $('table-controls').hidden = !['csv', 'tsv', 'xlsx', 'html', 'docx'].includes(format)
  $('math-controls').hidden = format !== 'math'
  $('smart-properties').hidden = !['math', 'image', 'csv', 'tsv', 'xlsx', 'html', 'docx'].includes(format)
  $('smart-thumbnails').hidden = !isImage || !images.length
  $('image-name').textContent = isImage && images.length ? (images.length === 1 ? images[0].name : images.length + ' 张图片')
    : originalFile?.name || ($('smart-text').value.trim() ? '粘贴或输入的内容' : '选择、粘贴或拖入内容')
  invalidatePreview(true, true)
}

function activeInsertionDialog() {
  return $(embeddedInsertion ? 'attachment-dialog' : 'smartdrop-dialog')
}

function openSmartDrop(embedded = false) {
  const target = activeSource()
  if (!target) { notify('请在同一个可编辑源文件区块选择插入位置。'); return }
  embeddedInsertion = embedded
  const { path, line, column } = sourceLine(target.path, target.from)
  selection = { projectId: project.id, ...target, text: documents.files.get(path).text }
  $('smart-position').textContent = path + ' · 第 ' + line + ' 行，第 ' + column + ' 列'
  images = []
  originalFile = null
  $('smart-text').value = ''
  $('smart-file').value = ''
  $('smart-thumbnails').replaceChildren()
  $('batch-images').replaceChildren()
  $('caption').value = $('image-label').value = ''
  $('image-width').value = 80
  $('placement').value = 'htbp'
  $('image-align').value = 'center'
  $('table-caption').value = $('table-label').value = ''
  $('table-width').value = 100
  $('table-fit').checked = $('table-header').checked = false
  $('table-style').value = 'booktabs'
  $('table-align').value = 'l'
  $('table-placement').value = 'htbp'
  $('math-mode').value = 'inline'
  $('format').value = 'markdown'
  showFormat()
  if (!embedded && !$('smartdrop-dialog').open) $('smartdrop-dialog').showModal()
}

const fileFormats = { md: 'markdown', markdown: 'markdown', tex: 'latex', csv: 'csv', tsv: 'tsv', txt: 'text',
  html: 'html', docx: 'docx', xlsx: 'xlsx' }

function fileData(source) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(reader.result.split(',', 2)[1])
    reader.onerror = () => reject(new Error('文件读取失败。'))
    reader.readAsDataURL(source)
  })
}

const isPicture = source => source.type.startsWith('image/') || /\.(?:png|jpe?g)$/i.test(source.name)

function setPictures(items) {
  images = items
  $('format').value = 'image'
  $('smart-thumbnails').replaceChildren(...items.slice(0, 4).map(item => {
    const img = document.createElement('img')
    img.alt = item.name
    img.src = 'data:image/' + (item.content.startsWith('iVBOR') ? 'png' : 'jpeg') + ';base64,' + item.content
    return img
  }))
  $('batch-images').replaceChildren()
  for (const item of items.length > 1 ? items : []) {
    const label = document.createElement('label')
    label.textContent = item.name + ' 的图注'
    const input = document.createElement('input')
    input.maxLength = 180
    input.addEventListener('input', invalidatePreview)
    label.append(input)
    $('batch-images').append(label)
    item.caption = input
  }
  showFormat()
}

async function acceptFiles(files) {
  if (!files.length) return
  const request = ++sourceRequest
  const valid = () => request === sourceRequest && $('smartdrop-dialog').open
  invalidatePreview(false, true)
  $('image-name').textContent = files.length === 1 ? files[0].name : files.length + ' 个文件'
  $('conversion-state').textContent = '正在读取文件…'
  if (files.every(isPicture)) {
    if (files.length > 12 || files.some(item => item.size > 5 * 1024 * 1024) ||
      files.reduce((total, item) => total + item.size, 0) > 12 * 1024 * 1024) throw new Error('一批最多 12 张、共 12 MiB。')
    const pictures = []
    for (const source of files) {
      const bitmap = await createImageBitmap(source)
      const valid = bitmap.width * bitmap.height <= 30_000_000
      bitmap.close()
      if (!valid) throw new Error('图片像素数超过限制。')
      pictures.push({ name: source.name || '剪贴板图片', content: await fileData(source) })
    }
    if (!valid()) return
    originalFile = null
    setPictures(pictures)
    return
  }
  if (files.length !== 1) throw new Error('文本、Word 或 Excel 请一次选择一个文件。')
  const source = files[0]
  const format = fileFormats[source.name.toLowerCase().split('.').at(-1)]
  const office = ['docx', 'xlsx'].includes(format)
  if (!format || source.size > (office ? 12 : 1) * 1024 * 1024) throw new Error('文件格式或大小超出支持范围。')
  const data = await fileData(source)
  if (!valid()) return
  if (office) {
    originalFile = { name: source.name, data }
    if (format === 'xlsx') {
      const worksheets = await api(projectApi('/sheets'), 'POST', { content: data })
      if (!valid()) return
      $('sheet').replaceChildren(...worksheets.map(sheet => {
        const item = new Option(sheet.name, sheet.name)
        item.dataset.range = sheet.range
        return item
      }))
      $('sheet-range').value = $('sheet').selectedOptions[0]?.dataset.range ?? ''
    }
  } else {
    const content = new TextDecoder('utf-8', { fatal: true }).decode(await source.arrayBuffer())
    if (!valid()) return
    $('smart-text').value = content
    originalFile = { name: source.name, text: $('smart-text').value, data }
  }
  $('format').value = format
  showFormat()
}

async function acceptTransfer(data) {
  const files = [...data.files]
  if (files.length) return acceptFiles(files)
  sourceRequest++
  const markdown = data.getData('text/markdown')
  const html = data.getData('text/html')
  const text = data.getData('text/plain')
  const useHTML = !markdown && richStructure(html)
  if (!markdown && !html && !text) throw new Error('剪贴板中没有可用的文本或图片。')
  originalFile = null
  $('smart-text').value = markdown || (useHTML ? html : text || html)
  $('format').value = markdown ? 'markdown' : useHTML || !text ? 'html' :
    guess(text) ?? (['image', 'docx', 'xlsx', 'html'].includes($('format').value) ? 'text' : $('format').value)
  if ($('format').value === 'math' && /^\s*(?:\$\$|\\\[)/.test(text)) $('math-mode').value = 'display'
  showFormat()
}

async function generatePreview(version) {
  await flush()
  if (version !== conversionVersion || !activeInsertionDialog().open) return
  const target = selection && documents.files.get(selection.path)
  if (!target || selection.projectId !== project.id || selection.text !== target.text) throw new Error('请选择新的插入位置。')
  const kind = $('format').value
  const content = ['docx', 'xlsx'].includes(kind) ? originalFile?.data : $('smart-text').value
  if (kind === 'image' ? !images.length : !content) throw new Error('请先提供待转换内容。')
  const before = position => Array.from(target.text.slice(0, position)).length
  const table = ['csv', 'tsv', 'xlsx', 'html', 'docx'].includes(kind)
  const image = kind === 'image'
  const result = await api(projectApi('/preview'), 'POST', {
    kind, content, path: target.path, revision: target.revision, entry: $('entry').value,
    math: kind === 'math' ? $('math-mode').value : undefined,
    name: image ? images[0]?.name : originalFile?.name,
    original: originalFile?.text === content ? originalFile.data : undefined,
    start: before(selection.from), end: before(selection.to),
    width: image ? $('image-width').valueAsNumber : undefined,
    placement: image ? $('placement').value : undefined,
    align: image ? $('image-align').value : undefined,
    sheet: kind === 'xlsx' ? $('sheet').value : undefined,
    region: kind === 'xlsx' ? $('sheet-range').value : undefined,
    images: image ? images.map(item => ({ name: item.name, content: item.content,
      caption: item.caption?.value ?? $('caption').value, label: images.length === 1 ? $('image-label').value : '' })) : undefined,
    table: table ? { width: $('table-width').valueAsNumber, caption: $('table-caption').value, label: $('table-label').value, style: $('table-style').value,
      align: $('table-align').value, placement: $('table-placement').value, fit: $('table-fit').checked, header: $('table-header').checked } : undefined,
  })
  if (version !== conversionVersion || !activeInsertionDialog().open) return
  preview = result
  $('conversion-state').textContent = $('conversion-state').textContent.replace(/正在解析…$/, '解析完成')
  $('dependencies').textContent = preview.packages.length
    ? '需要的宏包 · ' + preview.packages.join('、') + (preview.missing.length
      ? '；未发现显式声明 · ' + preview.missing.join('、') + '。请确认后手动配置。'
      : '；已找到声明。')
    : '此片段无需新增宏包。'
  $('conversion-warnings').textContent = [...preview.warnings, ...(preview.asset ? ['图片将保存到项目附件。'] : [])].join(' ')
  $('latex-preview').textContent = preview.latex
  renderStructure($('structure-preview'), preview)
  $('conversion-preview').hidden = false
  if (!applyingInsertion) $('insert').disabled = $('keep-attachment').disabled = false
}

function applyInsertion(result) {
  const target = documents.files.get(result.path)
  if (!target) return
  const prior = target.text
  const points = Array.from(prior)
  const from = points.slice(0, result.start).join('').length
  const to = points.slice(0, result.end).join('').length
  const latex = result.latex.replace(/\r\n?/g, '\n')
  rememberEditor()
  documents.apply([{ path: target.path, from, to, insert: latex }])
  documents.acknowledge([result])
  const mode = documents.mode
  documents.text()
  const cursor = documents.position(result.path, from + latex.length)
  mountEditor(mode, true, cursor)
  updateSaveStatus('已保存')
  scheduleAuto(result.path)
}

async function insertPreview(insert) {
  if (!preview || applyingInsertion) return
  await flush()
  if (!preview || applyingInsertion) return
  if (insert && (selection?.projectId !== project.id || documents.files.get(selection.path)?.text !== selection.text)) {
    throw new Error('源文件已改变，请重新选择插入位置。')
  }
  $('insert').disabled = $('keep-attachment').disabled = true
  applyingInsertion = true
  try {
    const result = await api(projectApi('/insert'), 'POST', { token: preview.token, insert })
    if (insert) applyInsertion(result)
    preview = null
    project = await api(projectApi())
    await refreshAttachments()
    if (activeInsertionDialog().open) activeInsertionDialog().close()
    if (insert) view.focus()
    else showPane(0)
  } finally {
    applyingInsertion = false
    $('insert').disabled = $('keep-attachment').disabled = !preview
  }
}

function download(data, name, type) {
  const url = URL.createObjectURL(new Blob([data], { type }))
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = name
  anchor.click()
  setTimeout(() => URL.revokeObjectURL(url), 5000)
}

function bytes(base64) { return Uint8Array.from(atob(base64), character => character.charCodeAt(0)) }

async function viewAttachment(path) {
  const request = ++attachmentRequest
  selectedAttachment = null
  $('attachment-heading').textContent = '附件'
  $('attachment-heading').title = ''
  $('attachment-status').textContent = '正在加载附件…'
  $('attachment-code').textContent = ''
  $('attachment-image').hidden = $('attachment-text-view').hidden = true
  $('attachment-insert').disabled = $('attachment-download').disabled = true
  $('attachment-adjust').hidden = true
  if (!$('attachment-dialog').open) $('attachment-dialog').showModal()
  const result = await api(projectApi('/attachments?path=' + encodeURIComponent(path)))
  if (request !== attachmentRequest || !$('attachment-dialog').open) return
  selectedAttachment = result
  $('attachment-status').textContent = ''
  $('attachment-heading').textContent = selectedAttachment.name
  $('attachment-heading').title = selectedAttachment.name
  $('attachment-code').textContent = selectedAttachment.latex
  const isImage = selectedAttachment.kind === 'image'
  $('attachment-image').hidden = !isImage
  $('attachment-adjust').hidden = !isImage
  $('attachment-text-view').hidden = isImage || ['docx', 'xlsx'].includes(selectedAttachment.kind)
  if (attachmentUrl) URL.revokeObjectURL(attachmentUrl)
  if (isImage) {
    attachmentUrl = URL.createObjectURL(new Blob([bytes(selectedAttachment.content)], {
      type: selectedAttachment.extension === '.png' ? 'image/png' : 'image/jpeg',
    }))
    $('attachment-image').src = attachmentUrl
  } else {
    $('attachment-original').textContent = new TextDecoder().decode(bytes(selectedAttachment.content))
  }
  $('attachment-insert').disabled = !file
  $('attachment-download').disabled = false
}

async function reuseAttachment() {
  const button = $('attachment-insert')
  button.disabled = true
  try {
    await insertAttachment(selectedAttachment.path)
    $('attachment-dialog').close()
    showPane(1)
    view.focus()
  } finally { button.disabled = false }
}

async function insertAttachment(path) {
  await flush()
  const anchor = activeSource()
  if (!anchor) throw new Error('请选择一个可编辑区块。')
  const target = documents.files.get(anchor.path)
  const count = offset => Array.from(target.text.slice(0, offset)).length
  const result = await api(projectApi('/reuse'), 'POST', {
    path: target.path, revision: target.revision, attachment: path, start: count(anchor.from), end: count(anchor.to),
  })
  applyInsertion(result)
}

async function browseFolder() {
  $('browse-folder').disabled = true
  try {
    const result = await api('/choose-folder', 'POST', { initial: $('folder-path').value.trim() || project?.folder || '' })
    if (result.folder) $('folder-path').value = result.folder
    return result.folder
  } finally { $('browse-folder').disabled = false }
}

async function submitOpen() {
  const folder = $('folder-path').value.trim() || await browseFolder()
  if (folder) await chooseProject(() => api('/open', 'POST', { folder }))
}

function showInspection(scan) {
  const sections = [
    scan.ready ? '已检测到静态编译条件' : '需要检查编译条件',
    '入口 · ' + (scan.entries.join('、') || '未找到含文档类的入口'),
    '文献 · ' + (scan.bib.join('、') || '未发现引用的文献文件'),
    '环境依赖 · ' + (scan.required.join('、') || '无显式依赖'),
    ...scan.relations.map(item => item.from + ' → ' + item.to),
    ...(scan.unavailable.length ? ['缺失或不可用 · ' + scan.unavailable.join('、')] : []),
    ...(scan.dynamic.length ? ['动态引用须经实际编译验证 · ' + scan.dynamic.join('、')] : []),
    ...scan.files,
  ]
  $('project-inspection').textContent = sections.join('\n')
  $('project-inspection').hidden = false
}

async function inspectFolder() {
  $('project-error').textContent = ''
  const folder = $('folder-path').value.trim() || await browseFolder()
  if (!folder) return
  const summary = await api('/inspect-folder', 'POST', { folder })
  showInspection(summary)
  return { folder, summary }
}

async function copyFolder() {
  const input = await inspectFolder()
  if (input) await chooseProject(() => api('/open', 'POST', { folder: input.folder, copy: true }))
}

async function previewProjectImport() {
  const source = $('project-upload').files[0]
  importToken = null
  $('import-confirm').hidden = $('import-name-field').hidden = true
  $('project-error').textContent = ''
  $('project-inspection').hidden = true
  if (!source) return
  if (source.size > 100 * 1024 * 1024) throw new Error('导入文件超过 100 MiB。')
  const result = await api('/import/preview', 'POST', { name: source.name, content: await fileData(source) })
  importToken = result.token
  $('import-name').value = result.name
  $('import-confirm').hidden = $('import-name-field').hidden = false
  showInspection(result)
}

async function viewVersion() {
  const version = $('history-version').value
  $('history-content').textContent = ''
  $('history-file').replaceChildren()
  $('history-restore').disabled = !version
  if (!version) return
  const record = await api(projectApi('/history?version=' + version))
  $('history-file').replaceChildren(...record.files.filter(path => /\.(tex|bib|sty|cls|txt|md|csv|tsv)$/i.test(path))
    .map(path => new Option(path, path)))
  if ($('history-file').value) await viewHistoryFile()
}

async function viewHistoryFile() {
  const result = await api(projectApi('/history?version=' + $('history-version').value +
    '&path=' + encodeURIComponent($('history-file').value)))
  $('history-content').textContent = result.text
}

async function openHistory() {
  await flush()
  if ($('history-dialog').open) { $('history-dialog').close(); return }
  $('history-dialog').show()
  const versions = await api(projectApi('/history'))
  $('history-status').textContent = versions.length ? '' : '保存正文后会自动创建历史版本。'
  $('history-version').replaceChildren(...versions.map(version => new Option(
    new Date(version.time).toLocaleString() + ' · ' + version.reason, version.id)))
  await viewVersion()
}

async function uploadFiles() {
  if (switching || !$('upload-files').files.length) return
  switching = true
  const files = [...$('upload-files').files]
  const failures = []
  try {
    await flush()
    for (const selected of files) {
      try {
        if (selected.size > 5 * 1024 * 1024) throw new Error('文件超过 5 MiB')
        const content = await fileData(selected)
        project = await api(projectApi('/upload'), 'POST', { name: selected.name, content })
        scheduleAuto(selected.name)
      } catch (error) { failures.push(selected.name + ' · ' + error.message) }
    }
    fillEntries($('entry').value || project.entry)
    if (!file && project.entry) showFile(await api(projectApi('/file?path=' + encodeURIComponent(project.entry))))
    await refreshAttachments()
    fileButtons()
    if (failures.length) notify(failures.join(' / '))
  } finally {
    switching = false
    $('upload-files').value = ''
  }
}

function savePdf() {
  if (!pdfBytes) throw new Error('请先成功编译，生成 PDF。')
  const name = (build?.artifact_entry || build?.entry)?.split('/').at(-1)?.replace(/\.tex$/i, '') || 'UnderBranch'
  download(pdfBytes, name + '.pdf', 'application/pdf')
}

async function exportKind(kind) {
  $('export-error').textContent = '正在导出…'
  await flush()
  if (kind === 'pdf') {
    savePdf()
    $('export-dialog').close()
    return
  }
  if (kind !== 'zip' && !$('entry').value) throw new Error('请选择 TeX 编译入口。')
  const includePdf = kind === 'zip' && $('export-preview').checked ? '&pdf=1' : ''
  const payload = await api(projectApi('/export?kind=' + kind + '&entry=' + encodeURIComponent($('entry').value) + includePdf))
  download(payload, project.name + '.' + kind)
  $('export-dialog').close()
}

$('switch-project').addEventListener('click', task(openProjectManager, projectError))
$('welcome-project').addEventListener('click', () => projectForm('create'))
$('library-open').addEventListener('click', () => projectForm('open'))
$('library-import').addEventListener('click', () => projectForm('import'))
$('project-form-close').addEventListener('click', () => projectForm())
$('project-search').addEventListener('input', drawRecent)
for (const button of document.querySelectorAll('[data-library]')) {
  button.addEventListener('click', () => librarySection(button.dataset.library))
}
for (const option of $('new-template').options) {
  const button = document.createElement('button')
  button.textContent = option.textContent
  button.addEventListener('click', () => {
    $('new-template').value = option.value
    $('new-template').dispatchEvent(new Event('change'))
    projectForm('create')
  })
  $('template-cards').append(button)
}
for (const control of document.querySelectorAll('[data-activity]')) {
  control.addEventListener('click', () => selectActivity(control.dataset.activity))
}
$('history-activity').addEventListener('click', task(openHistory, dialogError('history-status')))
let settingsReturn = 'home'
function closeSettings() {
  showSurface(settingsReturn)
  if (settingsReturn === 'workspace') void viewer.resize($('zoom').value, homeAnchor)
  $('settings-button').focus()
}
for (const control of [$('settings-button'), ...document.querySelectorAll('[data-settings]')]) {
  control.addEventListener('click', () => {
    if (!$('settings-page').hidden) { closeSettings(); return }
    settingsReturn = $('workspace').hidden ? 'home' : 'workspace'
    if (settingsReturn === 'workspace') {
      navigation++
      homeAnchor = viewer.capture()
    }
    showSurface('settings')
    $('theme-mode').focus()
  })
}
$('close-settings').addEventListener('click', closeSettings)
$('return-workspace').addEventListener('click', () => {
  showSurface('workspace')
  void viewer.resize($('zoom').value, homeAnchor)
})
$('project-folder').addEventListener('click', task(async () => {
  await navigator.clipboard.writeText(project.folder)
  notify('已复制项目路径')
}))
$('reveal-project').addEventListener('click', task(() => api(projectApi('/reveal'), 'POST', {})))
$('compile-config').addEventListener('click', () => {
  const dialog = $('compile-dialog')
  if (dialog.open) dialog.close()
  else { $('layout-dialog').close(); dialog.show() }
})
$('new-template').addEventListener('change', () => {
  $('create-submit').textContent = '新建' + $('new-template').selectedOptions[0].textContent
})
$('create-project').addEventListener('submit', task(() => chooseProject(() => api('/new', 'POST', {
  name: $('project-name').value, template: $('new-template').value, bibliography: $('new-bib').value,
  structure: $('new-split').checked ? 'split' : 'inline',
})), projectError))
$('open-project').addEventListener('submit', task(submitOpen, projectError))
$('browse-folder').addEventListener('click', task(browseFolder, projectError))
$('inspect-folder').addEventListener('click', task(inspectFolder, projectError))
$('copy-folder').addEventListener('click', task(copyFolder, projectError))
$('project-upload').addEventListener('change', task(previewProjectImport, projectError))
$('import-project').addEventListener('submit', task(async () => {
  if (!importToken) return
  await chooseProject(() => api('/import', 'POST', { token: importToken, name: $('import-name').value }))
  $('project-upload').value = ''
  await previewProjectImport()
}, projectError))
$('project-history').addEventListener('click', task(openHistory, dialogError('history-status')))
$('history-version').addEventListener('change', task(viewVersion, dialogError('history-status')))
$('history-file').addEventListener('change', task(viewHistoryFile, dialogError('history-status')))
$('history-restore').addEventListener('click', task(async () => {
  await flush()
  if (!window.confirm('恢复这份历史版本？当前项目会自动建立备份。')) return
  await displayProject(await api(projectApi('/history'), 'POST', { version: $('history-version').value }))
  $('history-dialog').close()
}, dialogError('history-status')))
$('project-rename').addEventListener('click', () => {
  $('rename-name').value = project.name
  $('project-rename').hidden = true
  $('rename-form').hidden = false
  $('rename-name').select()
})
function finishRename() {
  $('rename-form').hidden = true
  $('project-rename').hidden = false
  $('project-rename').focus()
}
$('rename-form').addEventListener('keydown', event => {
  if (event.key === 'Escape') { event.preventDefault(); finishRename() }
})
$('rename-form').addEventListener('submit', task(async () => {
  await flush()
  project = await api(projectApi('/rename'), 'POST', { name: $('rename-name').value })
  updateProjectHeading()
  finishRename()
}))
$('reconnect').addEventListener('click', task(async () => {
  try {
    const state = await refreshProjects()
    if (!project && state.active) await displayProject(await api('/projects/' + state.active), true)
    else if (!project) $('welcome').hidden = false
  } catch (error) {
    if (error.status === 403) location.reload()
    else throw error
  }
}))
for (const control of document.querySelectorAll('[data-close]')) {
  if (control.closest('.dialog-header')) {
    control.textContent = '×'
    control.setAttribute('aria-label', '关闭')
    control.title = '关闭'
  }
  control.addEventListener('click', () => $(control.dataset.close).close())
}
$('save').addEventListener('click', task(flush))
$('compile').addEventListener('click', task(event => compile(event.shiftKey)))
$('auto-compile').addEventListener('change', () => {
  if (!$('auto-compile').checked) {
    clearTimeout(autoTimer)
    autoPending = null
  }
})
$('sync-forward').addEventListener('click', task(() => {
  const origin = activeSource()
  if (origin) return syncPdf({ direction: 'forward', ...sourceLine(origin.path, origin.from) })
}, dialogError('sync-status')))
$('entry').addEventListener('change', task(async () => {
  const assessment = await api(projectApi('/analysis?entry=' + encodeURIComponent($('entry').value)))
  $('bib').value = assessment.bibliography
  if (!assessment.engines.includes($('engine').value)) $('engine').value = 'xelatex'
  updateCompileLabel()
  if (documents.mode === '@full') await openFull()
}))
$('engine').addEventListener('change', updateCompileLabel)
$('bib').addEventListener('change', task(previewBibliography, error => {
  if ($('bib-dialog').open) dialogError('bib-status')(error)
  else notify(error.message)
}))
$('bib').addEventListener('change', updateCompileLabel)
$('bib-dialog').addEventListener('close', () => {
  if (bibPlan !== false) $('bib').value = project.bibliography
  bibPlan = null
  updateCompileLabel()
})
$('bib-apply').addEventListener('click', task(async () => {
  if (!bibPlan) return
  await flush()
  await api(projectApi('/bibliography'), 'POST', bibPlan)
  const path = file?.path
  const mode = documents.mode
  project = await api(projectApi())
  if (mode === '@full') {
    delete $('editor').dataset.entry
    await openFull()
  } else if (path) showFile(await api(projectApi('/file?path=' + encodeURIComponent(path))))
  bibPlan = false
  $('bib').value = 'biber'
  $('bib-dialog').close()
  scheduleAuto($('entry').value)
}, dialogError('bib-status')))
$('show-smartdrop').addEventListener('click', () => openSmartDrop())
$('search-file').addEventListener('click', () => { if (view) openSearchPanel(view) })
for (const tool of document.querySelectorAll('[data-wrap]')) {
  tool.addEventListener('click', () => {
    if (!view || !activeSource()) return
    const range = view.state.selection.main
    const [before, after] = { bold: ['\\textbf{', '}'], italic: ['\\textit{', '}'], math: ['\\(', '\\)'] }[tool.dataset.wrap]
    const selected = view.state.sliceDoc(range.from, range.to)
    const from = range.from + before.length
    view.dispatch({ changes: { from: range.from, to: range.to, insert: before + selected + after },
      selection: { anchor: from, head: from + selected.length } })
    view.focus()
  })
}
$('upload-button').addEventListener('click', () => $('upload-files').click())
$('new-file').addEventListener('click', () => openFileActions())
$('file-action-form').addEventListener('submit', task(changeProjectFile, dialogError('file-action-status')))
$('file-action-delete').addEventListener('click', () => {
  fileAction.operation = 'delete'
  $('file-action-name').hidden = true
  $('file-action-input').required = false
  $('file-action-delete').hidden = true
  $('file-action-submit').textContent = '确认删除文件'
  $('file-action-status').textContent = '删除前会创建项目历史备份。'
})
$('upload-files').addEventListener('change', task(uploadFiles))
$('typeset').addEventListener('click', () => {
  $('compile-dialog').close()
  $('typeset-template').value = project.template || 'paper'
  $('typeset-font').value = project.font || 'song'
  $('typeset-size').value = project.size_px ?? (project.size ? Math.round(project.size * 96 / 72.27 * 100) / 100
    : ['paper', 'paper-two-column'].includes(project.template) ? 18.67 : 12)
  $('typeset-error').textContent = ''
  $('typeset-dialog').showModal()
})
$('typeset-form').addEventListener('submit', task(async () => {
  await flush()
  project = await api(projectApi('/template'), 'POST', {
    template: $('typeset-template').value, font: $('typeset-font').value, size_px: $('typeset-size').valueAsNumber,
  })
  fillEntries(project.entry)
  $('engine').value = 'xelatex'
  $('bib').value = project.bibliography
  updateCompileLabel()
  $('typeset-dialog').close()
  if (documents.mode === '@full') await openFull()
  drawTree()
  fileButtons()
}, dialogError('typeset-error')))
$('format').addEventListener('change', showFormat)
$('smart-file').addEventListener('change', task(() => acceptFiles([...$('smart-file').files]), smartError))
$('sheet').addEventListener('change', () => {
  $('sheet-range').value = $('sheet').selectedOptions[0]?.dataset.range ?? ''
  invalidatePreview()
})
$('conversion').addEventListener('submit', event => event.preventDefault())
$('smartdrop-dialog').addEventListener('close', () => { sourceRequest++; invalidatePreview(false) })
$('insert').addEventListener('click', task(() => insertPreview(true), smartError))
$('keep-attachment').addEventListener('click', task(() => insertPreview(false), smartError))
$('attachment-insert').addEventListener('click', task(reuseAttachment, dialogError('attachment-status')))
$('attachment-download').addEventListener('click', () => download(bytes(selectedAttachment.content), selectedAttachment.name))
$('attachment-adjust').addEventListener('click', () => {
  if (!file || !selectedAttachment) return
  const { name, content } = selectedAttachment
  if (embeddedInsertion) return
  openSmartDrop(true)
  if (!embeddedInsertion) return
  const options = $('attachment-properties')
  options.append($('conversion-state'), $('image-controls'), $('conversion-preview'), $('smart-error'), $('smart-footer'))
  options.hidden = false
  $('attachment-adjust').disabled = true
  setPictures([{ name, content }])
  $('caption').focus()
})
$('attachment-dialog').addEventListener('close', () => {
  if (embeddedInsertion) {
    embeddedInsertion = false
    sourceRequest++
    invalidatePreview(false, true)
    $('smart-properties').prepend($('image-controls'))
    $('smart-source-copy').append($('conversion-state'))
    document.querySelector('.smart-scroll').append($('conversion-preview'), $('smart-error'))
    $('smartdrop-dialog').append($('smart-footer'))
    $('attachment-properties').hidden = true
    $('attachment-adjust').disabled = false
  }
  if (attachmentUrl) URL.revokeObjectURL(attachmentUrl)
  attachmentUrl = null
})
for (const field of ['smart-text', 'caption', 'image-width', 'placement', 'image-align', 'image-label',
  'sheet-range', 'table-width', 'table-caption', 'table-label', 'table-align', 'table-placement', 'table-fit', 'table-header',
  'table-style', 'math-mode']) {
  $(field).addEventListener('input', () => invalidatePreview())
}
$('smartdrop-dialog').addEventListener('paste', event => {
  if (event.target.id !== 'smart-text' && !event.clipboardData?.files.length) return
  event.preventDefault()
  void acceptTransfer(event.clipboardData).catch(smartError)
})
$('drop-zone').addEventListener('dragover', event => { event.preventDefault(); $('drop-zone').classList.add('dragging') })
$('drop-zone').addEventListener('dragleave', () => $('drop-zone').classList.remove('dragging'))
$('drop-zone').addEventListener('drop', task(event => {
  $('drop-zone').classList.remove('dragging')
  return acceptTransfer(event.dataTransfer)
}, smartError))
$('follow-edit').checked = localStorage.getItem('ub.follow-edit') !== 'off'
$('follow-edit').addEventListener('change', () => {
  navigation++
  localStorage.setItem('ub.follow-edit', $('follow-edit').checked ? 'on' : 'off')
})
$('jump-page').addEventListener('change', () => {
  navigation++
  if ($('jump-page').validity.valid && $('jump-page').value) viewer.go($('jump-page').valueAsNumber)
  $('jump-page').value = pageNumber
})
$('zoom').addEventListener('change', task(() => { navigation++; return viewer.resize($('zoom').value) }))
for (const type of ['pointerdown', 'touchstart', 'keydown']) {
  $('pdf-area').addEventListener(type, () => { navigation++ }, { passive: true })
}
function pdfZoom(up) {
  if (!pdfId) return
  navigation++
  const next = Math.max(.25, Math.min(4, Math.round(viewer.scale * (up ? 1.12 : 1 / 1.12) * 100) / 100))
  const custom = $('zoom').querySelector('[data-custom-zoom]')
  custom?.remove()
  const option = new Option(Math.round(next * 100) + '%', String(next), true, true)
  option.dataset.customZoom = ''
  $('zoom').append(option)
  $('zoom').value = String(next)
  void task(() => viewer.resize(String(next)))()
}
$('zoom-out').addEventListener('click', () => pdfZoom(false))
$('zoom-in').addEventListener('click', () => pdfZoom(true))
$('pdf-area').addEventListener('wheel', event => {
  navigation++
  if (!event.ctrlKey && !event.metaKey) return
  event.preventDefault()
  if (event.deltaY) pdfZoom(event.deltaY < 0)
}, { passive: false })
$('export-menu').addEventListener('click', () => {
  $('export-error').textContent = ''
  $('export-preview').disabled = !pdfBytes
  if (!pdfBytes) $('export-preview').checked = false
  $('export-dialog').showModal()
})
for (const button of document.querySelectorAll('[data-export]')) {
  button.addEventListener('click', task(() => exportKind(button.dataset.export), error => { $('export-error').textContent = error.message }))
}
window.addEventListener('keydown', event => {
  if (event.key === 'Escape') {
    if (!$('settings-page').hidden) closeSettings()
    else {
      for (const id of ['layout-dialog', 'compile-dialog', 'history-dialog']) if ($(id).open) {
        $(id).close()
        break
      }
    }
  }
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 's') {
    event.preventDefault()
    void task(flush)()
  }
})
window.addEventListener('beforeunload', event => {
  rememberEditor()
  if (saveInFlight || documents.pending().length) event.preventDefault()
})

void task(async () => {
  const state = await refreshProjects()
  if (state.active) {
    try { await displayProject(await api('/projects/' + state.active), true) }
    catch (error) { $('welcome').hidden = false; notify(error.message) }
  } else $('welcome').hidden = false
})()
