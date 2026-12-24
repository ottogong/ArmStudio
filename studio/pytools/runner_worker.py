"""Standalone worker loaded by the selected CPython. Only standard library imports."""
import json
import os
from pathlib import Path
import subprocess
import sys
import traceback


def packages():
    from importlib.metadata import distributions
    items = [(item.metadata.get("Name"), item.version) for item in distributions()]
    return sorted([[k, v or ""] for k, v in items if k], key=lambda row: row[0].lower())


def pip_action(request):
    import sysconfig
    expected = Path(request["managed"])
    if (Path(sys.prefix).resolve() != expected or sys.base_prefix == sys.prefix
            or any(expected not in Path(sysconfig.get_path(key)).resolve().parents
                   for key in ("purelib", "platlib", "scripts"))):
        raise PermissionError("pip requires the selected project-managed virtual environment")
    action = request["action"]
    package = request["package"]
    command = [sys.executable, "-I", "-B", "-m", "pip", "--isolated", "--require-virtualenv",
               "--disable-pip-version-check", "--no-cache-dir", "--no-input", action]
    if action == "uninstall":
        command += ["--yes"]
    elif package.lower().endswith(".whl"):
        command += ["--no-index", "--no-deps"]
    subprocess.run(command + [package], check=True, stdin=subprocess.DEVNULL,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def run_tests(request):
    import unittest

    class ProjectLoader(unittest.TestLoader):
        def _find_test_path(self, full_path, pattern):
            path = Path(full_path)
            if path.resolve() != path or path.name in ("venv", "env", "node_modules", "__pycache__"):
                return None, False
            return super()._find_test_path(full_path, pattern)

    def flatten(suite):
        for test in suite:
            if isinstance(test, unittest.TestSuite):
                yield from flatten(test)
            else:
                yield test

    start = Path(request["directory"])
    root = Path(request["root"])
    sys.path.insert(0, str(root))
    loader = ProjectLoader()
    suite = loader.discover(str(start), top_level_dir=str(root if (start/"__init__.py").is_file() else start))
    if loader.errors:
        raise ImportError("\n".join(loader.errors))
    tests = list(flatten(suite))
    selected = request.get("test")
    if selected is not None:
        tests = [test for test in tests if test.id() == selected]
        if len(tests) != 1:
            raise ValueError("Test changed or is ambiguous. Discover tests again.")
        suite = unittest.TestSuite(tests)
    rows = [[test.id(), "pending"] for test in tests]
    if request["action"] == "discover":
        return dict(tests=rows)
    status = {test.id(): "pending" for test in tests}

    class Outcome(unittest.TextTestResult):
        def addSuccess(self, test):
            status[test.id()] = "pass"
            super().addSuccess(test)

    result = unittest.TextTestRunner(verbosity=2, resultclass=Outcome).run(suite)
    for key, items in (("skip", result.skipped), ("expected", result.expectedFailures),
                       ("fail", result.failures), ("error", result.errors)):
        for test, _ in items:
            owner = getattr(test, "test_case", test)
            status[owner.id()] = key
    for test in result.unexpectedSuccesses:
        status[test.id()] = "unexpected"
    return dict(tests=list(status.items()), success=result.wasSuccessful(), count=result.testsRun)


def run_script(request):
    import runpy
    import cProfile
    import pstats
    script = Path(request["script"])
    sys.path[:0] = [str(script.parent), request["root"]]
    sys.argv = [str(script)]
    profiler = cProfile.Profile() if request["action"] == "profile" else None
    try:
        if profiler:
            profiler.enable()
        runpy.run_path(str(script), run_name="__main__")
    except SystemExit as exc:
        if exc.code not in (0, None):
            raise
    finally:
        if profiler:
            profiler.disable()
    if profiler is None:
        return {}
    stats = pstats.Stats(profiler)
    rows = [[name, filename, line, calls, primitive, own*1000., total*1000.]
            for (filename, line, name), (primitive, calls, own, total, _) in stats.stats.items()]
    rows.sort(key=lambda row: row[-1], reverse=True)
    return dict(functions=rows[:5000], total_functions=len(rows), seconds=stats.total_tt)


def perform(request):
    action = request["action"]
    if action == "create":
        import venv
        venv.EnvBuilder(with_pip=True).create(request["directory"])
        return {}
    if action in ("probe", "packages", "install", "uninstall"):
        if action in ("install", "uninstall"):
            pip_action(request)
        return dict(version=sys.version.split()[0], packages=packages())
    if action in ("discover", "test"):
        return run_tests(request)
    if action in ("profile", "run"):
        return run_script(request)
    raise ValueError("Unknown task")


def main():
    scratch = Path(sys.argv[1])
    (scratch/"pid.tmp").write_text(str(os.getpid()), encoding="ascii")
    (scratch/"pid.tmp").replace(scratch/"pid")
    if sys.stdin.buffer.read(1) != b"1":
        return
    try:
        request = json.loads((scratch/"input.json").read_text(encoding="utf8"))
        result = perform(request)
        result.setdefault("success", True)
    except BaseException as exc:
        traceback.print_exc()
        result = dict(success=False, error=(str(exc) or type(exc).__name__)[:2048])
    (scratch/"output.json").write_text(json.dumps(result, ensure_ascii=True, allow_nan=False), encoding="ascii")


if __name__ == "__main__":
    main()
