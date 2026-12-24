# Python 语言服务

在同一工程的 `scripts` 中建立两个文件，就能看出语义补全和普通文本搜索的区别。以下片段只供编辑器分析，检查这些功能无需运行脚本。

`axis.py`

```python
def travel(speed: float, seconds: float) -> float:
    """按恒定速度估算位移，单位为米。"""
    return speed * seconds
```

`main.py`

```python
from axis import travel

distance = travel(0.2, 3)
print("travel", distance)
```

1. 在 `main.py` 新起一行输入 `tra`，补全应包含 `travel`。删去这行，避免产生未定义名称提示。
2. 在调用处查看提示，应能看到函数签名、类型标注和函数说明。跳转到定义应定位到 `axis.py` 的第一行。
3. 查找引用，检查定义、导入和调用。重命名预览应包含两个文件，保持字符串 `"travel"` 不变。确认前先检查所有改动和重名警告。
4. 把 `distance` 拼错为 `distnace`，检查 `F821` 未定义名称提示。撤销后将 `distance = travel(0.2, 3)` 改成 `distance=travel(0.2,3)`，格式化能恢复常用间距。

## 分析范围

| 项目 | 行为 |
| --- | --- |
| 索引 | 读取当前工程 `scripts/` 下的 Python 源码与类型存根，以及 `project.json` 中单独登记的 Python 文件。跳过链接、嵌套工程、点开头的目录和文件、Windows 隐藏目录和文件、虚拟环境、历史快照和运行记录。 |
| 草稿 | 以当前编辑器传来的内容覆盖临时副本，跨文件操作可以看到未保存的修改。关闭文档后，下一次同步恢复磁盘版本。工程外文件只接收显式传入的文本，不能参加工程重命名。 |
| 工程环境 | 工程脚本优先。选定解释器后，额外提供其常规 `site-packages` 路径供静态搜索。分析不会启动该解释器，亦不会执行它的 `.pth` 安装钩子。 |
| 补全与导航 | 基于 Jedi 的名称解析和类型推断。跳转与引用结果只显示已映射的脚本。类型提示依赖可解析的注解、存根和赋值，不能替代完整类型检查。 |
| 检查与格式化 | Ruff 使用隔离配置、Python 3.12 目标版本，检查 E4、E7、E9 和 F。识别 ArmStudio 注入的 `arm`、`robot`。检查和格式化都从标准输入读文本，不在工程中生成缓存。 |
| 改名 | 只生成预览，要求唯一的工程内定义，核对每个文件的原文、替换标识符和新语法。拒绝模块改名、内置名、未解析名称和跨工程编辑。确认与保存由编辑器负责。 |

预览、写入和撤销时都会重新检查源文件及其上级目录。若预览后把目录设为隐藏，或在子目录新增 `project.json`、`experiment.json`、`pyvenv.cfg`，该目录内的文件会失去改名资格。已打开的排除项可用编辑器传入的文本单独检查，不能通过手动打开或清单登记把它纳入工程改名。

字符串拼接的属性名、反射、动态导入、运行时生成的类和缺少存根的二进制扩展可能没有完整结果。涉及这些用法时，请再查找相关字符串并执行已有测试。脚本历史、实验快照与源文件分开保存，重命名不会重写历史。

## 本地运行和降级

语义请求按需启动 ArmStudio 安装环境中的 `python-lsp-server`。客户端经标准输入输出发送 LSP 消息，不使用网络服务。Jedi 在临时副本上分析项目，不运行被分析脚本。检查和格式化单独启动短时 Ruff 进程。语言服务持有的临时源码与缓存随正常关闭清理，程序异常退出时系统临时目录可能留有副本。

| 引擎状态 | 可用能力 |
| --- | --- |
| pylsp · Jedi · Ruff | 复用本地语言服务器，提供语义、检查和格式化。 |
| Jedi · Ruff | 语言服务器缺失或连接失败，单次启动隔离的 Jedi 进程。首次响应和重复查询可能较慢。 |
| Python · AST | 只提供当前文档的关键字与标识符候选、基础语法错误。语义导航和重命名不可用。 |

Ruff 可以独立缺失。此时语义功能仍由可用引擎提供，检查退至 Python 语法分析，格式化会给出明确错误。请检查 ArmStudio 自身的开发工具安装和当前语言服务状态。项目环境中另装 Ruff 不会替换编辑器使用的可执行文件。

## 无界面复验

在 ArmStudio 源码目录执行。第一条需要完整安装，第二条禁用第三方包验证最小功能。两条命令都只使用临时生成的示例工程。

```powershell
.\.venv\Scripts\python.exe -B -X utf8 checks\python_language.py
.\.venv\Scripts\python.exe -I -B -S -X utf8 checks\python_language.py --stdlib-only
```

测试覆盖真实 LSP 会话、重复补全、带表情的行、中文文件名和标识符、三文件改名、CRLF 保留、关闭草稿后的磁盘回退、同名本地模块优先、未执行顶层代码、检查和格式化、子进程退出及临时目录清理。两条命令均会验证预览后目录边界改变时能否拒绝写入和撤销，Windows 还会检查真实隐藏属性。

## 开发接口

`studio.pytools.language.LanguageService` 不依赖 Qt。每个工程由一个后台线程串行调用。行从 1 开始，列从 0 开始，按 Python 字符索引计数。界面使用 UTF-16 时应在调用边界换算位置。切换工程或解释器时关闭旧实例，再创建新实例。

```python
from studio.pytools.language import LanguageService

def inspect_call(root, current_text):
    main = root / "scripts" / "main.py"
    with LanguageService(root) as service:
        service.sync({main: current_text})
        return {
            "hover": service.hover(main, 3, 13),
            "definition": service.definition(main, 3, 13),
            "references": service.references(main, 3, 13),
            "diagnostics": service.diagnostics(main),
            "engine": service.status,
        }
```

每次 `sync` 都传全部活动文档的绝对路径和当前全文。`complete` 返回 `name` 和 `detail`，插入时替换完整标识符前缀。`format` 返回一份新文本。`rename` 返回绝对路径到原文、新文二元组的映射。三者均不写入原文件。手动管理生命周期时要在退出路径调用 `close()`，重复调用安全。
