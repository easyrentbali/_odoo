# BCA normalization

## 1.0.0 — unreleased

Added a bounded, separate Python parser for BCA CSV/XLSX/text PDF/printed scans, local Tesseract OCR, exact money/direction/date/balance/account checks, physical provenance and explicit human correction/confirmation.12isolated tests pass with91.96% executable-line coverage and no skipped OCR tests. Dependencies and platform OCR versions are pinned; the disclosed Pillow advisory remains in the audit receipt.

Native application review/import modules are under separate implementation and acceptance. No live bank file has been imported by this parser source publication.

## Native review/import adapter — unreleased, 23 December 2026

Add private CSV/XLSX/text-PDF/printed scanned-PDF normalization, row/page provenance, Indonesian amounts, period/account/balance validation, selected-row import and explicit OCR confirmation. Preserve genuine repeat occurrences; reject exact reuploads and require overlapping-period review. Retain native reconciliation and existing payments. Protect accepted source attachments from edits, public exposure and deletion.

The bounded parser uses a separate pinned Python environment and local Tesseract. Retain dependency/license/checksum provenance and the disclosed Pillow advisory in `image/bank_parser/`. No bank scraping, credential handling, transfers, recurring jobs or sample statements in live books.

Native isolated acceptance and executable-line coverage are recorded in `production/evidence/bca-native-20261223.json`. This is source qualification only: deployment, authenticated hosted UI and genuine-statement live reconciliation remain acceptance gates. The production runtime lock is unchanged.
