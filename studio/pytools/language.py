"""Static local Python tooling. The caller serializes requests on its worker thread."""

import ast
import importlib.util
import io
import json
import keyword
import os
import re
import subprocess
import sys
import tokenize
from pathlib import Path

from .language_rpc import PYTHON, Server, oneshot, uri_path
from .language_workspace import Overlay
from .refactor import valid_name


def _ruff_command():
    name = "ruff.exe" if os.name == "nt" else "ruff"
    folder = "Scripts" if os.name == "nt" else "bin"
    for path in (Path(sys.executable).with_name(name), Path(sys.prefix) / folder / name):
        if path.is_file():
            return str(path)
    return None


def _tokens(source):
    try:
        return list(tokenize.generate_tokens(io.StringIO(source).readline))
    except (tokenize.TokenError, SyntaxError) as exc:
        raise ValueError("请先修复脚本语法错误，再尝试重命名") from exc


def _verify_edit(before, after, original, replacement):
    # Verify each replacement in the original text. No whitespace, comments,
    # strings or unrelated edits may be smuggled into a whole-file LSP edit.
    tokens, changed = _tokens(before), _tokens(after)
    lines = before.split("\n")
    if len(tokens) != len(changed):
        return False
    for old, new in reversed(list(zip(tokens, changed))):
        if old.type == new.type and old.string == new.string:
            continue
        if not (
            old.type == new.type == tokenize.NAME and old.string == original and new.string == replacement
        ):
            return False
        index, begin = old.start
        line = lines[index - 1]
        lines[index - 1] = line[:begin] + replacement + line[old.end[1] :]
    return "\n".join(lines) == after


def _syntax(source):
    try:
        ast.parse(source)
    except SyntaxError as exc:
        return [
            dict(
                line=exc.lineno or 1,
                column=max(0, (exc.offset or 1) - 1),
                code="SyntaxError",
                message=exc.msg,
            )
        ]
    return []


def _basic_completion(source, prefix):
    names = set(keyword.kwlist)
    try:
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            if token.type == tokenize.NAME:
                names.add(token.string)
    except (tokenize.TokenError, SyntaxError):
        pass
    return dict(
        items=[
            dict(label=name, detail="Python")
            for name in sorted(names)
            if name.startswith(prefix) and name != prefix
        ]
    )


class LanguageService:
    """One project, one private mirror, at most one persistent pylsp process."""

    def __init__(self, root, interpreter=None):
        self.workspace = Overlay(root, interpreter)
        self._pylsp = importlib.util.find_spec("pylsp") is not None
        self._jedi = importlib.util.find_spec("jedi") is not None
        self._ruff = _ruff_command()
        self._server = None
        self._closed = False
        self._synced = False

    @property
    def status(self):
        if self._closed:
            return "Closed"
        semantic = "pylsp · Jedi" if self._pylsp else "Jedi" if self._jedi else "Python"
        return semantic + (" · Ruff" if self._ruff else " · AST")

    def _disable_server(self):
        self._pylsp = False
        if self._server:
            self._server.close(force=True)
            self._server = None

    def sync(self, documents):
        """Replace the full set of open buffers (absolute path -> unsaved text)."""
        if self._closed:
            raise RuntimeError("语言服务已关闭")
        self.workspace.sync(documents)
        self._synced = True
        if self._server:
            try:
                self._server.update(self.workspace.open)
            except (OSError, ValueError):
                self._disable_server()

    def _document(self, path):
        if self._closed:
            raise RuntimeError("语言服务已关闭")
        if not self._synced:
            self.sync({})
        path = self.workspace.path(path)
        if path not in self.workspace.documents:
            raise ValueError("文件不在当前工程脚本或已打开的 Python 文档中")
        return path, self.workspace.documents[path]

    def _request(self, action, path, line, col, new_name=None):
        path, source = self._document(path)
        lines = source.split("\n")
        if not 1 <= line <= len(lines) or not 0 <= col <= len(lines[line - 1].rstrip("\r")):
            raise ValueError("光标位置超出当前文档")
        ws = self.workspace
        mirror = ws.paths[path]
        params = dict(textDocument=dict(uri=mirror.as_uri()), position=dict(line=line - 1, character=col))
        if action == "references":
            params["context"] = dict(includeDeclaration=True)
        if new_name:
            params["newName"] = new_name
        if self._pylsp:
            try:
                if self._server is None:
                    self._server = Server(ws)
                self._server.update(ws.open | {path})
                return self._server.request("textDocument/" + action, params)
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
                self._disable_server()
        if self._jedi:
            request = dict(
                action=action,
                path=str(mirror),
                root=str(ws.mirror),
                extra=ws.extra,
                line=line,
                col=col,
                new_name=new_name,
            )
            script = str(Path(__file__).with_name("jedi_source.py"))
            try:
                code, output = oneshot([*PYTHON, script], ws.cwd, json.dumps(request))
                if code == 0:
                    return json.loads(output)
            except (OSError, ValueError, subprocess.SubprocessError):
                self._jedi = False
        if action == "completion":
            prefix = re.search(r"\w*$", lines[line - 1][:col]).group()
            return _basic_completion(source, prefix)
        if action == "rename":
            raise ValueError("无法安全生成重命名预览，请检查语法及 Jedi 是否可用")
        return None

    def complete(self, path, line, col):
        data = self._request("completion", path, line, col) or []
        items = data.get("items", []) if isinstance(data, dict) else data
        names = {}
        for item in items:
            label = item.get("label", "")
            name = (item.get("insertText") or label).split("(")[0].rstrip("=")
            if name.isidentifier() and name not in names:
                detail = " · ".join(filter(None, (label if label != name else "", item.get("detail"))))
                names[name] = dict(name=name, detail=detail)
        return list(names.values())

    def hover(self, path, line, col):
        result = self._request("hover", path, line, col) or {}
        contents = result.get("contents", [])
        if not isinstance(contents, list):
            contents = [contents]
        return "\n\n".join(
            item if isinstance(item, str) else item.get("value", "") for item in contents
        ).strip()

    def _locations(self, action, path, line, col):
        data = self._request(action, path, line, col) or []
        if isinstance(data, dict):
            data = [data]
        found = {}
        for entry in data:
            original = self.workspace.names.get(uri_path(entry["uri"]))
            if original is None:
                continue
            point = entry["range"]["start"]
            row, column = point["line"] + 1, point["character"]
            found[original, row, column] = dict(path=original, line=row, column=column)
        return list(found.values())

    def definition(self, path, line, col):
        return self._locations("definition", path, line, col)

    def references(self, path, line, col):
        return self._locations("references", path, line, col)

    def rename(self, path, line, col, new_name):
        """Return a preview only. Disk writes belong to the editor's confirmation step."""
        path, source = self._document(path)
        if not self.workspace.editable(path):
            raise ValueError("仅能重命名当前工程内的脚本符号")
        if not valid_name(new_name):
            raise ValueError("新名称必须是有效的 Python 标识符，不能是关键字")
        token = next(
            (t for t in _tokens(source) if t.type == tokenize.NAME and t.start <= (line, col) <= t.end),
            None,
        )
        if not token or keyword.iskeyword(token.string):
            raise ValueError("请将光标放在变量、类或函数名上")
        if token.string == new_name:
            return {}
        # pylsp's Jedi adapter drops RenameFile operations and can return
        # ordinary edits even for unresolved names or builtins. Require a
        # unique project declaration that is itself included in this edit.
        definitions = self.definition(path, line, col)
        if len(definitions) != 1:
            raise ValueError("仅支持具有唯一工程内定义的符号，不支持内置名称或外部库")
        definition = definitions[0]
        declaration = definition["path"]
        point = definition["line"], definition["column"]
        result = self._request("rename", path, line, col, new_name) or {}
        plan = {}
        for change in result.get("documentChanges", []):
            target = self.workspace.names.get(uri_path(change.get("textDocument", {}).get("uri", "")))
            if not target or not self.workspace.editable(target):
                raise ValueError("重命名涉及工程外或不可编辑的文件，操作已取消")
            edits = change.get("edits", [])
            if target in plan or len(edits) != 1 or edits[0]["range"]["start"] != dict(line=0, character=0):
                raise ValueError("无法验证重命名范围，操作已取消")
            old = self.workspace.documents[target]
            new = edits[0]["newText"]
            if old == new:
                continue
            if not _verify_edit(old, new, token.string, new_name) or _syntax(new):
                raise ValueError("重命名会改变其他内容或产生语法错误，操作已取消")
            plan[target] = old, new
        if path not in plan or declaration not in plan:
            raise ValueError("定义未参与修改，不支持重命名模块、文件或外部符号")
        before, after = plan[declaration]
        if not any(
            a.start == point and a.string == token.string and b.string == new_name
            for a, b in zip(_tokens(before), _tokens(after))
        ):
            raise ValueError("未能验证被重命名的工程内定义")
        return plan

    def _run_ruff(self, action, path, source):
        if self._ruff is None:
            return None
        args = [
            self._ruff,
            action,
            "--isolated",
            "--no-cache",
            "--target-version=py312",
            f"--stdin-filename={path.name}",
        ]
        if action == "check":
            args.extend(
                ["--output-format=json", "--select", "E4,E7,E9,F", "--config", 'builtins=["arm","robot"]']
            )
        try:
            code, output = oneshot([*args, "-"], self.workspace.cwd, source)
            if code == 0 or action == "check" and code == 1:
                return output
        except (OSError, subprocess.SubprocessError, ValueError):
            self._ruff = None
        return None

    def diagnostics(self, path):
        path, source = self._document(path)
        result = self._run_ruff("check", path, source)
        if result is None:
            return _syntax(source)
        return [
            dict(
                line=item["location"]["row"],
                column=item["location"]["column"] - 1,
                message=item["message"],
                code=item["code"] or "SyntaxError",
            )
            for item in json.loads(result)
        ]

    def format(self, path):
        path, source = self._document(path)
        output = self._run_ruff("format", path, source)
        if output is None:
            raise ValueError("无法格式化，请检查 Python 语法和 Ruff 安装")
        return output

    def close(self):
        if not self._closed:
            self._closed = True
            try:
                if self._server:
                    self._server.close()
            finally:
                self._server = None
                self.workspace.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
