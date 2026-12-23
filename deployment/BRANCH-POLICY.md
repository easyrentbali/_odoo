# Branch and source policy

Version: 1.1.0, 23 December 2026.

`main` is the maintained Easy Rent default, based on upstream `20.0`.
`20.0` is the matching upstream-version branch. `easyrent-19`, `19.0`, and the
pre-upgrade `main` history remain available as the supported runtime baseline.
GitHub's parent-default comparison may show commits ahead and no commits behind;
the Easy Rent history and deployment overlays are retained intentionally.

Original Easy Rent source is retained at `recovery/pre-main-20261223`.
Supported-release integration commit: `27ac28526f938df8af64c50dadf74a1d01b2b2ef`.
Reviewed upstream snapshot: `0b7512391325418e9a17905ba6640aab8725f65f`.
All prior custom source remains reachable and deployment overlays were byte-identical
after the upstream merge. This is source synchronization, not a runtime upgrade:
the image Dockerfile and runtime locks remain authoritative for deployed versions.
The newly synchronized application core has not had fresh full hosted qualification.

Open future feature and supported-release update PRs against `main`.
Keep deployed image and database migration qualification separate from branch sync.
Keep credentials, databases, private exports, screenshots and PDFs outside Git.
No branch synchronization triggers database migration or financial posting.
