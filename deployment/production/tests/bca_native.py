"""Native BCA sample imports; refuses every live database and starts no server."""
import base64
import io
import json
import os
import subprocess
import sys
import trace
from pathlib import Path

if os.environ.get('ERB_SYNC_ISOLATED_ACCEPTANCE') != '1' or os.environ.get('ERB_SYNC_TEST_PG_HOST') != 'accounting-sync-20261222-odoo-qa-pg':
    raise RuntimeError('Isolated BCA acceptance host required')
observed_lines = {}
def observe(frame, event, argument):
    filename = frame.f_code.co_filename
    if '/erb_bca_statement/' in filename:
        if event == 'line': observed_lines.setdefault(filename, set()).add(frame.f_lineno)
        return observe
    return None
sys.settrace(observe)
import odoo
from odoo import api
from odoo.modules.registry import Registry
from odoo.exceptions import AccessError, UserError
sys.path.insert(0, '/task/production/tests')
from test_bca_parser import CONTEXT, ROWS, csv_fixture, pdf_fixture

DATABASE = 'accounting_bca_qa_20261223'
odoo.tools.config.parse_config(['--no-http', '--db_host', os.environ['ERB_SYNC_TEST_PG_HOST'], '--db_user', os.environ['ERB_SYNC_TEST_PG_USER'],
    '--database', DATABASE, '--addons-path', '/opt/accounting-addons,/usr/lib/python3/dist-packages/odoo/addons'])
odoo.tools.config['db_password'] = os.environ['ERB_SYNC_TEST_PG_PASSWORD']
with Registry(DATABASE).cursor() as cr:
    env = api.Environment(cr, 1, {})
    env['ir.module.module'].update_list()
    module = env['ir.module.module'].search([('name', '=', 'erb_bca_statement')])
    if module.state != 'installed':
        module.button_immediate_install()
    else:
        module.button_immediate_upgrade()

with Registry(DATABASE).cursor() as cr:
    env = api.Environment(cr, 1, {'allowed_company_ids': [1]})
    company = env['res.company'].browse(1); assert company.name == 'PT EBM'
    company.write({'om_reconcile_auto': False, 'om_reconcile_tolerance': 0})
    bank = env['account.account'].search([('company_ids', 'in', [1]), ('account_type', '=', 'asset_cash')], limit=1)
    suspense = env['account.account'].search([('company_ids', 'in', [1]), ('account_type', '=', 'asset_current')], limit=1)
    journal = env['account.journal'].create({'name': 'ISOLATED BCA SAMPLE', 'type': 'bank', 'code': 'BCQ', 'company_id': 1,
        'default_account_id': bank.id, 'suspense_account_id': suspense.id})
    receivable = env['account.account'].search([('company_ids', 'in', [1]), ('account_type', '=', 'asset_receivable')], limit=1)
    partner = env['res.partner'].create({'name': 'BUDI / RECONSTRUCTED BCA SAMPLE', 'company_id': 1, 'property_account_receivable_id': receivable.id})
    outstanding = env['account.account'].create({'name': 'ISOLATED BCA receipts clearing', 'code': 'QABC001',
        'account_type': 'asset_current', 'reconcile': True, 'company_ids': [(6, 0, [1])]})
    method = journal.inbound_payment_method_line_ids.filtered(lambda method: method.code == 'manual')[:1]; method.payment_account_id = outstanding
    payment = env['account.payment'].create({'company_id': 1, 'journal_id': journal.id, 'payment_method_line_id': method.id,
        'partner_id': partner.id, 'partner_type': 'customer', 'payment_type': 'inbound', 'amount': 1000000,
        'currency_id': company.currency_id.id, 'date': '2026-12-01', 'memo': 'Existing reconstructed receipt'})
    payment.action_post()
    before_payments = env['account.payment'].search_count([])

    def review(content, format, journal=journal, **extra):
        return env['erb.bca.statement'].create({'company_id': 1, 'journal_id': journal.id, 'filename': 'RECONSTRUCTED-BCA.' + format,
            'source_file': base64.b64encode(content), 'format': format, 'number_format': 'id-ID', 'period_start': CONTEXT['period_start'],
            'period_end': CONTEXT['period_end'], 'account_number': CONTEXT['account'], 'account_verified': True,
            'opening_balance': CONTEXT['opening_balance'], 'closing_balance': CONTEXT['closing_balance'], 'is_sample': True, **extra})

    statement = review(csv_fixture(), 'csv'); statement.action_parse()
    assert statement.status == 'ready' and len(statement.row_ids) == 9
    statement.row_ids.write({'selected': True})
    statement.action_import(); assert statement.status == 'imported'
    assert len(statement.row_ids.native_line_id) == 9
    repeated = statement.row_ids.filtered(lambda row: 'Repeated genuine' in row.description)
    assert len(repeated.native_line_id) == 2
    assert env['account.payment'].search_count([]) == before_payments
    prior = statement.row_ids.native_line_id.ids; statement.action_import(); assert statement.row_ids.native_line_id.ids == prior
    duplicate = review(csv_fixture(), 'csv')
    try:
        with cr.savepoint(): duplicate.action_parse()
    except UserError:
        pass
    else:
        raise AssertionError('Exact reupload was accepted')
    # Same genuine data in another source file is an overlap, not an auto-deduplication decision.
    overlap = review(csv_fixture() + b'\n', 'csv'); overlap.action_parse(); assert overlap.overlap_names
    overlap.row_ids[:1].write({'selected': True})
    try:
        with cr.savepoint(): overlap.action_import()
    except UserError:
        pass
    else:
        raise AssertionError('Overlapping source imported without Finance review')
    invalid = review(csv_fixture() + b'\n\n', 'csv', closing_balance='1,00'); invalid.action_parse(); assert invalid.status == 'review'

    # Explicit native Finance matching reuses the existing posted receipt; never creates another payment.
    line = statement.row_ids[:1].native_line_id
    payment_line = payment.move_id.line_ids.filtered(lambda row: row.account_id == outstanding)
    assert len(payment_line) == 1
    line._om_reconcile({'partner_id': partner.id, 'matches': [{'aml_id': payment_line.id}]})
    assert line.is_reconciled
    assert env['account.payment'].search_count([]) == before_payments
    assert sum(line.move_id.line_ids.mapped('debit')) == sum(line.move_id.line_ids.mapped('credit'))
    action = line.om_action_reconcile(); assert action
    cases = ['native_module_install', 'private_file_retained', 'csv_review', 'native_selected_row_import', 'genuine_repeat_rows_preserved',
        'idempotent_import_retry', 'exact_reupload_denial', 'overlap_review_gate', 'invalid_balance_denial', 'no_duplicate_payment_created',
        'native_existing_receipt_reconciliation', 'balanced_bank_posting', 'normal_native_reconciliation_action']
    attachment = env['ir.attachment'].search([('res_model', '=', statement._name), ('res_id', '=', statement.id), ('res_field', '=', 'source_file')])
    assert len(attachment) == 1 and not attachment.public
    for operation in [lambda: attachment.write({'public': True}), lambda: attachment.write({'name': 'changed-source.csv'}), lambda: attachment.unlink()]:
        try:
            with cr.savepoint(): operation()
        except (AccessError, UserError):
            pass
        else:
            raise AssertionError('Imported source attachment protection was bypassed')
    cases.append('private_source_attachment_update_delete_denial')
    xlsx_script = "import io,json,sys;from openpyxl import Workbook;w=Workbook();s=w.active;s.append(['TANGGAL','KETERANGAN','MUTASI','DB/CR','SALDO']);[s.append(r)for r in json.load(sys.stdin)];b=io.BytesIO();w.save(b);sys.stdout.buffer.write(b.getvalue())"
    xlsx = subprocess.run(['/opt/erb-bank-python/bin/python', '-c', xlsx_script], input=json.dumps(ROWS).encode(), capture_output=True, check=True, timeout=20).stdout
    scan_script = "import io,sys,pypdfium2;d=pypdfium2.PdfDocument(sys.stdin.buffer.read());i=d[0].render(scale=3).to_pil().convert('RGB');b=io.BytesIO();i.save(b,format='PDF',resolution=216);sys.stdout.buffer.write(b.getvalue());d.close()"
    scan = subprocess.run(['/opt/erb-bank-python/bin/python', '-c', scan_script], input=pdf_fixture(), capture_output=True, check=True, timeout=20).stdout
    for code, content, format in [('BXQ', xlsx, 'xlsx'), ('BPQ', pdf_fixture(), 'pdf'), ('BSQ', scan, 'pdf')]:
        other_journal = journal.copy({'name': 'ISOLATED BCA ' + code, 'code': code})
        other = review(content, format, journal=other_journal); other.action_parse(); assert other.status == 'ready'
        other.row_ids.write({'selected': True})
        if code == 'BSQ':
            assert other.row_ids.filtered('ocr')
            try:
                with cr.savepoint(): other.action_import()
            except UserError:
                pass
            else:
                raise AssertionError('Unconfirmed OCR rows imported')
            other.row_ids.write({'ocr_confirmed': True})
        other.action_import(); assert len(other.row_ids.native_line_id) == 9
        cases.append('native_' + ('scanned_pdf' if code == 'BSQ' else format) + '_review_and_import')
    assert env['account.payment'].search_count([]) == before_payments
    result = {'passed': True, 'isolated': True, 'live_bank_writes': False, 'database': DATABASE, 'cases': cases,
        'native_statement_lines': len(statement.row_ids.native_line_id), 'payments_before': before_payments,
        'payments_after': env['account.payment'].search_count([]), 'native_reconciled': line.is_reconciled}
    print('ERB_BCA_NATIVE_RECEIPT=' + json.dumps(result), flush=True)
    sys.settrace(None)
    file = '/opt/accounting-addons/erb_bca_statement/models.py'
    executable = {line for line in trace._find_executable_linenos(file) if isinstance(line, int) and line > 0}
    observed = set().union(*(lines for file, lines in observed_lines.items() if file.endswith('/erb_bca_statement/models.py')))
    print('ERB_BCA_NATIVE_COVERAGE=' + json.dumps({'lines': len(executable), 'covered': len(executable & observed),
        'percent': round(100 * len(executable & observed) / len(executable), 2), 'missing': sorted(executable - observed)}), flush=True)
    cr.rollback()
