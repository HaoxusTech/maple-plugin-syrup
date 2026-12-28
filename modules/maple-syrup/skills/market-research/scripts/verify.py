"""Read back one scheduled Syrup artifact. Never fetch, regenerate or publish."""
from datetime import time
import json
from pathlib import Path
import subprocess
import sys
from zoneinfo import ZoneInfo

skills = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(skills / name / "scripts") for name in ("holding-sheet", "material-moves")]
import sheet
import moves
from market_rows import normalize_metric, window_starts
from move_calc import BASIS, as_time, decimal, qualifies


def sheet_result(day, unresolved, due, zone):
    directory = sheet.HOME / "syrup" / "sheets" / day
    sheet.private(directory)
    if any((directory / name).is_symlink() for name in ("snapshot.json", "summary.json")):
        raise ValueError("Unexpected report link")
    data, digest = sheet.snapshot_content(directory)
    data = sheet.with_summary(directory, data, digest)
    rows = data["holdings"]
    if data["schema"] != "holding-sheet/v1" or data["unresolved"] != unresolved:
        raise ValueError("Unexpected sheet")
    missing = 0
    for row in rows:
        for metric in sheet.METRICS:
            value = normalize_metric(row["metrics"][metric], cutoff=due, currency=row["currency"], kind=metric)
            missing += value["status"] not in ("observed", "not_applicable")
    windows = set(window_starts(due, zone))
    if any(set(row["news"]) != windows for row in rows):
        raise ValueError("Missing news windows")
    summary = data.get("summary_status", "pending")
    return data, rows, {"missing_metrics": missing, "summaries": summary}, bool(
        missing or unresolved or summary != "completed")


def move_result(day, revision, due, unresolved):
    directory = moves.HOME / "syrup" / "moves"
    sheet.private(directory)
    reports = []
    for path in directory.glob(day + "-*"):
        report = moves.read_report(directory, path.name)
        if (report["mode"] == "completed_session" and not report.get("amends")
                and report["holdings_revision"] == revision and as_time(report["cutoff"]) == due):
            reports.append(report)
    # Preserve older attempts. A single stored report must cover every
    # confirmed comparison. Never combine partial attempts into a new report.
    def confirmed(report):
        return {row["instrument_id"]: {k: v for k, v in row.items() if k != "retrieved_at"}
                for row in report["results"] if row["status"] != "incomplete"}

    data = max(reports, key=lambda report: len(confirmed(report)))
    best = confirmed(data)
    for report in reports:
        if any(best.get(key) != row for key, row in confirmed(report).items()):
            raise ValueError("Conflicting saved comparisons")
    rows = data["results"]
    if sum(row["instrument_id"] is None for row in rows) != len(unresolved):
        raise ValueError("Unaccounted holdings")
    for row in rows:
        if row["status"] in ("within_threshold", "material"):
            if (row["basis"] != BASIS
                    or not as_time(row["previous_close_at"]) < as_time(row["latest_close_at"]) <= due
                    or qualifies(decimal(row["latest_close"]), decimal(row["previous_close"]))
                    != (row["status"] == "material")):
                raise ValueError("Unconfirmed close comparison")
    gaps = sum(row["status"] not in ("closed", "within_threshold", "material") for row in rows)
    return data, [r for r in rows if r["instrument_id"]], {
        "incomplete": gaps, "material": sum(r["status"] == "material" for r in rows)}, bool(gaps)


def verify(job, due, zone):
    local = due.astimezone(zone)
    day = local.date().isoformat()
    if local.time() != {"syrup-sheet": time(6), "syrup-moves": time(8)}[job]:
        raise ValueError("Unexpected scheduled time")
    revision = sheet.current_revision()
    expected, unresolved = sheet.listings(revision)
    if job == "syrup-sheet":
        data, rows, detail, partial = sheet_result(day, unresolved, due, zone)
    else:
        data, rows, detail, partial = move_result(day, revision, due, unresolved)
    if (data["zone"] != zone.key or data["local_date"] != day or as_time(data["cutoff"]) != due
            or data["holdings_revision"] != revision or sheet.current_revision() != revision
            or len(rows) != len(expected)
            or {row["instrument_id"]: row["currency"] for row in rows} != expected):
        raise ValueError("Saved report does not match the scheduled portfolio")
    return {"status": "partial" if partial else "verified", "holdings": len(expected) + len(unresolved),
            "unresolved": len(unresolved), **detail}


if __name__ == "__main__":
    try:
        result = verify(sys.argv[1], as_time(sys.argv[2]), ZoneInfo(sys.argv[3]))
    except (IndexError, KeyError, OSError, ValueError, TypeError, AttributeError, subprocess.SubprocessError):
        result = {"status": "unverified"}
    print(json.dumps(result))
