"""Remove external hyperlinks from a PowerPoint copy."""

from __future__ import annotations

import argparse
from pathlib import Path, PurePosixPath
from typing import Any
from zipfile import BadZipFile, ZipFile

from lxml import etree  # type: ignore[import-untyped]


PACKAGE_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
DOCUMENT_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
HYPERLINK_TYPE = DOCUMENT_REL[1:-1] + "/hyperlink"
DRAWING = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
LINK_ELEMENTS = {DRAWING + "hlinkClick", DRAWING + "hlinkHover", DRAWING + "hlinkMouseOver"}


def read_xml(archive: ZipFile, name: str) -> Any:
    root = etree.fromstring(archive.read(name), etree.XMLParser(resolve_entities=False, no_network=True))
    if root.getroottree().docinfo.doctype:
        raise ValueError(f"Unexpected document type in {name}")
    return root


def strip_hyperlinks(source: Path, output: Path) -> int:
    with ZipFile(source) as archive:
        members = archive.infolist()
        names = set(archive.namelist())
        if len(names) != len(members) or not {"[Content_Types].xml", "ppt/presentation.xml"} <= names:
            raise ValueError("Expected a PowerPoint package with unique ZIP entries")
        if (len(members) > 10_000 or sum(item.file_size for item in members) > 256 * 1024**2
                or any(item.file_size > 32 * 1024**2 for item in members)):
            raise ValueError("PowerPoint package exceeds supported archive limits")

        edits: dict[str, bytes] = {}
        removed = 0
        for name in archive.namelist():
            path = PurePosixPath(name)
            if path.parent.name != "_rels" or not name.endswith(".rels"):
                continue
            relationships = read_xml(archive, name)
            links = [rel for rel in relationships.findall(PACKAGE_REL + "Relationship")
                     if rel.get("TargetMode") == "External" and rel.get("Type") == HYPERLINK_TYPE]
            if not links:
                continue

            link_ids = {rel.get("Id") for rel in links}
            if None in link_ids:
                raise ValueError(f"Hyperlink relationship has no ID in {name}")
            if name != "_rels/.rels":
                owner = str(path.parent.parent / path.name.removesuffix(".rels"))
                content = read_xml(archive, owner)
                actions = content.xpath("//*[@r:id]", namespaces={"r": DOCUMENT_REL[1:-1]})
                for action in actions:
                    if action.get(DOCUMENT_REL + "id") in link_ids:
                        if action.tag not in LINK_ELEMENTS or action.getparent() is None:
                            raise ValueError(f"Unsupported hyperlink action in {owner}")
                        action.getparent().remove(action)
                edits[owner] = etree.tostring(content.getroottree(), encoding="UTF-8")

            for rel in links:
                relationships.remove(rel)
            edits[name] = etree.tostring(relationships.getroottree(), encoding="UTF-8")
            removed += len(links)

        with output.open("xb") as destination:
            try:
                with ZipFile(destination, "w") as cleaned:
                    for item in members:
                        data = edits[item.filename] if item.filename in edits else archive.read(item)
                        cleaned.writestr(item, data)
                destination.flush()
            except BaseException:
                destination.close()
                output.unlink()
                raise
    return removed


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Original .pptx file")
    parser.add_argument("output", type=Path, help="New .pptx file (must not exist)")
    args = parser.parse_args()
    if args.source.suffix.lower() != ".pptx" or args.output.suffix.lower() != ".pptx":
        parser.error("Both paths must have a .pptx extension")
    try:
        removed = strip_hyperlinks(args.source, args.output)
    except (OSError, ValueError, KeyError, RuntimeError, BadZipFile, etree.XMLSyntaxError) as error:
        parser.exit(1, f"Error: {error}\n")
    print(f"Removed {removed} external hyperlink relationship(s). Wrote {args.output}")


if __name__ == "__main__":
    main()
