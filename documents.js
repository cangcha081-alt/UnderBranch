const normalize = text => text.replace(/^\uFEFF/, '').replace(/\r\n?/g, '\n')
const changeText = (text, changes) => [...changes].reverse().reduce(
  (value, change) => value.slice(0, change.from) + change.insert + value.slice(change.to), text)

export function sourceDocuments() {
  const files = new Map()
  const tabs = []
  const positions = new Map()
  const undoStack = []
  const redoStack = []
  let pieces = []
  let mode = ''
  let spans = []
  let needsLayout = true
  let lastEdit

  function receive(record) {
    const text = normalize(record.text)
    const prior = files.get(record.path)
    if (prior && prior.saved !== prior.text) return prior
    if (prior && prior.revision !== record.revision) {
      undoStack.length = redoStack.length = 0
      needsLayout = true
    }
    const file = { ...record, text, saved: text }
    files.set(file.path, file)
    return file
  }

  function setLayout(layout) {
    layout.files.forEach(receive)
    pieces = layout.parts.map(part => ({ ...part }))
    needsLayout = false
  }

  function start(key) {
    mode = key
    if (key !== '@full' && !tabs.includes(key)) tabs.push(key)
    return text()
  }

  function text() {
    spans = []
    if (!mode) return ''
    const file = files.get(mode)
    const source = mode === '@full' ? pieces : [{ path: mode, from: 0, to: file.text.length, editable: true }]
    let value = ''
    let previous
    for (const piece of source) {
      if (previous && previous !== piece.path) value += '\n% › ' + piece.path + '\n'
      const start = value.length
      value += files.get(piece.path).text.slice(piece.from, piece.to)
      spans.push({ ...piece, start, end: value.length })
      previous = piece.path
    }
    return value
  }

  function target(from, to = from, allowProtected = false) {
    const candidates = spans.filter(part => from >= part.start && to <= part.end && (part.editable || allowProtected))
    const span = candidates.find(part => from < part.end) ?? candidates.at(-1)
    if (!span) return null
    return { path: span.path, from: from - span.start + span.from, to: to - span.start + span.from }
  }

  function position(path, offset) {
    const span = spans.filter(part => part.path === path && offset >= part.from && offset <= part.to)
      .findLast(part => part.from === offset || offset < part.to) ??
      spans.find(part => part.path === path && offset === part.to)
    return span ? span.start + offset - span.from : null
  }

  function plan(changes) {
    const mapped = changes.map(change => {
      const origin = target(change.from, change.to)
      return origin && { ...origin, insert: change.insert }
    })
    return mapped.every(Boolean) ? mapped : null
  }

  function splitSelection(from, to, insert = '') {
    const changes = []
    for (const [i, part] of spans.entries()) {
      if (!part.editable || from >= part.end || to <= part.start) continue
      const next = spans[i + 1]
      const protectsLine = next?.path === part.path && !next.editable &&
        files.get(part.path).text[part.to - 1] === '\n'
      const start = Math.max(from, part.start)
      const end = Math.min(to, part.end - Number(protectsLine))
      if (start < end) changes.push({ from: start, to: end, insert: '' })
    }
    if (changes.length) changes[0].insert = insert
    return changes
  }

  function sortedByFile(changes) {
    const groups = new Map()
    for (const change of changes) {
      if (!groups.has(change.path)) groups.set(change.path, [])
      groups.get(change.path).push(change)
    }
    for (const group of groups.values()) group.sort((a, b) => a.from - b.from)
    return groups
  }

  function resizePieces(path, changes) {
    const own = pieces.filter(piece => piece.path === path).sort((a, b) => a.from - b.from)
    if (!own.length) return
    const sizes = new Map()
    for (const change of changes) {
      const candidates = own.filter(part => part.editable && change.from >= part.from && change.to <= part.to)
      const owner = candidates.find(part => change.from < part.to) ?? candidates.at(-1)
      if (!owner) { needsLayout = true; return }
      sizes.set(owner, (sizes.get(owner) ?? 0) + change.insert.length - change.to + change.from)
    }
    let offset = 0
    for (const piece of own) {
      const length = piece.to - piece.from + (sizes.get(piece) ?? 0)
      piece.from = offset
      piece.to = offset + length
      offset += length
    }
  }

  function apply(changes, recorded = true, groupTyping = false) {
    const inverse = []
    for (const [path, edits] of sortedByFile(changes)) {
      const file = files.get(path)
      let offset = 0
      for (const edit of edits) {
        const start = edit.from + offset
        inverse.push({ path, from: start, to: start + edit.insert.length, insert: file.text.slice(edit.from, edit.to) })
        offset += edit.insert.length - edit.to + edit.from
      }
      resizePieces(path, edits)
      const next = changeText(file.text, edits)
      const references = value => (value.match(/\\(?:input|include|includeonly|InputIfFileExists)\b[^\n]*/g) ?? []).join('\n')
      if (references(file.text) !== references(next)) needsLayout = true
      file.text = next
    }
    if (changes.length) {
      const end = changes.at(-1)
      lastEdit = { path: end.path, offset: end.from + end.insert.length }
    }
    if (!recorded || !changes.length) return
    const prior = undoStack.at(-1)
    const current = changes[0]
    const previous = prior?.changes[0]
    if (groupTyping && prior?.typing && Date.now() - prior.time <= 500 && changes.length === 1 && prior.changes.length === 1 &&
        current.path === previous.path && current.from === current.to && previous.from === previous.to &&
        current.from === previous.from + previous.insert.length) {
      previous.insert += current.insert
      prior.inverse[0].to += current.insert.length
      prior.time = Date.now()
    } else {
      undoStack.push({ changes, inverse, typing: groupTyping, time: Date.now() })
      if (undoStack.length > 180) undoStack.shift()
    }
    redoStack.length = 0
  }

  function history(redo) {
    const origin = redo ? redoStack : undoStack
    const entry = origin.pop()
    if (!entry) return false
    apply(redo ? entry.changes : entry.inverse, false)
    ;(redo ? undoStack : redoStack).push(entry)
    return true
  }

  function pending() {
    return [...files.values()].filter(file => file.saved !== file.text)
      .map(({ path, text, revision }) => ({ path, text, revision }))
  }

  function acknowledge(records) {
    for (const record of records) {
      const file = files.get(record.path)
      if (!file) continue
      file.revision = record.revision
      file.saved = normalize(record.text)
    }
  }

  function moved(path, destination) {
    const index = tabs.indexOf(path)
    const file = files.get(path)
    if (destination && file) files.set(destination, { ...file, path: destination })
    files.delete(path)
    if (destination && positions.has(path)) {
      const prior = positions.get(path)
      positions.set(destination, { ...prior, origin: prior.origin && { ...prior.origin, path: destination } })
    }
    positions.delete(path)
    if (index !== -1) {
      if (destination) tabs[index] = destination
      else tabs.splice(index, 1)
    }
    for (const stack of [undoStack, redoStack]) {
      for (let index = stack.length - 1; index >= 0; index--) {
        const action = stack[index]
        if (!action.changes.some(change => change.path === path)) continue
        if (!destination) stack.splice(index, 1)
        else for (const change of [...action.changes, ...action.inverse]) {
          if (change.path === path) change.path = destination
        }
      }
    }
    if (lastEdit?.path === path) lastEdit = destination ? { ...lastEdit, path: destination } : null
    needsLayout = true
  }

  return { files, tabs, positions, receive, setLayout, start, text, target, position, plan, apply, history,
    pending, acknowledge, moved, splitSelection, get mode() { return mode }, get needsLayout() { return needsLayout },
    get lastEdit() { return lastEdit }, get spans() { return spans } }
}
