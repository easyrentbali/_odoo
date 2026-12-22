"""Execute in Odoo shell in the exact hosted sample database, never live books."""
import base64
import hashlib
import io
import json
import subprocess

DATABASE = 'accounting_bca_qa_20261223_hosted'
assert env.cr.dbname == DATABASE, 'Refusing to seed any live accounting database'
revision = globals().get('QA_REVISION', 'initial')
assert revision in ('initial', 'retained-v2')
key = 'erb.bca.qa.hosted.20261223' + ('.retained-v2' if revision == 'retained-v2' else '')
existing = env['ir.config_parameter'].sudo().get_param(key)
if existing:
    result = json.loads(existing)
    assert result['database'] == DATABASE
    assert env['account.payment'].browse(result['payment_id']).exists()
    assert len(env['erb.bca.statement'].browse(result['statement_ids']).exists()) == 4
else:
    # The QA web-assets directory is ephemeral. Keep every new private sample
    # source in the isolated database so stopping this pod cannot discard it.
    env['ir.config_parameter'].sudo().set_param('ir_attachment.location', 'db')
    env['ir.cron'].with_context(active_test=False).search([]).write({'active': False})
    env['ir.mail_server'].with_context(active_test=False).search([]).write({'active': False})
    company = env['res.company'].browse(1)
    assert company.name == 'PT EBM' and company.currency_id.name == 'IDR'
    company.write({'om_reconcile_auto': False, 'om_reconcile_tolerance': 0})
    def account(code, name, kind, reconcile=False):
        if revision == 'retained-v2':
            code = code.replace('QABCA', 'QABCB')
        assert not env['account.account'].search_count([('code', '=', code)])
        return env['account.account'].create({'code': code, 'name': 'SAMPEL QA — ' + name,
            'account_type': kind, 'reconcile': reconcile, 'company_ids': [(6, 0, [company.id])]})
    bank = account('QABCA001', 'Bank BCA', 'asset_cash')
    suspense = account('QABCA002', 'Suspense', 'asset_current')
    outstanding = account('QABCA003', 'Penerimaan belum dicocokkan', 'asset_current', True)
    receivable = account('QABCA004', 'Piutang BUDI', 'asset_receivable', True)
    partner = env['res.partner'].create({'name': 'BUDI — SAMPEL REKONSTRUKSI AVANZA',
        'company_id': company.id, 'property_account_receivable_id': receivable.id})
    rows = [
        ['01/12', 'BUDI Avanza partial receipt - reconstructed sample', '1.000.000,00', 'CR', '11.000.000,00'],
        ['02/12', 'Combined receipts - reconstructed sample', '1.000.000,00', 'CR', '12.000.000,00'],
        ['03/12', 'Customer overpayment - reconstructed sample', '250.000,00', 'CR', '12.250.000,00'],
        ['04/12', 'BCA fee - reconstructed sample', '6.500,00', 'DB', '12.243.500,00'],
        ['05/12', 'Refundable deposit receipt - reconstructed sample', '300.000,00', 'CR', '12.543.500,00'],
        ['06/12', 'Deposit release - reconstructed sample', '400.000,00', 'DB', '12.143.500,00'],
        ['07/12', 'Customer refund - reconstructed sample', '1.150.000,00', 'DB', '10.993.500,00'],
        ['08/12', 'Repeated genuine transaction - reconstructed sample', '25.000,00', 'CR', '11.018.500,00'],
        ['08/12', 'Repeated genuine transaction - reconstructed sample', '25.000,00', 'CR', '11.043.500,00'],
    ]
    import csv
    output = io.StringIO(); writer = csv.writer(output, delimiter=';')
    writer.writerow(['TANGGAL', 'KETERANGAN', 'MUTASI', 'DB/CR', 'SALDO']); writer.writerows(rows)
    csv_bytes = output.getvalue().encode()
    xlsx_code = "import io,json,sys;from openpyxl import Workbook;w=Workbook();s=w.active;s.append(['TANGGAL','KETERANGAN','MUTASI','DB/CR','SALDO']);[s.append(r)for r in json.load(sys.stdin)];b=io.BytesIO();w.save(b);sys.stdout.buffer.write(b.getvalue())"
    xlsx_bytes = subprocess.run(['/opt/erb-bank-python/bin/python', '-c', xlsx_code],
        input=json.dumps(rows).encode(), capture_output=True, check=True, timeout=20).stdout
    lines = ['RECONSTRUCTED BCA SAMPLE - NOT A BANK STATEMENT', 'NO REKENING : 0001112222',
        'PERIODE : DESEMBER 2026', 'TANGGAL KETERANGAN CBG MUTASI SALDO', 'SALDO AWAL : 10.000.000,00']
    lines += [f'{row[0]} {row[1]} 0998 {row[2]} {row[3]} {row[4]}' for row in rows]
    lines += ['SALDO AKHIR : 11.043.500,00']
    content = ('BT /F1 7 Tf 25 805 Td 14 TL\n' + '\n'.join('(' + line.replace('(', '\\(').replace(')', '\\)') + ') Tj T*' for line in lines) + '\nET').encode()
    objects = [b'<< /Type /Catalog /Pages 2 0 R >>', b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
        b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>',
        b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>', b'<< /Length ' + str(len(content)).encode() + b' >>\nstream\n' + content + b'\nendstream']
    pdf_bytes = b'%PDF-1.4\n'; offsets = [0]
    for index, obj in enumerate(objects, 1):
        offsets.append(len(pdf_bytes)); pdf_bytes += str(index).encode() + b' 0 obj\n' + obj + b'\nendobj\n'
    xref = len(pdf_bytes); pdf_bytes += b'xref\n0 6\n0000000000 65535 f \n' + b''.join(f'{offset:010d} 00000 n \n'.encode() for offset in offsets[1:])
    pdf_bytes += b'trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n' + str(xref).encode() + b'\n%%EOF'
    scan_code = "import io,sys,pypdfium2;d=pypdfium2.PdfDocument(sys.stdin.buffer.read());i=d[0].render(scale=3).to_pil().convert('RGB');b=io.BytesIO();i.save(b,format='PDF',resolution=216);sys.stdout.buffer.write(b.getvalue());d.close()"
    scan_bytes = subprocess.run(['/opt/erb-bank-python/bin/python', '-c', scan_code], input=pdf_bytes,
        capture_output=True, check=True, timeout=20).stdout
    statements = env['erb.bca.statement']; journals = env['account.journal']
    for label, extension, data, code in [('CSV', 'csv', csv_bytes, 'QBC1'), ('XLSX', 'xlsx', xlsx_bytes, 'QBC2'),
            ('PDF teks', 'pdf', pdf_bytes, 'QBC3'), ('PDF pindai OCR', 'pdf', scan_bytes, 'QBC4')]:
        if revision == 'retained-v2':
            code = code.replace('QBC', 'QBD')
        journal = env['account.journal'].create({'name': 'SAMPEL BCA — ' + label, 'type': 'bank', 'code': code,
            'company_id': company.id, 'default_account_id': bank.id, 'suspense_account_id': suspense.id})
        method = journal.inbound_payment_method_line_ids.filtered(lambda item: item.code == 'manual')[:1]
        assert method
        method.payment_account_id = outstanding
        journals |= journal
        statements |= env['erb.bca.statement'].create({'company_id': company.id, 'journal_id': journal.id,
            'filename': 'SAMPEL-REKONSTRUKSI-BCA-' + label.replace(' ', '-') + ('-retained-v2' if revision == 'retained-v2' else '') + '.' + extension,
            'source_file': base64.b64encode(data), 'format': extension, 'number_format': 'id-ID',
            'account_number': '0001112222', 'account_verified': True, 'period_start': '2026-12-01',
            'period_end': '2026-12-31', 'opening_balance': '10.000.000,00', 'closing_balance': '11.043.500,00', 'is_sample': True})
    payment = env['account.payment'].create({'company_id': company.id, 'journal_id': journals[0].id,
        'payment_method_line_id': journals[0].inbound_payment_method_line_ids[:1].id,
        'partner_id': partner.id, 'partner_type': 'customer', 'payment_type': 'inbound', 'amount': 1000000,
        'currency_id': company.currency_id.id, 'date': '2026-12-01', 'memo': 'BUDI Avanza — SAMPEL QA penerimaan yang sudah ada'})
    payment.action_post()
    result = {'database': DATABASE, 'operation_id': key, 'statement_ids': statements.ids, 'row_count': len(rows),
        'fixture_revision': revision, 'source_storage': 'database',
        'payment_id': payment.id, 'payment_move_id': payment.move_id.id, 'payments_after_seed': env['account.payment'].search_count([]),
        'outstanding_account_id': outstanding.id, 'partner_id': partner.id,
        'source_sha256': {statement.filename: hashlib.sha256(base64.b64decode(statement.source_file)).hexdigest() for statement in statements}}
    env['ir.config_parameter'].sudo().set_param(key, json.dumps(result))
    env['ir.config_parameter'].sudo().set_param('web.base.url', 'https://bca-qa-odoo.intra.easyrentbali.com')
    # The clone intentionally omits original private attachments. Regenerate only compiled web assets.
    env['ir.attachment'].search([('url', '=like', '/web/assets/%')]).unlink()
    env.cr.commit()
print('BCA_QA_SEED=' + json.dumps(result))
