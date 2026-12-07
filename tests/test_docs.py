"""Documentation stays in step with the code."""

import re
from pathlib import Path

import anyio
import pytest
from test_server import make_settings

from mediascribe_mcp.config import ENV_PREFIX, Settings
from mediascribe_mcp.server import build_server

ROOT = Path(__file__).resolve().parent.parent
DOC_FILES = [
    ROOT / "README.md",
    ROOT / "SECURITY.md",
    ROOT / "CONTRIBUTING.md",
    ROOT / "CHANGELOG.md",
]
DOC_FILES += sorted((ROOT / "docs").glob("*.md"))
LINK_RE = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")


def test_all_settings_documented() -> None:
    text = (ROOT / "docs" / "configuration.md").read_text(encoding="utf-8")
    missing = [
        f"{ENV_PREFIX}{name.upper()}"
        for name in Settings.model_fields
        if f"{ENV_PREFIX}{name.upper()}" not in text
    ]
    assert not missing, f"undocumented settings: {missing}"


def _tool_names(tmp_path: Path) -> set[str]:
    media = tmp_path / "media"
    media.mkdir()
    # media_dirs on stdio registers transcribe_file as well.
    settings = make_settings(tmp_path, media_dirs=str(media))
    mcp = build_server(settings)

    async def names() -> set[str]:
        return {t.name for t in await mcp.list_tools()}

    return anyio.run(names)


def test_all_tools_documented(tmp_path: Path) -> None:
    names = _tool_names(tmp_path)
    assert {"get_transcript", "transcribe_file", "server_status"} <= names
    text = (ROOT / "README.md").read_text(encoding="utf-8") + (
        ROOT / "docs" / "clients.md"
    ).read_text(encoding="utf-8")
    missing = sorted(n for n in names if n not in text)
    assert not missing, f"tools missing from README/clients.md: {missing}"


@pytest.mark.parametrize("doc", DOC_FILES, ids=lambda p: str(p.relative_to(ROOT)))
def test_relative_links_resolve(doc: Path) -> None:
    for target in LINK_RE.findall(doc.read_text(encoding="utf-8")):
        if re.match(r"^[a-z][a-z0-9+.-]*:", target) or target.startswith("#"):
            continue
        path = target.split("#", 1)[0]
        if doc.name == "README.md" and path.startswith("../../"):
            # Repository-relative GitHub pages (badges, code scanning): GitHub
            # resolves them against /<owner>/<repo>/blob/main/, so no owner name.
            assert re.match(r"^\.\./\.\./(actions/workflows/[\w-]+\.yml|security/)", path), target
            workflow = re.match(r"^\.\./\.\./actions/workflows/([\w-]+\.yml)", path)
            if workflow:
                assert (ROOT / ".github" / "workflows" / workflow.group(1)).exists(), target
            continue
        assert (doc.parent / path).exists(), f"{doc.name}: broken link {target}"
