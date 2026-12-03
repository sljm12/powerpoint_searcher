import subprocess
import sys
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile


def test_cli_removes_external_hyperlinks_and_preserves_document(tmp_path: Path) -> None:
    script = Path(__file__).resolve().parents[1] / "scripts" / "strip_hyperlinks.py"
    source = tmp_path / "source.pptx"
    output = tmp_path / "clean.pptx"
    document_rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    drawing = "http://schemas.openxmlformats.org/drawingml/2006/main"
    content = f'''<root xmlns:r="{document_rel}" xmlns:a="{drawing}">
        <a:r><a:rPr><a:hlinkClick r:id="external"/></a:rPr><a:t>Visible text</a:t></a:r>
        <a:hlinkClick r:id="internal" action="ppaction://hlinksldjump"/>
    </root>'''
    relationships = f'''<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
        <Relationship Id="external" Type="{document_rel}/hyperlink" TargetMode="External" Target="https://example.invalid"/>
        <Relationship Id="internal" Type="{document_rel}/slide" Target="slide2.xml"/>
        <Relationship Id="image" Type="{document_rel}/image" TargetMode="External" Target="https://example.invalid/image.png"/>
    </Relationships>'''
    with ZipFile(source, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("ppt/presentation.xml", "<presentation/>")
        archive.writestr("ppt/media/image.png", b"image bytes")
        for part in ("slides/slide1", "notesSlides/notesSlide1"):
            folder, stem = part.split("/")
            archive.writestr(f"ppt/{part}.xml", content)
            archive.writestr(f"ppt/{folder}/_rels/{stem}.xml.rels", relationships)

    original = source.read_bytes()
    command = [sys.executable, str(script), str(source), str(output)]
    result = subprocess.run(command, check=True, capture_output=True, text=True)
    assert "Removed 2 external hyperlink" in result.stdout
    assert source.read_bytes() == original

    with ZipFile(output) as archive:
        assert archive.read("ppt/media/image.png") == b"image bytes"
        for folder, stem in (("slides", "slide1"), ("notesSlides", "notesSlide1")):
            cleaned = ElementTree.fromstring(archive.read(f"ppt/{folder}/{stem}.xml"))
            assert cleaned.findtext(f".//{{{drawing}}}t") == "Visible text"
            assert [action.get(f"{{{document_rel}}}id") for action in
                    cleaned.iter(f"{{{drawing}}}hlinkClick")] == ["internal"]
            rels = ElementTree.fromstring(archive.read(f"ppt/{folder}/_rels/{stem}.xml.rels"))
            assert [rel.get("Id") for rel in rels] == ["internal", "image"]

    cleaned_bytes = output.read_bytes()
    assert subprocess.run(command, capture_output=True).returncode == 1
    assert output.read_bytes() == cleaned_bytes
