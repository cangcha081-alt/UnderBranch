"""Offline Office import driven by the existing local Pandoc and openpyxl."""

import io
import re
from tempfile import TemporaryDirectory
from datetime import date, datetime, time
from urllib.parse import unquote
from zipfile import BadZipFile, ZipFile

from .archive import archive_files
from .projects import ProjectError
from .richtext import convert_html
from .smartdrop import Preview, escape
from .tables import format_table
from .transfer import run_pandoc

MAX_OFFICE = 12 * 1024 * 1024


def validated_package(data, expected):
    try:
        with ZipFile(io.BytesIO(data)) as archive:
            files = archive_files(archive)
            if expected not in files:
                raise ProjectError("文件内容与所选 Office 格式不符。")
            for name in files:
                if name.endswith((".xml", ".rels")):
                    blob = archive.read(files[name])
                    if re.search(rb"<!\s*(DOCTYPE|ENTITY)", blob.replace(b"\x00", b""), re.I):
                        raise ProjectError("Office 文档包含不受支持的 XML 声明。")
            return {name: archive.read(files[name]) for name in files
                    if expected.startswith("word/") and name.startswith("word/media/") and files[name].file_size <= 5 * 1024 * 1024}
    except (BadZipFile, NotImplementedError, RuntimeError) as error:
        raise ProjectError("无法读取该 Office 文件。") from error


def docx_preview(data, table_options):
    media = validated_package(data, "word/document.xml")
    with TemporaryDirectory() as work:
        html = run_pandoc(["--from=docx", "--to=html5", "--mathjax"], data, work)
    return convert_html(html.decode("utf-8"), table_options,
                        lambda url: media.get("word/" + unquote(url).removeprefix("./")))


def open_book(data, cached=True):
    try:
        from openpyxl import load_workbook
    except ImportError as error:
        raise ProjectError("Excel 解析组件缺失。便携版请恢复完整 Runtime，开发模式请参阅 requirements-office.txt。", 503) from error
    try:
        return load_workbook(io.BytesIO(data), read_only=True, data_only=cached, keep_links=False)
    except (OSError, KeyError, ValueError, BadZipFile) as error:
        raise ProjectError("无法解析 Excel 工作簿。") from error


def sheets(data):
    validated_package(data, "xl/workbook.xml")
    from contextlib import closing
    with closing(open_book(data)) as workbook:
        return [{"name": sheet.title, "range": sheet.calculate_dimension() if sheet.max_row and sheet.max_column else ""}
                for sheet in workbook.worksheets]


def visible_cell(value, number_format):
    if value is None:
        return ""
    if isinstance(value, (date, datetime, time)):
        return value.isoformat(sep=" ") if isinstance(value, datetime) else value.isoformat()
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        exact = re.fullmatch(r"(?:#,##)?0(?:\.(0{1,8}))?(%)?", number_format)
        if exact:
            digits = len(exact[1] or "")
            percent = bool(exact[2])
            prefix = "," if number_format.startswith("#,##") else ""
            return format(value * 100 if percent else value, f"{prefix}.{digits}f") + ("%" if percent else "")
    return str(value)


def xlsx_preview(data, sheet, region, options):
    from contextlib import closing
    validated_package(data, "xl/workbook.xml")
    with closing(open_book(data)) as values, closing(open_book(data, False)) as definitions:
        from openpyxl.utils.cell import range_boundaries

        if not isinstance(sheet, str) or sheet not in values.sheetnames:
            raise ProjectError("请选择要导入的工作表。")
        worksheet = values[sheet]
        if not isinstance(region, str):
            raise ProjectError("请输入合法的单元格区域。")
        area = region.strip() or worksheet.calculate_dimension()
        if not re.fullmatch(r"\$?[A-Za-z]{1,3}\$?[1-9]\d{0,6}(?::\$?[A-Za-z]{1,3}\$?[1-9]\d{0,6})?", area):
            raise ProjectError("请输入 A1:D10 形式的单元格区域。")
        start_col, start_row, end_col, end_row = range_boundaries(area)
        if not (1 <= end_col - start_col + 1 <= 60 and 1 <= end_row - start_row + 1 <= 1000
                and end_row <= 1048576 and end_col <= 16384):
            raise ProjectError("请选择最多 1000 行、60 列且位于工作表内的区域。")
        args = {"min_col": start_col, "min_row": start_row, "max_col": end_col, "max_row": end_row}
        display, latex, missing = [], [], []
        for values_row, style_row in zip(worksheet.iter_rows(**args), definitions[sheet].iter_rows(**args)):
            visible, formatted = [], []
            for value, style in zip(values_row, style_row):
                text = visible_cell(value.value, getattr(style, "number_format", "") or "")
                if getattr(style, "data_type", "") == "f" and value.value is None:
                    missing.append(style.coordinate)
                cell = escape(re.sub(r"\s*[\r\n]+\s*", " ", text))
                font = getattr(style, "font", None)
                if font and text:
                    if font.italic:
                        cell = r"\textit{" + cell + "}"
                    if font.bold:
                        cell = r"\textbf{" + cell + "}"
                visible.append(text)
                formatted.append(cell)
            display.append(visible)
            latex.append(formatted)
        if not display:
            raise ProjectError("所选区域没有可读取的单元格。")
        result = format_table(latex, display, options)
        warnings = (f"{len(missing)} 个公式没有已保存的计算结果，保留空单元格。位置如 "
                    + "、".join(missing[:8]) + "。请在 Excel 计算并保存后重试。",) if missing else ()
        return Preview(result.latex, result.packages, warnings, blocks=result.blocks)
