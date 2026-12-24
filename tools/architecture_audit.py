"""只读统计 studio 的内部导入图。统计包含延迟导入，不能把环直接当作运行故障。"""
import ast
from collections import Counter
import json
from pathlib import Path
import re
import sys


def audit(root):
    files = {".".join(p.relative_to(root).with_suffix("").parts).removesuffix(".__init__"): p
             for p in (root / "studio").rglob("*.py")}
    graph = {key: set() for key in files}
    counts = {}
    for name, path in files.items():
        src = path.read_text(encoding="utf-8-sig")
        package = name.split(".")
        if path.stem != "__init__":
            package.pop()
        tree = ast.parse(src)
        row = Counter(lines=len(src.splitlines()))
        for part in ast.walk(tree):
            imports = []
            if isinstance(part, ast.Import):
                imports = [alias.name for alias in part.names]
            if isinstance(part, ast.ImportFrom):
                base = package[:len(package)+1-part.level] if part.level else []
                prefix = ".".join(base + ([part.module] if part.module else []))
                imports = [prefix]+[prefix+"."+alias.name for alias in part.names]
            graph[name].update(x for x in imports if x in files and x != name and x != "studio")
            if any(x.startswith("PySide6") for x in imports):
                row["qt"] = 1
            if isinstance(part, ast.Constant) and isinstance(part.value, str):
                row["han"] += bool(re.search(r"[\u4e00-\u9fff]", part.value))
                row["colors"] += bool(re.search(r"#[0-9a-fA-F]{6}", part.value))
            if isinstance(part, ast.Call):
                key = getattr(part.func, "attr", getattr(part.func, "id", ""))
                if key in ("Thread", "ThreadPoolExecutor", "ProcessPoolExecutor", "Process", "QProcess", "Popen"):
                    row["jobs"] += 1
        counts[name] = row

    def reach(start):
        seen, queue = set(), [start]
        while queue:
            key = queue.pop()
            if key not in seen:
                queue.extend(graph[key])
                seen.add(key)
        return seen

    links = {k: reach(k) for k in files}
    rings = {tuple(sorted(b for b in links[a] if a in links[b])) for a in files}
    totals = Counter()
    for row in counts.values():
        totals.update(row)
    return dict(files=len(files), edges=sum(map(len, graph.values())), **totals,
                cycles=sorted((x for x in rings if len(x)>1), key=lambda x: (-len(x), x)),
                largest=sorted(((v["lines"], k) for k,v in counts.items()), reverse=True)[:12],
                modules={k: dict(counts[k], imports=sorted(graph[k])) for k in sorted(graph)})


if __name__ == "__main__":
    result = audit(Path(sys.argv[1] if len(sys.argv)>1 else "."))
    if len(sys.argv)>2:
        Path(sys.argv[2]).write_text(json.dumps(result, indent=2), encoding="utf8")
    result.pop("modules")
    print(json.dumps(result))
