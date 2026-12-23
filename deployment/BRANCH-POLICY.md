# Branch and source policy

Version: 1.2.0, 23 December 2026.

The GitHub default branch is `20.0`, matching the official Odoo upstream default.
This fork's candidate branch is based directly on upstream commit
`00591b69d9281a21690f083be7d190913f9f1f36` and contains 25 Easy Rent-authored
commits. The matching upstream tip is an ancestor, so the branch is zero behind
and its ahead count represents only Easy Rent commits. This PR targets
`20.0`; after merge, `20.0` remains the maintained default.

The prior `easyrentbali/odoo` repository is preserved unchanged as the history
and supported Odoo 19 runtime baseline. Its `easyrent-19` branch, recovery tag,
and deployed image/database remain separate. This clean source branch is not a
runtime upgrade: the image Dockerfile and runtime locks remain authoritative for
deployed versions, and the Odoo 20 core has not had fresh full hosted qualification.

Open future feature and supported-release update PRs against `20.0`.
Keep deployed image and database migration qualification separate from branch sync.
Keep credentials, databases, private exports, screenshots and PDFs outside Git.
No branch synchronization triggers database migration or financial posting.
