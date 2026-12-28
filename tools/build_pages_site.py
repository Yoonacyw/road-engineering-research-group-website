"""生成供 GitHub Pages 发布的纯静态公开站点目录。"""

from __future__ import annotations

import argparse
import re
import shutil
from pathlib import Path
from urllib.parse import unquote, urlsplit


ROOT = Path(__file__).resolve().parents[1]
PUBLIC_HTML = (
    "index.html",
    "about.html",
    "research.html",
    "members.html",
    "publications.html",
    "news.html",
    "join.html",
    "contact.html",
)
PUBLIC_CSS = (
    "style.css",
    "publications.css",
    "news.css",
    "members.css",
    "join.css",
    "contact.css",
    "custom-style.css",
)
PUBLIC_JS = (
    "main.js",
    "publications.js",
    "members.js",
    "contact.js",
)
PUBLIC_DATA = (
    "achievements.json",
    "members.json",
    "news.json",
    "site-style.json",
)
REFERENCE_PATTERN = re.compile(r"(?:href|src)=[\"']([^\"']+)[\"']")


def copy_file(relative: Path, output: Path) -> None:
    source = ROOT / relative
    if not source.is_file():
        raise FileNotFoundError(f"公开站点缺少文件：{relative.as_posix()}")
    destination = output / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)


def copy_tree(name: str, output: Path) -> None:
    source = ROOT / name
    if not source.is_dir():
        raise FileNotFoundError(f"公开站点缺少目录：{name}")
    shutil.copytree(source, output / name)


def validate_references(output: Path) -> None:
    """检查公开 HTML 中指向本站的文件是否完整。"""
    missing: list[str] = []
    for html_name in PUBLIC_HTML:
        page = output / html_name
        source = page.read_text(encoding="utf-8")
        for raw_reference in REFERENCE_PATTERN.findall(source):
            parsed = urlsplit(raw_reference.strip())
            if (
                parsed.scheme
                or parsed.netloc
                or not parsed.path
                or parsed.path.startswith("/")
            ):
                continue
            local_path = (page.parent / unquote(parsed.path)).resolve()
            try:
                local_path.relative_to(output.resolve())
            except ValueError:
                missing.append(f"{html_name} -> {raw_reference}（超出站点目录）")
                continue
            if not local_path.is_file():
                missing.append(f"{html_name} -> {raw_reference}")
    if missing:
        details = "\n".join(f"- {item}" for item in sorted(set(missing)))
        raise FileNotFoundError(f"公开页面存在缺失引用：\n{details}")


def build(output: Path) -> None:
    output = output.resolve()
    project_root = ROOT.resolve()
    try:
        output.relative_to(project_root)
    except ValueError as exc:
        raise ValueError("输出目录必须位于项目目录内") from exc
    if output == project_root:
        raise ValueError("输出目录不能是项目根目录")
    default_output = (project_root / "_site").resolve()
    temporary_root = (project_root / "tmp").resolve()
    if output != default_output and temporary_root not in output.parents:
        raise ValueError("输出目录仅允许使用 _site 或 tmp 下的子目录")
    if output.exists():
        shutil.rmtree(output)
    output.mkdir(parents=True)

    for name in PUBLIC_HTML:
        copy_file(Path(name), output)
    for name in PUBLIC_CSS:
        copy_file(Path("CSS") / name, output)
    for name in PUBLIC_JS:
        copy_file(Path("JS") / name, output)
    for name in PUBLIC_DATA:
        copy_file(Path("data") / name, output)
    copy_tree("images", output)
    copy_tree("files", output)
    (output / ".nojekyll").write_text("", encoding="utf-8")

    validate_references(output)
    print(f"GitHub Pages 公开站点已生成：{output}")
    print(f"公开页面：{len(PUBLIC_HTML)} 个")


def main() -> None:
    parser = argparse.ArgumentParser(description="生成 GitHub Pages 公开站点")
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "_site",
        help="输出目录，默认是项目根目录下的 _site",
    )
    args = parser.parse_args()
    build(args.output if args.output.is_absolute() else ROOT / args.output)


if __name__ == "__main__":
    main()
