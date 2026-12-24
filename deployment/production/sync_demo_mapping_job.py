"""Apply one explicitly authorized no-tax demonstration mapping in native shell.

The operator supplies private REQUEST data after a fresh matched recovery point.
This creates no invoice/payment and never enables unattended posting.
"""
import json

assert env.cr.dbname == 'accounting_full_gdb_20261218'
assert REQUEST['tax_policy'] == 'explicit_no_tax' and REQUEST['authorization_id']
assert REQUEST['company'] in ('PT EBM', 'PT AIZE') and REQUEST['billed_party']
assert 1 <= len(REQUEST['documents']) <= 10
company = env['res.company'].search([('name', '=', REQUEST['company'])])
assert len(company) == 1 and company.currency_id.name == REQUEST['currency']
env = env(context={**env.context, 'allowed_company_ids': company.ids})
receivable = env['account.account'].search([('company_ids', 'in', company.ids), ('code', '=', '13010'), ('account_type', '=', 'asset_receivable')])
assert len(receivable) == 1
partners = env['res.partner'].with_context(active_test=False).search([('name', '=', REQUEST['billed_party']), '|', ('company_id', '=', company.id), ('company_id', '=', False)])
assert len(partners) <= 1, 'Ambiguous billed party;never merge or guess an existing contact'
partner = partners or env['res.partner'].with_context(no_reset_password=True, mail_create_nosubscribe=True, tracking_disable=True).create({
    'name': REQUEST['billed_party'], 'company_id': company.id, 'customer_rank': 1,
    'property_account_receivable_id': receivable.id, 'comment': REQUEST['billing_note']})
assert partner.active and partner.with_company(company).property_account_receivable_id == receivable
journal = env['account.journal'].search([('company_id', '=', company.id), ('type', '=', 'sale'), ('name', '=', 'Sales')])
assert len(journal) == 1
result = {'database': env.cr.dbname, 'company': company.name, 'partner_id': partner.id, 'mappings': [], 'invoices_created': 0}
for document in REQUEST['documents']:
    assert document['kind'] == 'invoice' and document['source_id'].startswith('line:')
    account = env['account.account'].search([('company_ids', 'in', company.ids), ('code', '=', document['account_code']), ('account_type', 'in', ['income', 'income_other'])])
    assert len(account) == 1
    assert not env['erb.booking.sync'].search_count([('company_id', '=', company.id), ('source_id', '=', document['source_id'])]), 'Existing operation requires exact readback'
    mapping = env['erb.booking.sync.mapping'].search([('company_id', '=', company.id), ('source_id', '=', document['source_id']), ('kind', '=', 'invoice')])
    values = {'company_id': company.id, 'source_id': document['source_id'], 'kind': 'invoice', 'reviewed': True,
        'evidence_reference': REQUEST['authorization_id'] + ' / ' + document['reference'], 'partner_id': partner.id,
        'journal_id': journal.id, 'currency_id': company.currency_id.id, 'income_account_id': account.id, 'tax_policy': 'explicit_no_tax'}
    if mapping:
        assert len(mapping) == 1 and all(mapping[field].id == value if mapping._fields[field].type == 'many2one' else mapping[field] == value for field, value in values.items()), 'Existing mapping differs;do not overwrite'
    else:
        mapping = env['erb.booking.sync.mapping'].create(values)
    result['mappings'].append({'id': mapping.id, 'source_id': mapping.source_id, 'income_code': account.code, 'income_name': account.name})
admission = env['erb.booking.sync.company'].search([('company_id', '=', company.id)])
assert len(admission) <= 1
if admission:
    admission.enabled = True
else:
    admission = env['erb.booking.sync.company'].create({'company_id': company.id, 'enabled': True})
result['admission_id'] = admission.id
env.cr.commit()
print('DEMO_MAPPING=' + json.dumps(result))
