from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
LINK = re.compile(r"(?<!!)\[[^]]+\]\(([^)]+)\)")
REQUIRED = (
    "README.md",
    "docs/architecture.md",
    "docs/operations.md",
    "docs/repository-map.md",
    "docs/roles-and-security.md",
    "docs/troubleshooting.md",
)


def local_target(source: Path, raw: str) -> Path | None:
    target = raw.strip().split(maxsplit=1)[0].strip("<>")
    if not target or target.startswith(("#", "http://", "https://", "mailto:")):
        return None
    path_text = unquote(target.split("#", 1)[0])
    if not path_text:
        return None
    if path_text.startswith("/"):
        return ROOT / path_text.removeprefix("/")
    return source.parent / path_text


def main() -> None:
    missing = [path for path in REQUIRED if not (ROOT / path).exists()]
    broken: list[str] = []
    for source in sorted([ROOT / "README.md", *ROOT.glob("docs/**/*.md")]):
        for raw in LINK.findall(source.read_text()):
            target = local_target(source, raw)
            if target is not None and not target.resolve().exists():
                broken.append(f"{source.relative_to(ROOT)} -> {raw}")

    if missing or broken:
        details = [*(f"missing required file: {path}" for path in missing)]
        details.extend(f"broken local link: {link}" for link in broken)
        raise SystemExit("Documentation check failed:\n- " + "\n- ".join(details))

    print("Documentation check passed")


if __name__ == "__main__":
    main()
