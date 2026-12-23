# Self-hosted utilities for subscription renewals and pantry stock

Status: proposed in #1351.

Update, Dec 2026: Karakeep replaced Linkwarden, which has been removed from the cluster.

## Context

BentoPDF and IT-Tools cover PDF and general-purpose utilities. Draw.io, Excalidraw and Mermaid
cover diagramming. The next additions should fill a household workflow missing from the
[app inventory](../apps.md). Each stateful app adds upgrades, backups and ongoing maintenance
on a single-node cluster.

## Decision

| Candidate | Decision | Fit with the existing cluster |
| --- | --- | --- |
| Linkding | Reject | Karakeep and Linkwarden already collect, organize and search bookmarks. A third bookmark store splits that workflow. |
| Memos | Reject | Quick, chronological notes offer a different interface, but Joplin and the existing knowledge bases already cover personal notes and shared documentation. |
| Wallos | Choose | Adds a dedicated calendar and reminders for upcoming subscription renewals, alongside the general budgeting and transaction workflows in Actual and Firefly III. |
| Grocy | Choose | Adds quantities on hand, barcode-based stock entry, expiry tracking and restocking. Keep recipes and meal planning in Tandoor and durable household assets in Homebox. |
| Mealie | Reject | Tandoor already handles recipe management, meal planning and shopping lists. |
| Dozzle | Reject | A live log tail is convenient, but Alloy, Loki and Grafana already provide centralized logs and search, including retained logs. |
| Homarr | Reject | Homepage already gives users a launch page for services. Another dashboard would require maintaining the same links and integrations. |

[Wallos upstream](https://github.com/ellite/Wallos) · [Grocy upstream](https://grocy.info/)

## Consequences

Wallos will focus on forward-looking renewals with manual entry and optional reminders.
Grocy will start with pantry stock. Its value depends on recording stock as it comes in and
gets used. Both hold private household data and require internal routes, scoped network access,
Gatus checks and VolSync backups.

Each app has its own implementation issue and will ship in a separate PR. The implementation
PRs will include post-merge setup and backup checks for Tor.

- [Wallos implementation (#1524)](https://github.com/TorStava/home-ops/issues/1524)
- [Grocy implementation (#1525)](https://github.com/TorStava/home-ops/issues/1525)
