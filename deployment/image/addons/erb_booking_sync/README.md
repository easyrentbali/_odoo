# ERP booking draft connector

Version 19.0.1.0.1. LGPL-3.0, under this fork's license. This module is under implementation; the previous module version is installed, and this revision remains paused pending image and hosted acceptance.

The JSON-2 model is `erb.booking.sync`. Its public methods are `companies`, `readback` and `create_draft`. Every method requires `expected_database=accounting_full_gdb_20261218`; operations also require the native company ID. The ERP server retains API keys and explicitly intersects its actor/company grants with the native bot's company permissions. Native record rules apply throughout; financial operations do not use sudo.

`create_draft` accepts one immutable operation key, source document, source revision and company. It creates at most one draft in a single native transaction. The native ledger has unique operation and company/source/kind constraints. Changed source fingerprints require review. Retries read back the original operation before any creation. A short transaction lock serializes repeated operations; a failed transaction rolls back its new draft and ledger together.

Finance must create a company admission record and review each source mapping. Customer, journal, account, currency and explicit tax review are mandatory. Possible legacy invoice/payment matches block creation. Linking an imported document additionally requires an explicit native record selection and the retained GDB checksum/operation checkpoint; displayed numbers never establish identity.

The current adapter supports base-currency drafts and explicitly reviewed untaxed invoices, native payment drafts, credit notes and deposit liability journals. Other tax/FX mappings remain review gates. A credit note does not prove a cash refund. Payment allocation and posting use native Finance controls. Deposit release requires a posted original, reserves previous releases and rejects over-release. Refund and deposit mappings retain their immutable original document references.

The dedicated `ERP booking connector: drafts only` group cannot post account moves or directly set their final state. Native Finance identities retain approval rights. Sync ledgers are immutable and destination links are retained; no posted document is overwritten, cancelled or recreated by this adapter.

Offline policy tests are in `deployment/production/tests/test_booking_sync_policy.py`. Native ORM acceptance is in `booking_sync_native.py` and refuses any database host other than its named isolated test container. It uses labelled reconstructed records in a verified restored copy, rolls back financial fixtures, runs no HTTP server and leaves recurring jobs disabled. Hosted JSON-2/authenticated browser acceptance, genuine booking demonstrations and fresh pre-deployment recovery remain mandatory release gates.

The reference guard includes GDB PI/INV prefixes and parent roots for suffixes. An imported party/date/currency/amount overlap also requires Finance review; it never links by these values. A genuine incoming payment can remain an unallocated draft. Only an explicit original document identity can link an invoice; posting/allocation remain native Finance actions.
