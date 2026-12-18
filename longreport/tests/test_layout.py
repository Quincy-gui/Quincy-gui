"""Small in-memory PDF fixtures, with no report text in the comparison output."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from longreport.compare_layout import compare, main



def fixture(font="Helvetica", size=12, x=72, y=680, image_x=40, width=612, body="Private", count=1):
    """A valid PDF with one shared content stream and an embedded grayscale image."""
    ops = f"q 300 0 0 124 {image_x} 400 cm /I Do Q\n"
    if body:
        ops += f"BT /F {size} Tf {x} {y} Td ({body}) Tj ET\n"
    kids = " ".join(f"{6+n} 0 R" for n in range(count))
    page = f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width} 792] /Contents 4 0 R " \
           "/Resources << /Font << /F 3 0 R >> /XObject << /I 5 0 R >> >> >>"
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Count {count} /Kids [{kids}] >>",
        f"<< /Type /Font /Subtype /Type1 /BaseFont /{font} >>",
        f"<< /Length {len(ops)} >>\nstream\n{ops}endstream",
        "<< /Type /XObject /Subtype /Image /Width 1 /Height 1 /BitsPerComponent 8 "
        "/ColorSpace /DeviceGray /Length 1 >>\nstream\nx\nendstream",
    ] + [page] * count
    raw = "%PDF-1.4\n"
    entries = "0000000000 65535 f \n"
    for i, value in enumerate(objects, 1):
        entries += f"{len(raw):010d} 00000 n \n"
        raw += f"{i} 0 obj\n{value}\nendobj\n"
    raw += f"xref\n0 {len(objects)+1}\n{entries}trailer\n<< /Size {len(objects)+1} /Root 1 0 R >>\nstartxref\n{len(raw)}\n%%EOF\n"
    return raw.encode("ascii")


class LayoutTest(unittest.TestCase):
    def test_ignores_text_and_subsets(self):
        result = compare(fixture(font="ABCDEF+Helvetica"), fixture(font="KLIJKL+Helvetica", body="Changed", x=72.4))
        self.assertEqual(result["manualPages"], [])

    def test_position_dimensions_and_fonts(self):
        result = compare(fixture(), fixture(font="Courier", size=14, y=700, image_x=48, width=620))
        self.assertEqual(result["manualPages"], [1])
        diff = result["differences"][0]
        self.assertEqual(diff["reference"]["fonts"], [("Helvetica", 12)])
        self.assertEqual(diff["generated"]["imagesPt"], [[48, 400, 348, 524]])
        for label in ("页面尺寸", "字体或字号", "基线", "图片位置"):
            self.assertIn(label, "".join(diff["reasons"]))
        self.assertNotIn("Private", json.dumps(result))

    def test_extra_missing_and_image_only_pages(self):
        self.assertEqual(compare(fixture(), fixture(count=2))["manualPages"], [2])
        self.assertEqual(compare(fixture(count=3), fixture())["manualPages"], [2, 3])
        self.assertEqual(compare(fixture(body=""), fixture(body=""))["manualPages"], [1])

    def test_cli_84_pages(self):
        import tempfile
        console = StringIO()
        root = Path(__file__).resolve().parents[2] / "runtime"
        root.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=root) as tmp, patch.object(Path, "write_text") as writer, redirect_stdout(console):
            probe = Path(tmp) / "synthetic.pdf"
            probe.write_bytes(fixture(count=84))
            main([str(probe), str(probe), "--out", "result.json"])
        result = json.loads(writer.call_args.args[0])
        self.assertEqual(result["referencePages"], 84)
        self.assertEqual(result["generatedPages"], 84)
        self.assertEqual(result["manualPages"], [])
        self.assertNotIn("Private", console.getvalue())
        self.assertNotIn("Private", json.dumps(result))


if __name__ == "__main__":
    unittest.main()
