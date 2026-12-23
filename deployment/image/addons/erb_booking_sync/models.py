"""One native transaction per operation, under the authenticated user's permissions."""
from contextvars import ContextVar
from decimal import Decimal
import json
from odoo import api, fields, models, _
from odoo.exceptions import AccessError, ValidationError
from .policy import DATABASE, KINDS, document_payload, exact_minor, validate, legacy_reference_candidates

_internal = ContextVar('erb_booking_sync_internal', default=False)


class SyncCompany(models.Model):
    _name = 'erb.booking.sync.company'
    _description = 'Booking connector company admission'
    _rec_name = 'company_id'
    company_id = fields.Many2one('res.company', required=True, ondelete='restrict')
    enabled = fields.Boolean(default=False)
    _company_unique = models.Constraint('UNIQUE(company_id)', 'A connector company already exists.')


class SyncMapping(models.Model):
    _name = 'erb.booking.sync.mapping'
    _description = 'Finance-reviewed booking document mapping'
    _rec_name = 'source_id'
    company_id = fields.Many2one('res.company', required=True, ondelete='restrict')
    source_id = fields.Char(required=True, index=True)
    kind = fields.Selection([(kind, kind.replace('_', ' ').title()) for kind in KINDS], required=True)
    reviewed = fields.Boolean(default=False)
    evidence_reference = fields.Char(help='Private source/Finance review reference; never a password or token.')
    partner_id = fields.Many2one('res.partner', ondelete='restrict')
    journal_id = fields.Many2one('account.journal', ondelete='restrict')
    currency_id = fields.Many2one('res.currency', ondelete='restrict')
    income_account_id = fields.Many2one('account.account', ondelete='restrict')
    liability_account_id = fields.Many2one('account.account', ondelete='restrict')
    bank_account_id = fields.Many2one('account.account', ondelete='restrict')
    payment_method_line_id = fields.Many2one('account.payment.method.line', ondelete='restrict')
    tax_policy = fields.Selection([('explicit_no_tax', 'Finance reviewed: no tax'), ('needs_review', 'Needs tax review')], default='needs_review', required=True)
    original_move_id = fields.Many2one('account.move', ondelete='restrict')
    legacy_move_id = fields.Many2one('account.move', ondelete='restrict')
    legacy_payment_id = fields.Many2one('account.payment', ondelete='restrict')
    legacy_operation_id = fields.Char()
    legacy_source_sha256 = fields.Char()
    _source_unique = models.Constraint('UNIQUE(company_id,source_id,kind)', 'A source document mapping already exists.')

    def write(self, values):
        if set(values) - {'reviewed'}:
            for mapping in self:
                if self.env['erb.booking.sync'].search_count([('mapping_id', '=', mapping.id)], limit=1):
                    raise ValidationError(_('A used source mapping cannot be retargeted. Disable review and investigate its existing document.'))
        return super().write(values)


class BookingSync(models.Model):
    _name = 'erb.booking.sync'
    _description = 'Immutable ERP booking sync operation'
    _rec_name = 'source_reference'
    operation_key = fields.Char(required=True, index=True, readonly=True, copy=False)
    company_id = fields.Many2one('res.company', required=True, ondelete='restrict', readonly=True)
    source_id = fields.Char(required=True, index=True, readonly=True)
    kind = fields.Selection([(kind, kind) for kind in KINDS], required=True, readonly=True)
    source_reference = fields.Char(required=True, readonly=True)
    source_revision = fields.Char(required=True, readonly=True)
    source_payload = fields.Json(required=True, readonly=True)
    source_fingerprint = fields.Char(required=True, readonly=True)
    mapping_id = fields.Many2one('erb.booking.sync.mapping', required=True, readonly=True, ondelete='restrict')
    move_id = fields.Many2one('account.move', readonly=True, ondelete='restrict')
    payment_id = fields.Many2one('account.payment', readonly=True, ondelete='restrict')
    _operation_unique = models.Constraint('UNIQUE(operation_key)', 'This operation already exists.')
    _source_unique = models.Constraint('UNIQUE(company_id,source_id,kind)', 'This source already has an accounting operation.')

    @api.model_create_multi
    def create(self, values_list):
        if not _internal.get():
            raise AccessError(_('Sync identities are managed only by the transactional connector.'))
        return super().create(values_list)

    def write(self, values):
        raise AccessError(_('Sync operation evidence is immutable.'))

    def unlink(self):
        raise AccessError(_('Retain sync operation evidence and destination documents.'))

    @api.model
    def _company(self, company, expected_database):
        if self.env.cr.dbname != DATABASE or expected_database != DATABASE or not self.env.user.has_group('account.group_account_invoice'):
            raise AccessError(_('This connector is restricted to the approved full-data accounting database.'))
        if not str(company).isdigit():
            raise AccessError(_('Invalid company.'))
        selected = self.env['res.company'].browse(int(company)).exists()
        if not selected or selected not in self.env.user.company_ids or selected.name not in ('PT EBM', 'PT AIZE'):
            raise AccessError(_('Company is not permitted.'))
        return selected

    @api.model
    def companies(self, expected_database):
        if self.env.cr.dbname != DATABASE or expected_database != DATABASE:
            raise AccessError(_('Wrong physical database.'))
        if not self.env.user.has_group('account.group_account_invoice'):
            raise AccessError(_('Finance access is required.'))
        return [{'id': str(company.id), 'name': company.name} for company in self.env.user.company_ids
                if company.name in ('PT EBM', 'PT AIZE')]

    @api.model
    def _imported_move_matches(self, move, operation_id, source_sha):
        from pathlib import Path
        checkpoint = Path('/var/lib/odoo/.full-gdb-20261218/odoo-checkpoint.json')
        if not source_sha or len(source_sha) != 64 or not operation_id or move.ref != operation_id or not checkpoint.is_file() or checkpoint.stat().st_size > 16 * 1024 * 1024:
            return False
        provenance = json.loads(checkpoint.read_text())
        imported = provenance.get('operations', {}).get(operation_id, {})
        return provenance.get('source_sha256') == source_sha and imported.get('move_id') == move.id

    @api.model
    def _original_matches(self, mapping, document):
        source_id = document.get('originalDocumentId')
        if not source_id or not mapping.original_move_id:
            return False
        original = self.search([('company_id', '=', mapping.company_id.id), ('source_id', '=', source_id)], limit=2)
        if original:
            return len(original) == 1 and (original.move_id or original.payment_id.move_id) == mapping.original_move_id
        return self._imported_move_matches(mapping.original_move_id, source_id, mapping.legacy_source_sha256)

    def _result(self):
        self.ensure_one()
        document = self.source_payload
        move = self.move_id
        payment = self.payment_id
        native = payment or move
        native.check_access('read')
        if not native or native.company_id != self.company_id or native.currency_id.name != document['currency']:
            return {'review_code': 'SOURCE_CHANGED'}
        if payment:
            expected_direction = 'outbound' if document.get('refundMode') == 'cash' else 'inbound'
            if payment.payment_type != expected_direction or payment.partner_type != 'customer' or payment.partner_id != self.mapping_id.partner_id:
                return {'review_code': 'SOURCE_CHANGED'}
            amount = payment.amount
            state = 'posted' if payment.move_id.state == 'posted' else 'draft' if payment.state == 'draft' else 'needs_review'
            residual = None
        else:
            if document['kind'] in ('invoice', 'refund') and (move.partner_id != self.mapping_id.partner_id or move.move_type != ('out_refund' if document['kind'] == 'refund' else 'out_invoice')):
                return {'review_code': 'SOURCE_CHANGED'}
            amount = move.amount_total if move.is_invoice() else sum(move.line_ids.mapped('debit'))
            state = move.state if move.state in ('draft', 'posted') else 'needs_review'
            residual = move.amount_residual if move.is_invoice() else None
        if str(native.date) != document['sourceDate'] or exact_minor(amount, document['currencyDecimals']) != document['amountMinor']:
            return {'review_code': 'SOURCE_CHANGED'}
        result = {'operationKey': self.operation_key, 'sourceId': self.source_id, 'state': state,
                  'destinationId': str(native.id), 'destinationUrl': 'https://odoo.intra.easyrentbali.com/full-data-document/' + native._name + '/' + str(native.id) + '/' + str(self.company_id.id),
                  'amountMinor': document['amountMinor'], 'currency': document['currency']}
        if residual is not None:
            result['residualMinor'] = exact_minor(residual, document['currencyDecimals'])
        return result

    @api.model
    def readback(self, operation_key, source_id, company, expected_database):
        validate(operation_key, source_id, company, expected_database, self.env.cr.dbname)
        selected = self._company(company, expected_database)
        self = self.with_company(selected).with_context(allowed_company_ids=[selected.id])
        row = self.search([('operation_key', '=', operation_key), ('company_id', '=', selected.id), ('source_id', '=', source_id)], limit=2)
        if len(row) > 1:
            return {'review_code': 'LEGACY_REVIEW'}
        return row._result() if row else None

    def _owned_distinct_invoice(self, candidate, document):
        """A verified separate connector invoice is not an imported legacy match."""
        if candidate.x_gdb_reference or document['kind'] != 'invoice':
            return False
        owned = self.search([('move_id', '=', candidate.id), ('company_id', '=', candidate.company_id.id), ('kind', '=', 'invoice')], limit=2)
        if len(owned) != 1 or owned.mapping_id.legacy_move_id or owned.mapping_id.legacy_payment_id:
            return False
        original = owned.source_payload
        if original.get('reference') == document['reference'] or original.get('sourceId') == document['sourceId']:
            return False
        first, second = set(original.get('sourceLineIds', [])), set(document['sourceLineIds'])
        result = owned._result()
        return bool(first and second and first.isdisjoint(second) and result.get('state') in ('draft', 'posted') and not result.get('review_code'))

    @api.model
    def create_draft(self, operation_key, document, company, source_revision, expected_database):
        validate(operation_key, document.get('sourceId'), company, expected_database, self.env.cr.dbname)
        amount, fingerprint = document_payload(document, source_revision)
        selected = self._company(company, expected_database)
        self = self.with_company(selected).with_context(allowed_company_ids=[selected.id])
        # Serialize all operations on one native source identity. Native uniqueness is a second fence.
        self.env.cr.execute('SELECT pg_advisory_xact_lock(%s)', (int(operation_key[:15], 16),))
        existing = self.search([('company_id', '=', selected.id), ('source_id', '=', document['sourceId']), ('kind', '=', document['kind'])], limit=2)
        if existing:
            if len(existing) != 1 or existing.operation_key != operation_key or existing.source_fingerprint != fingerprint:
                return {'review_code': 'SOURCE_CHANGED'}
            return existing._result()
        admission = self.env['erb.booking.sync.company'].search([('company_id', '=', selected.id), ('enabled', '=', True)], limit=1)
        if not admission:
            return {'review_code': 'TARGET_DISABLED'}
        mapping = self.env['erb.booking.sync.mapping'].search([('company_id', '=', selected.id), ('source_id', '=', document['sourceId']), ('kind', '=', document['kind'])], limit=2)
        if len(mapping) != 1 or not mapping.reviewed or not mapping.evidence_reference or not mapping.partner_id or not mapping.journal_id or not mapping.currency_id:
            return {'review_code': 'MAPPING_REQUIRED'}
        if mapping.partner_id.company_id and mapping.partner_id.company_id != selected or mapping.journal_id.company_id != selected:
            return {'review_code': 'MAPPING_REQUIRED'}
        if mapping.currency_id.name != document['currency'] or mapping.currency_id.decimal_places != document['currencyDecimals'] or mapping.currency_id != selected.currency_id:
            # Foreign currency requires reviewed per-line issued-rate support; never use Odoo's live FX table implicitly.
            return {'review_code': 'MAPPING_REQUIRED'}
        move = self.env['account.move']
        payment = self.env['account.payment']
        if mapping.legacy_payment_id:
            payment = mapping.legacy_payment_id
            if mapping.legacy_move_id or document['kind'] != 'payment' or payment.company_id != selected or payment.partner_id != mapping.partner_id or not self._imported_move_matches(payment.move_id, mapping.legacy_operation_id, mapping.legacy_source_sha256):
                return {'review_code': 'LEGACY_REVIEW'}
        elif mapping.legacy_move_id:
            move = mapping.legacy_move_id
            # Mapping is explicit Finance evidence plus immutable source-operation identity, not a number match.
            if not self._imported_move_matches(move, mapping.legacy_operation_id, mapping.legacy_source_sha256):
                return {'review_code': 'LEGACY_REVIEW'}
            if document['kind'] in ('invoice', 'refund') and (move.partner_id != mapping.partner_id or move.move_type != ('out_refund' if document['kind'] == 'refund' else 'out_invoice')):
                return {'review_code': 'LEGACY_REVIEW'}
            if document['kind'] in ('deposit_receipt', 'deposit_release') and (move.move_type != 'entry' or not move.line_ids.filtered(lambda line: line.partner_id == mapping.partner_id)):
                return {'review_code': 'LEGACY_REVIEW'}
            if document['kind'] == 'payment':
                return {'review_code': 'LEGACY_REVIEW'}
        elif document['kind'] == 'invoice' or document['kind'] == 'refund' and document.get('refundMode') != 'cash':
            # Candidate search only blocks; it never links or changes imported history.
            labels = legacy_reference_candidates(document['reference'])
            candidates = self.env['account.move'].search([('company_id', '=', selected.id), ('state', '!=', 'cancel'), '|', '|',
                ('invoice_origin', 'in', labels), ('ref', 'in', labels), ('x_gdb_reference', 'in', labels)], limit=51)
            if len(candidates) > 50 or any(not self._owned_distinct_invoice(candidate, document) for candidate in candidates):
                return {'review_code': 'LEGACY_REVIEW'}
            # Imported labels may be formatted differently. A party/date/currency/
            # amount overlap is ambiguous evidence, not permission to create again.
            if self.env['account.move'].search_count([('company_id', '=', selected.id), ('state', '!=', 'cancel'),
                ('x_gdb_reference', '!=', False), ('partner_id', '=', mapping.partner_id.id),
                ('invoice_date', '=', document['sourceDate']), ('currency_id', '=', mapping.currency_id.id),
                ('amount_total', '=', float(amount))], limit=1):
                return {'review_code': 'LEGACY_REVIEW'}
            if mapping.tax_policy != 'explicit_no_tax' or not mapping.income_account_id or selected not in mapping.income_account_id.company_ids or mapping.income_account_id.account_type not in ('income', 'income_other') or mapping.journal_id.type != 'sale':
                return {'review_code': 'MAPPING_REQUIRED'}
            if document['kind'] == 'refund' and (not self._original_matches(mapping, document) or mapping.original_move_id.state != 'posted' or mapping.original_move_id.company_id != selected or mapping.original_move_id.partner_id != mapping.partner_id):
                return {'review_code': 'POSTING_REQUIRED'}
            values = {'move_type': 'out_refund' if document['kind'] == 'refund' else 'out_invoice', 'company_id': selected.id,
                'journal_id': mapping.journal_id.id, 'partner_id': mapping.partner_id.id, 'currency_id': mapping.currency_id.id,
                'date': document['sourceDate'], 'invoice_date': document['sourceDate'], 'invoice_date_due': document['sourceDate'],
                'invoice_payment_term_id': False, 'invoice_origin': document['reference'], 'ref': 'ERP ' + document['reference'],
                'invoice_line_ids': [(0, 0, {'name': document.get('description') or document['reference'], 'quantity': 1, 'price_unit': float(amount),
                    'account_id': mapping.income_account_id.id, 'tax_ids': [(6, 0, [])]})]}
            if document['kind'] == 'refund':
                values['reversed_entry_id'] = mapping.original_move_id.id
            move = self.env['account.move'].with_company(selected).create(values)
        elif document['kind'] == 'payment' or document['kind'] == 'refund' and document.get('refundMode') == 'cash':
            cash_refund = document.get('refundMode') == 'cash'
            if document.get('originalDocumentId') and (not self._original_matches(mapping, document) or mapping.original_move_id.state != 'posted' or mapping.original_move_id.company_id != selected or mapping.original_move_id.partner_id != mapping.partner_id):
                return {'review_code': 'POSTING_REQUIRED'}
            direction = 'outbound' if cash_refund else 'inbound'
            if mapping.journal_id.type not in ('bank', 'cash') or not mapping.payment_method_line_id or mapping.payment_method_line_id.journal_id != mapping.journal_id or mapping.payment_method_line_id.payment_type != direction:
                return {'review_code': 'MAPPING_REQUIRED'}
            if cash_refund:
                self.env.cr.execute('SELECT id FROM account_move WHERE id=%s FOR UPDATE', (mapping.original_move_id.id,))
                original_payment = self.env['account.payment'].search([('move_id', '=', mapping.original_move_id.id),
                    ('company_id', '=', selected.id), ('partner_id', '=', mapping.partner_id.id), ('payment_type', '=', 'inbound'),
                    ('currency_id', '=', mapping.currency_id.id)], limit=2)
                if len(original_payment) != 1 or original_payment.move_id.state != 'posted':
                    return {'review_code': 'SETTLEMENT_REQUIRED'}
                refunds = self.search([('company_id', '=', selected.id), ('kind', '=', 'refund'),
                    ('mapping_id.original_move_id', '=', mapping.original_move_id.id)])
                reserved = sum(Decimal(row.source_payload['amountMinor']).scaleb(-row.source_payload['currencyDecimals'])
                    for row in refunds if row.source_payload.get('refundMode') == 'cash' and row.payment_id and row.payment_id.state not in ('canceled', 'rejected'))
                if amount + reserved > Decimal(str(original_payment.amount)):
                    return {'review_code': 'SETTLEMENT_REQUIRED'}
            if self.env['account.payment'].search_count([('company_id', '=', selected.id), ('memo', '=', document['reference'])], limit=1):
                return {'review_code': 'LEGACY_REVIEW'}
            if self.env['account.payment'].search_count([('company_id', '=', selected.id), ('move_id.x_gdb_reference', '!=', False),
                ('state', '!=', 'canceled'), ('partner_id', '=', mapping.partner_id.id), ('date', '=', document['sourceDate']),
                ('currency_id', '=', mapping.currency_id.id), ('amount', '=', float(amount))], limit=1):
                return {'review_code': 'LEGACY_REVIEW'}
            payment = self.env['account.payment'].with_company(selected).create({'company_id': selected.id,
                'journal_id': mapping.journal_id.id, 'payment_method_line_id': mapping.payment_method_line_id.id,
                'payment_type': direction, 'partner_type': 'customer', 'partner_id': mapping.partner_id.id,
                'currency_id': mapping.currency_id.id, 'amount': float(amount), 'date': document['sourceDate'],
                'memo': document['reference'], 'invoice_ids': [(6, 0, mapping.original_move_id.ids if document.get('originalDocumentId') and not cash_refund else [])]})
        else:
            if not mapping.liability_account_id or not mapping.bank_account_id or mapping.journal_id.type != 'general' or mapping.liability_account_id.account_type not in ('liability_current', 'liability_non_current') or mapping.bank_account_id.account_type != 'asset_cash':
                return {'review_code': 'MAPPING_REQUIRED'}
            if any(selected not in account.company_ids for account in (mapping.liability_account_id, mapping.bank_account_id)):
                return {'review_code': 'MAPPING_REQUIRED'}
            if document['kind'] == 'deposit_release' and (not self._original_matches(mapping, document) or mapping.original_move_id.company_id != selected or mapping.original_move_id.state != 'posted'):
                return {'review_code': 'POSTING_REQUIRED'}
            if document['kind'] == 'deposit_release':
                original = mapping.original_move_id
                self.env.cr.execute('SELECT id FROM account_move WHERE id=%s FOR UPDATE', (original.id,))
                liability = original.line_ids.filtered(lambda line: line.account_id == mapping.liability_account_id and line.partner_id == mapping.partner_id)
                available = sum(Decimal(str(line.credit)) - Decimal(str(line.debit)) for line in liability)
                releases = self.search([('company_id', '=', selected.id), ('kind', '=', 'deposit_release'),
                    ('mapping_id.original_move_id', '=', original.id)])
                reserved = sum(Decimal(row.source_payload['amountMinor']).scaleb(-row.source_payload['currencyDecimals'])
                    for row in releases if row.move_id and row.move_id.state != 'cancel')
                if available <= 0 or amount + reserved > available:
                    return {'review_code': 'SETTLEMENT_REQUIRED'}
            inbound = document['kind'] == 'deposit_receipt'
            debit, credit = (mapping.bank_account_id, mapping.liability_account_id) if inbound else (mapping.liability_account_id, mapping.bank_account_id)
            move = self.env['account.move'].with_company(selected).create({'move_type': 'entry', 'company_id': selected.id,
                'journal_id': mapping.journal_id.id, 'date': document['sourceDate'], 'ref': document['reference'] + ' / ' + mapping.partner_id.display_name,
                'line_ids': [(0, 0, {'name': document['reference'], 'partner_id': mapping.partner_id.id, 'account_id': account.id,
                    'debit': float(amount) if is_debit else 0, 'credit': 0 if is_debit else float(amount)}) for account, is_debit in [(debit, True), (credit, False)]]})
        token = _internal.set(True)
        try:
            row = self.create({'operation_key': operation_key, 'company_id': selected.id, 'source_id': document['sourceId'],
                'kind': document['kind'], 'source_reference': document['reference'], 'source_revision': source_revision,
                'source_payload': document, 'source_fingerprint': fingerprint, 'mapping_id': mapping.id,
                'move_id': move.id or False, 'payment_id': payment.id or False})
        finally:
            _internal.reset(token)
        result = row._result()
        if result.get('review_code'):
            # A mismatched freshly created draft must roll back this whole native transaction.
            raise ValidationError(_('Native document differs from the accepted source. Nothing was created.'))
        return result


class DraftOnlyMove(models.Model):
    _inherit = 'account.move'

    def _post(self, soft=True):
        if self.env.user.has_group('erb_booking_sync.group_sync_bot'):
            raise AccessError(_('Connector accounts create drafts only. Finance must post through its native account.'))
        return super()._post(soft=soft)

    def write(self, values):
        if self.env.user.has_group('erb_booking_sync.group_sync_bot') and values.get('state') not in (None, 'draft'):
            raise AccessError(_('Finance approval is required.'))
        return super().write(values)
