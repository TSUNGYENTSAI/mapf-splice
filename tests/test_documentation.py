from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).parents[1]
README = ROOT / "README.md"
MARKDOWN_TARGET = re.compile(r"!?\[[^]]*]\(([^)]+)\)")
HTML_SOURCE = re.compile(r'<(?:img|source)\b[^>]*\bsrc="([^"]+)"')


def _local_targets(markdown: str) -> set[str]:
    raw_targets = MARKDOWN_TARGET.findall(markdown)
    raw_targets.extend(HTML_SOURCE.findall(markdown))
    targets = set()
    for raw_target in raw_targets:
        target = raw_target.strip().split("#", 1)[0]
        if not target or target.startswith("#") or urlparse(target).scheme:
            continue
        targets.add(target)
    return targets


def test_readme_local_links_and_media_resolve() -> None:
    markdown = README.read_text(encoding="utf-8")
    missing = sorted(
        target for target in _local_targets(markdown) if not (ROOT / target).exists()
    )
    assert missing == []
