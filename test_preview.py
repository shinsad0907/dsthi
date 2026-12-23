import base64
from datetime import datetime
from io import BytesIO
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from openpyxl import Workbook
from PIL import Image

from app import Index, create_app, make_snapshot, parse_page
import preview


def spreadsheet():
    book = Workbook()
    sheet = book.active
    sheet.title = "Phòng 1"
    sheet.merge_cells("A1:C1")
    sheet["A1"] = "Danh sách thi"
    sheet.append([42, "Cột ẩn", "Đặng Văn A"])
    sheet["A2"].number_format = "00000"
    sheet.append(["Hàng ẩn"])
    sheet.column_dimensions["B"].hidden = True
    sheet.row_dimensions[3].hidden = True
    book.create_sheet("Nội bộ").sheet_state = "hidden"
    book.create_sheet("Phòng 2")["A1"] = datetime(2026, 12, 23, 8, 15)
    output = BytesIO()
    book.save(output)
    return output.getvalue()


def pdf():
    output = BytesIO()
    Image.new("RGB", (180, 270), "white").save(
        output, format="PDF", save_all=True, append_images=[Image.new("RGB", (180, 270), "blue")])
    return output.getvalue()


class PreviewTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(preview.attachments.cache_clear)
        self.addCleanup(preview.document.cache_clear)
        rows = parse_page('<a href="../EXAM_LIST_Detail/?ID=123">IS 301 (A-C) (10:30 23/12/2026)</a>')
        index = Index(Path(folder.name) / "empty.json")
        index.current = make_snapshot(rows, time.time(), 1, 1)
        self.client = create_app(index).test_client()
        self.url = "/api/preview/123"
        self.detail = """
            <a href="../uploads/Exam/Danh sách.xlsx">Bảng tính</a>
            <a href="/uploads/Exam/Phòng%20thi.PDF?ver=2">PDF</a>
        """

    def test_links_are_limited_to_public_uploads(self):
        html = self.detail + """
            <a href="https://example.org/uploads/Exam/list.xlsx">External</a>
            <a href="/uploads/Exam/%2e%2e%2fprivate.pdf">Other path</a>
            <a href="/uploads/Exam/code.exe">Other type</a>
            <a href="/uploads/Exam/Phòng%20thi.PDF?ver=2#page=2">Duplicate</a>
            <a href="/uploads/Exam/a.xls">Legacy Excel</a>
        """
        links = preview.attachment_links(html, preview.BASE + "/EXAM_LIST_Detail/")
        self.assertEqual([f["name"] for f in links], ["Danh sách.xlsx", "Phòng thi.PDF", "a.xls"])
        self.assertTrue(all(f["url"].startswith(preview.BASE + "/uploads/Exam/") for f in links))

    def test_only_fetch_on_demand_and_only_known_notices(self):
        with patch("preview.download") as download:
            html = self.client.get("/?q=IS+301+A").get_data(as_text=True)
            self.assertIn("dev voletrieulan.shin", html)
            self.assertIn('data-api="/api/preview/123"', html)
            self.assertIn('class="selected">A', html)
            self.assertEqual(self.client.get("/api/preview/999").status_code, 404)
            download.assert_not_called()

    def test_xlsx_merges_visible_sheets_and_values(self):
        with patch("preview.download", side_effect=[self.detail, spreadsheet()]):
            response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.cache_control.no_store)
        data = response.get_json()
        self.assertEqual(data["kind"], "excel")
        first, second = data["sheets"]
        self.assertEqual(first["spans"], [[0, 0, 1, 2]])
        self.assertEqual(first["rows"], [["Danh sách thi", ""], ["00042", "Đặng Văn A"]])
        self.assertEqual(second["rows"], [["23/12/2026 08:15"]])
        self.assertEqual(len(data["files"]), 2)

    def test_pdf_navigation_uses_cached_document(self):
        with patch("preview.download", side_effect=[self.detail, pdf()]) as download:
            url = self.url + "?file=1&page="
            first, second = [self.client.get(url + n).get_json() for n in ("1", "2")]
            self.assertEqual((first["kind"], first["pages"], second["page"]), ("pdf", 2, 2))
            self.assertNotEqual(first["image"], second["image"])
            with Image.open(BytesIO(base64.b64decode(second["image"]))) as image:
                self.assertEqual(image.format, "PNG")
                self.assertEqual(max(image.size), 2000)
            self.assertEqual(self.client.get(url + "3").status_code, 422)
            self.assertEqual(download.call_count, 2)

    def test_no_attachment_and_failed_file(self):
        with patch("preview.download", return_value="<p>Chưa có tệp</p>"):
            self.assertEqual(self.client.get(self.url).status_code, 422)
        preview.attachments.cache_clear()
        with patch("preview.download", side_effect=[self.detail, b"<html>error</html>"]):
            self.assertEqual(self.client.get(self.url + "?file=-1").status_code, 422)
            response = self.client.get(self.url)
            self.assertEqual(response.status_code, 422)
            self.assertEqual(len(response.get_json()["files"]), 2)
            self.assertNotIn("<html>", response.get_json()["error"])

    def test_reject_oversized_sheet_instead_of_silently_truncating(self):
        with patch("preview.MAX_CELLS", 3):
            with self.assertRaises(preview.PreviewError):
                preview.excel(spreadsheet())

    def test_ignore_trailing_formatting_but_keep_internal_gaps_and_zero(self):
        book = Workbook()
        sheet = book.active
        sheet["A1"] = "POS 151"
        sheet.merge_cells("A1:C1")
        sheet["B2144"] = "Dòng cuối"
        sheet["C2144"] = 0
        sheet["L48776"].number_format = "0000"
        sheet["XFD50000"] = "  "
        buffer = BytesIO()
        book.save(buffer)
        result = preview.excel(buffer.getvalue())["sheets"][0]
        self.assertEqual(len(result["rows"]), 2144)
        self.assertEqual(result["rows"][1], ["", "", ""])
        self.assertEqual(result["rows"][-1], ["", "Dòng cuối", "0"])
        self.assertEqual(result["spans"], [(0, 0, 1, 3)])


if __name__ == "__main__":
    unittest.main()
