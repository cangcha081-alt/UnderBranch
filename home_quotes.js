const DEFAULT_QUOTES = [
  '文章千古事，得失寸心知。｜杜甫',
  '纸上得来终觉浅，绝知此事要躬行。｜陆游',
  '吟安一个字，捻断数茎须。｜卢延让',
  '读书破万卷，下笔如有神。｜杜甫',
  '行到水穷处，坐看云起时。｜王维',
  '路漫漫其修远兮，吾将上下而求索。｜屈原',
]

function readList(value) {
  const rows = value.split(/\r?\n/).map(line => line.trim()).filter(Boolean)
  if (!rows.length || rows.length > 24 || rows.some(line => line.length > 100)) return null
  return rows
}

export function homeQuotes() {
  const $ = id => document.getElementById(id)
  const field = $('quote-settings')
  let quotes
  let selected
  try {
    quotes = readList(localStorage.getItem('ub.quotes') || '')
    selected = sessionStorage.getItem('ub.quote.selected')
  } catch {}
  quotes ??= DEFAULT_QUOTES
  const day = new Date()
  const dayNumber = Date.UTC(day.getFullYear(), day.getMonth(), day.getDate()) / 86400000
  let index = quotes.includes(selected) ? quotes.indexOf(selected) : dayNumber % quotes.length
  field.value = quotes.join('\n')

  function show(animate = false) {
    const box = $('home-quote')
    const [line, ...author] = quotes[index].split('｜')
    $('quote-line').textContent = line.trim()
    $('quote-author').textContent = author.length ? '——' + author.join('｜').trim() : ''
    for (const id of ['quote-prev', 'quote-next']) $(id).disabled = quotes.length < 2
    try { sessionStorage.setItem('ub.quote.selected', quotes[index]) } catch {}
    if (animate && document.documentElement.dataset.motion === 'on' &&
        !matchMedia('(prefers-reduced-motion: reduce)').matches) {
      box.getAnimations().forEach(animation => animation.cancel())
      box.animate([{ opacity: 1 }, { opacity: .35, offset: .18 }, { opacity: 1 }], { duration: 200 })
    }
  }

  function change(step) {
    index = (index + step + quotes.length) % quotes.length
    show(true)
  }

  function save(rows) {
    if (!rows) { $('quote-status').textContent = '请输入 1–24 句，每行最多 100 字。'; return }
    const active = quotes[index]
    quotes = rows
    index = Math.max(0, quotes.indexOf(active))
    field.value = quotes.join('\n')
    show()
    try {
      localStorage.setItem('ub.quotes', field.value)
      $('quote-status').textContent = '已保存'
    } catch { $('quote-status').textContent = '本次会话已更新。浏览器未能保存设置。' }
  }

  $('quote-prev').onclick = () => change(-1)
  $('quote-next').onclick = () => change(1)
  $('quote-save').onclick = () => save(readList(field.value))
  $('quote-default').onclick = () => save(DEFAULT_QUOTES)
  show()
}
