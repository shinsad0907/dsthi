"""Tra cứu đường dẫn danh sách thi công khai của Đại học Duy Tân."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import json
import logging
import os
from pathlib import Path
import re
import tempfile
import threading
import time
import unicodedata
from urllib.parse import parse_qs, urljoin, urlsplit

from bs4 import BeautifulSoup
from flask import Flask, jsonify, render_template, request
import requests
from waitress import serve

from preview import BASE, PreviewError, preview

LIST_URL = BASE + "/EXAM_LIST/"
WORKERS = 10
DEFAULT_PAGES = 67  # The portal currently ends at 1,000 notices (66 × 15 + 10).
VN = timezone(timedelta(hours=7))
CACHE = Path(os.environ.get("DTU_CACHE", Path(__file__).with_name("exam-cache.json")))
POSTED = re.compile(r"\s*\((\d{1,2}:\d{2}\s+\d{1,2}/\d{1,2}/\d{4})\)\s*$")
COURSE = re.compile(r"(?<![A-Z0-9-])((?:[A-Z]{2,8}-)?[A-Z]{2,8})\s*([0-9]{3,4})([A-Z]{1,3})?(?![A-Z0-9])")
QUERY = re.compile(r"(?:(?P<prefix>[A-Z]{2,8})(?:\s*-\s*|\s+))?(?P<subject>[A-Z]{2,8})\s*(?P<number>[0-9]{3,4})(?:[\s-]*(?P<section>[A-Z][A-Z0-9]{0,5}))?")
SECTION = re.compile(r"[A-Z][A-Z0-9]{0,5}")
EXAM_TIME = re.compile(r"(?<!\d)(\d{8})[ _-]+(\d{1,2})[H:](\d{2})(?!\d)")
log = logging.getLogger("dtu")


def norm(s):
    return " ".join(unicodedata.normalize("NFKC", s).upper().replace("–", "-").replace("—", "-").split())


def parse_query(raw):
    m = QUERY.fullmatch(norm(raw)) if len(raw) <= 64 else None
    if not m:
        return None
    g = m.groupdict()
    return (g["prefix"] + "-" if g["prefix"] else "") + g["subject"] + " " + g["number"], g["section"]


@dataclass(frozen=True)
class Notice:
    id: str
    title: str
    posted: str
    exam: str
    entries: tuple
    @property
    def url(self):
        return f"{BASE}/EXAM_LIST_Detail/?ID={self.id}&lang=VN"


def labels(title):
    title = norm(title)
    entries = []
    for m in COURSE.finditer(title):
        tail = title[m.end():]
        classes = ()
        group = re.match(r"^\s*\(([A-Z0-9 ,;/.-]{1,160})\)", tail)
        if group:
            parts = re.split(r"\s*[-,;/]\s*", group[1].strip())
            if all(SECTION.fullmatch(p) for p in parts):
                classes = tuple(dict.fromkeys(parts))
        if not classes and m[3]:
            classes = (m[3],)
        if not classes:
            single = re.match(r"^\s+([A-Z][A-Z0-9]{0,3})(?=\s*(?:[-_]|$))", tail)
            if single:
                classes = (single[1],)
        entries.append((m[1] + " " + m[2], classes))
    return tuple(entries)


def parse_page(html):
    soup = BeautifulSoup(html, "html.parser")
    out = {}
    for a in soup.find_all("a", href=True):
        target = urlsplit(urljoin(LIST_URL, a["href"]))
        if (target.scheme != "https" or target.netloc != "pdaotao.duytan.edu.vn"
                or not re.fullmatch(r"/exam_list_detail/(?:default\.aspx)?", target.path, re.I)):
            continue
        args = {k.lower(): v for k, v in parse_qs(target.query).items()}
        key = args.get("id", [""])[0]
        if not re.fullmatch(r"[0-9]{1,10}", key):
            continue
        text = " ".join(a.stripped_strings)
        stamp = POSTED.search(text)
        if not stamp:
            continue
        try:
            posted = datetime.strptime(stamp[1], "%H:%M %d/%m/%Y").isoformat()
        except ValueError:
            continue
        title = text[:stamp.start()].strip()
        if not title:
            continue
        exam = ""
        m = EXAM_TIME.search(norm(title))
        if m:
            for fmt in ("%Y%m%d", "%d%m%Y"):
                try:
                    day = datetime.strptime(m[1], fmt)
                    if not 2000 <= day.year <= 2100:
                        continue
                    exam = day.replace(hour=int(m[2]), minute=int(m[3])).strftime("%d/%m/%Y • %H:%M")
                    break
                except ValueError:
                    pass
        out[key] = Notice(key, title[:500], posted, exam, labels(title))
    return tuple(out.values())


@dataclass(frozen=True)
class Snapshot:
    rows: tuple = ()
    indexed_at: float = 0
    good: int = 0
    total: int = 0
    issue: str = ""
    by_code: dict = None


def make_snapshot(rows=(), indexed_at=0, good=0, total=0, issue=""):
    rows = tuple(sorted(rows, key=lambda n: (n.posted, int(n.id)), reverse=True))
    index = {}
    for n in rows:
        pairs = {}
        for code, classes in n.entries:
            pairs.setdefault(code, set()).update(classes)
        for code, classes in pairs.items():
            index.setdefault(code, []).append((n, tuple(sorted(classes))))
    return Snapshot(rows, indexed_at, good, total, issue, {k: tuple(v) for k, v in index.items()})


def load_cache(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        rows = [Notice(x["id"], x["title"], x["posted"], x["exam"],
                       tuple((code, tuple(classes)) for code, classes in x["entries"]))
                for x in data["rows"]]
        return make_snapshot(rows, data["indexed_at"], data["good"], data["total"], data["issue"])
    except FileNotFoundError:
        return make_snapshot()
    except (ValueError, KeyError, TypeError, OSError):
        log.warning("Không đọc được cache; chờ lượt cập nhật.")
        return make_snapshot()


def save_cache(path, snapshot):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=path.name + ".", delete=False) as f:
            tmp = Path(f.name)
            json.dump(dict(rows=[asdict(n) for n in snapshot.rows], indexed_at=snapshot.indexed_at,
                           good=snapshot.good, total=snapshot.total, issue=snapshot.issue),
                      f, ensure_ascii=False)
        os.replace(tmp, path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


class RequestGate:
    def __init__(self, interval=0.5):
        self.interval = interval
        self.next_start = 0.
        self.lock = threading.Lock()
        self.stopped = threading.Event()
        self.retry_after = 0

    def enter(self):
        with self.lock:
            if self.stopped.wait(max(0., self.next_start - time.monotonic())):
                return False
            self.next_start = time.monotonic() + self.interval
            return True

    def pause(self, value, fallback=300):
        try:
            seconds = float(int(value))
        except (TypeError, ValueError):
            try:
                stamp = parsedate_to_datetime(value)
                if stamp.tzinfo is None:
                    stamp = stamp.replace(tzinfo=timezone.utc)
                seconds = stamp.timestamp() - time.time()
            except (ValueError, TypeError, AttributeError, OverflowError):
                seconds = fallback
        self.retry_after = max(self.retry_after, int(seconds), fallback)
        self.stopped.set()


def fetch(page, gate):
    if not gate.enter():
        return ()
    try:
        with requests.get(LIST_URL, params={"lang": "VN", "page": page}, timeout=(4, 7),
                          allow_redirects=False, stream=True,
                          headers={"User-Agent": "DTU-Exam-Link-Index/1.0 (public notice index)"}) as resp:
            if resp.status_code in (403, 429, 503):
                gate.pause(resp.headers.get("Retry-After"), fallback=900 if resp.status_code == 403 else 300)
                log.warning("Nguồn trả HTTP %s, dừng lượt tải.", resp.status_code)
                return ()
            if resp.status_code != 200:
                return ()
            body = bytearray()
            deadline = time.monotonic() + 15
            for part in resp.iter_content(16384):
                body.extend(part)
                if len(body) > 1_000_000 or time.monotonic() > deadline:
                    return ()
            return parse_page(bytes(body))
    except requests.RequestException:
        log.warning("Không tải được trang %s.", page)
        return ()


def reuse_middle(batches, previous, last_head, pages):
    """Reuse older pages only when both ends align with the previous index."""
    head = batches.get(last_head, ())
    tail = batches.get(pages, ())
    if not head or not tail:
        return False
    size = len(head)
    if any(len(batches.get(i, ())) != size for i in range(1, last_head + 1)):
        return False
    start = next((i for i, row in enumerate(previous) if row.id == head[0].id), None)
    if start is None or previous[start:start + size] != head:
        return False
    end = start + (pages - last_head) * size
    if previous[end:end + len(tail)] != tail:
        return False
    for page in range(last_head + 1, pages):
        offset = start + (page - last_head) * size
        batches[page] = previous[offset:offset + size]
    return True


class Index:
    def __init__(self, path=CACHE):
        self.path = path
        self.current = load_cache(path)
        self.writer = threading.Lock()

    def refresh(self, pages, fetcher=fetch, interval=0.5, *, persist=True, incremental=False):
        if not self.writer.acquire(blocking=False):
            return 0
        try:
            gate = RequestGate(interval)
            batches = {}
            previous = self.current
            can_reuse = incremental and pages > 3 and previous.good == previous.total == pages
            with ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="dtu") as pool:
                def collect(numbers):
                    tasks = {pool.submit(fetcher, page, gate): page for page in numbers}
                    for job in as_completed(tasks):
                        rows = job.result()
                        if rows:
                            batches[tasks[job]] = rows

                if can_reuse:
                    # Avoid a full sequentially throttled crawl on each Vercel cold start.
                    collect((1, 2, pages))
                    head = 2
                    while head < pages - 1 and not gate.stopped.is_set():
                        if reuse_middle(batches, previous.rows, head, pages):
                            break
                        end = min(head + WORKERS, pages - 1)
                        collect(range(head + 1, end + 1))
                        head = end
                else:
                    collect(range(1, pages + 1))
            seen_patterns, latest = set(), {}
            for page in sorted(batches):
                rows = batches[page]
                signature = frozenset(r.id for r in rows)
                if signature in seen_patterns:
                    continue
                seen_patterns.add(signature)
                for row in rows:
                    latest.setdefault(row.id, row)
            good = len(seen_patterns)
            if good == 0:
                self.current = replace(previous, good=0, total=pages, issue="Chưa tải được dữ liệu mới từ trường.")
                return gate.retry_after
            issue = "" if good == pages else "Một số trang chưa tải được hoặc bị trùng; kết quả có thể thiếu."
            if issue:
                latest = {**{r.id: r for r in previous.rows}, **latest}
            self.current = make_snapshot(latest.values(), time.time(), good, pages, issue)
            if persist:
                try:
                    save_cache(self.path, self.current)
                except OSError:
                    log.exception("Không lưu được cache; vẫn phục vụ từ bộ nhớ.")
            log.info("Đã cập nhật %s/%s trang khác nhau, %s thông báo.", good, pages, len(latest))
            return gate.retry_after
        finally:
            self.writer.release()


def result(n, code, classes):
    title = re.sub(r"\s*\([A-Za-z0-9 ,;/.-]+\)\s*$", "", n.title) if classes else n.title
    if code:
        match = next((m for m in COURSE.finditer(title.upper())
                      if m[1] + " " + m[2] == code and not title[m.end():].strip()), None)
        if match:
            title = title[:match.start()].strip(" -_")
    return dict(id=n.id, title=n.title, name=title or code or n.title, code=code, url=n.url,
                classes=classes, exam=n.exam,
                posted=datetime.fromisoformat(n.posted).strftime("%d/%m/%Y %H:%M"))


def search(snapshot, code, section):
    exact, uncertain = [], []
    for n, cls in (snapshot.by_code or {}).get(code, ()):
        row = result(n, code, cls)
        if not section or section in cls:
            exact.append(row)
        elif not cls:
            uncertain.append(row)
    return exact[:80], uncertain[:25]


def create_app(index):
    return configure_app(Flask(__name__, static_folder="public/static"), index)


def configure_app(app, index, *, on_demand=False):
    app.config["WEB_ANALYTICS"] = os.environ.get("VERCEL_ENV") == "production"

    if on_demand:
        # A Vercel instance reuses the bundled snapshot until it is stale.
        # Refresh during a request, without a daemon or writes to the project.
        next_refresh = index.current.indexed_at + 600
        refresh_lock = threading.Lock()

        @app.before_request
        def refresh_if_stale():
            nonlocal next_refresh
            if request.endpoint not in ("home", "api", "show_file") or time.time() < next_refresh:
                return
            if not refresh_lock.acquire(blocking=False):
                return
            try:
                if time.time() >= next_refresh:
                    next_refresh = time.time() + 600
                    backoff = index.refresh(DEFAULT_PAGES, persist=False, incremental=True)
                    next_refresh = time.time() + max(600, backoff)
            except Exception:
                log.exception("Không cập nhật được dữ liệu, giữ bản đã lưu.")
            finally:
                refresh_lock.release()

    def context():
        snap = index.current
        return snap, dict(stamp=datetime.fromtimestamp(snap.indexed_at, VN).strftime("%d/%m/%Y %H:%M:%S")
                          if snap.indexed_at else "", good=snap.good, total=snap.total,
                          issue=snap.issue, source_url=LIST_URL)

    @app.get("/")
    def home():
        q = request.args.get("q", "")
        snap, meta = context()
        parsed = parse_query(q) if q else None
        exact, uncertain = search(snap, *parsed) if parsed else ([], [])
        error = "Nhập mã môn hợp lệ, ví dụ CR 250 C hoặc SMI-ECO 152 C." if q and not parsed else ""
        recent = [] if q else [result(n, *(n.entries[0] if n.entries else ("", ())))
                               for n in snap.rows[:5]]
        return render_template("index.html", q=q[:64], error=error, checked=bool(parsed),
                               section=parsed[1] if parsed else None, recent=recent,
                               exact=exact, uncertain=uncertain, **meta), 400 if error else 200

    @app.get("/api/preview/<notice_id>")
    def show_file(notice_id):
        notice = next((n for n in index.current.rows if n.id == notice_id), None)
        if not notice:
            return jsonify(error="Thông báo không còn trong danh sách. Hãy tra cứu lại."), 404
        try:
            data = preview(notice.url, request.args.get("file", 0, type=int),
                           request.args.get("page", 1, type=int))
        except PreviewError as exc:
            data = dict(error=str(exc))
        response = jsonify(data)
        response.headers["Cache-Control"] = "private, no-store"
        return response, 422 if "error" in data else 200

    @app.get("/api/search")
    def api():
        parsed = parse_query(request.args.get("q", ""))
        if not parsed:
            return jsonify(error="Ví dụ q=CR 250 C"), 400
        snap, meta = context()
        exact, uncertain = search(snap, *parsed)
        return jsonify(course=parsed[0], section=parsed[1], exact=exact, unverified_section=uncertain,
                       ready=bool(snap.indexed_at), **meta), 200 if snap.indexed_at else 503

    @app.get("/health")
    def health():
        return jsonify(ready=bool(index.current.indexed_at), notices=len(index.current.rows))

    return app


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--pages", type=int, default=DEFAULT_PAGES, help="Số trang gần nhất (1–80).")
    parser.add_argument("--refresh-minutes", type=int, default=10, help="Khoảng nghỉ giữa các lượt (tối thiểu 5 phút).")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--web-threads", type=int, default=12)
    parser.add_argument("--refresh-once", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.pages <= 80 or args.refresh_minutes < 5 or not 1 <= args.web_threads <= 64:
        parser.error("--pages 1–80, --refresh-minutes ≥ 5, --web-threads 1–64")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    index = Index()
    if args.refresh_once:
        index.refresh(args.pages)
        return 0 if index.current.good else 1

    def update_loop():
        while True:
            backoff = 0
            try:
                backoff = index.refresh(args.pages)
            except Exception:
                log.exception("Lượt cập nhật lỗi; giữ dữ liệu đang phục vụ.")
            time.sleep(max(args.refresh_minutes * 60, backoff))

    threading.Thread(target=update_loop, daemon=True, name="dtu-update").start()
    serve(create_app(index), host=args.host, port=args.port, threads=args.web_threads,
          connection_limit=200, channel_timeout=25, max_request_header_size=16384,
          max_request_body_size=4096, expose_tracebacks=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


# Vercel detects this module-level Flask instance during the build.
app = Flask(__name__, static_folder="public/static")
configure_app(app, Index(), on_demand=True)
