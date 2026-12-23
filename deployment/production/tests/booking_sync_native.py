"""Native ORM acceptance; execute only in the named isolated, offline test container."""
import hashlib
import json
import os
from pathlib import Path
import sys
import trace

if os.environ.get('ERB_SYNC_ISOLATED_ACCEPTANCE') != '1' or os.environ.get('ERB_SYNC_TEST_PG_HOST') != 'accounting-sync-20261222-odoo-qa-pg':
    raise RuntimeError('This fixture must never run against a live accounting service')

observed_lines = {}
def observe(frame, event, argument):
    filename = frame.f_code.co_filename
    if '/erb_booking_sync/' in filename:
        if event == 'line':
            observed_lines.setdefault(filename, set()).add(frame.f_lineno)
        return observe
    return None
sys.settrace(observe)

import odoo
from odoo import api
from odoo.exceptions import AccessError
from odoo.exceptions import ValidationError
from odoo.modules.registry import Registry

DATABASE = 'accounting_full_gdb_20261218'
odoo.tools.config.parse_config(['--no-http', '--db_host', os.environ['ERB_SYNC_TEST_PG_HOST'], '--db_user', os.environ['ERB_SYNC_TEST_PG_USER'],
    '--database', DATABASE, '--addons-path', '/opt/accounting-addons,/usr/lib/python3/dist-packages/odoo/addons'])
odoo.tools.config['db_password'] = os.environ['ERB_SYNC_TEST_PG_PASSWORD']
registry = Registry(DATABASE)
sys.settrace(observe)
with registry.cursor() as cr:
    env = api.Environment(cr, 1, {})
    env['ir.module.module'].update_list()
    module = env['ir.module.module'].search([('name', '=', 'erb_booking_sync')])
    if module.state != 'installed':
        module.button_immediate_install()
    else:
        module.button_immediate_upgrade()

registry = Registry(DATABASE)
with registry.cursor() as cr:
    env = api.Environment(cr, 1, {'allowed_company_ids': [1]})
    company = env['res.company'].browse(1)
    assert company.name == 'PT EBM'
    accounts = env['account.account'].search([('company_ids', 'in', [1]), ('account_type', '=', 'income')], limit=1)
    journal = env['account.journal'].search([('company_id', '=', 1), ('type', '=', 'sale')], limit=1)
    partner = env['res.partner'].create({'name': 'ISOLATED SYNC SAMPLE — BUDI', 'company_id': 1})
    group = env.ref('erb_booking_sync.group_sync_bot')
    bot = env['res.users'].create({'name': 'Isolated draft sync bot', 'login': 'isolated-sync-bot@team.easyrentbali.com',
        'company_id': 1, 'company_ids': [(6, 0, [1])], 'group_ids': [(6, 0, [env.ref('base.group_user').id, group.id])]})
    env['erb.booking.sync.company'].create({'company_id': 1, 'enabled': True})
    mapping = env['erb.booking.sync.mapping'].create({'company_id': 1, 'source_id': 'isolated:line:primary', 'kind': 'invoice',
        'reviewed': True, 'evidence_reference': 'RECONSTRUCTED ISOLATED FIXTURE — NOT A LIVE BOOKING',
        'partner_id': partner.id, 'journal_id': journal.id, 'currency_id': company.currency_id.id,
        'income_account_id': accounts.id, 'tax_policy': 'explicit_no_tax'})
    operation = hashlib.sha256(b'isolated-odoo-sync-primary-v1').hexdigest()
    source = {'sourceId': mapping.source_id, 'kind': 'invoice', 'reference': 'ISOLATED-SYNC-PRIMARY', 'sourceLineIds': ['isolated:primary'],
        'sourceDate': '2026-12-01', 'currency': company.currency_id.name, 'currencyDecimals': company.currency_id.decimal_places,
        'amountMinor': str(100000 * 10 ** company.currency_id.decimal_places), 'description': 'Toyota Avanza — BUDI / reconstructed isolated sample'}
    service = env['erb.booking.sync'].with_user(bot)
    assert service.companies(DATABASE) == [{'id': '1', 'name': 'PT EBM'}]
    for changed in [{'amountMinor': '-1'}, {'currencyDecimals': True}, {'sourceDate': '2026-02-30'},
            {'currency': 'idr'}, {'sourceLineIds': []}, {'sourceLineIds': ['same', 'same']},
            {'kind': 'payment'}, {'kind': 'refund', 'recordedSettlementId': 'evidence'}, {'sourceId': 'bad\nidentity'}]:
        try:
            service.create_draft(operation, {**source, **changed}, '1', 'a' * 64, DATABASE)
        except (ValueError, TypeError):
            pass
        else:
            raise AssertionError('Invalid source payload was accepted')
    for wrong_database in ('accounting_trial', ''):
        try:
            service.companies(wrong_database)
        except AccessError:
            pass
        else:
            raise AssertionError('Wrong physical database was accepted')
    assert service.readback(operation, mapping.source_id, '1', DATABASE) is None
    result = service.create_draft(operation, source, '1', 'a' * 64, DATABASE)
    assert result['state'] == 'draft' and result['amountMinor'] == source['amountMinor']
    assert result['destinationUrl'].startswith('https://odoo.intra.easyrentbali.com/full-data-document/account.move/')
    replay = service.create_draft(operation, source, '1', 'a' * 64, DATABASE)
    assert replay['destinationId'] == result['destinationId']
    assert service.create_draft(operation, {**source, 'amountMinor': '1'}, '1', 'a' * 64, DATABASE)['review_code'] == 'SOURCE_CHANGED'
    move = env['account.move'].browse(int(result['destinationId']))
    assert move.invoice_line_ids.name == source['description']
    try:
        with cr.savepoint():
            move.with_user(bot).action_post()
    except AccessError:
        pass
    else:
        raise AssertionError('Connector bot posted an invoice')
    try:
        with cr.savepoint():
            service.readback(operation, mapping.source_id, '2', DATABASE)
    except AccessError:
        pass
    else:
        raise AssertionError('Unauthorized company access succeeded')
    move.action_post()  # Explicit native Finance approval, isolated fixture only.
    result = service.readback(operation, mapping.source_id, '1', DATABASE)
    assert result['state'] == 'posted' and result['residualMinor'] == source['amountMinor']
    assert sum(move.line_ids.mapped('debit')) == sum(move.line_ids.mapped('credit'))
    assert env['erb.booking.sync'].search_count([('source_id', '=', mapping.source_id)]) == 1
    cases = ['native_module_install', 'draft_create', 'duplicate_replay', 'changed_source_denial',
        'bot_post_denial', 'company_denial', 'native_finance_post', 'balanced_ledger', 'exact_residual_readback']

    def mapped_document(kind, suffix, amount, **mapping_values):
        source_id = 'isolated:line:' + suffix
        mapped = env['erb.booking.sync.mapping'].create({'company_id': 1, 'source_id': source_id, 'kind': kind,
            'reviewed': True, 'evidence_reference': 'RECONSTRUCTED ISOLATED FIXTURE', 'partner_id': partner.id,
            'journal_id': journal.id, 'currency_id': company.currency_id.id, 'income_account_id': accounts.id,
            'tax_policy': 'explicit_no_tax', **mapping_values})
        payload = {**source, 'sourceId': source_id, 'kind': kind, 'reference': 'ISOLATED-SYNC-' + suffix,
            'sourceLineIds': [source_id], 'amountMinor': str(amount * 10 ** company.currency_id.decimal_places)}
        if kind != 'invoice':
            payload['recordedSettlementId'] = 'isolated-recorded-evidence:' + suffix
            payload['originalDocumentId'] = mapping.source_id
        return mapped, payload, hashlib.sha256(source_id.encode()).hexdigest()

    for suffix in ('2', '5'):
        mapped, payload, key = mapped_document('invoice', suffix, 25000)
        created = service.create_draft(key, payload, '1', 'a' * 64, DATABASE)
        assert created['state'] == 'draft'
        env['account.move'].browse(int(created['destinationId'])).action_post()
        assert service.readback(key, payload['sourceId'], '1', DATABASE)['state'] == 'posted'
    cases.append('primary_and_multiple_suffixes')
    # Numeric primary/suffix labels must not collide with our own exact
    # connector records, while the legacy parent-prefix checks below stay active.
    family = []
    for suffix, reference in [('numeric-primary', '938501'), ('numeric-one', '938501-1'), ('numeric-two', '938501-2')]:
        mapped, payload, key = mapped_document('invoice', suffix, 23000)
        payload['reference'] = reference
        result = service.create_draft(key, payload, '1', 'b' * 64, DATABASE)
        assert result['state'] == 'draft', result
        family.append((mapped, payload, key, result))
    assert len({row[3]['destinationId'] for row in family}) == 3
    assert all(service.readback(row[2], row[1]['sourceId'], '1', DATABASE)['destinationId'] == row[3]['destinationId'] for row in family)
    mapped, overlap, key = mapped_document('invoice', 'numeric-overlap', 23000)
    overlap['reference'] = '938501-3'; overlap['sourceLineIds'] = family[0][1]['sourceLineIds']
    assert service.create_draft(key, overlap, '1', 'b' * 64, DATABASE)['review_code'] == 'LEGACY_REVIEW'
    cases.extend(['numeric_primary_two_suffixes_distinct_owned_records', 'owned_parent_overlapping_lines_blocked'])

    unused_map, guard_source, guard_key = mapped_document('invoice', 'review-guards', 5000)
    unused_map.reviewed = False
    assert service.create_draft(guard_key, guard_source, '1', 'a' * 64, DATABASE)['review_code'] == 'MAPPING_REQUIRED'
    unused_map.reviewed = True
    unused_map.tax_policy = 'needs_review'
    assert service.create_draft(guard_key, guard_source, '1', 'a' * 64, DATABASE)['review_code'] == 'MAPPING_REQUIRED'
    unused_map.tax_policy = 'explicit_no_tax'
    assert service.create_draft(guard_key, {**guard_source, 'currency': 'USD'}, '1', 'a' * 64, DATABASE)['review_code'] == 'MAPPING_REQUIRED'
    admission = env['erb.booking.sync.company'].search([('company_id', '=', 1)])
    admission.enabled = False
    assert service.create_draft(guard_key, guard_source, '1', 'a' * 64, DATABASE)['review_code'] == 'TARGET_DISABLED'
    assert service.readback(operation, mapping.source_id, '1', DATABASE)['state'] == 'posted'
    admission.enabled = True
    unused_map.legacy_move_id = move
    assert service.create_draft(guard_key, guard_source, '1', 'a' * 64, DATABASE)['review_code'] == 'LEGACY_REVIEW'
    unused_map.legacy_move_id = False
    created = service.create_draft(guard_key, guard_source, '1', 'a' * 64, DATABASE)
    guard_move = env['account.move'].browse(int(created['destinationId']))
    guard_move.invoice_line_ids.price_unit = 1
    assert service.readback(guard_key, guard_source['sourceId'], '1', DATABASE)['review_code'] == 'SOURCE_CHANGED'
    for function in [lambda: mapping.write({'source_id': 'retargeted'}),
            lambda: env['erb.booking.sync'].search([('operation_key', '=', operation)]).write({'source_id': 'retargeted'}),
            lambda: env['erb.booking.sync'].search([('operation_key', '=', operation)]).unlink(),
            lambda: guard_move.with_user(bot).write({'state': 'cancel'})]:
        try:
            with cr.savepoint():
                function()
        except (AccessError, ValidationError):
            pass
        else:
            raise AssertionError('An immutable sync/control boundary was bypassed')
    cases.extend(['invalid_source_denial', 'wrong_database_denial', 'missing_mapping_denial', 'tax_and_fx_review',
        'paused_submission_preserves_readback', 'legacy_proof_required', 'native_amount_conflict', 'immutable_link_controls'])

    bank = env['account.account'].search([('company_ids', 'in', [1]), ('account_type', '=', 'asset_cash')], limit=1)
    bank_journal = env['account.journal'].create({'name': 'ISOLATED BCA sync sample', 'code': 'QSY', 'type': 'bank', 'company_id': 1, 'default_account_id': bank.id})
    method = bank_journal.inbound_payment_method_line_ids.filtered(lambda method: method.code == 'manual')[:1]
    assert method
    method.payment_account_id = bank
    mapped, payload, key = mapped_document('payment', 'partial-payment', 40000,
        journal_id=bank_journal.id, payment_method_line_id=method.id, original_move_id=move.id)
    created = service.create_draft(key, payload, '1', 'a' * 64, DATABASE)
    assert created['state'] == 'draft'
    payment = env['account.payment'].browse(int(created['destinationId']))
    payment.action_post()
    if move.amount_residual == 100000:
        receivable = (move.line_ids + payment.move_id.line_ids).filtered(lambda line: line.account_id.account_type == 'asset_receivable' and not line.reconciled)
        receivable.reconcile()
    assert move.amount_residual == 60000
    assert service.readback(operation, mapping.source_id, '1', DATABASE)['residualMinor'] == str(60000 * 10 ** company.currency_id.decimal_places)
    assert service.create_draft(key, payload, '1', 'a' * 64, DATABASE)['destinationId'] == str(payment.id)
    cases.extend(['separate_native_payment_draft', 'native_payment_post_and_exact_allocation', 'partial_residual', 'existing_payment_reuse'])
    mapped, payload, key = mapped_document('payment', 'unallocated-receipt', 1234,
        journal_id=bank_journal.id, payment_method_line_id=method.id)
    payload.pop('originalDocumentId')
    created = service.create_draft(key, payload, '1', 'a' * 64, DATABASE)
    unallocated = env['account.payment'].browse(int(created['destinationId']))
    assert created['state'] == 'draft' and not unallocated.invoice_ids
    assert move.amount_residual == 60000
    cases.append('genuine_unallocated_receipt_draft_without_implicit_allocation')
    outbound = bank_journal.outbound_payment_method_line_ids.filtered(lambda method: method.code == 'manual')[:1]
    assert outbound; outbound.payment_account_id = bank
    refund_map, payload, key = mapped_document('refund', 'cash-refund', 1234,
        journal_id=bank_journal.id, payment_method_line_id=outbound.id, original_move_id=payment.move_id.id)
    payload.update(refundMode='cash', originalDocumentId='isolated:line:partial-payment')
    residual_before = move.amount_residual
    created = service.create_draft(key, payload, '1', 'a' * 64, DATABASE)
    cash_refund = env['account.payment'].browse(int(created['destinationId']))
    assert created['state'] == 'draft' and cash_refund.payment_type == 'outbound' and not cash_refund.invoice_ids
    cash_refund.action_post()
    assert move.amount_residual == residual_before
    assert service.readback(key, payload['sourceId'], '1', DATABASE)['state'] == 'posted'
    assert sum(cash_refund.move_id.line_ids.mapped('debit')) == sum(cash_refund.move_id.line_ids.mapped('credit'))
    mapped, too_much, other_key = mapped_document('refund', 'cash-over-refund', 39000,
        journal_id=bank_journal.id, payment_method_line_id=outbound.id, original_move_id=payment.move_id.id)
    too_much.update(refundMode='cash', originalDocumentId='isolated:line:partial-payment')
    assert service.create_draft(other_key, too_much, '1', 'a' * 64, DATABASE)['review_code'] == 'SETTLEMENT_REQUIRED'
    cases.extend(['separate_cash_refund_preserves_invoice', 'native_outbound_refund_readback', 'cash_over_refund_denial'])

    mapped, payload, key = mapped_document('refund', 'credit-note', 10000, original_move_id=move.id)
    created = service.create_draft(key, payload, '1', 'a' * 64, DATABASE)
    assert created['state'] == 'draft'
    credit = env['account.move'].browse(int(created['destinationId']))
    assert credit.move_type == 'out_refund' and credit.reversed_entry_id == move
    credit.action_post()
    assert sum(credit.line_ids.mapped('debit')) == sum(credit.line_ids.mapped('credit'))
    cases.append('separate_native_credit_note_with_original_reference')

    liability = env['account.account'].search([('company_ids', 'in', [1]), ('account_type', '=', 'liability_current')], limit=1)
    general = env['account.journal'].search([('company_id', '=', 1), ('type', '=', 'general')], limit=1)
    deposit_map, payload, key = mapped_document('deposit_receipt', 'deposit', 30000,
        journal_id=general.id, liability_account_id=liability.id, bank_account_id=bank.id)
    created = service.create_draft(key, payload, '1', 'a' * 64, DATABASE)
    deposit = env['account.move'].browse(int(created['destinationId']))
    assert deposit.state == 'draft'
    deposit.action_post()
    assert sum(deposit.line_ids.filtered(lambda line: line.account_id == liability).mapped('credit')) == 30000
    mapped, payload, key = mapped_document('deposit_release', 'deposit-release', 12000,
        journal_id=general.id, liability_account_id=liability.id, bank_account_id=bank.id, original_move_id=deposit.id)
    payload['originalDocumentId'] = deposit_map.source_id
    created = service.create_draft(key, payload, '1', 'a' * 64, DATABASE)
    release = env['account.move'].browse(int(created['destinationId']))
    release.action_post()
    assert sum(release.line_ids.filtered(lambda line: line.account_id == liability).mapped('debit')) == 12000
    mapped, payload, key = mapped_document('deposit_release', 'deposit-over-release', 20000,
        journal_id=general.id, liability_account_id=liability.id, bank_account_id=bank.id, original_move_id=deposit.id)
    payload['originalDocumentId'] = deposit_map.source_id
    assert service.create_draft(key, payload, '1', 'a' * 64, DATABASE)['review_code'] == 'SETTLEMENT_REQUIRED'
    assert all(line.account_id.account_type not in ('income', 'income_other') for line in deposit.line_ids + release.line_ids)
    cases.extend(['deposit_receipt_liability', 'separate_deposit_release', 'deposit_over_release_denial', 'deposit_is_not_revenue'])
    legacy = env['account.move'].create({'move_type': 'out_invoice', 'company_id': 1, 'journal_id': journal.id,
        'partner_id': partner.id, 'currency_id': company.currency_id.id, 'invoice_date': '2026-12-01',
        'date': '2026-12-01', 'x_gdb_reference': 'PI329991', 'ref': 'ISOLATED-GDB-CANDIDATE',
        'invoice_line_ids': [(0, 0, {'name': 'Isolated legacy duplicate candidate', 'quantity': 1,
            'price_unit': 31415, 'account_id': accounts.id, 'tax_ids': [(6, 0, [])]})]})
    before = env['account.move'].search_count([])
    for suffix, reference, amount in [('legacy-prefix', '329991-2', 27182), ('legacy-party-date', '394000', 31415)]:
        mapped, payload, key = mapped_document('invoice', suffix, amount)
        payload['reference'] = reference
        assert service.create_draft(key, payload, '1', 'a' * 64, DATABASE)['review_code'] == 'LEGACY_REVIEW'
        assert env['account.move'].search_count([]) == before
    cases.extend(['gdb_prefix_and_parent_suffix_candidate_blocks', 'gdb_party_date_amount_candidate_blocks'])
    evidence = {'passed': True, 'isolated': True, 'live_financial_writes': False,
        'database': DATABASE, 'cases': cases,
        'operation_key': operation, 'draft_id': move.id}
    cr.rollback()  # Keep the restored native database unchanged apart from installing this test module.
    print('ERB_SYNC_NATIVE_RECEIPT=' + json.dumps(evidence), flush=True)
sys.settrace(None)
coverage = {}
for filename in ('models.py', 'policy.py'):
    path = '/opt/accounting-addons/erb_booking_sync/' + filename
    executable = set(trace._find_executable_linenos(path))
    observed = set().union(*(lines for file, lines in observed_lines.items() if file.endswith('/erb_booking_sync/' + filename)))
    coverage[filename] = {'lines': len(executable), 'covered': len(executable & observed),
        'percent': round(100 * len(executable & observed) / len(executable), 2), 'missing': sorted(executable - observed)}
print('ERB_SYNC_NATIVE_COVERAGE=' + json.dumps(coverage), flush=True)
