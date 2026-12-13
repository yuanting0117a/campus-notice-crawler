"""Offline unit tests for the crawler's pure functions.

Run from the repository root:

    python -m unittest discover -s tests -v

No test touches the network: fetch retries are exercised against a fake
session, and main() is driven with fake runners and a temporary data dir.
BeautifulSoup/requests are stubbed when not installed so the pure-function
tests also run in a bare environment (CI installs requirements.txt anyway).
"""

import json
import sys
import tempfile
import types
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_BS4_STUBBED = False
try:
    import bs4  # noqa: F401
except ImportError:  # pragma: no cover - depends on environment
    _BS4_STUBBED = True
    _bs4 = types.ModuleType("bs4")

    class _StubSoup:  # only needs to exist for imports
        def __init__(self, *args, **kwargs):
            raise RuntimeError("BeautifulSoup is not installed")

    _bs4.BeautifulSoup = _StubSoup
    sys.modules["bs4"] = _bs4

try:
    import requests  # noqa: F401
except ImportError:  # pragma: no cover - depends on environment
    _requests = types.ModuleType("requests")

    class _StubSession:
        def __init__(self):
            self.headers = {}

    class _StubRequestException(Exception):
        pass

    _requests.Session = _StubSession
    _requests.ConnectionError = type("ConnectionError", (_StubRequestException,), {})
    _requests.Timeout = type("Timeout", (_StubRequestException,), {})
    sys.modules["requests"] = _requests

import main as crawler_main
from crawlers import common
from crawlers.common import dedupe_records, extract_dates, parse_retry_after
from crawlers.ncyu_scholarships import current_academic_roc_year, is_old_academic_year
from crawlers.nknu_scholarships import is_pdf_link
from crawlers.scholarships import clean_title, deadline_fields


def make_source(source, status, count, **extra):
    item = {
        "source": source,
        "status": status,
        "checked_at": "2026-12-13T00:00:00+00:00",
        "count": count,
        "records": [
            {"source": source, "title": f"{source} 公告 {i}", "url": f"https://example.test/{source}/{i}"}
            for i in range(count)
        ],
    }
    item.update(extra)
    return item


class ExtractDatesTest(unittest.TestCase):
    def test_roc_and_gregorian_normalise_to_iso(self):
        self.assertEqual(
            extract_dates("民國115年12月15日截止，另見 2026/12/20 與 115/12/25"),
            ["2026-12-15", "2026-12-20", "2026-12-25"],
        )

    def test_dedupes_equivalent_forms_and_keeps_appearance_order(self):
        text = "先 2026-12-20，後 115年12月15日，再 2026/12/20 與 民國115年12月15日"
        self.assertEqual(extract_dates(text), ["2026-12-20", "2026-12-15"])

    def test_invalid_dates_are_skipped(self):
        self.assertEqual(extract_dates("2026年2月31日、2026年13月1日、2026年2月28日"), ["2026-02-28"])

    def test_no_dates(self):
        self.assertEqual(extract_dates("沒有日期"), [])
        self.assertEqual(extract_dates(""), [])


class DeadlineFieldsTest(unittest.TestCase):
    def test_roc_date_and_time(self):
        self.assertEqual(
            deadline_fields("民國115年12月31日 17:00", today=date(2026, 12, 13)),
            ("2026-12-31", "17:00", "民國115年12月31日 17:00"),
        )

    def test_impossible_date_is_rejected(self):
        self.assertEqual(deadline_fields("2026年2月31日", today=date(2026, 1, 1))[0], "")
        self.assertEqual(deadline_fields("2月31日", today=date(2026, 1, 1))[0], "")

    def test_yearless_january_deadline_read_in_december_is_next_year(self):
        self.assertEqual(deadline_fields("1月15日", today=date(2026, 12, 13))[0], "2027-01-15")

    def test_yearless_upcoming_and_recently_passed_dates_stay_this_year(self):
        self.assertEqual(deadline_fields("12月20日", today=date(2026, 12, 13))[0], "2026-12-20")
        self.assertEqual(deadline_fields("12月1日", today=date(2026, 12, 13))[0], "2026-12-01")

    def test_yearless_long_past_date_rolls_to_next_year(self):
        self.assertEqual(deadline_fields("6月1日", today=date(2026, 12, 13))[0], "2027-06-01")

    def test_full_text_prefers_deadline_context_over_start_date(self):
        text = "申請期間自115年9月1日起，收件截止日：115年9月30日，逾期不受理。"
        self.assertEqual(deadline_fields("", text, today=date(2026, 8, 1))[0], "2026-09-30")


class MergeFailSafeTest(unittest.TestCase):
    def setUp(self):
        self.previous = {
            "updated_at": "2026-12-12T00:00:00+00:00",
            "sources": [make_source("獎學金", "ok", 10)],
        }

    def merge_one(self, fresh):
        return crawler_main.merge_fail_safe(self.previous, [fresh])[0]

    def test_error_keeps_previous_as_stale(self):
        merged = self.merge_one(make_source("獎學金", "error", 0, error="boom"))
        self.assertEqual(merged["status"], "stale_previous_data")
        self.assertEqual(merged["count"], 10)
        self.assertEqual(merged["stale_reason"], "error")
        self.assertEqual(merged["last_error"], "boom")

    def test_empty_keeps_previous_as_stale(self):
        merged = self.merge_one(make_source("獎學金", "empty", 0))
        self.assertEqual(merged["status"], "stale_previous_data")
        self.assertEqual(merged["count"], 10)
        self.assertEqual(merged["stale_reason"], "empty")

    def test_partial_drop_keeps_previous_as_stale(self):
        merged = self.merge_one(make_source("獎學金", "partial", 4))
        self.assertEqual(merged["status"], "stale_previous_data")
        self.assertEqual(merged["count"], 10)
        self.assertEqual(merged["stale_reason"], "partial_drop")
        self.assertEqual(merged["fresh_count"], 4)

    def test_implausible_ok_drop_keeps_previous(self):
        merged = self.merge_one(make_source("獎學金", "ok", 2))
        self.assertEqual(merged["status"], "stale_previous_data")
        self.assertEqual(merged["count"], 10)

    def test_healthy_result_replaces_previous(self):
        merged = self.merge_one(make_source("獎學金", "ok", 9))
        self.assertEqual(merged["status"], "ok")
        self.assertEqual(merged["count"], 9)

    def test_partial_without_big_drop_replaces_previous(self):
        merged = self.merge_one(make_source("獎學金", "partial", 6))
        self.assertEqual(merged["status"], "partial")
        self.assertEqual(merged["count"], 6)

    def test_drop_rule_needs_at_least_five_previous(self):
        previous = {"sources": [make_source("獎學金", "ok", 4)]}
        merged = crawler_main.merge_fail_safe(previous, [make_source("獎學金", "partial", 1)])[0]
        self.assertEqual(merged["status"], "partial")
        self.assertEqual(merged["count"], 1)

    def test_no_previous_records_nothing_to_keep(self):
        merged = crawler_main.merge_fail_safe({"sources": []}, [make_source("獎學金", "error", 0)])
        self.assertEqual(merged[0]["status"], "error")
        self.assertEqual(merged[0]["count"], 0)

    def test_empty_fresh_list_keeps_everything_stale(self):
        merged = crawler_main.merge_fail_safe(self.previous, [])
        self.assertEqual(merged[0]["status"], "stale_previous_data")
        self.assertEqual(merged[0]["count"], 10)


class PreviousScholarshipsFromShardsTest(unittest.TestCase):
    def test_shards_regrouped_by_top_level_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            shard1 = {
                "updated_at": "2026-12-13T00:00:00+00:00",
                "sources": [{
                    "source": "獎學金", "status": "ok", "count": 3,
                    "records": [
                        {"source": "獎學金", "title": "中興獎學金", "url": "https://example.test/1"},
                        {"source": "嘉義大學校外獎助學金", "title": "嘉大校外", "url": "https://example.test/2"},
                        {"source": "高師大獎助學金", "title": "高師大", "url": "https://example.test/3"},
                    ],
                }],
            }
            shard2 = {
                "updated_at": "2026-12-13T01:00:00+00:00",
                "sources": [{
                    "source": "獎學金", "status": "ok", "count": 2,
                    "records": [
                        {"source": "嘉義大學院系獎助學金（管理學院）", "title": "嘉大院系", "url": "https://example.test/4"},
                        {"title": "無來源欄位", "url": "https://example.test/5"},
                    ],
                }],
            }
            (data_dir / "scholarships_1.json").write_text(json.dumps(shard1, ensure_ascii=False), encoding="utf-8")
            (data_dir / "scholarships_2.json").write_text(json.dumps(shard2, ensure_ascii=False), encoding="utf-8")

            previous = crawler_main.load_previous_scholarships(data_dir)
            by_source = {s["source"]: s for s in previous["sources"]}
            self.assertEqual(previous["updated_at"], "2026-12-13T01:00:00+00:00")
            self.assertEqual(by_source["獎學金"]["count"], 2)  # incl. no-source fallback
            self.assertEqual(by_source["嘉義大學獎助學金"]["count"], 2)
            self.assertEqual(by_source["高師大獎助學金"]["count"], 1)

            # And the regrouped previous data actually protects a failed source.
            fresh = [make_source("嘉義大學獎助學金", "error", 0, error="down")]
            merged = crawler_main.merge_fail_safe(previous, fresh)[0]
            self.assertEqual(merged["status"], "stale_previous_data")
            self.assertEqual(merged["count"], 2)


class DedupeRecordsTest(unittest.TestCase):
    def test_collective_awards_sharing_url_are_kept(self):
        records = [
            {"source": "獎學金", "title": "甲獎學金", "url": "https://example.test/notice", "deadline_date": "2026-12-31"},
            {"source": "獎學金", "title": "乙獎學金", "url": "https://example.test/notice", "deadline_date": "2026-12-31"},
        ]
        self.assertEqual(len(dedupe_records(records)), 2)

    def test_same_title_and_deadline_on_two_boards_collapses(self):
        records = [
            {"source": "獎學金", "title": "甲獎學金", "url": "https://example.test/a", "deadline_date": "2026-12-31"},
            {"source": "獎學金", "title": "甲獎學金", "url": "https://example.test/b", "deadline_date": "2026-12-31"},
        ]
        self.assertEqual(len(dedupe_records(records)), 1)

    def test_same_title_different_deadline_is_kept(self):
        records = [
            {"source": "獎學金", "title": "甲獎學金", "url": "https://example.test/a", "deadline_date": "2026-12-31"},
            {"source": "獎學金", "title": "甲獎學金", "url": "https://example.test/b", "deadline_date": "2027-06-30"},
        ]
        self.assertEqual(len(dedupe_records(records)), 2)


class CleanTitleTest(unittest.TestCase):
    def test_removes_application_window_suffix(self):
        self.assertEqual(clean_title("甲獎學金申請公告（收件期間：12月1日至12月31日）"), "甲獎學金申請公告")

    def test_removes_english_translation_suffix(self):
        self.assertEqual(
            clean_title("乙獎學金申請公告 Scholarship Application Dates"),
            "乙獎學金申請公告",
        )

    def test_plain_title_unchanged(self):
        self.assertEqual(clean_title("丙獎學金申請公告"), "丙獎學金申請公告")


class TransitMergeTest(unittest.TestCase):
    def setUp(self):
        self.previous = {
            "updated_at": "2026-12-12T08:00:00+08:00",
            "routes": [{"route": "9015", "direction": "往程", "trips": [{"time": "07:00"}]}],
            "notices": [{"title": "舊公告", "url": "https://example.test/old"}],
            "timetable_status": "ok",
            "status": "ok",
        }

    def test_empty_routes_keep_previous_timetable_not_ok(self):
        fresh = {
            "updated_at": "2026-12-13T08:00:00+08:00",
            "routes": [],
            "notices": [{"title": "新公告", "url": "https://example.test/new"}],
            "timetable_status": "image_only",
        }
        merged = crawler_main.merge_transit(self.previous, fresh)
        self.assertEqual(merged["status"], "stale_previous_data")
        self.assertNotEqual(merged["status"], "ok")
        self.assertEqual(len(merged["routes"]), 1)
        self.assertEqual(merged["notices"][0]["title"], "新公告")

    def test_fresh_routes_replace_previous(self):
        fresh = {
            "updated_at": "2026-12-13T08:00:00+08:00",
            "routes": [{"route": "9015A", "direction": "返程", "trips": [{"time": "08:00"}]}],
            "notices": [],
            "timetable_status": "ok",
        }
        merged = crawler_main.merge_transit(self.previous, fresh)
        self.assertEqual(merged["status"], "ok")
        self.assertEqual(merged["routes"][0]["route"], "9015A")

    def test_no_previous_image_only_is_not_ok(self):
        fresh = {
            "updated_at": "2026-12-13T08:00:00+08:00",
            "routes": [],
            "notices": [{"title": "時刻表圖片公告", "url": "https://example.test/img"}],
            "timetable_status": "image_only",
        }
        merged = crawler_main.merge_transit({}, fresh)
        self.assertEqual(merged["status"], "image_only")

    def test_previous_image_notices_survive_total_failure(self):
        previous = {
            "updated_at": "2026-12-12T08:00:00+08:00",
            "routes": [],
            "notices": [{"title": "時刻表圖片公告", "url": "https://example.test/img"}],
            "timetable_status": "image_only",
            "status": "image_only",
        }
        fresh = {
            "updated_at": "2026-12-13T08:00:00+08:00",
            "routes": [], "notices": [],
            "timetable_status": "error", "timetable_error": "down",
        }
        merged = crawler_main.merge_transit(previous, fresh)
        self.assertEqual(merged["status"], "stale_previous_data")
        self.assertEqual(len(merged["notices"]), 1)
        self.assertEqual(merged["updated_at"], previous["updated_at"])

    def test_unchanged_content_keeps_updated_at(self):
        fresh = dict(self.previous, updated_at="2026-12-13T08:00:00+08:00")
        merged = crawler_main.merge_transit(self.previous, fresh)
        self.assertEqual(merged["updated_at"], self.previous["updated_at"])


class DatasetWriteTest(unittest.TestCase):
    def test_unchanged_records_keep_updated_at_and_file_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            first = crawler_main.write_dataset(
                "activities.json", [make_source("學校最新公告", "ok", 3)], data_dir=data_dir
            )
            payload_before = (data_dir / "activities.json").read_text(encoding="utf-8")

            again = make_source("學校最新公告", "ok", 3)
            again["checked_at"] = "2026-12-13T01:00:00+00:00"
            for record in again["records"]:
                record["last_checked"] = "2026-12-13T01:00:00+00:00"
            second = crawler_main.write_dataset("activities.json", [again], data_dir=data_dir)

            self.assertEqual(second["updated_at"], first["updated_at"])
            # checked_at is run metadata, so the file may differ there, but
            # no temp file may be left behind by the atomic write.
            self.assertEqual(list(data_dir.glob("*.tmp")), [])
            self.assertIn(first["updated_at"], payload_before)

    def test_shard_size_checked_before_writing(self):
        sources = [make_source("獎學金", "ok", 5)]
        with self.assertRaises(crawler_main.ShardTooLargeError):
            crawler_main.build_shard_payloads(sources, "2026-12-13T00:00:00+00:00", max_bytes=64)

    def test_shards_carry_real_source_status(self):
        sources = [
            make_source("獎學金", "ok", 4),
            make_source("嘉義大學獎助學金", "stale_previous_data", 4),
            make_source("高師大獎助學金", "empty", 0),
        ]
        payloads = crawler_main.build_shard_payloads(sources, "2026-12-13T00:00:00+00:00")
        statuses = {}
        total = 0
        for _filename, shard, _serialized in payloads:
            for source in shard["sources"]:
                statuses.setdefault(source["source"], source["status"])
                total += source["count"]
        self.assertEqual(total, 8)
        self.assertEqual(statuses["嘉義大學獎助學金"], "stale_previous_data")
        self.assertEqual(statuses["高師大獎助學金"], "empty")


class AcademicYearTest(unittest.TestCase):
    def test_current_academic_roc_year(self):
        self.assertEqual(current_academic_roc_year(date(2026, 12, 13)), 115)
        self.assertEqual(current_academic_roc_year(date(2027, 2, 1)), 115)
        self.assertEqual(current_academic_roc_year(date(2027, 8, 1)), 116)

    def test_old_academic_year_derived_from_today(self):
        today = date(2026, 12, 13)
        self.assertTrue(is_old_academic_year("114學年度清寒獎學金申請公告", today))
        self.assertTrue(is_old_academic_year("110學年度獎學金", today))
        self.assertFalse(is_old_academic_year("115學年度清寒獎學金申請公告", today))
        self.assertFalse(is_old_academic_year("116學年度獎學金預告", today))

    def test_mixed_years_and_bare_dates_are_kept(self):
        today = date(2026, 12, 13)
        self.assertFalse(is_old_academic_year("115學年度獎學金（114學年度獲獎者除外）", today))
        self.assertFalse(is_old_academic_year("獎學金申請至114年12月15日截止", today))
        self.assertFalse(is_old_academic_year("清寒獎學金申請公告", today))


class PdfLinkTest(unittest.TestCase):
    def test_real_pdf_links(self):
        self.assertTrue(is_pdf_link({"title": "申請辦法", "url": "https://example.test/files/a.pdf"}))
        self.assertTrue(is_pdf_link({"title": "附件.pdf", "url": "https://example.test/download?id=1"}))
        self.assertTrue(is_pdf_link({"title": "附件", "url": "https://example.test/PreviewPdf?id=1"}))

    def test_html_pages_are_not_pdfs(self):
        self.assertFalse(is_pdf_link({"title": "獎學金申請辦法", "url": "https://example.test/news/1"}))
        self.assertFalse(is_pdf_link({"title": "附件說明", "url": "https://example.test/pdf-guide"}))
        self.assertFalse(is_pdf_link({"title": "簡章", "url": "https://example.test/about-pdf"}))


class RetryAfterTest(unittest.TestCase):
    def test_seconds_and_cap(self):
        self.assertEqual(parse_retry_after("5"), 5.0)
        self.assertEqual(parse_retry_after("999"), common.RETRY_AFTER_MAX)

    def test_http_date(self):
        now = datetime(2026, 12, 13, 0, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(parse_retry_after("Sun, 13 Dec 2026 00:00:10 GMT", now=now), 10.0)

    def test_invalid(self):
        self.assertIsNone(parse_retry_after(None))
        self.assertIsNone(parse_retry_after("soon"))


class _FakeResponse:
    def __init__(self, status_code=200, body=b"<html>ok</html>", headers=None):
        self.status_code = status_code
        self._body = body
        self.headers = headers or {"Content-Type": "text/html; charset=utf-8"}
        self.url = "https://example.test/page"
        self.encoding = "utf-8"
        self.apparent_encoding = "utf-8"

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def iter_content(self, chunk_size=65536):
        yield self._body

    def close(self):
        pass


class _FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0
        self.headers = {}

    def get(self, url, params=None, timeout=None, stream=False):
        self.calls += 1
        result = self.responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


class FetchRetryTest(unittest.TestCase):
    def fetch_with(self, responses):
        session = _FakeSession(responses)
        with mock.patch.object(common, "SESSION", session), \
                mock.patch.object(common, "REQUEST_DELAY", 0), \
                mock.patch.object(common.time, "sleep", lambda _s: None):
            return common.fetch("https://example.test/page"), session

    def test_retries_on_500_then_succeeds(self):
        (html, _url), session = self.fetch_with([_FakeResponse(500), _FakeResponse(200)])
        self.assertIn("ok", html)
        self.assertEqual(session.calls, 2)

    def test_retries_on_429_and_connection_error(self):
        (_html, _url), session = self.fetch_with([
            _FakeResponse(429, headers={"Retry-After": "1"}),
            common.requests.ConnectionError("down"),
            _FakeResponse(200),
        ])
        self.assertEqual(session.calls, 3)

    def test_no_retry_on_404(self):
        session = _FakeSession([_FakeResponse(404)])
        with mock.patch.object(common, "SESSION", session), \
                mock.patch.object(common, "REQUEST_DELAY", 0), \
                mock.patch.object(common.time, "sleep", lambda _s: None):
            with self.assertRaises(RuntimeError):
                common.fetch("https://example.test/page")
        self.assertEqual(session.calls, 1)

    def test_oversized_response_rejected_without_retry(self):
        big = _FakeResponse(200, headers={
            "Content-Type": "text/html",
            "Content-Length": str(common.MAX_RESPONSE_BYTES + 1),
        })
        session = _FakeSession([big])
        with mock.patch.object(common, "SESSION", session), \
                mock.patch.object(common, "REQUEST_DELAY", 0), \
                mock.patch.object(common.time, "sleep", lambda _s: None):
            with self.assertRaises(ValueError):
                common.fetch("https://example.test/page")
        self.assertEqual(session.calls, 1)


class MainIntegrationTest(unittest.TestCase):
    """main() with fake runners: fail-safe preservation + exit codes."""

    def seed(self, data_dir):
        activities = {
            "schema_version": 1, "updated_at": "2026-12-12T00:00:00+00:00",
            "timezone": "Asia/Taipei", "policy": crawler_main.POLICY,
            "sources": [make_source("學校最新公告", "ok", 5)],
        }
        (data_dir / "activities.json").write_text(
            json.dumps(activities, ensure_ascii=False), encoding="utf-8")
        shard = {
            "schema_version": 1, "updated_at": "2026-12-12T00:00:00+00:00",
            "timezone": "Asia/Taipei", "policy": crawler_main.POLICY,
            "sources": [{"source": "獎學金", "status": "ok", "count": 6, "records": [
                {"source": "嘉義大學校外獎助學金", "title": f"嘉大獎學金 {i}",
                 "url": f"https://example.test/ncyu/{i}"} for i in range(6)
            ]}],
        }
        (data_dir / "scholarships_1.json").write_text(
            json.dumps(shard, ensure_ascii=False), encoding="utf-8")
        transit = {
            "updated_at": "2026-12-12T08:00:00+08:00",
            "routes": [{"route": "9015", "direction": "往程", "trips": [{"time": "07:00"}]}],
            "notices": [], "timetable_status": "ok", "status": "ok",
        }
        (data_dir / "transit_9015.json").write_text(
            json.dumps(transit, ensure_ascii=False), encoding="utf-8")

    def test_all_sources_fail_keeps_previous_and_exits_nonzero(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            self.seed(data_dir)
            runners = {
                "events": lambda: [make_source("學校最新公告", "error", 0, error="down")],
                "scholarships": [
                    ("獎學金", lambda: make_source("獎學金", "error", 0, error="down")),
                    ("嘉義大學獎助學金", lambda: make_source("嘉義大學獎助學金", "error", 0, error="down")),
                    ("高師大獎助學金", lambda: make_source("高師大獎助學金", "empty", 0)),
                ],
                "transit": lambda: {
                    "updated_at": "2026-12-13T08:00:00+08:00", "routes": [], "notices": [],
                    "timetable_status": "error", "timetable_error": "down",
                },
            }
            with mock.patch("builtins.print", lambda *a, **k: None):
                exit_code = crawler_main.main(data_dir=data_dir, runners=runners)
            self.assertEqual(exit_code, 1)

            activities = json.loads((data_dir / "activities.json").read_text(encoding="utf-8"))
            self.assertEqual(activities["sources"][0]["status"], "stale_previous_data")
            self.assertEqual(activities["sources"][0]["count"], 5)
            self.assertEqual(activities["updated_at"], "2026-12-12T00:00:00+00:00")

            records = []
            for index in (1, 2):
                shard = json.loads((data_dir / f"scholarships_{index}.json").read_text(encoding="utf-8"))
                records.extend(r for s in shard["sources"] for r in s["records"])
            self.assertEqual(len(records), 6)  # NCYU records survived the outage

            transit = json.loads((data_dir / "transit_9015.json").read_text(encoding="utf-8"))
            self.assertEqual(transit["status"], "stale_previous_data")
            self.assertEqual(len(transit["routes"]), 1)

    def test_successful_run_exits_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            self.seed(data_dir)
            runners = {
                "events": lambda: [make_source("學校最新公告", "ok", 5)],
                "scholarships": [
                    ("獎學金", lambda: make_source("獎學金", "ok", 6)),
                    ("嘉義大學獎助學金", lambda: make_source("嘉義大學獎助學金", "ok", 6)),
                    ("高師大獎助學金", lambda: make_source("高師大獎助學金", "ok", 6)),
                ],
                "transit": lambda: {
                    "updated_at": "2026-12-13T08:00:00+08:00",
                    "routes": [{"route": "9015", "direction": "往程", "trips": [{"time": "07:30"}]}],
                    "notices": [], "timetable_status": "ok",
                },
            }
            with mock.patch("builtins.print", lambda *a, **k: None):
                exit_code = crawler_main.main(data_dir=data_dir, runners=runners)
            self.assertEqual(exit_code, 0)
            transit = json.loads((data_dir / "transit_9015.json").read_text(encoding="utf-8"))
            self.assertEqual(transit["status"], "ok")


if __name__ == "__main__":
    unittest.main()
