"""Isolated one-request Jedi fallback. Started by LanguageService with Python -I."""

import json
import sys
from pathlib import Path


def answer(request):
    import jedi

    jedi.settings.auto_import_modules = []
    path = Path(request["path"])
    project = jedi.Project(
        request["root"],
        load_unsafe_extensions=False,
        smart_sys_path=False,
        sys_path=[str(path.parent), *request["extra"], *sys.path],
    )
    script = jedi.Script(path=path, project=project)
    point = dict(line=request["line"], column=request["col"])
    action = request["action"]
    if action == "completion":
        return dict(
            items=[dict(insertText=item.name, label=item.description) for item in script.complete(**point)]
        )
    if action == "hover":
        definitions = script.infer(**point) or script.goto(**point, follow_imports=True)
        if definitions:
            item = definitions[0]
            return dict(contents=item.docstring() or item.description)
        return {}
    if action == "rename":
        plan = script.rename(**point, new_name=request["new_name"])
        if plan.get_renames():
            return None
        changes = []
        for file, edit in plan.get_changed_files().items():
            edits = [dict(newText=edit.get_new_code(), range=dict(start=dict(line=0, character=0)))]
            changes.append(dict(textDocument=dict(uri=Path(file).as_uri()), edits=edits))
        return dict(documentChanges=changes)
    locations = (
        script.goto(**point, follow_imports=True)
        if action == "definition"
        else script.get_references(**point)
    )
    return [
        dict(
            uri=Path(item.module_path).as_uri(),
            range=dict(start=dict(line=item.line - 1, character=item.column)),
        )
        for item in locations
        if item.module_path is not None and item.line is not None and item.column is not None
    ]


if __name__ == "__main__":
    request = json.loads(sys.stdin.buffer.read())
    print(json.dumps(answer(request), ensure_ascii=False))
