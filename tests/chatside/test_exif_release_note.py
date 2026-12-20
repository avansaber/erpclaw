from pathlib import Path


def test_exif_correction_quotes_the_3_6_2_release_note():
    """The correction describes the earlier release note's format, dimensions and file size."""
    changelog = (Path(__file__).resolve().parents[2] / "CHANGELOG.md").read_text(encoding="utf-8")
    current = changelog.split("\n## 3.7.3 (", 1)[1].split("\n## ", 1)[0]
    earlier = changelog.split("\n## 3.6.2 (", 1)[1].split("\n## ", 1)[0]
    jpeg = "a JPEG of up to 2000 by 2000 pixels and about 3.9 MB"
    assert f"{jpeg} went with its Exif data" in earlier
    assert f'The note about Exif data in the 3.6.2 changelog now specifies "{jpeg}".' in current
