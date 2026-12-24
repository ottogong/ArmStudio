"""记录来源和单位。保留既有事件字段与各记录格式，缺少元数据的旧行仍可读取。"""
from datetime import datetime, timezone
import json
from pathlib import Path

from . import __version__


def metadata(source, *, project=None, device=None, clock="simulation_s", units=None):
    info = getattr(project, "data", {}) or {}
    return dict(schema="armstudio.record/1", software=__version__, source=source,
                utc=datetime.now(timezone.utc).isoformat(), clock=clock,
                units=units if units is not None else {"hinge":"rad", "slide":"m", "time":"s"},
                project={k:info[k] for k in ("name", "version", "physics_source") if k in info},
                device=device or {})


def events(path):
    """迭代 JSONL，保持历史记录原样。只对行格式负责。"""
    with Path(path).open(encoding="utf-8-sig") as stream:
        for index, line in enumerate(stream, 1):
            if line.strip():
                try:
                    event = json.loads(line)
                    if not isinstance(event, dict):
                        raise ValueError
                except ValueError as exc:
                    raise ValueError(f"记录第 {index} 行无效") from exc
                yield event


def write_event(stream, clock, kind, **fields):
    stream.write(json.dumps(dict(t=round(clock, 8), event=kind, **fields),
                            ensure_ascii=False, allow_nan=False) + "\n")
    stream.flush()
