"""Offline Python tooling verification. Only synthetic documents are analyzed."""

import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from studio.pytools.language import LanguageService


def rejected(call):
    try:
        call()
    except ValueError:
        return
    raise AssertionError("expected a validation error")


def save(path, source):
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_bytes(source.encode("utf8"))
    return path


def project_boundaries(base):
    """A previously valid preview must stop being writable if an ancestor changes."""
    from studio.pytools import refactor

    root = base / "boundaries"
    before, after = "speed = 1\n", "travel = 1\n"
    primary = save(root / "scripts" / "main.py", before)
    nested = save(root / "scripts" / "sub" / "model.py", before)
    ignored = save(root / "scripts" / ".private" / "secret.py", before)
    registered = save(root / "assets" / "helpers.py", before)
    archive = save(root / "scripts" / "RECORDINGS" / "copy.py", before)
    save(root / "project.json", json.dumps({
        "scripts": [p.relative_to(root).as_posix() for p in (nested, ignored, registered, archive)]
    }))
    allowed = {primary, nested, registered}
    edits = {p: (before, after) for p in allowed}
    for name in ("__debug__", "__ｄｅｂｕｇ__"):
        candidate = {primary: (before, before.replace("speed", name))}
        rejected(lambda: refactor.prepare(root, candidate, "speed", name))
    changes, _ = refactor.prepare(root, edits, "speed", "travel")
    assert {c.path for c in changes} == allowed
    with LanguageService(root) as svc:
        svc.sync({})
        assert set(svc.workspace.paths) == allowed

        def blocked(path):
            assert not svc.workspace.editable(path)
            svc.sync({})
            assert path not in svc.workspace.paths
            # Explicit buffers remain inspectable, isolated from the project mirror.
            svc.sync({path: before})
            assert not svc.workspace.paths[path].is_relative_to(svc.workspace.mirror)
            assert not svc.workspace.editable(path)
            rejected(lambda: refactor.prepare(root, edits, "speed", "travel"))
            rejected(lambda: refactor.apply(root, changes))
            rejected(lambda: refactor.apply(root, tuple(c.reverse() for c in changes)))
            assert all(p.read_bytes() == before.encode() for p in allowed)

        for path, name in ((nested, "project.json"), (nested, "EXPERIMENT.JSON"), (registered, "pyvenv.cfg")):
            marker = save(path.parent / name, "{}")
            blocked(path)
            marker.unlink()
            assert not svc.workspace.editable(path)  # A previously excluded buffer must be resynced.
            svc.sync({})
            assert svc.workspace.editable(path)

        if os.name == "nt":
            import ctypes
            import stat

            def hidden(path, flag):
                setter = ctypes.windll.kernel32.SetFileAttributesW
                setter.argtypes = (ctypes.c_wchar_p, ctypes.c_uint32)
                setter.restype = ctypes.c_int
                assert setter(str(path), stat.FILE_ATTRIBUTE_HIDDEN if flag else stat.FILE_ATTRIBUTE_NORMAL)

            for path, parent in ((nested, nested.parent), (registered, registered), (nested, root / "scripts")):
                hidden(parent, True)
                try:
                    blocked(path)
                finally:
                    hidden(parent, False)
                svc.sync({})
                assert set(svc.workspace.paths) == allowed
    assert "PySide6" not in sys.modules
    print("hidden files, source roots, nested projects and preview/write/undo boundaries OK")


def fixture(base):
    root = base / "工程 #2"
    scripts = root / "scripts"
    save(
        root / "project.json",
        json.dumps(
            dict(scripts=["scripts/main.py", "startup.py", "../outside.py", "scripts/nested/private.py"])
        ),
    )
    save(root / "startup.py", "count = 0")
    save(base / "outside.py", "ignored = True")
    marker = base / "should-not-exist"
    forbidden = f"import pathlib; pathlib.Path({str(marker)!r}).touch()\n"
    for folder in ("history", "runs", "checkpoints", ".venv", "experiments", "snapshots"):
        save(scripts / folder / "stale.py", forbidden)
    save(scripts / "nested" / "project.json", "{}")
    save(scripts / "nested" / "private.py", forbidden)
    save(scripts / "sitecustomize.py", forbidden)
    save(scripts / "json.py", forbidden)
    save(scripts / "pylsp.py", forbidden)
    save(root / "pyproject.toml", "this is malformed\n")
    save(base / "private" / "hidden.py", forbidden)
    try:
        (scripts / "alias").symlink_to(base / "private", target_is_directory=True)
        (scripts / "linked.py").symlink_to(base / "outside.py")
    except OSError:
        pass  # Windows may not grant users permission to create symlinks.
    env = root / ".venv"
    interpreter = save(env / ("Scripts/python.exe" if os.name == "nt" else "bin/python"), forbidden)
    site = env / "Lib/site-packages"
    save(site / "sitecustomize.py", forbidden)
    save(site / "custom.pth", forbidden)
    save(site / "axis.py", forbidden + "def unrelated(): pass\n")
    save(site / "static_tools.py", forbidden + "def special_speed(): pass\n")
    helper = save(scripts / "axis.py", forbidden + "def old_speed(): pass\n")
    main = save(scripts / "main.py", "raise RuntimeError('never run')\n")
    other = save(scripts / "other.py", "from axis import motion\r\nmotion(4)\r\n")
    return root, interpreter, marker, helper, main, other, forbidden


def real_service(base):
    root, interpreter, marker, helper, main, other, forbidden = fixture(base)
    body = forbidden + 'def motion(alpha: float) -> float:\n    """移动关节"""\n    return alpha*2\n'
    program = 'from axis import motion\nprint("🤖", motion(12))\n# motion\nmot\n'
    original = {file: file.read_bytes() for file in (main, helper, other)}
    with LanguageService(root, interpreter) as svc:
        mirror = svc.workspace.mirror
        svc.sync({helper: body, main: program})
        assert svc._server is None
        assert {p.name for p in svc.workspace.paths} == {
            "axis.py",
            "main.py",
            "other.py",
            "startup.py",
            "sitecustomize.py",
            "pylsp.py",
            "json.py",
        }
        diagnostics = svc.diagnostics(main)
        assert any(d["line"] == 4 and d["column"] == 0 and d["code"] == "F821" for d in diagnostics)
        assert svc._server is None
        result = svc.complete(main, 4, 3)
        assert "motion" in {v["name"] for v in result} and svc.complete(main, 4, 3) == result
        assert svc.status.startswith("pylsp") and "Ruff" in svc.status, svc.status
        server = svc._server
        assert server and server.proc.poll() is None
        definition = svc.definition(main, 2, 14)
        assert definition == [dict(path=helper, line=2, column=4)], definition
        references = svc.references(main, 2, 14)
        assert len(references) == 5 and {r["path"] for r in references} == {main, helper, other}, references
        assert dict(path=main, line=2, column=11) in references
        hover = svc.hover(main, 2, 14)
        assert "移动关节" in hover and "float" in hover, hover
        edits = svc.rename(main, 2, 14, "travel")
        assert set(edits) == {main, helper, other}, edits
        assert edits[main] == (program, program.replace("motion", "travel", 2))
        assert edits[helper] == (body, body.replace("motion", "travel"))
        assert edits[other][1] == "from axis import travel\r\ntravel(4)\r\n"
        rejected(lambda: svc.rename(main, 2, 14, "class"))
        rejected(lambda: svc.rename(main, 2, 14, "__debug__"))
        rejected(lambda: svc.rename(main, 1, 7, "new_module"))
        rejected(lambda: svc.rename(main, 2, 3, "new_builtin"))
        rejected(lambda: svc.rename(main, 4, 1, "unresolved"))
        rejected(lambda: svc.complete(main, 1, 800))
        assert svc._server is server and server.proc.poll() is None

        # Unsaved edits appear immediately. Closing the editor restores disk content.
        inspect = "import axis\naxis."

        def field():
            return {r["name"] for r in svc.complete(main, 2, 5)}

        svc.sync({helper: body, main: inspect})
        assert "motion" in field()
        svc.sync({helper: body.replace("motion", "rotate"), main: inspect})
        names = field()
        assert "rotate" in names and "motion" not in names, names
        svc.sync({main: inspect})
        assert "old_speed" in field()
        svc.sync({main: "import static_tools\nstatic_tools.spe"})
        names = svc.complete(main, 2, 16)
        assert "special_speed" in {r["name"] for r in names}, names
        external = base / "outside.py"
        svc.sync({external: "outside = 1\n"})
        rejected(lambda: svc.rename(external, 1, 2, "changed"))

        scratch = main.with_name("__armstudio_scratch_2.py")
        code = '速度= 1\nprint("🤖", missing)\narm.reset()\nrobot.reset()\n'
        svc.sync({scratch: code})
        messages = svc.diagnostics(scratch)
        assert len(messages) == 1 and messages[0]["code"] == "F821" and messages[0]["column"] == 11, (
            messages
        )
        assert svc.format(scratch).startswith("速度 = 1\n")
        assert svc.rename(scratch, 1, 1, "角度")[scratch][1] == code.replace("速度", "角度")
        localized = main.with_name("脚本 符号 #.py")
        module = main.with_name("模块.py")
        localized_source = 'from 模块 import 速度\nprint("🤖", 速度)\n'
        svc.sync({localized: localized_source, module: "速度 = 1\n"})
        edits = svc.rename(localized, 2, 12, "绝对速度")
        assert edits[localized][1] == localized_source.replace("速度", "绝对速度")
        assert edits[module] == ("速度 = 1\n", "绝对速度 = 1\n")
        svc.sync({scratch: "if :\n"})
        assert svc.diagnostics(scratch)
        rejected(lambda: svc.format(scratch))
        assert not scratch.exists()
        assert svc._server is server
        assert not marker.exists() and all(file.read_bytes() == raw for file, raw in original.items())
        assert "PySide6" not in sys.modules
    svc.close()
    assert not mirror.parent.exists() and server.proc.poll() is not None and not server.reader.is_alive()
    print(
        "pylsp stdio, Unicode, overlays, type hints, references, 3-file rename, static environment, Ruff and cleanup OK"
    )

    with LanguageService(root) as svc:
        svc.sync({helper: body, main: program})
        svc._pylsp = False
        assert svc.definition(main, 2, 14) == definition and "Jedi" in svc.status
        assert set(svc.rename(main, 2, 14, "travel")) == {main, helper, other}
        assert svc._server is None
    assert not marker.exists()
    print("isolated Jedi fallback OK")


def minimal_service(base):
    main = base / "scripts" / "main.py"
    with LanguageService(base) as svc:
        svc._pylsp = svc._jedi = False
        svc._ruff = None
        svc.sync({main: "motor = 1\nmot\n"})
        assert "motor" in {item["name"] for item in svc.complete(main, 2, 3)}
        assert svc.definition(main, 2, 3) == [] and svc.hover(main, 1, 0) == ""
        rejected(lambda: svc.rename(main, 1, 1, "axis"))
        svc.sync({main: "def bad(:\n"})
        assert svc.diagnostics(main)[0]["code"] == "SyntaxError"
        rejected(lambda: svc.format(main))
        assert svc._server is None
    print("stdlib syntax and keyword fallback OK")


if __name__ == "__main__":
    with TemporaryDirectory(prefix="armstudio-check-") as directory:
        base = Path(directory).resolve()
        project_boundaries(base)
        minimal_service(base)
        if "--stdlib-only" not in sys.argv:
            real_service(base)
