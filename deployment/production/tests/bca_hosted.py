"""Native browser imports against the exact isolated BCA database only.

Accepted effects are read back by retained statement IDs. The test never calls
an import/posting API directly, accesses a live bank source or creates payments.
"""
from pathlib import Path
from datetime import datetime, timezone
import hashlib
import json
import subprocess
import sys
import time

PRODUCTION = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PRODUCTION))
from access import STATE, private_json
from common import read_env, DEPLOYMENT_ENV
from bca_qa_host import DATABASE, HOST, CHECKPOINT
from hosted import call
from owned_browser_cleanup import close_owned

SESSION = 'bca-odoo-browser-20261223'
OUTPUT = STATE.parent / 'sync-20261222'
REVISION = json.loads(CHECKPOINT.read_text()).get('seed', {}).get('fixture_revision', 'initial') if CHECKPOINT.exists() else 'initial'
SUFFIX = '-retained-v2' if REVISION == 'retained-v2' else ''
RECEIPT = OUTPUT / ('odoo-bca-browser-acceptance' + SUFFIX + '.private.json')


def evaluate(script):
    return call(SESSION, 'eval', '--stdin', input=script)['result']


def click(role, name):
    snapshot = call(SESSION, 'snapshot', '-i', '-c')
    matches = [ref for ref, row in snapshot['refs'].items() if row.get('role') == role and row.get('name') == name]
    if len(matches) != 1:
        raise AssertionError('Expected one current native QA control: ' + name)
    call(SESSION, 'click', '@' + matches[0])


def native(model, method, args=None, kwargs=None):
    payload = {'model': model, 'method': method, 'args': args or [], 'kwargs': kwargs or {}}
    code = "(async()=>{const s=await fetch('/web/session/get_session_info',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({jsonrpc:'2.0',method:'call',params:{},id:1})});const info=(await s.json()).result;if(info?.db!==" + json.dumps(DATABASE) + ")throw Error('Wrong QA database');const r=await fetch('/web/dataset/call_kw', {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({jsonrpc:'2.0',method:'call',id:2,params:" + json.dumps(payload) + "})});const result=await r.json();if(result.error)throw Error('Native QA readback failed');return result.result})()"
    # Only read methods are admitted here. All parsing/import actions use native UI controls.
    if method not in ('read', 'search_read', 'search_count'):
        raise ValueError('Browser acceptance readback cannot post or import through RPC')
    return evaluate(code)


def capture(label):
    target = OUTPUT / ('odoo-bca-' + label + SUFFIX + '.private.png')
    call(SESSION, 'screenshot', str(target)); target.chmod(0o600)
    return {'path': str(target), 'sha256': hashlib.sha256(target.read_bytes()).hexdigest()}


def run():
    source = json.loads(CHECKPOINT.read_text())
    if source['stage'] != 'published' or source['database'] != DATABASE or not DATABASE.startswith('accounting_bca_qa_'):
        raise ValueError('Published isolated bank fixture required')
    receipt = json.loads(RECEIPT.read_text()) if RECEIPT.exists() else {'operation_id': 'bca-odoo-hosted-20261223-1',
        'database': DATABASE, 'origin': 'https://' + HOST, 'image': source['image'], 'image_source': source['image_source'],
        'created_at': datetime.now(timezone.utc).isoformat(), 'statements': {}, 'cases': [], 'screenshots': [],
        'live_financial_writes': False, 'new_payments': 0, 'passed': False}
    if receipt['database'] != DATABASE or receipt['image'] != source['image']:
        raise ValueError('Bank test checkpoint source differs')
    private_json(RECEIPT, receipt)
    values = read_env(DEPLOYMENT_ENV, deployment=True)
    login = receipt['origin'] + '/web/login?db=' + DATABASE
    saved = False
    try:
        if call(SESSION, 'session', 'info').get('active'):
            raise ValueError('Test browser already active; preserve its owning operation')
        call(SESSION, 'open', login)
        call(SESSION, 'auth', 'save', SESSION, '--url', login, '--username', values['ODOO_FINANCE_LOGIN'], '--password-stdin',
            '--username-selector', 'input[name=login]', '--password-selector', 'input[name=password]', '--submit-selector', 'button[type=submit]', input=values['ODOO_FINANCE_PASSWORD'])
        saved = True; call(SESSION, 'auth', 'login', SESSION)
        call(SESSION, 'wait', '--fn', "!!document.querySelector('.o_main_navbar')")
        call(SESSION, 'set', 'viewport', '1800', '1000')
        assert native('account.payment', 'search_count', [[]]) == source['seed']['payments_after_seed']
        call(SESSION, 'click', '.o_navbar_apps_menu button')
        click('menuitem', 'Akuntansi')
        call(SESSION, 'wait', '--fn', "!![...document.querySelectorAll('[role=menuitem]')].find(x=>x.textContent.trim()==='Review e-Statement BCA')")
        click('menuitem', 'Review e-Statement BCA')
        call(SESSION, 'wait', '--fn', "document.querySelectorAll('.o_list_renderer .o_data_row').length>=4")
        receipt['cases'] = list(dict.fromkeys(receipt['cases'] + ['native_finance_login', 'normal_accounting_bank_review_menu']))
        for index, statement_id in enumerate(source['seed']['statement_ids']):
            label = ['csv', 'xlsx', 'pdf-text', 'pdf-scan'][index]
            observed = native('erb.bca.statement', 'read', [[statement_id], ['filename', 'status', 'format', 'row_ids', 'is_sample']])[0]
            assert observed['is_sample'] and observed['filename'].startswith('SAMPEL-REKONSTRUKSI-BCA-')
            entry = receipt['statements'].setdefault(str(statement_id), {'format': label})
            if index:
                click('link', 'Review e-Statement BCA')
                call(SESSION, 'wait', '--fn', "document.querySelectorAll('.o_list_renderer .o_data_row').length>=4")
            click('cell', observed['filename'])
            call(SESSION, 'wait', '--fn', "!!document.querySelector('.o_form_renderer')")
            if observed['status'] == 'draft':
                if entry.get('parse_dispatched'):
                    raise ValueError('Uncertain parse is retained; inspect its native statement before another action')
                entry['parse_dispatched'] = True; private_json(RECEIPT, receipt)
                started = time.monotonic(); click('button', 'Parse / validasi ulang')
                call(SESSION, 'wait', '--fn', "document.querySelectorAll('.o_field_widget[name=row_ids] .o_data_row').length===9")
                entry['parse_duration_seconds'] = round(time.monotonic() - started, 3)
            observed = native('erb.bca.statement', 'read', [[statement_id], ['status', 'row_ids']])[0]
            assert observed['status'] in ('ready', 'imported') and len(observed['row_ids']) == 9
            already_imported = observed['status'] == 'imported'
            rows = native('erb.bca.statement.row', 'read', [observed['row_ids'], ['selected', 'ocr', 'ocr_confirmed', 'native_line_id', 'source_row_id', 'date', 'description', 'direction', 'amount', 'balance', 'errors']])
            if index:
                original = native('erb.bca.statement', 'read', [[source['seed']['statement_ids'][0]], ['row_ids']])[0]
                expected_rows = native('erb.bca.statement.row', 'read', [original['row_ids'], ['date', 'description', 'direction', 'amount', 'balance']])
                for row, expected in zip(rows, expected_rows, strict=True):
                    assert not row['errors']
                    for field in ['date', 'direction', 'amount', 'balance']:
                        assert row[field] == expected[field], 'Sample parse differs from the independently retained CSV source: ' + field
                    assert ' '.join(row['description'].casefold().split()) == ' '.join(expected['description'].casefold().split()), 'Sample OCR description needs correction before confirmation'
            if observed['status'] == 'ready':
                if entry.get('import_dispatched'):
                    raise ValueError('Uncertain native import is retained; do not blindly replay it')
                for row_index, row in enumerate(rows):
                    prefix = f'.o_field_widget[name=row_ids] .o_data_row:nth-child({row_index + 1}) '
                    if not row['selected']:
                        call(SESSION, 'scrollintoview', prefix + 'td[name=selected]')
                        call(SESSION, 'click', prefix + 'td[name=selected]')
                        call(SESSION, 'wait', '--fn', 'document.querySelector(' + json.dumps(prefix + 'td[name=selected] input') + ').checked===true')
                    if row['ocr'] and not row['ocr_confirmed']:
                        call(SESSION, 'scrollintoview', prefix + 'td[name=ocr_confirmed]')
                        call(SESSION, 'click', prefix + 'td[name=ocr_confirmed]')
                        call(SESSION, 'check', prefix + 'td[name=ocr_confirmed] input')
                        call(SESSION, 'wait', '--fn', 'document.querySelector(' + json.dumps(prefix + 'td[name=ocr_confirmed] input') + ').checked===true')
                receipt['screenshots'].append(capture(label + '-review'))
                entry['import_dispatched'] = True; private_json(RECEIPT, receipt)
                started = time.monotonic(); click('button', 'Impor baris terpilih')
                # The native action opens the resulting bank-transaction list.
                call(SESSION, 'wait', '--fn', "!!document.querySelector('.o_list_view') && !document.querySelector('.o_form_view') && document.querySelectorAll('.o_list_renderer .o_data_row').length===9")
                entry['import_duration_seconds'] = round(time.monotonic() - started, 3)
            observed = native('erb.bca.statement', 'read', [[statement_id], ['status', 'row_ids']])[0]
            rows = native('erb.bca.statement.row', 'read', [observed['row_ids'], ['native_line_id', 'source_row_id', 'amount', 'balance', 'ocr', 'ocr_confirmed']])
            assert observed['status'] == 'imported' and len(rows) == 9
            assert len({row['native_line_id'][0] for row in rows if row['native_line_id']}) == 9
            assert len({row['source_row_id'] for row in rows}) == 9
            assert rows[-1]['balance'] == 11043500 and rows[-2]['amount'] == rows[-1]['amount'] == 25000
            assert all(not row['ocr'] or row['ocr_confirmed'] for row in rows)
            assert native('account.payment', 'search_count', [[]]) == source['seed']['payments_after_seed']
            entry['native_line_ids'] = [row['native_line_id'][0] for row in rows]; entry['verified'] = True
            if already_imported:
                entry['recovered_by_exact_statement_readback'] = True
                click('button', 'Buka hasil / pencocokan Finance')
                call(SESSION, 'wait', '--fn', "!!document.querySelector('.o_list_view') && !document.querySelector('.o_form_view') && document.querySelectorAll('.o_list_renderer .o_data_row').length===9")
            receipt['screenshots'].append(capture(label + '-imported'))
            receipt['cases'] = list(dict.fromkeys(receipt['cases'] + [label + '_native_ui_import', label + '_provenance_balances_repeated_rows', label + '_no_duplicate_payment']))
            private_json(RECEIPT, receipt)
        receipt['passed'] = True; receipt['completed_at'] = datetime.now(timezone.utc).isoformat(); private_json(RECEIPT, receipt)
        print(json.dumps({'passed': True, 'cases': len(receipt['cases']), 'formats': 4, 'bank_rows': 36, 'new_payments': 0, 'live_financial_writes': False}))
        return receipt
    finally:
        receipt['cleanup'] = close_owned(SESSION)
        if saved:
            call(SESSION, 'auth', 'delete', SESSION)
            receipt['cleanup']['after_vault_delete'] = close_owned(SESSION)
        private_json(RECEIPT, receipt)


if __name__ == '__main__':
    run()
