"""Compare locale keys and named fields, inventory legacy UI strings without importing Qt."""
import argparse
import ast
import json
from pathlib import Path
import re
from string import Formatter

STUDIO = Path(__file__).resolve().parents[1] / "studio"
FIXED = {"QLabel", "QPushButton", "QCheckBox", "QRadioButton", "QGroupBox", "QAction",
         "addMenu", "addAction", "setText", "setTitle", "setWindowTitle", "setPlaceholderText",
         "setToolTip", "setAccessibleName"}


def fields(value):
    return sorted(field for _, field, _, _ in Formatter().parse(value) if field is not None)


def load(path):
    def unique(rows):
        result = {}
        for key, value in rows:
            if key in result or not isinstance(value, str) or not value.strip():
                raise ValueError(f"{path.name} invalid or duplicate key {key}")
            result[key] = value
        return result
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)


def audit():
    folder = STUDIO / "locales"
    source = load(folder/"zh.json")
    issues, backlog = [], []
    for path in sorted(set(folder.glob("*.json")) | {folder/"en.json"}):
        other = load(path)
        for key in sorted(set(source) | set(other)):
            if key not in source or key not in other or fields(source[key]) != fields(other[key]):
                issues.append(f"{path.name} missing key or inconsistent parameters {key}")
    known = set(source.values())
    for file in sorted(STUDIO.rglob("*.py")):
        module = ast.parse(file.read_text(encoding="utf-8-sig"))
        for node in ast.walk(module):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            first = node.args[0]
            name = getattr(node.func, "attr", getattr(node.func, "id", ""))
            if not isinstance(first, ast.Constant) or not isinstance(first.value, str):
                continue
            value = first.value
            location = f"{file.relative_to(STUDIO)}:{node.lineno}"
            if name in FIXED and re.search(r"[\u4e00-\u9fff]", value) and value not in known:
                backlog.append(f"{location} {value[:64]}")
            if name in {"ui_text", "tr"} and "." in value and not value.endswith(".") and value not in source:
                issues.append(f"{location} unknown resource {value}")
    return len(source), issues, backlog


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--all", action="store_true", help="print all literal candidates")
    parser.add_argument("--strict", action="store_true", help="fail on legacy candidates as well")
    args = parser.parse_args()
    count, issues, backlog = audit()
    for line in issues + (backlog if args.all else backlog[:10]):
        print(line)
    print(f"{count} locale keys, {len(issues)} errors, {len(backlog)} untranslated literal candidates")
    raise SystemExit(int(bool(issues or args.strict and backlog)))
