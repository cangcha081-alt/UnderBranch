// Render only normalized preview objects. Clipboard HTML is never placed in the DOM.
export const richStructure = html => /<(?:h[1-6]|table|ul|ol|strong|b|em|i|pre|blockquote|img|math)\b|class=["'][^"']*\b(?:math|katex)\b/i.test(html)

export function renderStructure(container, result) {
  container.replaceChildren()
  for (const block of result.blocks ?? []) {
    if (block.tag === 'table') {
      const title = document.createElement('p')
      title.textContent = [block.caption, block.rows.length + ' 行 × ' + block.rows[0].length + ' 列'].filter(Boolean).join(' · ')
      const table = document.createElement('table')
      for (const [rowIndex, row] of block.rows.slice(0, 25).entries()) {
        const line = table.insertRow()
        for (const value of row) {
          const cell = document.createElement(block.header && rowIndex === 0 ? 'th' : 'td')
          cell.textContent = value
          line.append(cell)
        }
      }
      container.append(title, table)
      if (block.rows.length > 25) {
        const note = document.createElement('p')
        note.textContent = '结构预览展示前 25 行，LaTeX 包含所选全部行。'
        container.append(note)
      }
    } else if (block.tag === 'image') {
      const file = result.images[block.asset]
      const image = document.createElement('img')
      image.alt = block.text || '导入图片'
      image.src = 'data:image/' + (file.extension === '.png' ? 'png' : 'jpeg') + ';base64,' + file.content
      const figure = document.createElement('figure')
      const caption = document.createElement('figcaption')
      caption.textContent = block.text
      figure.append(image, caption)
      container.append(figure)
    } else if (block.tag === 'list') {
      const list = document.createElement(block.ordered ? 'ol' : 'ul')
      for (const text of block.items) {
        const item = document.createElement('li')
        item.textContent = text
        list.append(item)
      }
      container.append(list)
    } else {
      const node = document.createElement(/^(h[1-6]|p|pre|blockquote)$/.test(block.tag) ? block.tag : 'pre')
      node.textContent = block.text
      container.append(node)
    }
  }
}
