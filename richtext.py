"""Convert local rich text into LaTeX without mounting supplied HTML."""

import base64
import binascii
from dataclasses import dataclass, field
from html.parser import HTMLParser
import re
from urllib.parse import quote, urlsplit

from .smartdrop import ConversionError, Preview, escape, image_preview
from .tables import format_table

VOID = {"br", "hr", "img", "input", "link", "meta", "wbr", "col", "param", "source"}
IGNORED = {"head", "style", "script", "template", "noscript", "iframe", "object", "svg"}
HEADINGS = ("section", "subsection", "subsubsection", "paragraph", "subparagraph", "subparagraph")


@dataclass
class Node:
    tag: str
    attrs: dict = field(default_factory=dict)
    children: list = field(default_factory=list)

    def text(self):
        return "".join(node if isinstance(node, str) else node.text() for node in self.children)

    def descendants(self, tag):
        for node in self.children:
            if isinstance(node, Node):
                if node.tag == tag:
                    yield node
                yield from node.descendants(tag)


class Parser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("root")
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        if len(self.stack) > 100:
            raise ConversionError("HTML 层级过深。")
        if tag in {"td", "th", "tr", "li", "p"} and self.stack[-1].tag == tag:
            self.stack.pop()
        node = Node(tag, {key: value or "" for key, value in attrs})
        self.stack[-1].children.append(node)
        if tag not in VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                break

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def convert_html(source, options=None, media=None):
    if len(source) > 4 * 1024 * 1024:
        raise ConversionError("富文本内容超过 4 MiB。")
    if source.startswith("Version:") and (start := source.lower().find("<html")) >= 0:
        source = source[start:]
    parser = Parser()
    parser.feed(source)
    parser.close()
    packages, warnings, assets, blocks = set(), set(), [], []

    def picture(node):
        url = node.attrs.get("src", "")
        data = media(url) if media else None
        if data is None and (match := re.fullmatch(r"data:image/(?:png|jpeg);base64,([A-Za-z0-9+/=\s]+)", url)):
            try:
                data = base64.b64decode("".join(match[1].split()), validate=True)
            except binascii.Error:
                pass
        if not data or len(data) > 5 * 1024 * 1024:
            warnings.add("跳过外链、不可读或超过 5 MiB 的图片。可将图片文件单独拖入。")
            return ""
        if len(assets) >= 12 or sum(len(item[1]) for item in assets) + len(data) > 12 * 1024 * 1024:
            raise ConversionError("一批最多保留 12 张图片，共 12 MiB。")
        name = node.attrs.get("alt", "")[:180]
        try:
            item = image_preview(data, caption=name)
        except ConversionError:
            warnings.add("跳过无法识别的图片，支持 PNG 和 JPEG。")
            return ""
        blocks.append({"tag": "image", "text": name, "asset": len(assets)})
        assets.append((item.asset.as_posix(), data, name))
        packages.update(item.packages)
        return "\n" + item.latex + "\n"

    def structure(node):
        plain, rows, reserved = [], [], {}
        for y, row in enumerate(node.descendants("tr")):
            if y >= 1000:
                raise ConversionError("富文本表格最多支持 1000 行。")
            rendered, visible, x = [], [], 0

            def fill():
                nonlocal x
                while (y, x) in reserved:
                    rendered.append("")
                    visible.append("")
                    x += 1

            for cell in row.children:
                if not isinstance(cell, Node) or cell.tag not in {"td", "th"}:
                    continue
                fill()
                value = cell.text().strip()
                latex = inline(cell.children).strip().replace("\n", " ")
                if x >= 60:
                    raise ConversionError("富文本表格最多支持 60 列。")
                rendered.append(latex)
                visible.append(value)
                spans = [cell.attrs.get(key, "1") for key in ("rowspan", "colspan")]
                height, width = [min(int(span), 60) if span.isdecimal() and len(span) <= 3 else 1 for span in spans]
                if width > 1 or height > 1:
                    warnings.add("表格中的合并单元格展开为空白占位，原文字保留在左上单元格。")
                for dy in range(max(1, height)):
                    for dx in range(max(1, width)):
                        if dx or dy:
                            reserved[(y + dy, x + dx)] = True
                x += 1
            fill()
            if rendered:
                rows.append(rendered)
                plain.append(visible)
        if not rows:
            return ""
        columns = max(map(len, rows))
        for row, visible in zip(rows, plain):
            extra = [""] * (columns - len(row))
            row.extend(extra)
            visible.extend(extra)
        result = format_table(rows, plain, options)
        packages.update(result.packages)
        blocks.extend(result.blocks)
        return result.latex + "\n"

    def render(node):
        if isinstance(node, str):
            return escape(re.sub(r"\s+", " ", node))
        tag, attrs = node.tag, node.attrs
        if tag in IGNORED:
            return ""
        classes = set(attrs.get("class", "").split())
        if tag == "math" or classes & {"math", "katex", "katex-display"}:
            annotation = next((part.text() for part in node.descendants("annotation")
                               if part.attrs.get("encoding") == "application/x-tex"), "")
            formula = (annotation or node.text()).strip()
            formula = re.sub(r"^\\[([]|\\[)\]]$", "", formula)
            packages.add("amsmath")
            blocks.append({"tag": "math", "text": formula})
            pair = (r"\[", r"\]") if classes & {"display", "katex-display"} or attrs.get("display") == "block" else (r"\(", r"\)")
            return pair[0] + formula + pair[1]
        if tag == "img":
            return picture(node)
        if tag == "table":
            return structure(node)
        if tag == "pre":
            code = node.text()
            if r"\end{verbatim}" in code:
                raise ConversionError("代码中包含 verbatim 结束标记，请拆分后导入。")
            blocks.append({"tag": "pre", "text": code})
            return "\\begin{verbatim}\n" + code.rstrip() + "\n\\end{verbatim}\n\n"
        content = inline(node.children)
        if re.fullmatch(r"h[1-6]", tag):
            blocks.append({"tag": tag, "text": node.text().strip()})
            return "\\" + HEADINGS[int(tag[1]) - 1] + "{" + content.strip() + "}\n\n"
        if tag == "p":
            if node.text().strip():
                blocks.append({"tag": "p", "text": node.text().strip()})
            return content.strip() + "\n\n"
        if tag in {"b", "strong", "i", "em", "code", "sup", "sub"}:
            macro = {"b": "textbf", "strong": "textbf", "i": "textit", "em": "textit", "code": "texttt",
                     "sup": "textsuperscript", "sub": "textsubscript"}[tag]
            return "\\" + macro + "{" + content + "}"
        if tag == "blockquote":
            blocks.append({"tag": "blockquote", "text": node.text().strip()})
            return "\\begin{quote}\n" + content + "\\end{quote}\n"
        if tag in {"ul", "ol"}:
            ordered = tag == "ol"
            environment = "enumerate" if ordered else "itemize"
            blocks.append({"tag": "list", "ordered": ordered, "items": [
                part.text().strip() for part in node.children if isinstance(part, Node) and part.tag == "li"]})
            start = attrs.get("start", "1")
            counter = rf"\setcounter{{enumi}}{{{int(start) - 1}}}" + "\n" if ordered and start.isdecimal() and len(start) < 6 and start != "1" else ""
            return f"\\begin{{{environment}}}\n{counter}{content}\\end{{{environment}}}\n"
        if tag == "li":
            return r"\item " + content.strip() + "\n"
        if tag == "a":
            url = attrs.get("href", "")
            if urlsplit(url).scheme in {"http", "https", "mailto"}:
                packages.add("hyperref")
                encoded = quote(url, safe=":/?&=+@-._~%#,!").replace("%", r"\%").replace("#", r"\#")
                return r"\href{" + encoded + "}{" + content + "}"
        if tag == "br":
            return r"\\" + "\n"
        return content

    def inline(nodes):
        return "".join(render(node) for node in nodes)

    if not any(parser.root.descendants("table")) and (rows := list(parser.root.descendants("tr"))):
        result = structure(Node("table", children=rows)).strip()
    else:
        result = inline(parser.root.children).strip()
    if not result:
        raise ConversionError("富文本没有可转换的正文。")
    return Preview(result + "\n", tuple(sorted(packages)), tuple(sorted(warnings)), blocks=tuple(blocks)), assets
