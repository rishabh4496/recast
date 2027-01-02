"""What changed in each version, from CHANGELOG.md and from the notes of newer GitHub releases."""

import re
from pathlib import Path

CHANGELOG = Path(__file__).resolve().parents[1] / "CHANGELOG.md"
VERSION_HEADING = re.compile(r"^##\s+v?(\d+(?:\.\d+){0,2})\b\s*(?:[—–-]+\s*(\d{4}-\d{2}-\d{2}))?")
SECTION_HEADING = re.compile(r"^(?:#{2,6}\s+(.+?)\s*#*|\*\*(.+?)\*\*:?)$")
BULLET = re.compile(r"^(?:[-*+•]|\d+[.)])\s+(.*)$")


def plain(text: str) -> str:
    """One line of Markdown as plain words."""
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    return re.sub(r"\*\*|__|`", "", text).strip()


def parse_sections(markdown: str) -> list[dict]:
    """Headed lists of points. A line of text that is not in a list is a point of its own."""
    sections: list[dict] = []
    open_item = False

    def section(title: str) -> dict:
        sections.append({"title": title, "items": []})
        return sections[-1]

    for raw in (markdown or "").replace("\r\n", "\n").split("\n"):
        line = raw.strip()
        if not line or set(line) <= {"-", "=", "*", "_"}:
            open_item = False
            continue
        heading = SECTION_HEADING.match(line)
        if heading:
            section(plain(heading.group(1) or heading.group(2)))
            open_item = False
            continue
        bullet = BULLET.match(line)
        current = sections[-1] if sections else section("")
        if bullet:
            current["items"].append(plain(bullet.group(1)))
            open_item = True
        elif open_item and raw[:1].isspace():
            current["items"][-1] += " " + plain(line)      # the rest of a wrapped point
        else:
            current["items"].append(plain(line))
            open_item = False
    return [each for each in sections if each["items"]]


def parse_changelog(markdown: str) -> list[dict]:
    """Every version in the file, in the order written (newest first)."""
    versions: list[tuple[str, str | None, list[str]]] = []
    for line in (markdown or "").replace("\r\n", "\n").split("\n"):
        heading = VERSION_HEADING.match(line)
        if heading:
            versions.append((heading.group(1), heading.group(2), []))
        elif versions:
            versions[-1][2].append(line)
    return [{"version": version, "date": date, "sections": parse_sections("\n".join(body))}
            for version, date, body in versions]


def bundled(path: Path = CHANGELOG) -> list[dict]:
    """The history that came with this copy. Empty when the file is not there."""
    try:
        return parse_changelog(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeDecodeError):
        return []
