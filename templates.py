"""ReadyWrite entries and typography for standard project folders."""

from decimal import Decimal, InvalidOperation
from html import escape
import re
import shutil

from .projects import TEMPLATE, ProjectError, local_path, atomic_write


TEMPLATES = {
    # key: (display label, group, document class, layout family)
    "paper": ("中文论文", "中文文档", "[UTF8,fontset=fandol,zihao=-4,a4paper]{ctexart}", "article"),
    "paper-two-column": ("中文双栏论文", "中文文档", "[UTF8,fontset=fandol,zihao=-4,a4paper,twocolumn]{ctexart}", "article"),
    "report": ("中文报告", "中文文档", "[UTF8,fontset=fandol,zihao=-4,a4paper]{ctexrep}", "report"),
    "thesis": ("中文学位论文（通用）", "中文文档", "[UTF8,fontset=fandol,zihao=-4,a4paper,openany,oneside]{ctexbook}", "thesis"),
    "book": ("中文书籍", "中文文档", "[UTF8,fontset=fandol,zihao=-4,a4paper]{ctexbook}", "book"),
    "english": ("英文论文", "英文文档", "[11pt,a4paper]{article}", "article"),
    "english-report": ("英文报告", "英文文档", "[11pt,a4paper]{report}", "report"),
    "english-book": ("英文书籍", "英文文档", "[11pt,a4paper]{book}", "book"),
    "ieee-conference": ("IEEE 会议论文", "投稿与会议", "[conference]{IEEEtran}", "ieee"),
    "ieee-journal": ("IEEE 期刊论文", "投稿与会议", "[journal]{IEEEtran}", "ieee"),
    "acm": ("ACM 会议论文", "投稿与会议", "[sigconf,nonacm]{acmart}", "acm"),
    "springer": ("Springer LNCS", "投稿与会议", "{llncs}", "springer"),
    "elsevier": ("Elsevier 期刊论文", "投稿与会议", "[preprint]{elsarticle}", "elsevier"),
    "apa": ("APA 7 学术稿件", "投稿与会议", "[man,biblatex,a4paper]{apa7}", "apa"),
    "aps": ("APS 期刊论文（REVTeX）", "投稿与会议", "[aps,prl,reprint]{revtex4-2}", "aps"),
    "beamer": ("Beamer 演示文稿（中英）", "演示", "[UTF8,fontset=fandol,aspectratio=169]{ctexbeamer}", "slides"),
}
FONTS = {"song": "FandolSong", "hei": "FandolHei", "kai": "FandolKai", "fang": "FandolFang"}
DEFAULT_SIZE = 12
STYLE = "underbranch-style.tex"
STYLE_SIGNATURE = "% UnderBranch generated typography.\n"
PAPER_SIZE = (r"\let\UnderBranchBaseNormalSize\normalsize" + "\n" +
              r"\renewcommand\normalsize{\UnderBranchBaseNormalSize\zihao{4}}" + "\n" +
              r"\AtBeginDocument{\normalsize}")


BOOK_HEADINGS = "\\let\\subsubsection\\subsection\n\\let\\subsection\\section\n\\let\\section\\chapter\n"
BOOK_ABSTRACT = r"\chapter*{摘要}% UnderBranch abstract"
ABSTRACT_END = "% UnderBranch abstract end"
ENGLISH_CJK = r"\usepackage[UTF8,scheme=plain,fontset=fandol]{ctex}"
STYLE_INPUT = r"\InputIfFileExists{underbranch-style.tex}{}{}"
BIB_STYLE = {"ieee": "IEEEtran", "acm": "ACM-Reference-Format", "springer": "splncs04",
             "elsevier": "elsarticle-num", "aps": "apsrev4-2"}
CHAPTERS = ("Introduction", "Methods", "Experimental Design", "Results", "Conclusion")
PUBLISHER_PACKAGES = r"\usepackage{amsmath,amsfonts,graphicx,booktabs}"
INLINE_SOURCE = re.compile(r"(?ms)^% UnderBranch source ([^\n]+)\n(.*?)\n% UnderBranch end source \1$")
FOOTNOTE_CITES = (
    "% UnderBranch superscript citations\n"
    "\\makeatletter\n\\AtBeginDocument{\\def\\@cite#1#2{\\textsuperscript{\\scriptsize[#1\\if@tempswa , #2\\fi]}}}\n"
    "\\makeatother\n"
)


def template_options():
    groups = {}
    for key, (label, group, _, _) in TEMPLATES.items():
        selected = " selected" if key == "paper" else ""
        groups.setdefault(group, []).append(f'<option value="{key}"{selected}>{escape(label)}</option>')
    return "".join(f'<optgroup label="{escape(group)}">{"".join(options)}</optgroup>'
                   for group, options in groups.items())


def template_bibliography(template):
    return "biber" if template == "apa" else "bibtex"


def entry_text(template, abstract=None, bibliography=None):
    _, group, document_class, family = TEMPLATES[template]
    english = group in {"英文文档", "投稿与会议"}
    if abstract is None:
        if english:
            abstract = "Summarize the research question, methods and findings."
        else:
            stock = (TEMPLATE / "main.tex").read_text(encoding="utf-8")
            abstract = stock.split(r"\begin{abstract}")[1].split(r"\end{abstract}")[0].strip()
    documents = [r"\documentclass" + document_class]
    if english:
        documents.append(ENGLISH_CJK)
    publisher = group == "投稿与会议"
    if publisher or family == "slides":
        documents.append(PUBLISHER_PACKAGES)
    else:
        documents.extend([r"\input{layout.tex}", FOOTNOTE_CITES.rstrip()])
    if template in {"paper", "paper-two-column"}:
        documents.append(PAPER_SIZE)
    if not publisher:
        documents.append(STYLE_INPUT)
    if bibliography == "biber" and family != "apa":
        documents.extend([r"\usepackage[backend=biber,style=numeric]{biblatex}", r"\addbibresource{references.bib}"])
    if family == "springer":
        documents.append(r"\institute{Institution}")
    elif family == "apa":
        documents.extend([r"\shorttitle{Research article}\authorsaffiliations{Institution}",
                          r"\addbibresource{references.bib}",
                          r"\abstract{% UnderBranch abstract" + "\n" + abstract + "\n" + ABSTRACT_END + "\n}"])
    if family not in {"elsevier", "aps"}:
        documents.append(r"\input{metadata.tex}")
    documents.append(r"\begin{document}")
    wrapped_abstract = "\\begin{abstract}\n" + abstract + "\n\\end{abstract}"
    if family == "elsevier":
        documents.extend([r"\begin{frontmatter}", r"\input{metadata.tex}", wrapped_abstract, r"\end{frontmatter}"])
    elif family == "aps":
        documents.extend([r"\input{metadata.tex}", wrapped_abstract, r"\maketitle"])
    elif family == "acm":
        documents.extend([wrapped_abstract, r"\maketitle"])
    elif family == "apa":
        documents.append(r"\maketitle")
    elif family == "slides":
        documents.append(r"\begin{frame}\titlepage\end{frame}")
    else:
        documents.append(r"\maketitle")
        if family in {"book", "thesis"}:
            documents.extend([r"\chapter*{Abstract}" if english else BOOK_ABSTRACT, abstract, ABSTRACT_END])
        else:
            documents.append(wrapped_abstract)
    if not publisher and family != "slides":
        documents.extend([r"\tableofcontents", r"\clearpage"])
    if family in {"book", "report", "thesis"}:
        documents.append(BOOK_HEADINGS.rstrip())
    names = sorted((TEMPLATE / "chapters").glob("*.tex"))
    sources = [r"\input{chapters/" + path.name + "}" for path in names]
    reference = (r"\printbibliography" if bibliography == "biber" or family == "apa" else
                 "\\bibliographystyle{" + BIB_STYLE.get(family, "plain") + "}\n\\bibliography{references}")
    if family == "slides":
        documents.extend([r"\begin{frame}{摘要 / Abstract}% UnderBranch abstract", abstract, ABSTRACT_END, r"\end{frame}"])
        for name, source in zip(("引言", "方法", "实验", "结果", "结论"), sources):
            # Contents are ordinary project chapters, including floating tables or figures.
            documents.extend([r"\begin{frame}[fragile,allowframebreaks]{" + name + "}", source, r"\end{frame}"])
        documents.extend([r"\begin{frame}[allowframebreaks]{参考文献 / References}", reference, r"\end{frame}"])
    else:
        documents.extend([*sources, reference])
    documents.append(r"\end{document}")
    return "% UnderBranch ReadyWrite\n" + "\n".join(documents) + "\n"


def create_template(root, template, bibliography=None):
    bibliography = bibliography or template_bibliography(template)
    backend = {"bibtex": "BibTeX", "biber": "Biber"}[bibliography]
    note = ("% UnderBranch Environment\n"
            "% Engine: XeLaTeX\n"
            "% Distribution: TeX Live 2026 (reference)\n"
            f"% Bibliography: {backend}\n"
            f"% Template: {TEMPLATES[template][0]}\n\n")
    atomic_write(root / "main.tex", (note + entry_text(template, bibliography=bibliography)).encode("utf-8"))
    _, group, _, family = TEMPLATES[template]
    if group != "投稿与会议" and template not in {"paper", "paper-two-column"}:
        atomic_write(root / STYLE, style_text("song", Decimal(DEFAULT_SIZE)).encode("utf-8"))
    if group in {"英文文档", "投稿与会议"}:
        author = "\\author{Author Name}\n"
        if family == "acm":
            author += "\\affiliation{\\institution{Institution}\\city{City}\\country{Country}}\n"
        (root / "metadata.tex").write_text("\\title{Research Article}\n" + author + "\\date{\\today}\n", encoding="utf-8")
        for file, label in zip(sorted((root / "chapters").glob("*.tex")), CHAPTERS):
            file.write_text(f"\\section{{{label}}}\nDescribe the {label.lower()} here. See~\\cite{{knuth1984texbook}}.\n", encoding="utf-8")


def inline_template(root):
    """Inline only the known ReadyWrite input lines in their original positions."""
    entry = root / "main.tex"
    source = entry.read_text(encoding="utf-8")
    known = {"layout.tex", "metadata.tex", *(f"chapters/{path.name}" for path in (root / "chapters").glob("*.tex"))}
    atomic_write(entry, inline_entry(source, {name: (root / name).read_text(encoding="utf-8") for name in known}).encode("utf-8"))
    shutil.rmtree(root / "chapters")
    for name in ("layout.tex", "metadata.tex"):
        (root / name).unlink()

def inline_entry(source, parts):
    def substitute(match):
        name = match[1]
        if name not in parts:
            return match[0]
        snippet = parts[name].rstrip("\n")
        return f"% UnderBranch source {name}\n{snippet}\n% UnderBranch end source {name}"
    return re.sub(r"(?m)^\\input\{([^{}]+)\}$", substitute, source)


def source_abstract(source):
    start = re.search(r"\\begin\{abstract\}|\% UnderBranch abstract\n", source)
    end = re.search(r"\\end\{abstract\}|\% UnderBranch abstract end", source[start.end():]) if start else None
    return source[start.end():start.end() + end.start()].strip() if end else None


def apply_inline(projects, project_id, record, root, template, font, size):
    current = record.get("profile_entry") or "main.tex"
    profiles = {**record.get("inline_entries", {}), record.get("template", "paper"): current}
    destination = profiles.get(template, f"underbranch-{template}.tex")
    target = local_path(root, destination)
    style_name = STYLE if destination == "main.tex" else f"{target.stem}-style.tex"
    style = local_path(root, style_name)
    if style.exists() and not style.read_text(encoding="utf-8").startswith(STYLE_SIGNATURE):
        raise ProjectError("当前排版文件已有自定义设置。", 409)
    content = None
    source = local_path(root, current).read_text(encoding="utf-8-sig")
    bibliography = record.get("bibliography") or template_bibliography(template)
    if template not in profiles:
        if target.exists():
            raise ProjectError("同名入口已存在，已保留当前项目文件。", 409)
        matches = INLINE_SOURCE.findall(source)
        parts = dict(matches)
        chapters = {"chapters/" + path.name for path in (TEMPLATE / "chapters").glob("*.tex")}
        if len(parts) != len(matches) or not (chapters | {"metadata.tex"}) <= parts.keys():
            raise ProjectError("当前入口的模板正文标记不完整。请通过新建项目选用其他模板。", 409)
        default_layout = (TEMPLATE / "layout.tex").read_text(encoding="utf-8")
        parts.setdefault("layout.tex", default_layout)
        content = inline_entry(entry_text(template, source_abstract(source), bibliography), parts)
        content = content.replace(STYLE_INPUT, rf"\InputIfFileExists{{{style_name}}}{{}}{{}}")
    elif not target.is_file():
        raise ProjectError("已选模板的入口文件不存在，请检查项目文件。", 409)
    projects.history.capture(project_id, "调整排版前", forced=True)
    if content is not None:
        atomic_write(target, content.encode("utf-8"))
    atomic_write(style, style_text(font, size).encode("utf-8"))
    profiles[template] = destination
    record.update(template=template, font=font, size_px=float(size), profile_entry=destination,
                  bibliography=bibliography, inline_entries=profiles)
    projects.persist()
    projects.history.changed(project_id)
    return projects.describe(project_id)


def style_text(font, size):
    face = FONTS[font]
    bold = f",BoldFont={face}-Bold.otf" if font in {"song", "hei"} else ",AutoFakeBold=true"
    return STYLE_SIGNATURE + (
        f"\\setCJKmainfont[{bold.lstrip(',')}]{{{face}-Regular.otf}}\n"
        f"\\renewcommand\\normalsize{{\\fontsize{{{size * Decimal('0.75'):f}bp}}{{{size * Decimal('0.975'):f}bp}}\\selectfont}}\n"
        "\\AtBeginDocument{\\normalsize}\n"
    )


def apply(projects, project_id, template, font, size):
    if not isinstance(template, str) or template not in TEMPLATES or not isinstance(font, str) or font not in FONTS:
        raise ProjectError("请选择有效的模板和字体。")
    if type(size) not in {int, float}:
        raise ProjectError("请输入 6 至 96 px 的正文字号。")
    try:
        size = Decimal(str(size))
        valid = size.is_finite() and 6 <= size <= 96
    except InvalidOperation:
        valid = False
    if not valid:
        raise ProjectError("请输入 6 至 96 px 的正文字号。")
    with projects.lock:
        record, root = projects._record(project_id)
        if TEMPLATES[template][1] == "投稿与会议":
            raise ProjectError("投稿模板请在新建项目时选择，其字号和版式由原文档类维护。")
        if record.get("structure") == "inline":
            return apply_inline(projects, project_id, record, root, template, font, size)
        required = ["layout.tex", "metadata.tex", "references.bib", *[
            "chapters/" + path.name for path in (TEMPLATE / "chapters").glob("*.tex")
        ]]
        if not all(local_path(root, path).is_file() for path in required):
            raise ProjectError("此项目使用自定义文件结构。请新建所需模板，或在项目现有导言区调整排版。")
        previous_entry = record.get("profile_entry") or "main.tex"
        current = previous_entry
        if record.get("template") != template or not record.get("profile_entry"):
            current = f"underbranch-{template}.tex"
        target = local_path(root, current)
        style = local_path(root, STYLE)
        snippet = style_text(font, size)
        old_style = style.read_text(encoding="utf-8") if style.exists() else None
        old_entry = target.read_text(encoding="utf-8") if target.exists() else None
        if old_style is not None and not old_style.startswith(STYLE_SIGNATURE):
            raise ProjectError("排版文件已被自定义，请保留原文件并在编辑器中调整。", 409)
        if old_entry and STYLE_INPUT not in old_entry:
            raise ProjectError("同名入口已存在。请保留原文件或使用自定义排版。", 409)
        projects.history.capture(project_id, "调整排版前", forced=True)
        if old_entry is None:
            source = local_path(root, previous_entry).read_text(encoding="utf-8")
            atomic_write(target, entry_text(template, source_abstract(source)).encode("utf-8"))
        atomic_write(style, snippet.encode("utf-8"))
        record.update(template=template, font=font, size_px=float(size),
                      profile_entry=current, bibliography=template_bibliography(template))
        projects.persist()
        projects.history.changed(project_id)
        return projects.describe(project_id)
