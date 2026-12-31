# Maple-Syrup

Maple-Syrup is a finance-assistant flavor of the Maple AI agent harness.
Install or disable Maple-Syrup as one plugin. Holdings, company research
and price-move reports share a [research skill](modules/maple-syrup/skills/market-research/SKILL.md). All skills share
one setting and one [research role](modules/maple-syrup/SOUL.md). Syrup
provides factual research without investment recommendations. Turning it
off preserves private data. Scheduled reports still require a working
scheduler and data sources.

## Package layout

The repository follows the Maple plugin template. The [Maple catalog](manifest.json)
declares one plugin, its holdings tool and two scheduled jobs. The
[local Codex marketplace](.agents/plugins/marketplace.json) points to the same
[package](modules/maple-syrup/.codex-plugin/plugin.json) and its four skills.
The package also retains its local marketplace for standalone module exports.

To check a release from a Linux Maple checkout with plugin inspection support,
set `plugin` to the absolute path of this repository and run

```sh
python3 -m scripts.plugin_catalog --inspect "$plugin" --revision "$(git -C "$plugin" rev-parse HEAD)"
```

Expect the `maple-syrup` catalog entry. Discovery does not authorize access to
private holdings or start jobs. The deployment controls approval and activation.

## Holdings and research

Holdings accepts partial positions in the private Git repository. The plugin
declares two daily worker tasks in local time. At 06:00 the worker
refreshes the private sheet and cited summaries silently. At 08:00 it
checks for significant changes and reports verified moves over 5% in
either direction. Both tasks use Maple's normal scheduled worker path. A confirmed listing index in ~/syrup/listings.json can supply
missing identifiers. Unresolved holdings stay visible.

For a question about favorable market conditions, compare past results
with ordinary periods and show the downside. State what the comparison
can and cannot tell us. For a percentage alert, agree on the reference
price and check the saved watch. Neither request requires owning the asset.
A watch is separate from the daily report and never places an order.

No data subscription is required to install the package. The worker uses Maple's existing web access for missing data, including
when no market feed is configured. A configured market_file supplies holding-observations/v1
through Maple's existing web relay. Optional sec_cik can specify a CIK or
auto for the existing SEC lookup. Source coverage and successful worker
completion determine whether a daily sheet is complete.

Use the holding-sheet SKILL.md for the exact collection and readback interface.
The tests directory contains isolated developer fixtures. Integrated fixtures
use the matching Maple checkout and runtime. Never target user data.

## License

Maple-Syrup is licensed under the [Apache License 2.0](LICENSE).
The license covers the plugin independently of Maple Core.
