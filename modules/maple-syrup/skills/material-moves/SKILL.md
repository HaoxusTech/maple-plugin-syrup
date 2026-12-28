---
name: material-moves
description: Explain a holding's completed-session move with evidence, historical comparisons, and updated portfolio exposures.
---

**Required phases.** Check each listing and its exchange calendar, compare
the latest two completed sessions, save and verify the private report, then
report only qualifying moves. An intraday quote cannot replace a close.
Try another dated source when blocked. If the closes remain uncertain, leave
the comparison incomplete. Read existing results before repeating a write.

Use market-research for missing inputs. Resolve company-only holdings in the private
listing index as described in holding-sheet, even if the earlier job missed them. Run `scripts/morning_report.py --zone ZONE`.
For listings without a reliable feed, add `--research` and pass the
[dated closes](references/closes.md) on stdin. Include the latest two completed
sessions and earlier history when available. Other listings keep their feeds.
Check the saved report against current holdings. Separate verified facts from
attributed opinions. Explain gaps. Historical returns do not predict future returns.

Use the generated private report for the evidence table and comparison
chart. For a user-requested recheck, run `scripts/morning_report.py` with the
saved report's time zone and `--amend` followed by its private directory name.
It reuses the original cutoff. If the result is updated, give the user the
labeled corrected report. If it is unchanged or unconfirmed, relay the
result and keep the earlier report available. This command has no
scheduled Slack notice. Label historical replays and keep them out of scheduled alert
delivery. A quiet or closed market needs no routine alert. Do not say a
check succeeded if the expected observations were unavailable.

For the scheduled run, follow the [readback examples](../market-research/SKILL.md)
for `syrup-moves`. Retain verified results and identify any remaining gaps.
