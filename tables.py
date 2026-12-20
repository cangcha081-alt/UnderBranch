"""Convert structured cells to bounded LaTeX tables."""

from .smartdrop import ConversionError, Preview, escape, valid_label


def format_table(rows, display, options=None):
    options = options or {}
    if not rows or not rows[0] or len(rows) > 1000 or len(rows[0]) > 60:
        raise ConversionError("请选择 1 至 1000 行、最多 60 列的表格。")
    columns = len(rows[0])
    if any(len(row) != columns for row in rows):
        raise ConversionError("各行列数不同。请检查分隔符、引号或合并单元格。")
    width = options.get("width", 100)
    caption, label = options.get("caption", ""), options.get("label", "")
    placement, alignment = options.get("placement", "htbp"), options.get("align", "l")
    style = options.get("style", "booktabs")
    if type(width) is not int or not 1 <= width <= 100:
        raise ConversionError("表格宽度应在 1–100% 之间。")
    if not isinstance(caption, str) or len(caption) > 180 or not valid_label(label):
        raise ConversionError("表格标题或标签无效。")
    if placement not in {"h", "ht", "htbp", "t", "b", "p"} or alignment not in {"l", "c", "r"}:
        raise ConversionError("表格位置或对齐方式无效。")
    header = options.get("header") is True
    fit = options.get("fit") is True or width < 100 or sum(
        max(len(str(row[index])) for row in display) for index in range(columns)
    ) > 84
    if style not in {"booktabs", "grid"}:
        raise ConversionError("表格样式无效。")
    grid = style == "grid"
    packages = set() if grid else {"booktabs"}
    top, middle, bottom = ((r"\hline", "", "") if grid else (r"\toprule", r"\midrule", r"\bottomrule"))
    head = ([r"\caption{" + escape(caption) + "}"] if caption else []) + ([r"\label{" + label + "}"] if label else [])
    body = [" & ".join(row) + r" \\" + (r" \hline" if grid else "") for row in rows]
    if header and middle:
        body.insert(1, middle)
    if len(rows) > 40:
        packages.update({"longtable", "array"})
        width_per_column = max(.006, (width / 100 - .10) / columns)
        command = {"l": "raggedright", "c": "centering", "r": "raggedleft"}[alignment]
        cell = rf">{{\{command}\arraybackslash}}p{{{width_per_column:.4f}\linewidth}}"
        spec = "|" + "|".join([cell] * columns) + "|" if grid else cell * columns
        if label and not caption:
            head.insert(0, r"\caption{}")
        if head:
            head[-1] += r" \\"
        if header:
            lines = 1 if grid else 2
            body[lines:lines] = [r"\endfirsthead", top, *body[:lines], r"\endhead"]
        code = [r"\begin{longtable}{" + spec + "}", *head, top, *body, bottom, r"\end{longtable}"]
    else:
        spec = "|" + "|".join([alignment] * columns) + "|" if grid else alignment * columns
        code = [r"\begin{tabular}{" + spec + "}", top, *body, bottom, r"\end{tabular}"]
        if fit:
            packages.add("graphicx")
            code = [rf"\resizebox{{{width / 100:g}\linewidth}}{{!}}{{%", *code, "}"]
        if head:
            if label and not caption:
                head.insert(0, r"\refstepcounter{table}")
            code = [r"\begin{table}[" + placement + "]", r"\centering", *head, *code, r"\end{table}"]
    return Preview("\n".join(line for line in code if line) + "\n", tuple(sorted(packages)),
                   blocks=({"tag": "table", "rows": display, "header": header, "caption": caption},))
