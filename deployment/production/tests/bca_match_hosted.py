"""Native Finance matching of a reconstructed receipt in the exact hosted QA DB.

All mutations use the visible native controls. Exact retained line identities
are read before any retry; a lost response never authorizes another validation.
"""
import json
import time
from datetime import datetime, timezone

from bca_hosted import (CHECKPOINT, DATABASE, HOST, OUTPUT, SESSION, SUFFIX, RECEIPT as IMPORT_RECEIPT, call,
    capture, click, close_owned, evaluate, native, private_json, read_env, DEPLOYMENT_ENV)

RECEIPT = OUTPUT / ('odoo-bca-matching-acceptance' + SUFFIX + '.private.json')


def matching_evidence(seed, line_id):
    line = native('account.bank.statement.line', 'read', [[line_id],
        ['is_reconciled', 'move_id', 'amount', 'journal_id', 'company_id']])[0]
    payment = native('account.payment', 'read', [[seed['payment_id']], ['move_id', 'amount']])[0]
    payment_move = native('account.move', 'read', [[payment['move_id'][0]], ['name']])[0]
    entries = native('account.move.line', 'search_read', [[['move_id', 'in',
        [line['move_id'][0], payment['move_id'][0]]]]], {'fields':
        ['id', 'move_id', 'account_id', 'debit', 'credit', 'amount_residual', 'matched_debit_ids', 'matched_credit_ids']})
    clearing = [row for row in entries if row['account_id'][0] == seed['outstanding_account_id']]
    ids = {row['id'] for row in clearing}
    pairs = native('account.partial.reconcile', 'search_read', [[['debit_move_id', 'in', list(ids)],
        ['credit_move_id', 'in', list(ids)]]], {'fields': ['debit_move_id', 'credit_move_id', 'amount']}) if ids else []
    return {'line': line, 'payment': payment, 'payment_move_name': payment_move['name'], 'entries': entries, 'clearing': clearing,
        'pairs': pairs, 'payment_count': native('account.payment', 'search_count', [[]])}


def run():
    source = json.loads(CHECKPOINT.read_text())
    imports = json.loads(IMPORT_RECEIPT.read_text())
    if source['database'] != DATABASE or source['stage'] != 'published' or not imports['passed']:
        raise ValueError('Exact isolated published/imported QA checkpoint required')
    seed = source['seed']; line_id = imports['statements'][str(seed['statement_ids'][0])]['native_line_ids'][0]
    receipt = json.loads(RECEIPT.read_text()) if RECEIPT.exists() else {
        'operation_id': 'odoo-bca-native-match-20261223-1', 'database': DATABASE,
        'origin': 'https://' + HOST, 'image': source['image'], 'image_source': source['image_source'],
        'statement_line_id': line_id, 'payment_id': seed['payment_id'], 'live_financial_writes': False,
        'started_at': datetime.now(timezone.utc).isoformat(), 'passed': False}
    if receipt['statement_line_id'] != line_id or receipt['image'] != source['image']:
        raise ValueError('Matching checkpoint differs')
    private_json(RECEIPT, receipt); saved = False
    try:
        if call(SESSION, 'session', 'info').get('active'):
            raise ValueError('Another owned browser operation is active')
        values = read_env(DEPLOYMENT_ENV, deployment=True)
        login = receipt['origin'] + '/web/login?db=' + DATABASE
        call(SESSION, 'open', login)
        call(SESSION, 'auth', 'save', SESSION, '--url', login, '--username', values['ODOO_FINANCE_LOGIN'],
            '--password-stdin', '--username-selector', 'input[name=login]', '--password-selector',
            'input[name=password]', '--submit-selector', 'button[type=submit]', input=values['ODOO_FINANCE_PASSWORD'])
        saved = True; call(SESSION, 'auth', 'login', SESSION)
        call(SESSION, 'wait', '--fn', "!!document.querySelector('.o_main_navbar')")
        call(SESSION, 'set', 'viewport', '1800', '1000')
        before = matching_evidence(seed, line_id)
        receipt['last_readback'] = before; private_json(RECEIPT, receipt)
        if before['payment_count'] != seed['payments_after_seed'] or before['line']['amount'] != 1000000:
            raise ValueError('Exact source receipt or sample line differs')
        call(SESSION, 'click', '.o_navbar_apps_menu button'); click('menuitem', 'Akuntansi')
        call(SESSION, 'wait', '--fn', "!![...document.querySelectorAll('[role=menuitem]')].find(x=>x.textContent.trim()==='Review e-Statement BCA')")
        receipt['accounting_menu'] = call(SESSION, 'snapshot', '-i', '-c')
        private_json(RECEIPT, receipt)
        click('button', 'Akuntansi'); click('menuitem', 'Bank Reconciliation')
        call(SESSION, 'wait', '--fn', "!!document.querySelector('.o_om_bank_rec_journal')")
        call(SESSION, 'select', '.o_om_bank_rec_journal', str(before['line']['journal_id'][0]))
        if before['line']['is_reconciled']:
            call(SESSION, 'click', '[data-filter="reconciled"]')
        selector = '.o_om_bank_rec_transaction[data-id="' + str(line_id) + '"]'
        call(SESSION, 'wait', selector); call(SESSION, 'click', selector)
        call(SESSION, 'wait', '--fn', "!!document.querySelector('.o_om_bank_rec_header') && !!document.querySelector(" + json.dumps(selector + '.o_selected') + ")")
        if not before['line']['is_reconciled']:
            if receipt.get('validation_dispatched'):
                raise ValueError('Uncertain validation retained; inspect exact line evidence before another action')
            payment_line = next(row for row in before['clearing'] if row['move_id'][0] == seed['payment_move_id'])
            expected = '.o_om_bank_rec_match_row'
            if not evaluate("[...document.querySelectorAll('" + expected + " a')].some(x=>x.textContent.trim()===" + json.dumps(before['payment_move_name']) + ")"):
                candidate = '.o_om_bank_rec_candidate[data-id="' + str(payment_line['id']) + '"]'
                click('link', 'Match journal items')
                call(SESSION, 'wait', '--fn', "!!document.querySelector('.o_om_bank_rec_candidate_search')")
                snapshot = call(SESSION, 'snapshot', '-i', '-c')
                search = [ref for ref, row in snapshot['refs'].items() if row.get('role') == 'searchbox'
                    and row.get('name') == 'Search a reference, a partner or an amount']
                assert len(search) == 1
                call(SESSION, 'fill', '@' + search[0], before['payment_move_name'])
                call(SESSION, 'wait', candidate); call(SESSION, 'click', candidate)
            call(SESSION, 'wait', '--fn', "!!document.querySelector('.o_om_bank_rec_validate:not([disabled])')")
            receipt['proposal_screenshot'] = capture('native-match-proposal')
            receipt['validation_dispatched'] = True; private_json(RECEIPT, receipt)
            start = time.monotonic(); call(SESSION, 'click', '.o_om_bank_rec_validate')
            call(SESSION, 'wait', '--fn', "!document.querySelector('.o_om_bank_rec_validate') || !!document.querySelector('.o_om_bank_rec_validate[disabled]')")
            receipt['validation_seconds'] = round(time.monotonic() - start, 3)
        after = matching_evidence(seed, line_id)
        # The UI can finish its refresh before authoritative readback becomes
        # visible. Poll the same retained line; never repeat validation.
        for _ in range(5):
            if after['line']['is_reconciled']:
                break
            time.sleep(.5)
            after = matching_evidence(seed, line_id)
        receipt['last_readback'] = after; private_json(RECEIPT, receipt)
        assert after['line']['is_reconciled'] and len(after['clearing']) == 2 and len(after['pairs']) == 1
        assert after['pairs'][0]['amount'] == 1000000 and all(row['amount_residual'] == 0 for row in after['clearing'])
        assert after['payment_count'] == seed['payments_after_seed']
        for move_id in [after['line']['move_id'][0], seed['payment_move_id']]:
            assert round(sum(row['debit'] - row['credit'] for row in after['entries'] if row['move_id'][0] == move_id), 2) == 0
        call(SESSION, 'click', '[data-filter="reconciled"]')
        call(SESSION, 'wait', selector); call(SESSION, 'click', selector)
        call(SESSION, 'wait', '--fn', "!!document.querySelector(" + json.dumps(selector + '.o_selected.o_reconciled') + ") && !!document.querySelector('.o_om_bank_rec_header')")
        receipt['evidence'] = after; receipt['result_screenshot'] = capture('native-match-result')
        receipt['recovered_by_exact_line_readback'] = bool(before['line']['is_reconciled'])
        receipt['passed'] = True; receipt['completed_at'] = datetime.now(timezone.utc).isoformat()
        private_json(RECEIPT, receipt)
        print(json.dumps({'passed': True, 'matched_existing_payment': True, 'new_payments': 0,
            'balanced_entries': True, 'live_financial_writes': False}))
    except Exception:
        receipt['last_snapshot'] = call(SESSION, 'snapshot', '-i', '-c')
        raise
    finally:
        receipt['cleanup'] = close_owned(SESSION)
        if saved:
            call(SESSION, 'auth', 'delete', SESSION)
            receipt['cleanup']['after_vault_delete'] = close_owned(SESSION)
        private_json(RECEIPT, receipt)


if __name__ == '__main__':
    run()
