"""Deterministic LaTeX previews for text, tables, Markdown and images."""

from dataclasses import dataclass
import csv
from hashlib import sha256
from functools import lru_cache
import io
from pathlib import PurePosixPath
import re
import struct
from urllib.parse import quote, urlsplit
from uuid import uuid4
import zlib

SPECIAL = dict(zip(
    r"\{}$&#%_~^",
    (r"\textbackslash{}", r"\{", r"\}", r"\$", r"\&", r"\#", r"\%", r"\_",
     r"\textasciitilde{}", r"\textasciicircum{}"),
))
ESCAPES = str.maketrans(SPECIAL)
MAX_TEXT = 256_000


class ConversionError(ValueError):
    pass


@dataclass(frozen=True)
class Preview:
    latex: str
    packages: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    asset: PurePosixPath | None = None
    blocks: tuple = ()


def escape(text):
    return text.translate(ESCAPES)


def table(rows, alignment=None):
    if not rows or not rows[0]:
        raise ConversionError("表格为空。")
    width = len(rows[0])
    for index, row in enumerate(rows, 1):
        if len(row) != width:
            raise ConversionError(f"表格第 {index} 行有 {len(row)} 列，预期 {width} 列。")
    header, *body = [" & ".join(row) + r" \\" for row in rows]
    alignment = alignment or "l" * width
    return "\n".join([rf"\begin{{tabular}}{{{alignment}}}", r"\toprule", header, r"\midrule",
                      *body, r"\bottomrule", r"\end{tabular}"]) + "\n"


@lru_cache(maxsize=1)
def markdown_parser():
    try:
        import mistune
    except ModuleNotFoundError as error:
        raise ConversionError("预览 Markdown 需要安装 requirements.txt 中的 Mistune 依赖。") from error
    return mistune.create_markdown(renderer="ast", plugins=["math", "table"])


def markdown_preview(source):
    packages, warnings = set(), set()

    def render_all(nodes):
        return "".join(render(node) for node in nodes)

    def render(node):
        kind = node["type"]
        raw = node.get("raw", "")
        attrs = node.get("attrs", {})
        children = node.get("children", [])
        if kind == "text":
            return escape(raw)
        if kind == "softbreak":
            return "\n"
        if kind == "linebreak":
            return r"\\" + "\n"
        if kind == "codespan":
            return rf"\texttt{{{escape(raw)}}}"
        if kind in ("inline_math", "block_math"):
            packages.add("amsmath")
            warnings.add("数学节点保留原始 TeX。插入和编译前请检查其中的命令。")
            return rf"\({raw}\)" if kind == "inline_math" else rf"\[{raw}\]" + "\n\n"
        if kind == "block_code":
            if r"\end{verbatim}" in raw:
                raise ConversionError("代码块含 verbatim 结束标记，请拆分后再转换。")
            return "\\begin{verbatim}\n" + raw.rstrip("\n") + "\n\\end{verbatim}\n\n"
        if kind == "table":
            head, *bodies = children
            headers = head["children"]
            align = "".join({"left": "l", "center": "c", "right": "r", None: "l"}[cell["attrs"]["align"]]
                            for cell in headers)
            rows = [[render_all(cell["children"]) for cell in headers]]
            for body in bodies:
                rows.extend([render_all(cell["children"]) for cell in row["children"]] for row in body["children"])
            packages.add("booktabs")
            return table(rows, align) + "\n"
        if kind == "blank_line":
            return ""
        if kind not in {"heading", "paragraph", "block_text", "strong", "emphasis", "list", "list_item", "link", "block_quote"}:
            raise ConversionError(f"此 PoC 暂不支持 Markdown 节点 {kind}。")
        content = render_all(children)
        if kind == "heading":
            levels = ("section", "subsection", "subsubsection", "paragraph", "subparagraph")
            level = attrs["level"]
            if level > len(levels):
                warnings.add("六级标题转换为 subparagraph。")
            return rf"\{levels[min(level, len(levels)) - 1]}{{{content}}}" + "\n\n"
        if kind in ("paragraph", "block_text"):
            return content + ("\n\n" if kind == "paragraph" else "")
        if kind == "block_quote":
            return "\\begin{quote}\n" + content + "\\end{quote}\n\n"
        if kind in ("strong", "emphasis"):
            command = "textbf" if kind == "strong" else "textit"
            return rf"\{command}{{{content}}}"
        if kind == "list":
            environment = "enumerate" if attrs["ordered"] else "itemize"
            start = attrs.get("start", 1) if attrs["ordered"] else 1
            counter = rf"\setcounter{{enumi}}{{{start - 1}}}" + "\n" if start != 1 else ""
            return rf"\begin{{{environment}}}" + "\n" + counter + content + rf"\end{{{environment}}}" + "\n\n"
        if kind == "list_item":
            return r"\item " + content + "\n"
        url = attrs["url"]
        parts = urlsplit(url)
        if parts.scheme not in ("https", "http") or not parts.netloc:
            raise ConversionError("此 PoC 仅支持绝对 HTTP 和 HTTPS 链接。")
        encoded = quote(url, safe=":/?&=+@-._~%#,!';[]").replace("%", r"\%").replace("#", r"\#")
        packages.add("hyperref")
        return rf"\href{{{encoded}}}{{{content}}}"

    def text(node):
        return node.get("raw", "") + "".join(text(child) for child in node.get("children", []))

    blocks = []
    nodes = markdown_parser()(source)
    for node in nodes:
        kind = node["type"]
        tag = "h" + str(node["attrs"]["level"]) if kind == "heading" else {
            "block_code": "pre", "block_math": "math", "list": "list", "block_quote": "blockquote",
        }.get(kind, "p")
        if kind == "table":
            head, *bodies = node["children"]
            rows = [[text(cell) for cell in head["children"]]]
            rows.extend([text(cell) for cell in row["children"]] for body in bodies for row in body["children"])
            blocks.append({"tag": "table", "rows": rows, "header": True})
        elif kind != "blank_line":
            block = {"tag": tag, "text": text(node)}
            if kind == "list":
                block.update(items=[text(item) for item in node["children"]], ordered=node["attrs"]["ordered"])
            blocks.append(block)
    latex = render_all(nodes)
    return Preview(latex.rstrip() + "\n", tuple(sorted(packages)), tuple(sorted(warnings)), blocks=tuple(blocks))


def preview(source, kind, table_options=None, math_mode="inline"):
    if len(source) > MAX_TEXT:
        raise ConversionError("输入超过 PoC 的 256,000 字符上限。")
    if kind == "markdown":
        return markdown_preview(source)
    if kind in ("csv", "tsv"):
        delimiter = "," if kind == "csv" else "\t"
        try:
            rows = list(csv.reader(io.StringIO(source.removeprefix("\ufeff"), newline=""),
                                   delimiter=delimiter, strict=True))
        except csv.Error as error:
            raise ConversionError(f"无法解析表格，检查引号和分隔符。{error}") from error
        from .tables import format_table
        visible = [[re.sub(r"[\r\n]+", " ", cell) for cell in row] for row in rows]
        return format_table([[escape(cell) for cell in row] for row in visible], visible, table_options)
    if kind == "text":
        return Preview(escape(source))
    if kind == "latex":
        return Preview(source, warnings=("LaTeX 片段原样保留。插入和编译前请检查其中的命令。",))
    if kind == "math":
        formula = source.strip()
        if not formula or math_mode not in {"inline", "display", "numbered"}:
            raise ConversionError("请输入公式并选择有效的排版方式。")
        for prefix, suffix in ((r"\(", r"\)"), (r"\[", r"\]"), ("$$", "$$"), ("$", "$")):
            if formula.startswith(prefix) and formula.endswith(suffix) and len(formula) > len(prefix + suffix):
                formula = formula[len(prefix):-len(suffix)].strip()
                break
        if math_mode == "inline":
            latex = r"\(" + formula + r"\)"
        elif math_mode == "display":
            latex = "\n\\[\n" + formula + "\n\\]\n"
        else:
            latex = "\n\\begin{equation}\n" + formula + "\n\\end{equation}\n"
        return Preview(latex, ("amsmath",), blocks=({"tag": "math", "text": formula},))
    raise ConversionError(f"此 PoC 暂不支持输入格式 {kind}。")


def valid_label(label):
    return isinstance(label, str) and (not label or bool(re.fullmatch(r"[A-Za-z0-9:_./\-]{1,100}", label)))


def png_valid(data):
    offset, began = 8, False
    while offset + 12 <= len(data):
        size, kind = struct.unpack_from(">I4s", data, offset)
        end = offset + 12 + size
        if end > len(data) or zlib.crc32(data[offset + 4:end - 4]) != struct.unpack_from(">I", data, end - 4)[0]:
            return False
        if not began:
            if kind != b"IHDR" or size != 13:
                return False
            width, height = struct.unpack_from(">II", data, offset + 8)
            if not (0 < width * height <= 30_000_000):
                return False
            began = True
        if kind == b"IEND":
            return size == 0 and end == len(data)
        offset = end
    return False


def image_preview(data, *, caption, width_percent=80, placement="htbp", label="", align="center"):
    if width_percent not in range(1, 101) or placement not in {"h", "ht", "t", "b", "p", "htbp"}:
        raise ConversionError("图片宽度或浮动位置无效。")
    if not valid_label(label) or align not in {"left", "center", "right"}:
        raise ConversionError("图片标签或对齐方式无效。")
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        if not png_valid(data):
            raise ConversionError("PNG 已损坏或像素数超限。")
        extension = ".png"
    elif data.startswith(b"\xff\xd8\xff"):
        extension = ".jpg"
    else:
        raise ConversionError("此 PoC 仅识别 PNG 和 JPEG 图片签名。")
    digest = sha256(data).hexdigest()
    asset = PurePosixPath("assets", f"{digest}{extension}")
    code = "\n".join([
        rf"\begin{{figure}}[{placement}]",
        {"center": r"\centering", "left": r"\raggedright", "right": r"\raggedleft"}[align],
        rf"\includegraphics[width={width_percent / 100:g}\linewidth]{{{asset}}}",
        rf"\caption{{{escape(caption)}}}",
        r"\label{" + (label or f"fig:{digest[:12]}-{uuid4().hex[:12]}") + "}",
        r"\end{figure}",
        "",
    ])
    return Preview(code, ("graphicx",), asset=asset)
