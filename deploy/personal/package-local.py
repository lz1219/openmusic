"""打包在本机构建的 OpenMusic 前端和当前分支的运行端源码。"""

import argparse
import json
import re
import subprocess
import tarfile
from pathlib import Path


def add_folder(archive: tarfile.TarFile, path: Path, target: str) -> None:
    for file in sorted(path.rglob("*")):
        if file.is_file():
            archive.add(file, f"{target}/{file.relative_to(path).as_posix()}", recursive=False)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="OpenMusic 源码检出目录")
    parser.add_argument("output", type=Path, help="输出 tar.gz 路径")
    args = parser.parse_args()
    source = args.source.resolve(strict=True)
    dist = source / "client/dist"
    index = (dist / "index.html").read_text(encoding="utf-8")
    referenced = re.findall(r'[/"]assets/([^"?#]+\.(?:js|css))', index)
    if not referenced or any(not (dist / "assets" / name).is_file() for name in referenced):
        parser.error("前端产物不完整，请先在源码目录运行 npm run build:check")

    tracked = subprocess.check_output(
        ["git", "ls-files", "-z", "--", "server", "deploy/updater"],
        cwd=source,
    ).decode("utf-8").split("\0")
    version = json.loads((dist / "version.json").read_text(encoding="utf-8"))
    release = json.loads((source / "release-notes.json").read_text(encoding="utf-8"))
    build_id = version["buildId"]
    if version.get("notes") != release.get("notes") or not any(
        build_id.encode("utf-8") in chunk.read_bytes()
        for chunk in (dist / "assets").glob("*.js")
    ):
        parser.error("前端脚本与版本说明不一致，请重新运行 npm run build:check")
    context_files = Path(__file__).resolve().parent
    with tarfile.open(args.output, "w:gz", compresslevel=3) as archive:
        archive.add(context_files / "runtime.Dockerfile", "Dockerfile", recursive=False)
        archive.add(source / "deploy/docker-entrypoint.sh", "docker-entrypoint.sh", recursive=False)
        for name in sorted(filter(None, tracked)):
            file = source / name
            if file.suffix not in {".js", ".mjs", ".cjs", ".json"} or file.name.endswith(".test.js") or file.name == "testFakeRedis.js":
                continue
            target = name.removeprefix("deploy/")
            archive.add(file, target, recursive=False)
        add_folder(archive, dist, "client/dist")
        add_folder(archive, source / "static", "static")
    print(f"{args.output}  {args.output.stat().st_size:,} 字节  {build_id}")


if __name__ == "__main__":
    main()
