"""Run only in a disposable Maple container with an empty home. No network or model."""
import json
from pathlib import Path
import subprocess
import sys
from zoneinfo import ZoneInfo

root = Path(__file__).resolve().parents[1]
skills = root / "modules/maple-syrup/skills"
sys.path.insert(0, str(skills / "market-research/scripts"))
from verify import sheet, moves, as_time, BASIS

zone = ZoneInfo("America/Toronto")
day = "2026-12-14"
cutoff = as_time(day+"T11:00:00Z")
jobs = json.loads((root / "manifest.json").read_bytes())[0]["schedules"]


def run(script, *args, data=None):
    raw = subprocess.check_output([sys.executable, "-I", str(script), *args],
                                  input=json.dumps(data).encode(), timeout=30)
    return json.loads(raw)


def check(index, expected, date=day, **details):
    job = jobs[index]
    result = run(skills.parent / job["verify"], job["id"],
                 date + ("T13:00:00Z" if index else "T11:00:00Z"), zone.key)
    assert result["status"] == expected, result
    assert all(result[k] == v for k, v in details.items()), result
    print(job["id"], result)


if (sheet.HOME / "syrup").exists():
    raise RuntimeError("Use an empty, disposable container.")
store = skills / "holdings/scripts/holdings.py"
positions = {"schema":"holdings/v1", "holdings":[
    dict(exchange="XNAS", symbol=s, currency="USD", units="2") for s in ("ONE", "TWO", "THREE")]}
saved = run(store, "save", "--expected", "none", data=positions)
revision = saved["revision"]
assert run(store, "read")["document"] == saved["document"]
assert not run(store, "save", "--expected", revision, data=positions)["changed"]
check(0, "unverified")
check(1, "unverified")
evidence = {"coverage":{"from":"2025-01-01T00:00:00Z","through":cutoff.isoformat()}}
for metric, basis in (("price","completed_close"), ("pe","trailing_12_months"), ("market_cap","source_reported")):
    evidence[metric] = dict(status="observed", basis=basis, value="12", unit="ratio" if metric=="pe" else "USD",
                            as_of=cutoff.isoformat(), retrieved_at=cutoff.isoformat(), source="https://example.org/feed")
listings = sheet.holdings_at(revision)
sheet.publish(revision=revision, cutoff=cutoff, local_zone=zone, observations=dict.fromkeys(listings, evidence))
directory = sheet.HOME / "syrup/sheets" / day
payload, digest = sheet.snapshot_content(directory)
check(0, "partial")
sheet.save_summary(cutoff.date(), dict(snapshot_sha256=digest, summaries=[]))
check(0, "verified", holdings=3)
check(0, "unverified", "2026-12-15")
snapshot = directory / "snapshot.json"
original = snapshot.read_bytes()
payload["holdings"].pop()
snapshot.write_text(json.dumps(payload))
check(0, "unverified")
snapshot.write_bytes(original)
check(0, "verified", holdings=3)

data = dict(holdings_revision=revision, holdings=saved["document"], cutoff=day+"T13:00:00Z",
            zone=zone.key, observations={})
reports = moves.HOME / "syrup/moves"
moves.write_report(reports, moves.projection(data, replay=True))
check(1, "unverified")
no_close, _ = moves.write_report(reports, moves.projection(data, replay=False))
check(1, "partial", incomplete=3)
assert no_close.is_dir()
data["observations"] = dict.fromkeys(listings, {"market_status":"closed","calendar_source":"https://example.org/days"})
data["observations"]["XNAS:ONE"] = dict(market_status="completed",
    latest_session="2026-12-11", previous_session="2026-12-10",
    latest_close_at="2026-12-11T21:00:00Z", previous_close_at="2026-12-10T21:00:00Z",
    retrieved_at=data["cutoff"], calendar_sessions=["2026-12-10", "2026-12-11"],
    calendar_source="https://example.org/days",
    history=dict(market_zone="America/New_York", basis=BASIS,
                 source="https://example.org/prices", sessions=[
                    dict(session="2026-12-10",split_adjusted_close="100"),
                    dict(session="2026-12-11",split_adjusted_close="106")]))
moves.write_report(reports, moves.projection(data, replay=False))
check(1, "verified", holdings=3, material=1)
check(1, "unverified", "2026-12-15")
# A new retrieval time creates a distinct report with the same comparisons.
data["observations"]["XNAS:ONE"]["retrieved_at"] = "2026-12-14T13:02:00Z"
_, created = moves.write_report(reports, moves.projection(data, replay=False))
assert created and no_close.is_dir()
check(1, "verified", holdings=3, material=1)
data["observations"]["XNAS:ONE"]["history"]["sessions"][1]["split_adjusted_close"] = "101"
moves.write_report(reports, moves.projection(data, replay=False))
check(1, "unverified")
positions["holdings"][0]["units"] = "3"
run(store, "save", "--expected", revision, data=positions)
check(0, "unverified")
check(1, "unverified")
