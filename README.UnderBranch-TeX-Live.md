# UnderBranch 离线候选第三方运行时清单

本文件记录已核对材料与未完成的公开再分发义务。TeX Live 为各 TeX 用户组协作项目，UnderBranch 固定软件包、生成格式并规范化字体路径与构建注释。请向 UnderBranch 项目反馈本候选的集成问题。

| 组件 | 版本和已核对的材料 | 公开分发尚需核对 |
| --- | --- | --- |
| Pandoc | 3.9 x64，pypandoc_binary 1.17 wheel 来源，执行文件摘要固定。GPLv2 原文见 third_party/PANDOC-COPYING.md。主要版权 John MacFarlane 及贡献者 | 核对二进制与上游发行/构建配方。准备完整对应源码、构建脚本、静态链接依赖及各版权声明，落实适用的交付方式 |
| CPython | 官方 3.14.3 amd64 嵌入包及 PSF 许可。runtime/python/LICENSE.txt 保留历史、版权和该发行包的第三方许可文本 | 核对 Windows VC 运行库及附带组件的再分发授权 |
| Python wheels | Mistune 3.2.1 BSD-3-Clause，openpyxl 3.1.5 MIT，et-xmlfile 2.0.0 MIT 并保留历史 Python 许可，defusedxml 0.7.1 PSF。随包 dist-info 保留完整许可证和版权 | 公开发行前检查原始 wheel 的版本、许可证及 NOTICE 无遗漏 |
| TeX Live | 2026 Windows，253 个固定 revision，见 third_party/TEXLIVE-PACKAGES.json。原 LICENSE.TL 和 LICENSE.CTAN 保留 | 逐文件核对源码和文档。目录数据有未标注项与 other-free，不能用统一许可覆盖。检查 LPPL、GPL/LGPL、文档类与原生依赖 |
| TeX 字体 | Fandol GPL-3.0 附字体例外，Libertinus OFL，另含 Latin Modern、Libertine、Inconsolata、CJK 等。固定归档及目录许可标签见包级清单 | 收齐实际字体的原始许可证、通知和适用源码，核对生成映射与所用字体 |
| Windows 原生组件 | 保留 TeX Live 与 CPython 官方发行物中的 DLL。VC/UCRT 名称和文件摘要见 Runtime 清单 | Microsoft 重分发条款，特别是 MSVCR100、VC 14 及 UCRT |
| Poppler 与数据 | poppler-data 0.4.12，保留 COPYING、COPYING.adobe、COPYING.gpl2。TeX Live 附带 PDF 工具 | 核对和二进制匹配的 Poppler 源码与组件清单 |
| Ghostscript、Perl、Biber 等 | 均来自固定 TeX Live Windows 包。Ghostscript 自带 COPYING，已有文件随运行树保留 | 对照包级清单追踪内部依赖、许可和准确源码版本 |

[TeX Live 许可](https://tug.org/texlive/doc/texlive-en/texlive-en.html) · [Pandoc 源码标签与许可](https://github.com/jgm/pandoc/tree/3.9) · [CPython 许可](https://docs.python.org/3.14/license.html) · [微软 VC 再分发条件](https://learn.microsoft.com/en-us/cpp/windows/redistributing-visual-cpp-files) · [Fandol](https://ctan.org/pkg/fandol) · [Libertinus Fonts](https://ctan.org/pkg/libertinus-fonts)

运行时文件清单列出每个二进制、字体、配置和数据文件。TeX 包记录是来源索引，不能替代许可证原文。当前候选保留已有通知并给出缺项，尚不足以授予公开再分发。
