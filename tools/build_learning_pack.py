"""将 B125 编程实验、两段实录与回放导出器组合成独立的 Windows 资料包。"""
import argparse
from hashlib import file_digest, sha256
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


ROOT = Path(__file__).resolve().parents[1]
LAB = "B125 双沙盒反馈轨迹复演"
MOVIES = ("在工作台写第一段Python", "双沙盒同帧回放")
TOOL_FILES = ("导出双沙盒影片.cmd", "launch_paired_movie.ps1", "paired_movie_picker.py", "render_paired_demo.py")


def checksum(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def build(release_dir, commit, output):
    checks = release_dir / ("正式验收-" + commit[:7])
    labs = release_dir / "实验"
    runtime = json.loads((checks / "portable-runtime.json").read_bytes())
    if not runtime["git_commit"].startswith(commit):
        raise ValueError("验收记录与所选应用版本不符")
    project = json.loads((labs / (LAB + " · 验收.json")).read_bytes())
    archive = labs / project["archive"]
    if project["release_git"] != runtime["git_commit"] or checksum(archive) != project["archive_sha256"]:
        raise ValueError("B125 实验包与验收记录不符")
    files = {"使用说明.md": ROOT / "examples/paired_lab/配套资料使用说明.md", archive.name: archive}
    for name in MOVIES:
        movie = checks / (name + ".mp4")
        record = json.loads((checks / (name + ".json")).read_bytes())
        if checksum(movie) != record["mp4_sha256"]:
            raise ValueError(f"视频与逐帧解码验收记录不符：{movie.name}")
        files[movie.name] = movie
    for name in TOOL_FILES:
        source = ROOT / "tools" / name
        if checksum(source) != checksum(labs / "回放导出" / name):
            raise ValueError(f"本机导出工具与资料包来源不一致：{name}")
        files["回放导出/" + name] = source
    guide = ROOT / "docs/双沙盒记录导出影片.md"
    if checksum(guide) != checksum(labs / "回放导出/使用说明.md"):
        raise ValueError("本机导出说明与源文档不一致")
    files["回放导出/使用说明.md"] = guide

    manifest = {"application_commit": runtime["git_commit"], "application_zip_sha256": runtime["sha256"],
                "files": {name: {"bytes": path.stat().st_size, "sha256": checksum(path)}
                          for name, path in sorted(files.items())}}
    output = output.resolve()
    if output.exists():
        raise FileExistsError(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=output.parent, delete=False, suffix=".tmp") as handle:
        temp = Path(handle.name)
    try:
        with ZipFile(temp, "w") as package:
            for name in sorted([*files, "资料清单.json"]):
                if name in files:
                    data = files[name].read_bytes()
                else:
                    data = (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode("utf8")
                info = ZipInfo("ArmStudio/实验/" + name, (2020, 1, 1, 0, 0, 0))
                info.create_system = 0
                package.writestr(info, data, compress_type=ZIP_DEFLATED, compresslevel=6)
        with ZipFile(temp) as package:
            for name, expected in manifest["files"].items():
                actual = package.read("ArmStudio/实验/" + name)
                if len(actual) != expected["bytes"] or sha256(actual).hexdigest() != expected["sha256"]:
                    raise ValueError(f"资料包回读不一致：{name}")
        temp.rename(output)
    finally:
        temp.unlink(missing_ok=True)
    digest = checksum(output)
    output.with_suffix(".zip.sha256").write_text(digest + "  " + output.name + "\n", encoding="utf8")
    return {"file": output.name, "sha256": digest, "bytes": output.stat().st_size,
            "members": len(files) + 1, "application_commit": runtime["git_commit"]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("release_dir", type=Path)
    parser.add_argument("commit", help="主程序提交的短或完整 SHA")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(json.dumps(build(args.release_dir, args.commit, args.output), ensure_ascii=False, indent=2))
