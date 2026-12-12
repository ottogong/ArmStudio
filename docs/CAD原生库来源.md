# STEP 运行库的第三方来源

Windows x64 便携版使用 CPython 3.12 的 cadquery-ocp-novtk 8.0.1.1.0。PyPI 与 CadQuery GitHub 发布的该 wheel 的 SHA-256 均为 af3ecbeaf28ee4df17a07c8a3b88e3009bb820c7f4c7d7d1732745d064c96781。本页列出其 cadquery_ocp_novtk.libs 目录中全部 **24 个非 TK DLL**。OCP、OCCT 和打包项目的主许可由现有 STEP 许可清单另行收录。[PyPI 发布](https://pypi.org/project/cadquery-ocp-novtk/8.0.1.1.0/) · [CadQuery 发布](https://github.com/CadQuery/ocp-build-system/releases/tag/v8.0.1.1.0) · [原生库锁](../tools/portable-cad-native-licenses.json) · [STEP 主许可](../tools/portable-step-licenses.json)

## 二进制如何认定

CadQuery 固定提交 eace4e42 的 Windows 工作流从 conda-forge 创建 micromamba 环境，安装 freeimage=3.18.*、freetype=2.12.* 等依赖，再用 delvewheel 打包。wheel 自身的 DELVEWHEEL 记录给出程序版本 1.13.1 和实际 repair 命令。工作流里这些通配版本的最终求解结果未随 wheel 发布。[环境文件](https://github.com/CadQuery/ocp-build-system/blob/eace4e42cfa2c162ac39bc36864534fe5f5787a6/environment.yml) · [Windows 构建和修复命令](https://github.com/CadQuery/ocp-build-system/blob/eace4e42cfa2c162ac39bc36864534fe5f5787a6/.github/actions/build-ocp/action.yml)

实际核对找到了 19 个包含对应原始 DLL 字节的 conda-forge win-64 包。11 个 DLL 的全文 SHA-256 与 wheel 中的文件一致。另 13 个 DLL 的导入依赖名称经过修复。逐个按 PE 普通导入、延迟导入的原顺序，取所引用的改名 DLL 指纹及零分隔符，再追加候选源 DLL 的**全部字节**计算 SHA-256，前 32 位十六进制值逐项复现了 wheel 的文件名。在 24 个 DLL 上均通过了这项复验。锁中保存了源包、原 DLL、wheel DLL 以及每份许可的哈希。[delvewheel 1.13.1](https://pypi.org/project/delvewheel/1.13.1/) · [离线复验实现](../tools/cad_native_notices.py)

这可以确认表中归档含有匹配的二进制。发布构建机实际从哪个镜像、哪个包含相同字节的 build 号取得它们，仍没有当时的 micromamba 事务记录可核对。同一个微软再发行程序可以被多个 conda 构建收录。表中版本均取自已核实档案的 info/index.json。

| 上游组件 / 已核对的分发版本 | wheel 内 DLL 基名 | 随包许可或版权材料 |
| --- | --- | --- |
| FreeImage 3.18.0 | FreeImage | FreeImage Public License、GPLv2 和 GPLv3 原文 |
| FreeType 2.12.1 | freetype | FTL 和 GPLv2 原文 |
| OpenEXR 3.4.15 | Iex、IlmThread、OpenEXR、OpenEXRCore | BSD 三条款及版权 |
| Imath 3.2.2 | Imath | BSD 三条款及版权 |
| libjpeg-turbo 3.2.0 | jpeg8 | LICENSE.md 与其引用的 IJG README |
| Little CMS 2.19.1 | lcms2 | MIT 及版权。DLL 版本资源报告 2.19.0.0 |
| Esri LERC 4.2.0 | Lerc | Apache 2.0 原文，加同一上游源码包中的 NOTICE |
| XZ Utils / liblzma 5.8.3 | liblzma | COPYING 与 COPYING.0BSD |
| libpng 1.6.59 | libpng16 | PNG Reference Library License v2 及历代版权 |
| WebP 1.6.0 | libwebp、libsharpyuv、libwebpmux | BSD 三条款，另附同源 PATENTS 与 AUTHORS |
| OpenJPEG 2.5.4 | openjp2 | BSD 两条款及版权 |
| OpenJPH 0.31.0 | openjph | BSD 两条款及版权 |
| LibRaw 0.22.2 | raw | 该分发包随附的 LGPL 2.1 |
| LibTIFF 4.7.2 | tiff | LibTIFF 许可与版权 |
| libdeflate 1.25 | deflate | MIT 及版权 |
| zlib 1.3.2 | zlib | zlib 许可与版权 |
| Zstandard 1.5.7 | zstd | 该分发包随附的 BSD 三条款 |
| Microsoft VC Runtime、OpenMP Runtime 14.51.36247 | msvcp140、vcomp140 | 各原包携带的微软 RTF、DOCX 和 TXT 三种文本。两个 DLL 的版本资源均为 14.51.36247.0 |

源文件中的上游包地址、源码哈希、二进制包的 build 字符串、许可标识和包内成员路径可在同一锁内逐项查阅。FreeImage 的已核对配方另外链接 jxrlib 1.1 的静态库。该构建包只有 libjxrglue.lib、libjpegxr.lib 及命令行程序，便携版因此补入其 BSD 两条款文本。此项单列为 FreeImage 构建依赖，24 个独立 DLL 的计数保持不变。[逐文件清单](../tools/portable-cad-native-licenses.json)

**署名**

This software is based in part on the work of the Independent JPEG Group.

Portions of this software are copyright © 2022 The FreeType Project (www.freetype.org). All rights reserved.

This program uses FreeImage, a free, open source image library supporting all common bitmap formats. [FreeImage](https://freeimage.sourceforge.net/)

LERC © 2015–2026 Esri。Microsoft Visual C++ 和 OpenMP 运行库 © Microsoft Corporation。微软包内的 TXT 首页注明它是 RTF 的阅读副本。再发行权利适用微软 Visual Studio 许可条款及可分发文件清单。[微软分发清单](https://learn.microsoft.com/en-us/visualstudio/releases/2026/redistribution) · [C++ 运行库分发说明](https://learn.microsoft.com/en-us/cpp/windows/redistributing-visual-cpp-files)

## 取用许可

便携包内的 THIRD-PARTY/cadquery-ocp-novtk/native-libraries/ 按组件存放实际文本，SOURCES.json 是每一项归档与哈希。默认工具缓存中有 19 个 DLL 来源包、1 个 jxrlib 包及 2 个补充许可源码包，共 16,893,886 字节。在工程根目录运行以下命令，可直接用已核验缓存复验全部 24 个 DLL，提取 32 份原始许可、署名与专利文本，并写入来源清单。Windows 自带的 tar 读取 .conda 内的 tar.zst，CPython 3.12 无需额外解压包。

~~~powershell
.\.venv\Scripts\python.exe tools\cad_native_notices.py ..\releases\ArmStudio\_cache ..\releases\ArmStudio\_cache\cad-native-notices-8.0.1.1.0
~~~
