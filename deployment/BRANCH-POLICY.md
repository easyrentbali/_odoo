# Branch and source policy

Version: 1.0.0, 23 December 2026.

`main` is the maintained Easy Rent default, based on upstream `19.0`.
`easyrent-19` remains available as the compatibility/review branch.
Do not merge another major release or upstream develop/master to clear a fork banner.
GitHub may compare our main with the parent default instead of the compatible release.
Use an explicit `19.0` comparison for maintenance.

Original Easy Rent source is retained at `recovery/pre-main-20261223`.
Supported-release integration commit: `468d5e965dc7991797f1147455b4a8be4e0bec07`.
Reviewed upstream snapshot: `ee4370acb7cb176e6149db8e4eef7463ea151049`.
All prior custom source remains reachable and deployment overlays were byte-identical
after the upstream merge. This is source synchronization, not a runtime upgrade:
the image Dockerfile and runtime locks remain authoritative for deployed versions.
The newly synchronized application core has not had fresh full hosted qualification.

Open future feature and supported-release update PRs against `main`.
Use a separate explicit version-evaluation branch for major-version migration.
Keep credentials, databases, private exports, screenshots and PDFs outside Git.
No branch synchronization triggers database migration or financial posting.
