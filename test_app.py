from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from app import DEFAULT_PAGES, Index, configure_app, create_app, make_snapshot, parse_page, parse_query, search
from flask import Flask


def fixture():
    return parse_page("""
    <a href="../EXAM_LIST_Detail/?ID=100&amp;lang=VN">Nền Tảng Hệ Thống Máy Tính CR 250 (A-AC-C-E) (08:16 22/12/2026)</a>
    <a href="../EXAM_LIST_Detail/?ID=101&amp;lang=VN">Nền Tảng Hệ Thống Máy Tính CR 250 (AC-CC) (09:00 22/12/2026)</a>
    <a href="../EXAM_LIST_Detail/?ID=102&amp;lang=VN">Nền Tảng Hệ Thống Máy Tính CR 250 (09:01 22/12/2026)</a>
    <a href="../EXAM_LIST_Detail/?ID=103&amp;lang=VN">Căn Bản Kinh Tế Vĩ Mô - SMI-ECO 152 (A-C-E-G) (07:15 22/12/2026)</a>
    <a href="../EXAM_LIST_Detail/?ID=104&amp;lang=VN">20261224_07h30_ENG217_WRITING LEVEL 3 (14:40 22/12/2026)</a>
    <a href="../EXAM_LIST_Detail/?ID=105&amp;lang=VN">24122026_9H30_ISCS211_BASICS OF PROGRAMMING (14:53 21/12/2026)</a>
    <a href="https://elsewhere.invalid/EXAM_LIST_Detail/?ID=106">CR 250 (C) (09:00 22/12/2026)</a>
    <a href="../EXAM_LIST_Detail/?ID=107">CR 250 C (09:00 22/12/2026)</a>
    <a href="../EXAM_LIST_Detail/?ID=108">Cơ Sở Dữ Liệu IS 301 (A-C-E-G-I-K-M-O-Q-S-U) (08:16 22/12/2026)</a>
    """)


class ExamTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.index = Index(Path(self.tmp.name) / "cache.json")
        self.index.current = make_snapshot(fixture(), time.time(), 1, 1)
        self.app = create_app(self.index)

    def test_exact_class_vs_ac_and_uncertain(self):
        exact, uncertain = search(self.index.current, *parse_query("cr250c"))
        self.assertEqual(len(exact), 2)
        self.assertTrue(all(x["url"].split("ID=")[1].split("&")[0] in ("100", "107") for x in exact))
        self.assertEqual(len(uncertain), 1)
        self.assertTrue(uncertain[0]["url"].endswith("ID=102&lang=VN"))

    def test_prefixes_and_compact_course(self):
        self.assertEqual(parse_query("SMI ECO 152 c"), ("SMI-ECO 152", "C"))
        self.assertEqual(parse_query("CR 250"), ("CR 250", None))
        rows, _ = search(self.index.current, *parse_query("SMI-ECO 152 C"))
        self.assertEqual(len(rows), 1)
        self.assertEqual(search(self.index.current, *parse_query("ECO 152 C")), ([], []))
        self.assertEqual(len(search(self.index.current, *parse_query("IS 301 C"))[0]), 1)

    def test_exam_vs_posting_and_link(self):
        dates = {r.id: r for r in fixture()}
        self.assertEqual(dates["104"].exam, "24/12/2026 • 07:30")
        self.assertEqual(dates["105"].exam, "24/12/2026 • 09:30")
        self.assertEqual(dates["103"].exam, "")
        self.assertEqual(dates["103"].posted, "2026-12-22T07:15:00")
        self.assertNotIn("106", dates)

    def test_partial_refresh_and_restart_keep_cache(self):
        rows = fixture()
        def fake(page, _):
            return rows[:1] if page == 1 else ()
        self.index.refresh(3, fetcher=fake, interval=0)
        cached = Index(self.index.path)
        self.assertEqual(cached.current.good, 1)
        self.assertEqual(len(cached.current.rows), len(rows))
        cached.refresh(3, fetcher=lambda *_: (), interval=0)
        self.assertEqual(cached.current.good, 0)
        self.assertEqual(len(cached.current.rows), len(rows))

    def test_duplicate_pages_are_not_counted_twice(self):
        self.index.refresh(3, fetcher=lambda *_: fixture(), interval=0)
        self.assertEqual(self.index.current.good, 1)
        self.assertEqual(len(self.index.current.rows), len(fixture()))
        self.assertTrue(self.index.current.issue)

    def test_code_first_beyond_page_30_survives_incremental_refresh(self):
        target, = parse_page("""
        <a href="../EXAM_LIST_Detail/?ID=65571">16122026_9H30_PSUACC421_PHÂN TÍCH BÁO CÁO TÀI CHÍNH (15:03 14/12/2026)</a>
        """)
        base = replace(fixture()[0], posted=target.posted)
        rows = [replace(base, id=str(66036 - i)) for i in range(1000)]
        rows[31 * 15] = target
        calls = []

        def fetch_page(page, gate):
            calls.append(page)
            return tuple(rows[(page - 1) * 15:page * 15])

        self.index.refresh(DEFAULT_PAGES, fetch_page, interval=0)
        self.assertEqual(len(self.index.current.rows), 1000)
        calls.clear()
        rows.insert(0, replace(base, id="66037"))
        rows.pop()
        self.index.refresh(DEFAULT_PAGES, fetch_page, interval=0, persist=False, incremental=True)
        self.assertCountEqual(calls, [1, 2, 67])
        self.assertEqual([n.id for n in self.index.current.rows], [n.id for n in rows])
        result = self.app.test_client().get("/api/search?q=PSUACC421").get_json()
        self.assertEqual(result["exact"][0]["id"], "65571")
        self.assertEqual(result["exact"][0]["exam"], "16/12/2026 • 09:30")
        self.assertEqual(result["good"], 67)
        self.assertFalse(result["issue"])

    def test_incremental_refresh_reloads_middle_when_boundaries_disagree(self):
        base = fixture()[0]
        rows = [replace(base, id=str(200 - i)) for i in range(8)]
        self.index.current = make_snapshot(rows, time.time(), 8, 8)
        rows[4] = replace(rows[4], title="Đã thay đổi")
        rows[-1] = replace(rows[-1], id="120")
        self.index.refresh(8, lambda page, _: (rows[page - 1],), interval=0, incremental=True)
        self.assertEqual(self.index.current.rows, tuple(rows))

    def test_there_is_one_updater_and_at_most_ten_workers(self):
        started = threading.Event()
        release = threading.Event()
        guard = threading.Lock()
        active = 0
        peak = 0
        def fake(*_):
            nonlocal peak, active
            with guard:
                active += 1
                peak = max(peak, active)
                if active == 10:
                    started.set()
            release.wait(3)
            with guard:
                active -= 1
            return fixture()
        with ThreadPoolExecutor(1) as runner:
            future = runner.submit(self.index.refresh, 25, fake, 0)
            try:
                self.assertTrue(started.wait(2))
                self.assertEqual(self.index.refresh(12, fetcher=fake, interval=0), 0)
            finally:
                release.set()
            future.result(timeout=5)
        self.assertEqual(peak, 10)

    def test_home_and_invalid_query(self):
        with self.app.test_client() as c:
            r = c.get("/", query_string={"q": "CR 250 C"})
            self.assertEqual(r.status_code, 200)
            self.assertIn("ID=100&amp;lang=VN", r.get_data(as_text=True))
            self.assertNotIn("ID=101&amp;lang=VN", r.get_data(as_text=True))
            self.assertEqual(c.get("/api/search?q=invalid").status_code, 400)
            self.assertEqual(c.get("/", query_string={"q": "<script>alert(1)</script>"}).status_code, 400)
            self.assertNotIn("<script>alert(1)", c.get("/", query_string={"q": "<script>alert(1)</script>"}).get_data(as_text=True))

    def test_analytics_only_in_production(self):
        for env in ("production", "preview", "development", ""):
            with self.subTest(env=env), patch.dict("os.environ", VERCEL_ENV=env):
                client = create_app(self.index).test_client()
                html = client.get("/?q=IS+301+A").get_data(as_text=True)
                self.assertEqual(html.count("/_vercel/insights/script.js"), int(env == "production"))
                self.assertIn("<footer><small>dev.vltl.shin</small></footer>", html)

    def test_on_demand_refresh_only_when_stale(self):
        self.index.current = make_snapshot(fixture(), time.time() - 601, 1, 1)
        client = configure_app(Flask(__name__, static_folder="public/static"),
                               self.index, on_demand=True).test_client()
        with patch.object(self.index, "refresh", return_value=0) as refresh:
            self.assertEqual(client.get("/health").status_code, 200)
            for asset in ("style.css", "preview.js"):
                with client.get("/static/" + asset) as response:
                    self.assertEqual(response.status_code, 200)
            refresh.assert_not_called()
            self.assertEqual(client.get("/").status_code, 200)
            self.assertEqual(client.get("/api/search?q=IS301A").status_code, 200)
            refresh.assert_called_once_with(67, persist=False, incremental=True)

    def test_100_parallel_requests_do_not_hit_origin(self):
        def one(_):
            with self.app.test_client() as c:
                r = c.get("/api/search?q=CR+250+C")
                return r.status_code, len(r.get_json()["exact"])
        with patch("app.requests.get", side_effect=AssertionError("Web search hit the origin")) as origin:
            with ThreadPoolExecutor(24) as pool:
                self.assertEqual(list(pool.map(one, range(100))), [(200, 2)] * 100)
            origin.assert_not_called()

if __name__ == "__main__":
    unittest.main()
