from __future__ import annotations

import copy
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from crawlers.events import run as run_events
from crawlers.scholarships import run as run_scholarships
from crawlers.ncyu_scholarships import run as run_ncyu_scholarships
from crawlers.nknu_scholarships import run as run_nknu_scholarships
from crawlers.transit import run as run_transit

ROOT = Path(__file__).parent
DATA = ROOT / "data"

POLICY = "不去重；來源失敗時保留上次成功資料；原文優先於摘要。"
SHARD_COUNT = 2
MAX_SHARD_BYTES = 90 * 1024 * 1024
# A source that suddenly returns less than this fraction of its previous
# record count (when it previously had at least DROP_MIN_PREVIOUS records)
# is treated as a partial failure rather than a genuine mass expiry.
DROP_RATIO = 0.5
DROP_MIN_PREVIOUS = 5
# Timestamp fields that change every run even when the data does not; they
# are ignored when deciding whether content (and therefore updated_at)
# actually changed.
VOLATILE_KEYS = {"updated_at", "last_checked", "checked_at", "last_attempt", "run_at"}

SCHOLARSHIP_SOURCE_ORDER = ["獎學金", "嘉義大學獎助學金", "高師大獎助學金"]


class ShardTooLargeError(RuntimeError):
    """Raised before writing when a scholarship shard would be too large."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def load_previous(path):
    """Read a previous dataset JSON file; return an empty dataset on failure."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return {"updated_at": None, "sources": []}
    if not isinstance(data, dict):
        return {"updated_at": None, "sources": []}
    data.setdefault("updated_at", None)
    if not isinstance(data.get("sources"), list):
        data["sources"] = []
    return data


def top_level_scholarship_source(record, fallback="獎學金"):
    """Map a scholarship record's (sub-)source to its top-level source name.

    Records inside the shards carry sub-source names such as
    「嘉義大學校外獎助學金」 or 「嘉義大學院系獎助學金（管理學院）」, while the
    crawler entry points report 「嘉義大學獎助學金」 / 「高師大獎助學金」 /
    「獎學金」.  Grouping must use the top-level name or the fail-safe merge
    can never find the previous records for a failed source.
    """
    source = (record or {}).get("source") or ""
    if source.startswith("嘉義大學"):
        return "嘉義大學獎助學金"
    if source.startswith("高師大") or source.startswith("高雄師範"):
        return "高師大獎助學金"
    if source:
        return source
    return fallback or "獎學金"


def load_previous_scholarships(data_dir=DATA):
    """Rebuild the previous scholarship dataset.

    The published data lives in ``scholarships_1.json`` / ``scholarships_2.json``
    shards (``scholarships.json`` is deleted after sharding), so the previous
    records must be reconstructed from the shards and regrouped by source.
    A leftover ``scholarships.json`` from an interrupted run, when it holds
    records, is preferred because it already has the source grouping.
    """
    data_dir = Path(data_dir)
    legacy = load_previous(data_dir / "scholarships.json")
    if any(source.get("records") for source in legacy.get("sources", [])):
        return legacy

    grouped: dict[str, list] = {}
    seen_records = set()
    updated_at = None
    for shard_path in sorted(data_dir.glob("scholarships_*.json")):
        shard = load_previous(shard_path)
        if shard.get("updated_at") and (updated_at is None or shard["updated_at"] > updated_at):
            updated_at = shard["updated_at"]
        for source in shard.get("sources", []):
            fallback = source.get("source") or "獎學金"
            for record in source.get("records", []) or []:
                if not isinstance(record, dict):
                    continue
                # Guard against the same record appearing in two shards.
                fingerprint = json.dumps(record, ensure_ascii=False, sort_keys=True)
                if fingerprint in seen_records:
                    continue
                seen_records.add(fingerprint)
                grouped.setdefault(top_level_scholarship_source(record, fallback), []).append(record)

    names = [name for name in SCHOLARSHIP_SOURCE_ORDER if name in grouped]
    names += [name for name in grouped if name not in SCHOLARSHIP_SOURCE_ORDER]
    return {
        "updated_at": updated_at,
        "sources": [
            {"source": name, "status": "ok", "count": len(grouped[name]), "records": grouped[name]}
            for name in names
        ],
    }


def _stale_reason(fresh_item, previous_records):
    """Return why fresh data should not replace previous data, or None."""
    if not previous_records:
        return None
    status = fresh_item.get("status")
    fresh_count = len(fresh_item.get("records") or [])
    if status == "error":
        return "error"
    if status == "empty" or fresh_count == 0:
        return "empty"
    if (
        len(previous_records) >= DROP_MIN_PREVIOUS
        and fresh_count < DROP_RATIO * len(previous_records)
    ):
        # Covers partial results and implausible "ok" results alike: losing
        # more than half the records in one run almost always means the
        # source page changed shape or was truncated, not that half the
        # announcements genuinely disappeared within the hour.
        return "partial_drop"
    return None


def merge_fail_safe(previous, fresh):
    """Merge fresh per-source results over the previous dataset.

    A source that errors, returns nothing, or drops to less than half its
    previous record count keeps its previous records, marked
    ``stale_previous_data`` so the site/run status can show the data is old.
    """
    previous = previous or {}
    old = {x.get("source"): x for x in previous.get("sources", []) if isinstance(x, dict)}
    fresh = list(fresh or [])
    if not fresh:
        # The whole crawl failed before producing per-source results.
        merged = []
        for item in previous.get("sources", []):
            keep = copy.deepcopy(item)
            keep["status"] = "stale_previous_data"
            keep["count"] = len(keep.get("records") or [])
            keep.setdefault("last_error", "crawl produced no results")
            merged.append(keep)
        return merged

    merged = []
    for item in fresh:
        item = dict(item)
        item["records"] = list(item.get("records") or [])
        item["count"] = len(item["records"])
        old_item = old.get(item.get("source")) or {}
        old_records = old_item.get("records") or []
        reason = _stale_reason(item, old_records)
        if reason:
            keep = copy.deepcopy(old_item)
            keep["records"] = copy.deepcopy(old_records)
            keep["count"] = len(old_records)
            keep["status"] = "stale_previous_data"
            keep["stale_reason"] = reason
            keep["fresh_count"] = len(item["records"])
            keep["last_attempt"] = item.get("checked_at")
            keep["last_error"] = item.get("error") or (
                f"fresh result discarded ({reason}: {len(item['records'])} records, "
                f"previous {len(old_records)})"
            )
            if item.get("warnings"):
                keep["warnings"] = item["warnings"]
            merged.append(keep)
        else:
            merged.append(item)
    return merged


def _strip_volatile(value):
    if isinstance(value, dict):
        return {k: _strip_volatile(v) for k, v in value.items() if k not in VOLATILE_KEYS}
    if isinstance(value, list):
        return [_strip_volatile(v) for v in value]
    return value


def content_fingerprint(value) -> str:
    """Stable fingerprint of dataset content, ignoring run timestamps."""
    return json.dumps(_strip_volatile(value), ensure_ascii=False, sort_keys=True)


def atomic_write_json(path, data) -> bool:
    """Write JSON via a temp file + os.replace so readers never see a
    half-written file.  Returns True when the file content changed."""
    path = Path(path)
    payload = json.dumps(data, ensure_ascii=False, indent=2)
    try:
        if path.read_text(encoding="utf-8") == payload:
            return False
    except Exception:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.tmp")
    try:
        with tmp_path.open("w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return True


def _sources_fingerprint(sources) -> str:
    """Fingerprint of the records themselves, ignoring per-source run
    metadata (status, checked_at, warnings, ...) that changes every run.
    Previous scholarship sources reconstructed from shards only carry
    source/status/count/records, so comparing whole source dicts would
    never match and updated_at would churn hourly."""
    entries = [
        {"source": source.get("source"), "records": source.get("records") or []}
        for source in sources or []
        if source.get("records")
    ]
    entries.sort(key=lambda entry: entry["source"] or "")
    return content_fingerprint(entries)


def build_dataset(previous, fresh):
    """Build a dataset dict, reusing the previous updated_at when the
    merged records are unchanged (apart from run timestamps)."""
    sources = merge_fail_safe(previous, fresh)
    updated_at = _now_iso()
    if previous and previous.get("updated_at"):
        if _sources_fingerprint(sources) == _sources_fingerprint(previous.get("sources", [])):
            updated_at = previous["updated_at"]
    return {
        "schema_version": 1,
        "updated_at": updated_at,
        "timezone": "Asia/Taipei",
        "policy": POLICY,
        "sources": sources,
    }


def write_dataset(filename, fresh, data_dir=DATA, previous=None):
    data_dir = Path(data_dir)
    if previous is None:
        previous = load_previous(data_dir / filename)
    result = build_dataset(previous, fresh)
    atomic_write_json(data_dir / filename, result)
    return result


def build_shard_payloads(sources, updated_at, max_bytes=MAX_SHARD_BYTES):
    """Split scholarship sources into size-balanced shard payloads.

    Returns a list of ``(filename, shard_dict, serialized_bytes)``.  Raises
    ShardTooLargeError *before* anything is written when a shard would
    exceed ``max_bytes``.  Each shard keeps per-source entries (with the
    source's real status, including stale_previous_data) instead of one
    synthetic always-ok entry.
    """
    tagged = []  # (top_level_source, status, record)
    empty_sources = []
    for source in sources:
        records = source.get("records") or []
        if not records:
            empty_sources.append(source)
        for record in records:
            tagged.append((source.get("source"), source.get("status", "ok"), record))

    buckets: list[list] = [[] for _ in range(SHARD_COUNT)]
    sizes = [0] * SHARD_COUNT
    for entry in tagged:
        payload_size = len(
            json.dumps(entry[2], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        )
        target = min(range(SHARD_COUNT), key=lambda i: sizes[i])
        buckets[target].append(entry)
        sizes[target] += payload_size

    payloads = []
    for index, bucket in enumerate(buckets, start=1):
        grouped: dict[str, dict] = {}
        for source_name, status, record in bucket:
            entry = grouped.setdefault(
                source_name,
                {"source": source_name, "status": status, "count": 0, "records": []},
            )
            entry["records"].append(record)
            entry["count"] = len(entry["records"])
        shard_sources = list(grouped.values())
        if index == 1:
            # Keep zero-record sources visible (with their status) in shard 1.
            for source in empty_sources:
                shard_sources.append(
                    {
                        "source": source.get("source"),
                        "status": source.get("status", "empty"),
                        "count": 0,
                        "records": [],
                    }
                )
        if not shard_sources:
            shard_sources = [{"source": "獎學金", "status": "empty", "count": 0, "records": []}]
        shard = {
            "schema_version": 1,
            "updated_at": updated_at,
            "timezone": "Asia/Taipei",
            "policy": POLICY,
            "sources": shard_sources,
        }
        serialized = json.dumps(shard, ensure_ascii=False, indent=2).encode("utf-8")
        if len(serialized) >= max_bytes:
            raise ShardTooLargeError(
                f"scholarships_{index}.json would be {len(serialized)} bytes "
                f"(limit {max_bytes}); keeping previous shards."
            )
        payloads.append((f"scholarships_{index}.json", shard, serialized))
    return payloads


def merge_transit(previous, fresh):
    """Merge a fresh transit result over the previous timetable.

    Fresh data with no routes never overwrites a previous timetable that has
    routes, and is never labelled ok.  When there is no previous timetable
    either, the fresh result (e.g. the official timetable image notice) is
    published with its real status (image_only / error).
    """
    previous = previous if isinstance(previous, dict) else {}
    fresh = dict(fresh or {})
    fresh_routes = fresh.get("routes") or []
    previous_routes = previous.get("routes") or []

    if fresh_routes:
        result = fresh
        result["status"] = "ok"
    elif previous_routes or (previous.get("notices") and not fresh.get("notices")):
        # Keep the previous timetable (or, when there never were routes,
        # the previous timetable-image notices) rather than publishing an
        # empty result.
        result = copy.deepcopy(previous)
        # Notices may still be newer even when the timetable fetch failed.
        if fresh.get("notices"):
            result["notices"] = fresh["notices"]
        result["status"] = "stale_previous_data"
        result["timetable_status"] = fresh.get("timetable_status", "error")
        error = fresh.get("timetable_error") or fresh.get("notice_fetch_error")
        if error:
            result["last_error"] = error
            result["timetable_error"] = error
        if fresh.get("timetable_note"):
            result["timetable_note"] = fresh["timetable_note"]
    else:
        result = fresh
        result.setdefault("routes", [])
        result.setdefault("notices", [])
        result["status"] = fresh.get("timetable_status") or "error"

    # Timetable/notices unchanged apart from timestamps and status fields:
    # keep the previous updated_at so hourly runs do not produce noise
    # commits.
    def _transit_fingerprint(data):
        return content_fingerprint(
            {
                key: value
                for key, value in (data or {}).items()
                if key
                not in {
                    "status",
                    "timetable_status",
                    "timetable_error",
                    "timetable_note",
                    "last_error",
                }
            }
        )

    if previous.get("updated_at") and _transit_fingerprint(result) == _transit_fingerprint(previous):
        result["updated_at"] = previous["updated_at"]
    return result


def _source_succeeded(item) -> bool:
    return item.get("status") in ("ok", "partial") and bool(item.get("records"))


def _error_source(source, exc):
    return {
        "source": source,
        "status": "error",
        "checked_at": _now_iso(),
        "count": 0,
        "records": [],
        "error": str(exc),
    }


def main(data_dir=DATA, runners=None) -> int:
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    runners = runners or {}
    events_runner = runners.get("events", run_events)
    scholarship_runners = runners.get(
        "scholarships",
        [
            ("獎學金", run_scholarships),
            ("嘉義大學獎助學金", run_ncyu_scholarships),
            ("高師大獎助學金", run_nknu_scholarships),
        ],
    )
    transit_runner = runners.get("transit", run_transit)

    errors: list[str] = []

    # --- Activities -------------------------------------------------------
    previous_activities = load_previous(data_dir / "activities.json")
    try:
        fresh_events = events_runner()
    except Exception as exc:  # whole-crawl failure: keep previous as stale
        errors.append(f"events: {exc}")
        fresh_events = [
            _error_source(source.get("source"), exc)
            for source in previous_activities.get("sources", [])
        ]
    events = build_dataset(previous_activities, fresh_events)

    # --- Scholarships -----------------------------------------------------
    previous_scholarships = load_previous_scholarships(data_dir)
    fresh_scholarships = []
    for source_name, runner in scholarship_runners:
        try:
            fresh_scholarships.append(runner())
        except Exception as exc:
            errors.append(f"scholarships/{source_name}: {exc}")
            fresh_scholarships.append(_error_source(source_name, exc))
    # The NCHU scholarship source is the university internal list; tag it
    # explicitly for profile filtering.
    for source in fresh_scholarships:
        if source.get("source") == "獎學金":
            for record in source.get("records", []) or []:
                record.setdefault("school_scope", "nchu")
    scholarships = build_dataset(previous_scholarships, fresh_scholarships)

    shard_payloads = None
    try:
        shard_payloads = build_shard_payloads(
            scholarships["sources"], scholarships["updated_at"]
        )
    except ShardTooLargeError as exc:
        # Checked before writing: previous shards stay untouched and the
        # rest of the run (activities/transit/run_status) still publishes.
        errors.append(str(exc))

    # --- Transit ----------------------------------------------------------
    transit_path = data_dir / "transit_9015.json"
    previous_transit = {}
    try:
        loaded = json.loads(transit_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            previous_transit = loaded
    except Exception:
        previous_transit = {}
    try:
        fresh_transit = transit_runner()
    except Exception as exc:
        errors.append(f"transit: {exc}")
        fresh_transit = {
            "source": previous_transit.get("source", "臺灣公路客運即時動態資訊網（官方時刻表）"),
            "source_url": previous_transit.get("source_url", "https://www.taiwanbus.tw/eBUSPage/"),
            "operator_url": previous_transit.get("operator_url", "https://www.tcbus.com.tw/"),
            "updated_at": _now_iso(),
            "routes": [],
            "notices": [],
            "notice": previous_transit.get(
                "notice", "班次可能因日期、例假日及業者調度調整；出發前請以官方即時資訊為準。"
            ),
            "timetable_status": "error",
            "timetable_error": str(exc),
        }
    transit = merge_transit(previous_transit, fresh_transit)

    # --- Publish (all payloads validated above; writes are atomic) --------
    atomic_write_json(data_dir / "activities.json", events)
    if shard_payloads is not None:
        for filename, shard, _serialized in shard_payloads:
            atomic_write_json(data_dir / filename, shard)
        (data_dir / "scholarships.json").unlink(missing_ok=True)
    atomic_write_json(transit_path, transit)

    report = {
        "run_at": _now_iso(),
        "events": [
            {
                "source": s.get("source"),
                "status": s.get("status"),
                "count": s.get("count", len(s.get("records") or [])),
                "error": s.get("error") or s.get("last_error"),
            }
            for s in events["sources"]
        ],
        "scholarships": [
            {
                "source": s.get("source"),
                "status": s.get("status"),
                "count": s.get("count", len(s.get("records") or [])),
                "error": s.get("error") or s.get("last_error"),
                "warnings": s.get("warnings", []),
                "detail_pages_fetched": s.get("detail_pages_fetched"),
                "internal_categories_crawled": s.get("internal_categories_crawled"),
                "department_boards_crawled": s.get("department_boards_crawled"),
                "attachment_count": s.get("attachment_count"),
            }
            for s in scholarships["sources"]
        ],
        "transit": {
            "status": transit.get("status", "error"),
            "timetable_status": transit.get("timetable_status"),
            "routes": len(transit.get("routes") or []),
            "notice_count": len(transit.get("notices") or []),
            "error": transit.get("timetable_error") or transit.get("last_error"),
        },
        "errors": errors,
    }
    atomic_write_json(data_dir / "run_status.json", report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(
        "Scholarship shards:",
        [(p.name, p.stat().st_size) for p in sorted(data_dir.glob("scholarships_*.json"))],
    )

    # Exit non-zero when nothing fresh succeeded (so the scheduled workflow
    # goes red instead of silently committing stale data forever) or when
    # the shards could not be published.
    any_fresh_success = (
        any(_source_succeeded(s) for s in fresh_events)
        or any(_source_succeeded(s) for s in fresh_scholarships)
        or bool(fresh_transit.get("routes"))
        or (
            fresh_transit.get("timetable_status") == "image_only"
            and bool(fresh_transit.get("notices"))
        )
    )
    if shard_payloads is None or not any_fresh_success:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
