"""Isolated Open CASCADE worker. Machine-readable results go to a JSON file, not OCCT stdout."""
import argparse
import json
from pathlib import Path
import sys

from .project import atomic_write


def main(argv=None):
    parser = argparse.ArgumentParser(description="读取 STEP 装配出现项，或生成按 CAD 世界毫米放置的分件 STL")
    parser.add_argument("action", choices=["scan", "tessellate"])
    parser.add_argument("input", type=Path)
    parser.add_argument("result", type=Path)
    parser.add_argument("--request", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    source, result = args.input.resolve(), args.result.resolve()
    if (result.suffix.lower() != ".json" or result == source
            or args.request and args.request.resolve() == result):
        parser.error("结果需要独立的 .json 文件，不能指向源文件或请求")
    try:
        from .step_geometry import StepAssembly
        if args.action == "scan":
            payload = StepAssembly(source).manifest
        else:
            if not args.request or not args.out:
                raise ValueError("选件转换需要 --request 请求和 --out 空目录")
            request = json.loads(args.request.read_text(encoding="utf-8-sig"))
            if not isinstance(request, dict) or not isinstance(request.get("sha256"), str):
                raise ValueError("请求须包含扫描结果的 sha256 和出现项 ids")
            scene = StepAssembly(source, request["sha256"])
            payload = scene.tessellate(request.get("ids"), args.out,
                                       request.get("linear_mm", .15), request.get("angular_rad", .35))
    except ImportError as exc:
        payload = dict(ok=False, error=f"STEP 后端加载失败，请核对运行时的 Open CASCADE 依赖。{exc}")
    except Exception as exc:
        payload = dict(ok=False, error=f"{exc}" or type(exc).__name__)
    try:
        atomic_write(result, json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8"))
    except OSError as exc:
        print(f"无法写入 STEP 结果文件：{exc}", file=sys.stderr)
        return 2
    return 0 if payload["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
