"""Read public DTU notice attachments on demand. Never accept a client-supplied URL."""
from base64 import b64encode
from bisect import bisect_left
from datetime import date, datetime, time as clock
from io import BytesIO
import logging
import re
import threading
import time
from urllib.parse import unquote, urljoin, urlsplit
from zipfile import ZipFile

from bs4 import BeautifulSoup
from cachetools import TTLCache, cached
import openpyxl
import pypdfium2 as pdfium
import requests
import xlrd

BASE = "https://pdaotao.duytan.edu.vn"
MAX_FILE = 12 * 1024**2
MAX_CELLS = 200_000
_pdf_lock = threading.Lock()  # PDFium calls cannot overlap, even for separate documents.
_excel_slots = threading.BoundedSemaphore(2)
_origin_lock = threading.Lock()
_next_request = 0.0
_backoff = 0.0


class PreviewError(Exception):
    pass


def download(url, limit):
    global _next_request, _backoff
    with _origin_lock:
        if time.monotonic() < _backoff:
            raise PreviewError("Cổng trường đang giới hạn truy cập. Vui lòng thử lại sau.")
        time.sleep(max(0, _next_request - time.monotonic()))
        _next_request = time.monotonic() + .5
    try:
        with requests.get(url, timeout=(4, 10), stream=True, allow_redirects=False,
                          headers={"User-Agent": "DTU-Exam-Link-Index/1.0 (public notice preview)"}) as response:
            if response.status_code in (403, 429, 503):
                retry = response.headers.get("Retry-After", "")
                delay = int(retry) if re.fullmatch(r"\d{1,7}", retry) else 0
                _backoff = time.monotonic() + max(delay, 900 if response.status_code == 403 else 300)
            if response.status_code != 200:
                raise PreviewError("Không lấy được tài liệu từ cổng trường.")
            data = bytearray()
            deadline = time.monotonic() + 20
            for block in response.iter_content(65536):
                data.extend(block)
                if len(data) > limit:
                    raise PreviewError("Tệp quá lớn để xem trước.")
                if time.monotonic() > deadline:
                    raise PreviewError("Cổng trường phản hồi quá chậm. Vui lòng thử lại.")
            return bytes(data)
    except requests.RequestException as exc:
        raise PreviewError("Không kết nối được với cổng trường. Vui lòng thử lại.") from exc


def attachment_links(html, notice_url):
    files = {}
    for a in BeautifulSoup(html, "html.parser").select("a[href]"):
        url = urlsplit(urljoin(notice_url, a["href"].strip()))
        path = unquote(url.path)
        if (url.scheme not in ("http", "https") or url.netloc.lower() != urlsplit(BASE).netloc
                or not re.fullmatch(r"/uploads/Exam/[^\\/?#%\x00-\x1f]+\.(?:xls[xm]?|pdf)", path, re.I)):
            continue
        link = url._replace(scheme="https", fragment="").geturl()
        files[link] = {"name": path.rsplit("/", 1)[1], "url": link}
    return list(files.values())


@cached(TTLCache(128, 180), condition=threading.Condition())
def attachments(notice_url):
    return attachment_links(download(notice_url, 1_000_000), notice_url)


@cached(TTLCache(32 * 1024**2, 180, getsizeof=len), condition=threading.Condition())
def document(url):
    return download(url, MAX_FILE)


def pdf_page(data, number):
    with _pdf_lock, pdfium.PdfDocument(data) as pdf:
        if not 1 <= number <= len(pdf):
            raise PreviewError("Trang PDF không tồn tại.")
        page = pdf[number - 1]
        try:
            scale = 2000 / max(page.get_size())
            bitmap = page.render(scale=scale)
            try:
                output = BytesIO()
                bitmap.to_pil().save(output, format="PNG")
            finally:
                bitmap.close()
        finally:
            page.close()
        return dict(kind="pdf", pages=len(pdf), page=number,
                    image=b64encode(output.getvalue()).decode("ascii"))


def display(value, fmt=""):
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%d/%m/%Y %H:%M" if value.time() else "%d/%m/%Y")
    if isinstance(value, date):
        return value.strftime("%d/%m/%Y")
    if isinstance(value, clock):
        return value.strftime("%H:%M")
    if isinstance(value, (float, int)) and not isinstance(value, bool) and int(value) == value:
        digits = len(fmt) if re.fullmatch("0{1,30}", fmt) else 0
        return str(int(value)).zfill(digits)
    return str(value).strip()


def sheet_data(name, rows, merges, hidden_rows, hidden_cols):
    # Work in zero-based coordinates. Translate merged ranges after dropping hidden cells.
    row_ids = [i for i in range(len(rows)) if i not in hidden_rows]
    col_ids = [i for i in range(len(rows[0])) if i not in hidden_cols] if rows else []
    visible = [[rows[i][j] for j in col_ids] for i in row_ids]
    spans = []
    for top, bottom, left, right in merges:
        if top in hidden_rows or left in hidden_cols:
            continue
        r, end_r = bisect_left(row_ids, top), bisect_left(row_ids, bottom)
        c, end_c = bisect_left(col_ids, left), bisect_left(col_ids, right)
        if end_r > r and end_c > c and (end_r - r > 1 or end_c - c > 1):
            spans.append((r, c, end_r - r, end_c - c))
    return dict(name=name, rows=visible, spans=spans)


def data_bounds(sheet):
    """Ignore trailing formatting without allocating the entire Excel grid."""
    height = width = 1
    # openpyxl's iter_rows() materializes missing cells up to max_row/max_column.
    # Inspect only stored cells first, including zero and False as real values.
    for cell in sheet._cells.values():
        value = cell.value
        if value is None or (isinstance(value, str) and not value.strip()):
            continue
        height = max(height, cell.row)
        width = max(width, cell.column)
    return height, width


def modern_sheets(data, check_size):
    with ZipFile(BytesIO(data)) as archive:
        if sum(f.file_size for f in archive.infolist()) > 40 * 1024**2:
            raise PreviewError("Tệp Excel quá lớn để xem trước.")
    book = openpyxl.load_workbook(BytesIO(data), data_only=True, keep_links=False)
    try:
        for sheet in book.worksheets:
            if sheet.sheet_state != "visible":
                continue
            height, width = data_bounds(sheet)
            check_size(height, width)
            rows = [[display(cell.value, cell.number_format) for cell in row]
                    for row in sheet.iter_rows(max_row=height, max_col=width)]
            hidden_rows = {i - 1 for i, dim in sheet.row_dimensions.items() if dim.hidden}
            hidden_cols = {i for dim in sheet.column_dimensions.values() if dim.hidden
                           for i in range(dim.min - 1, min(dim.max, width))}
            merges = ((m.min_row - 1, m.max_row, m.min_col - 1, m.max_col)
                      for m in sheet.merged_cells.ranges)
            yield sheet_data(sheet.title, rows, merges, hidden_rows, hidden_cols)
    finally:
        book.close()


def legacy_sheets(data, check_size):
    with xlrd.open_workbook(file_contents=data, formatting_info=True, on_demand=True) as book:
        for sheet in book.sheets():
            if sheet.visibility:
                continue
            check_size(sheet.nrows, sheet.ncols)
            rows = []
            for i in range(sheet.nrows):
                row = []
                for cell in sheet.row(i):
                    value = cell.value
                    if cell.ctype == xlrd.XL_CELL_DATE:
                        value = xlrd.xldate_as_datetime(value, book.datemode)
                        if 0 <= cell.value < 1:
                            value = value.time()
                    fmt = book.format_map[book.xf_list[cell.xf_index].format_key].format_str
                    row.append(display(value, fmt))
                rows.append(row)
            yield sheet_data(sheet.name, rows, sheet.merged_cells,
                             {i for i, dim in sheet.rowinfo_map.items() if dim.hidden},
                             {i for i, dim in sheet.colinfo_map.items() if dim.hidden})


def excel(data):
    remaining = MAX_CELLS
    count = 0

    def check_size(height, width):
        nonlocal remaining, count
        count += 1
        remaining -= height * width
        if remaining < 0 or height > 15000 or width > 256 or count > 40:
            raise PreviewError("Bảng tính quá lớn để xem trước đầy đủ.")

    with _excel_slots:
        reader = modern_sheets if data.startswith(b"PK") else legacy_sheets
        sheets = list(reader(data, check_size))
        if not sheets:
            raise PreviewError("Tệp không có trang tính hiển thị.")
        return dict(kind="excel", sheets=sheets)


def preview(notice_url, file_index, page):
    files = attachments(notice_url)
    if not files:
        raise PreviewError("Thông báo chưa có tệp Excel hoặc PDF được hỗ trợ.")
    if not 0 <= file_index < len(files):
        raise PreviewError("Tệp không tồn tại.")
    try:
        data = document(files[file_index]["url"])
        if data.startswith(b"%PDF-"):
            result = pdf_page(data, page)
        elif data.startswith((b"PK\x03\x04", b"\xd0\xcf\x11\xe0")):
            result = excel(data)
        else:
            raise PreviewError("Tệp nhận được không phải Excel hoặc PDF hợp lệ.")
    except PreviewError as exc:
        result = dict(error=str(exc))
    except Exception:
        logging.getLogger("dtu").exception("Không đọc được tệp đính kèm.")
        result = dict(error="Không đọc được tài liệu. Tệp có thể bị lỗi hoặc có mật khẩu.")
    return dict(files=files, **result)
