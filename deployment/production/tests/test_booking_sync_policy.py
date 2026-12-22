"""Offline policy tests; native ORM/Finance acceptance is a separate deployment gate."""
from pathlib import Path
import importlib.util
import unittest

SOURCE = Path(__file__).resolve().parents[2] / 'image/addons/erb_booking_sync/policy.py'
spec = importlib.util.spec_from_file_location('booking_sync_policy', SOURCE)
policy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(policy)


class BookingPolicyTests(unittest.TestCase):
    def test_legacy_labels_include_gdb_prefixes_and_parent_for_suffix_review(self):
        for reference in ('32762-2', '32762.2', 'PI 32762', 'INV-32762.3'):
            with self.subTest(reference=reference):
                self.assertIn('PI32762', policy.legacy_reference_candidates(reference))
                self.assertIn('PI 32762', policy.legacy_reference_candidates(reference))
        self.assertNotIn('32762', policy.legacy_reference_candidates('OTHER-32762'))

    def setUp(self):
        self.document = {'sourceId': 'line:uuid', 'reference': '32587-2', 'kind': 'invoice', 'sourceLineIds': ['uuid'],
                         'sourceDate': '2026-12-01', 'currency': 'IDR', 'amountMinor': '12500000', 'currencyDecimals': 2}

    def test_only_exact_full_database_and_company_identity(self):
        policy.validate('a' * 64, 'line:uuid', '1', policy.DATABASE, policy.DATABASE)
        for database, actual, company in [('accounting_trial', policy.DATABASE, '1'), (policy.DATABASE, 'accounting_trial', '1'), (policy.DATABASE, policy.DATABASE, '-1')]:
            with self.assertRaises(PermissionError):
                policy.validate('a' * 64, 'line:uuid', company, database, actual)
        with self.assertRaises(ValueError):
            policy.validate('number-only', 'line:uuid', '1', policy.DATABASE, policy.DATABASE)

    def test_exact_decimal_and_source_revision(self):
        amount, digest = policy.document_payload(self.document, 'a' * 64)
        self.assertEqual(str(amount), '125000.00')
        self.assertEqual(policy.exact_minor(amount, 2), '12500000')
        self.assertEqual(len(digest), 64)
        self.assertNotEqual(digest, policy.document_payload({**self.document, 'amountMinor': '12500001'}, 'a' * 64)[1])
        with self.assertRaises(ValueError):
            policy.exact_minor('1.001', 2)

    def test_invalid_dates_money_identities_and_settlements_fail(self):
        cases = [{'sourceDate': '2026-02-30'}, {'sourceDate': '20261201'}, {'currency': 'idr'}, {'amountMinor': '-1'},
                 {'amountMinor': '0'}, {'currencyDecimals': True}, {'sourceId': 'bad\nidentity'},
                 {'amountMinor': '9007199254740992'}, {'sourceLineIds': []}, {'sourceLineIds': ['x', 'x']},
                 {'kind': 'payment'}, {'kind': 'refund', 'recordedSettlementId': 'payment-1'}]
        cases.extend([{'refundMode': 'cash'}, {'kind': 'refund', 'refundMode': 'unknown'}])
        for changed in cases:
            with self.subTest(changed=changed), self.assertRaises((ValueError, TypeError)):
                policy.document_payload({**self.document, **changed}, 'a' * 64)
        policy.document_payload({**self.document, 'kind': 'refund', 'recordedSettlementId': 'payment-1', 'originalDocumentId': 'original'}, 'a' * 64)
        policy.document_payload({**self.document, 'kind': 'refund', 'refundMode': 'cash', 'recordedSettlementId': 'payment-1', 'originalDocumentId': 'original'}, 'a' * 64)


if __name__ == '__main__':
    unittest.main()
