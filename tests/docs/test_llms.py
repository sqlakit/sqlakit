"""Check the files a coding agent receives from a versioned docs build."""

import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASE = "https://sqlakit.readthedocs.io/en/latest/"


def test_llms_exports(tmp_path: Path) -> None:
    subprocess.run(  # noqa: S603
        [sys.executable, "-m", "mkdocs", "build", "--strict", "-d", str(tmp_path)],
        cwd=ROOT,
        env={**os.environ, "READTHEDOCS_CANONICAL_URL": BASE},
        check=True,
    )
    index = (tmp_path / "llms.txt").read_text()
    full = (tmp_path / "llms-full.txt").read_text()
    links = re.findall(r"^- \[.*?\]\((.*?)\)", index, re.MULTILINE)
    assert index.startswith("# SQLAKit\n")
    assert set(links) == {
        BASE + path.relative_to(tmp_path).with_suffix(".md").as_posix()
        for path in tmp_path.rglob("index.html")
    }
    for link in links:
        path = tmp_path / link.removeprefix(BASE)
        assert path.read_text().strip() in full
        html = path.with_suffix(".html").read_text()
        assert 'rel="describedby"' in html
        assert 'rel="alternate" type="text/markdown" href="index.md"' in html

    assert "get_or_create(" in (tmp_path / "reference/index.md").read_text()
    assert "::: sqlakit." not in full
    assert "--8<--" not in full
    assert (
        "```python\n@db.transaction\ndef add_user"
        in (tmp_path / "comparison/index.md").read_text()
    )
    examples = (tmp_path / "examples/index.md").read_text()
    for module in (ROOT / "examples").glob("*.py"):
        assert module.read_text().strip() in examples
