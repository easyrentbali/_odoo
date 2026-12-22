"""Native Finance upload/review/import. No automated bank scraping or payment creation."""
from contextvars import ContextVar
from decimal import Decimal
import base64
import hashlib
import json
import subprocess
from odoo import api, fields, models, _
from odoo.exceptions import AccessError, UserError, ValidationError

_internal = ContextVar('erb_bca_statement_internal', default=False)


class StatementSourceAttachment(models.Model):
    _inherit = 'ir.attachment'

    def _check_bca_source_change(self, values=None):
        for attachment in self:
            if attachment.res_model != 'erb.bca.statement' or not attachment.res_id:
                continue
            if values and values.get('public'):
                raise AccessError(_('BCA statement sources must remain private.'))
            statement = self.env['erb.bca.statement'].browse(attachment.res_id).exists()
            if statement.row_ids.filtered('native_line_id'):
                raise UserError(_('Retain the original private attachment of the imported bank statement.'))

    def write(self, values):
        if set(values) & {'raw', 'datas', 'db_datas', 'store_fname', 'res_model', 'res_id', 'res_field', 'public', 'name', 'type', 'url'}:
            self._check_bca_source_change(values)
        return super().write(values)

    def unlink(self):
        self._check_bca_source_change()
        return super().unlink()


def run_parser(content, format, context, selected=None, confirmed=None):
    payload = {'content_base64': base64.b64encode(content).decode(), 'format': format, 'context': context}
    if selected is not None:
        payload.update(selected_ids=selected, confirmed_ocr_ids=confirmed or [])
    try:
        result = subprocess.run(['/opt/erb-bank-python/bin/python', '/opt/erb-bank-parser/cli.py'],
            input=json.dumps(payload).encode(), capture_output=True, timeout=90, check=False)
        if result.returncode or len(result.stdout) > 8 * 1024 * 1024:
            raise ValueError('Parser review required')
        parsed = json.loads(result.stdout)
        if parsed.get('error'):
            raise ValueError('Parser review required')
        return parsed
    except (ValueError, OSError, subprocess.SubprocessError):
        raise UserError(_('BCA parsing needs review. Check file type, account, period, number format and balances. The private source is retained.')) from None


class Statement(models.Model):
    _name = 'erb.bca.statement'
    _description = 'Private BCA statement review'
    _rec_name = 'filename'
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company, ondelete='restrict')
    journal_id = fields.Many2one('account.journal', required=True, ondelete='restrict', domain="[('company_id','=',company_id),('type','=','bank')]")
    filename = fields.Char(required=True)
    source_file = fields.Binary(required=True, attachment=True)
    format = fields.Selection([('csv', 'CSV'), ('xlsx', 'XLSX'), ('pdf', 'Text or printed scanned PDF')], required=True)
    number_format = fields.Selection([('id-ID', '1.234,56'), ('en-US', '1,234.56')], required=True)
    period_start = fields.Date(required=True)
    period_end = fields.Date(required=True)
    account_number = fields.Char(required=True)
    account_verified = fields.Boolean(string='Account checked against private statement', default=False)
    unmarked_credit = fields.Boolean(string='This source format uses unmarked amounts for credits', default=False)
    opening_balance = fields.Char(required=True, help='Use the selected number format.')
    closing_balance = fields.Char(required=True, help='Use the selected number format.')
    corrections_json = fields.Text(default='{}', help='Explicit corrections keyed by immutable source row ID; source bytes remain unchanged.')
    summary_corrections_json = fields.Text(default='{}')
    is_sample = fields.Boolean(string='Reconstructed sample', default=True)
    genuine_evidence_reference = fields.Char(help='Required for live books. A sample or manual bank-check status is not genuine bank evidence.')
    acknowledge_overlap = fields.Boolean(string='Finance reviewed the listed overlapping periods', default=False)
    source_sha256 = fields.Char(readonly=True, copy=False, index=True)
    result_json = fields.Json(readonly=True, copy=False)
    review_revision = fields.Char(readonly=True, copy=False)
    status = fields.Selection([('draft', 'Upload'), ('review', 'Needs review'), ('ready', 'Validated — select rows'), ('imported', 'Imported — Finance matching')], default='draft', required=True, readonly=True)
    issues = fields.Text(readonly=True)
    overlap_names = fields.Text(readonly=True)
    row_ids = fields.One2many('erb.bca.statement.row', 'statement_id')
    _exact_source_unique = models.Constraint('UNIQUE(company_id,journal_id,source_sha256)', 'This exact statement source already has a retained review in this company/journal.')

    @api.model_create_multi
    def create(self, values_list):
        if not _internal.get() and any(set(values) & {'source_sha256', 'result_json', 'review_revision', 'status', 'issues', 'overlap_names', 'row_ids'} for values in values_list):
            raise AccessError(_('Parse and validation evidence is managed by the BCA workflow.'))
        return super().create(values_list)

    def _authorize(self):
        self.ensure_one(); self.check_access('write')
        if not self.env.user.has_group('account.group_account_invoice') or self.company_id not in self.env.user.company_ids:
            raise AccessError(_('Native Finance and company access are required.'))
        if self.journal_id.company_id != self.company_id or self.journal_id.type != 'bank' or self.company_id.currency_id.name != 'IDR':
            raise UserError(_('Choose the permitted company and its IDR bank journal.'))
        if self.journal_id.bank_account_id.acc_number and ''.join(filter(str.isdigit, self.account_number)) != ''.join(filter(str.isdigit, self.journal_id.bank_account_id.acc_number)):
            raise UserError(_('The selected journal bank account differs from the statement account.'))

    def _context(self):
        try:
            corrections = json.loads(self.corrections_json or '{}'); summaries = json.loads(self.summary_corrections_json or '{}')
        except ValueError:
            raise UserError(_('Corrections must be valid JSON. Original cells remain in the source file.')) from None
        return {'company': self.company_id.name, 'bank': 'BCA', 'account': self.account_number, 'currency': 'IDR',
            'number_format': self.number_format, 'period_start': str(self.period_start), 'period_end': str(self.period_end),
            'opening_balance': self.opening_balance, 'closing_balance': self.closing_balance,
            'account_verified_from_source': self.account_verified, 'unmarked_amounts_are_credit': self.unmarked_credit,
            'corrections': corrections, 'summary_corrections': summaries}

    def _source(self):
        content = base64.b64decode(self.source_file or b'', validate=True)
        if not content or len(content) > 10 * 1024 * 1024:
            raise UserError(_('BCA files must be at most10MiB.'))
        return content

    def write(self, values):
        managed = {'source_sha256', 'result_json', 'review_revision', 'status', 'issues', 'overlap_names'}
        if managed.intersection(values) and not _internal.get():
            raise AccessError(_('Parse and validation evidence is managed by the BCA workflow.'))
        if not _internal.get():
            for record in self:
                if record.row_ids.filtered('native_line_id'):
                    raise UserError(_('Imported statements and their private source cannot be changed. Retain the native results for review.'))
            # Any source/context change invalidates the accepted parse and requires another explicit review.
            if 'row_ids' in values:
                for command in values['row_ids']:
                    if len(command) != 3 or command[0] != 1 or command[1] not in self.row_ids.ids or set(command[2]) - {'selected', 'ocr_confirmed'}:
                        raise AccessError(_('Only row selections and explicit OCR confirmations can be changed here.'))
            if set(values) - {'row_ids', 'acknowledge_overlap'}:
                values = {**values, 'status': 'draft', 'review_revision': False}
        return super().write(values)

    def unlink(self):
        if any(record.row_ids.filtered('native_line_id') for record in self):
            raise UserError(_('Retain imported bank source and row provenance.'))
        return super().unlink()

    def action_parse(self):
        self._authorize()
        if self.row_ids.filtered('native_line_id'):
            raise UserError(_('Imported rows must be retained and cannot be reparsed.'))
        content = self._source(); parsed = run_parser(content, self.format, self._context())
        overlap = self.search([('id', '!=', self.id), ('company_id', '=', self.company_id.id), ('journal_id', '=', self.journal_id.id),
            ('source_sha256', '!=', False), ('period_start', '<=', self.period_end), ('period_end', '>=', self.period_start)])
        exact = self.search([('id', '!=', self.id), ('company_id', '=', self.company_id.id), ('journal_id', '=', self.journal_id.id), ('source_sha256', '=', parsed['source_sha256'])], limit=1)
        if exact:
            raise UserError(_('This exact source file is already retained in BCA review %s. Open that review; do not upload it again.') % exact[0].display_name)
        revision = hashlib.sha256(json.dumps([parsed, self._context()], sort_keys=True, default=str).encode()).hexdigest()
        old_choices = {row.source_row_id: (row.selected, row.ocr_confirmed) for row in self.row_ids}
        token = _internal.set(True)
        try:
            self.row_ids.unlink()
            for row in parsed['rows']:
                selected, confirmed = old_choices.get(row['id'], (False, False))
                self.env['erb.bca.statement.row'].create({'statement_id': self.id, 'company_id': self.company_id.id,
                    'source_row_id': row['id'], 'page': row['page'], 'source_rows': json.dumps(row['source_rows']),
                    'date': row.get('date'), 'description': row['description'], 'direction': row.get('direction'),
                    'amount': float(Decimal(row.get('amount_minor', 0)) / 100), 'balance': float(Decimal(row.get('running_balance_minor', 0)) / 100),
                    'ocr': row['ocr'], 'ocr_confidence': row.get('ocr_confidence'), 'ocr_confirmed': confirmed,
                    'errors': '\n'.join(row['errors']), 'selected': selected and row['valid']})
            self.write({'source_sha256': parsed['source_sha256'], 'result_json': parsed, 'review_revision': revision,
                'status': 'ready' if parsed['valid'] else 'review', 'issues': '\n'.join(parsed['issues']),
                'overlap_names': '\n'.join(record.display_name for record in overlap)})
        finally:
            _internal.reset(token)
        return True

    def action_import(self):
        self._authorize()
        self.env.cr.execute('SELECT id FROM erb_bca_statement WHERE id=%s FOR UPDATE', (self.id,))
        self.invalidate_recordset()
        if self.status == 'imported':
            return self.action_open_transactions()
        if self.status != 'ready' or not self.review_revision:
            raise UserError(_('Parse, review and validate this statement before importing.'))
        if self.overlap_names and not self.acknowledge_overlap:
            raise UserError(_('An overlapping period is retained. Review those statements before selecting any rows.'))
        if self.is_sample and not self.env.cr.dbname.startswith('accounting_bca_qa_'):
            raise UserError(_('Reconstructed samples can be imported only in the isolated bank-test database.'))
        if not self.is_sample and not self.genuine_evidence_reference:
            raise UserError(_('Live bank imports require genuine statement evidence and its private reference.'))
        if self.company_id.om_reconcile_auto or self.company_id.om_reconcile_tolerance:
            raise UserError(_('Disable automatic reconciliation and tolerance writeoffs before importing. Finance matching is a separate step.'))
        selected = self.row_ids.filtered('selected')
        if not selected:
            raise UserError(_('Select the validated rows to import.'))
        parsed = run_parser(self._source(), self.format, self._context(), selected.mapped('source_row_id'), self.row_ids.filtered('ocr_confirmed').mapped('source_row_id'))
        revision = hashlib.sha256(json.dumps([{key: value for key, value in parsed.items() if key != 'selected_rows'}, self._context()], sort_keys=True, default=str).encode()).hexdigest()
        if revision != self.review_revision:
            raise UserError(_('The source or corrections changed. Parse and review again before importing.'))
        by_id = {row.source_row_id: row for row in selected}
        token = _internal.set(True)
        try:
            for row in parsed['selected_rows']:
                stored = by_id[row['id']]
                if stored.native_line_id:
                    continue
                native = self.env['account.bank.statement.line'].with_company(self.company_id).create({
                    'journal_id': self.journal_id.id, 'date': row['date'], 'payment_ref': row['description'],
                    'amount': float(Decimal(row['signed_minor']) / 100), 'unique_import_id': str(self.journal_id.id) + '-erb-bca:' + row['id']})
                stored.write({'native_line_id': native.id})
            self.write({'status': 'imported'})
        finally:
            _internal.reset(token)
        return self.action_open_transactions()

    def action_open_transactions(self):
        self.ensure_one(); self.check_access('read')
        return {'type': 'ir.actions.act_window', 'name': _('BCA transactions — Finance matching'),
            'res_model': 'account.bank.statement.line', 'view_mode': 'list,form', 'domain': [('id', 'in', self.row_ids.native_line_id.ids)]}


class StatementRow(models.Model):
    _name = 'erb.bca.statement.row'
    _description = 'Private BCA row provenance and Finance selection'
    _order = 'id'
    statement_id = fields.Many2one('erb.bca.statement', required=True, ondelete='cascade')
    company_id = fields.Many2one('res.company', required=True, ondelete='restrict')
    selected = fields.Boolean(default=False)
    ocr_confirmed = fields.Boolean(default=False, string='OCR checked against original page')
    source_row_id = fields.Char(required=True, readonly=True, index=True)
    page = fields.Integer(readonly=True)
    source_rows = fields.Char(readonly=True)
    date = fields.Date(readonly=True)
    description = fields.Text(readonly=True)
    direction = fields.Char(readonly=True)
    amount = fields.Float(readonly=True, digits=(16, 2))
    balance = fields.Float(readonly=True, digits=(16, 2))
    ocr = fields.Boolean(readonly=True)
    ocr_confidence = fields.Float(readonly=True)
    errors = fields.Text(readonly=True)
    native_line_id = fields.Many2one('account.bank.statement.line', readonly=True, ondelete='restrict')
    _source_unique = models.Constraint('UNIQUE(statement_id,source_row_id)', 'This source row is already retained.')

    @api.model_create_multi
    def create(self, values_list):
        if not _internal.get():
            raise AccessError(_('Source rows are created only by the parser.'))
        return super().create(values_list)

    def write(self, values):
        if not _internal.get() and set(values) - {'selected', 'ocr_confirmed'}:
            raise AccessError(_('Source cells and provenance are immutable. Use explicit reviewed corrections and reparse.'))
        if not _internal.get() and any(row.statement_id.status == 'imported' for row in self):
            raise UserError(_('Retain the imported selection and confirmations.'))
        return super().write(values)

    def unlink(self):
        if not _internal.get() or self.filtered('native_line_id'):
            raise AccessError(_('Retain source row provenance.'))
        return super().unlink()
