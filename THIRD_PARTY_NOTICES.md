# Windows 第三方声明

以下材料随预览 ZIP 分发，路径从解压根目录算起。

| 组件 | 范围 | 随包许可与版权 |
| --- | --- | --- |
| CodeMirror 6 及打包依赖 | LaTeX 编辑器、命令、搜索、语法与辅助模块 | `app/static/vendor/EDITOR-LICENSES.txt`，包含各模块版本、许可证及版权声明 |
| Mozilla PDF.js 6.5.438 | PDF 渲染、文字选择与 Worker | Apache License 2.0，`app/static/vendor/PDFJS-LICENSE.txt` |
| Adobe CMap Resources | PDF 字符映射 | Adobe 重新分发条款，`app/static/vendor/cmaps/LICENSE` |
| Foxit Software PDF 字体 | PDF.js 备用字体 | Foxit 的许可与版权声明，`app/static/vendor/standard_fonts/LICENSE_FOXIT` |
| Liberation Sans 1.07.4 | PDF.js 备用字体 | GPL v2 附字体例外，`app/static/vendor/standard_fonts/LICENSE_LIBERATION`。对应源码及构建脚本随包提供于 `third_party/liberation-fonts-1.07.4-source.tar.gz` |

字体源码归档来自 Liberation Fonts 上游提交 `1b25642191bb57c05d128f6a20d9567e3079c2b8`，SHA-256 为 `f948f0979a8dcb8b19e23dc0b57c4cc80b23dd516190009d1639ed389098e2d8`。 [PDF.js 6.5.438 字体说明](https://github.com/mozilla/pdf.js/blob/v6.5.438/external/standard_fonts/README.md) · [字体源码上游](https://github.com/liberationfonts/liberation-1.7-fonts)

应用侧影由项目提供。CPython 3.14.3 嵌入发行包许可见 runtime/python/LICENSE.txt。Mistune 3.2.1、openpyxl 3.1.5、et-xmlfile 2.0.0、defusedxml 0.7.1 的原始许可文件和元数据保留在 runtime/python/packages 下各自的 .dist-info 目录。归档来源及 SHA-256 见 runtime/python/manifest.json。离线候选的 TeX Live、字体、Pandoc 及分发审查见 third_party/README.UnderBranch-TeX-Live.md。
