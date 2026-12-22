# Easy Rent accounting on Zeabur OSS

Approved deployment of the retained ERPNext 16.62.0 and Odoo 19 Community images
with original and full GDB datasets. No import or business posting is replayed.

## Guarded operations

`access.py` pins the API server and cluster UID. Mutations are restricted to
`accounting-erpnext`, `accounting-odoo`, the dedicated retained StorageClass and
the restricted accounting certificate issuer. Credentials are data-only private
inputs under `~/.local/state/accounting-trial/zeabur-production/`, never source.

Run the scripts from this checkout using Python 3. Recovery copies are distinct
from the stopped local application volumes. `dump_copies.py` produces fresh
logical backups and scratch-restores every database. `provision.py prepare`
creates private storage/database staging. `provision.py restore` retains exact
operation checkpoints and refuses to overwrite uncertain nonempty databases.
After a disconnect, `readback.py` compares every table and can adopt a matching
checkpoint using `--adopt-exact`. It never reruns a financial import.

`configure_destination.py` changes only destination connection settings, native
DB grants, host URLs and outgoing-email/cron controls. `verify_files.py` verifies
all retained regular files and symlinks; three ERP destination configuration
files are explicit exceptions. `admission.py` checks current CPU reservations
and both actual/reserved memory before application startup. A failure requires
review; do not evict unrelated workloads or buy capacity automatically.

## Dataset selection

Full GDB is the default. Both applications expose `/original-trial` and
`/full-data`. ERP uses a durable HttpOnly selection cookie; Odoo uses explicit
allowlisted database selection with database listing disabled. Native accounts
are preserved. PT AIZE example documents remain unposted; no real-company
intercompany automation is enabled.

## Persistence and recovery limits

Single replicas use dedicated RWO Longhorn volumes with Retain and one storage
replica. This is not high availability. Preserve local cold and logical backups
independently. No recurring backup schedule is installed. Never delete a PVC or
local recovery volume while diagnosing a failed acceptance check.

The operation receipts record immutable image/source IDs, restored table counts,
file hashes, resource identities and actual acceptance results. An image build,
HTTP success or old trial screenshot does not establish hosted acceptance.

## Isolated BCA hosted qualification

Deployment tooling 1.0.12 adds `bca_qa_host.py` and `bca_qa_seed.py` for a
separate, least-privilege sample database. Capacity checks retain a 512 MiB
margin and refuse an existing operation without its checkpoint. The dedicated
QA certificate issuer preserves the platform issuer's existing selectors.
Never seed or import reconstructed statements in either live dataset.

Run the hosted checks with the existing private PDF-tool Python environment:
`tests/bca_hosted.py`, then `tests/bca_match_hosted.py`. All imports and Finance
matching use native UI controls; RPC helpers admit read methods only. A lost
response is resolved by the original statement/line readback before any retry.
The source revision and image digest remain distinct from these test scripts.

QA web assets are disposable; new sample attachments use isolated database
storage (`ir_attachment.location=db`). Before stopping QA, export its four
original sources privately, verify their recorded hashes and verify those same
database bytes after pod deletion. The first file-storage fixture failed that
retention check; retain its evidence, do not reuse it as a passing result. The
`retained-v2` fixture and new receipts keep that failure separate.

The December 23 hosted check accepted four formats/36 rows, preserved repeated
rows, required explicit OCR confirmation and matched an existing Rp1,000,000
sample receipt with balanced entries and zero duplicate payments. Both live
applications, original filestores and imported books were unchanged. This does
not establish genuine live bank reconciliation or booking-sync acceptance.

## Manual recovery

Keep the entire private `final-backups/<timestamp>/` directory together with its
`receipt.private.json` and each application's `*-runtime.private.json`. Database
members are MariaDB `.sql`/`.sql.gz` and PostgreSQL custom-format `.pgdump`; file
members contain both ERP sites or both Odoo filestores. The receipt records each
member's SHA256 and complete table-count controls. Interrupted files are retained
for diagnosis and are never selected as successful backup members.

For an authorized restore, create new isolated database/file targets with the
recorded engine and application image digests. Verify every receipt checksum
first. Restore MariaDB SQL (`gzip -dc` for `.sql.gz`) with the matching preserved
users, or use `pg_restore --exit-on-error` into each named PostgreSQL database.
Extract the matching file archive with its original ownership. Restore the
private runtime configuration, ERP encryption keys and database credentials;
never generate replacements or replay `bench new-site`, Odoo initialization or
financial import/posting jobs. Compare every table and file hash, then run the
native/full/original and hosted regressions before enabling an ingress. A failed
restore must retain its evidence and must not overwrite the current databases.

`final_backup.py --resume` resumes only completed members whose local checksum
and recorded scratch restore still match. New incomplete SQL streams are not
adopted. MariaDB dumps are compressed beside the source before transfer, checked
against the source checksum and gzip CRC/footer, then independently restored.
No recurring backup service or schedule is installed.

Kubernetes exec transfer may terminate without a complete gzip stream. File
archives are created remotely, then read in bounded 4MiB chunks with exact
length and final SHA256 checks before archive parsing and scratch extraction.
The client uses supported SPDY exec transport; a successful process exit alone
does not certify a complete backup.

Zeabur namespaces use the native `zeabur.com/project=true` model. The platform
dashboard redirects to its existing identity/passkey login. Resource registration
can be verified through the approved Kubernetes admin connection; interactive
owner dashboard visibility requires that login and is reported separately.

Before restoring service, apply the private `destination-safety.private.json`
overlay packaged with the final snapshot, or run `configure_destination.py`
against restored staging. Both ERP site configurations must have
`pause_scheduler=1` and `mute_emails=1`; Odoo cron/mail-server records remain
disabled. The original ERP trial's recurring template is retained with its
original database setting, while the destination file flag pauses execution.
For a running destination, the narrow command
`configure_destination.py erpnext --pause-live-schedulers` changes these two
configuration flags only. Do not enable unattended jobs during recovery.

## Finding the full GDB records in Odoo

Open https://odoo.intra.easyrentbali.com/full-data and sign in with the existing
Finance/admin account. Select **PT EBM** in the company selector. The first page
may be Discuss; use the app menu → **Akuntansi → Pelanggan → Faktur**. The direct
invoice route after login is https://odoo.intra.easyrentbali.com/odoo/customer-invoices.
The migrated PT EBM books contain 6,188 posted customer invoices and 753 posted
vendor bills. The invoice list also contains a separately labelled unposted
illustration. PT AIZE is the illustrative company, with no imported EBM ledger.

The dashboard's built-in **Penjualan** and **Pembelian** journals are empty;
imported documents use **Zahir Trial Sales**, **Zahir Trial Purchases** and
**Zahir Trial Journal**, retained legacy journal names within the full database.
These cards appear farther down the dashboard. A journal-specific empty screen
does not establish missing source data. The normal invoice menu shows all
permitted journals; check the selected company, dataset and active filters.
No data reimport or journal renaming is required to reach these records.

### Draft connector access

After module installation, run `python3 deployment/production/sync_access.py odoo` from this fork. It checks the ready immutable image and full-data database, creates only a dedicated PT EBM draft-only account, and leaves company submissions disabled. Existing Finance/admin credentials are never rotated. The private native checkpoint and operator state retain the one-time credential; a retry verifies the existing identity/key instead of issuing another key. An inconsistent checkpoint is a recovery gate. Odoo keys expire after 90 days; renewal is an explicit operator action, not an unattended job. Do not commit or copy the private checkpoints into images.

Cash refunds use `kind=refund, refundMode=cash` and require the exact original incoming payment identity plus its Finance-reviewed native mapping. A credit note uses the existing invoice reversal flow. Both create drafts and require native Finance approval; a cash refund never creates a credit note or silently changes invoice allocations. Previous refunds reserve the original receipt amount, including drafts.
