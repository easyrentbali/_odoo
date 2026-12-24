"""Atomic, permission-preserving counterpart drafts for explicit company pairs."""
from contextvars import ContextVar
from odoo import api, fields, models, _
from odoo.exceptions import AccessError, UserError, ValidationError

_internal = ContextVar('erb_intercompany_internal', default=False)
_posting = ContextVar('erb_intercompany_posting', default=False)


class IntercompanyRule(models.Model):
    _name = 'erb.intercompany.rule'
    _description = 'Automatic Intercompany Draft Rule'
    _rec_name = 'name'

    name = fields.Char(required=True)
    enabled = fields.Boolean(default=False)
    source_company_id = fields.Many2one('res.company', required=True, ondelete='restrict')
    target_company_id = fields.Many2one('res.company', required=True, ondelete='restrict')
    target_partner_id = fields.Many2one('res.partner', related='target_company_id.partner_id', store=True, readonly=True)
    purchase_journal_id = fields.Many2one('account.journal', required=True, ondelete='restrict')
    expense_account_id = fields.Many2one('account.account', required=True, ondelete='restrict')

    @api.constrains('source_company_id', 'target_company_id', 'purchase_journal_id', 'expense_account_id', 'enabled')
    def _validate_pair(self):
        for rule in self:
            if rule.source_company_id == rule.target_company_id or rule.source_company_id.currency_id != rule.target_company_id.currency_id:
                raise ValidationError(_('Use two different companies with the same base currency.'))
            if rule.purchase_journal_id.company_id != rule.target_company_id or rule.purchase_journal_id.type != 'purchase':
                raise ValidationError(_('The purchase journal must belong to the target buyer company.'))
            if rule.target_company_id not in rule.expense_account_id.company_ids or rule.expense_account_id.account_type != 'expense':
                raise ValidationError(_('Choose an expense account belonging to the target company.'))
            if rule.enabled and self.search_count([('id','!=',rule.id),('enabled','=',True),('source_company_id','=',rule.source_company_id.id),('target_company_id','=',rule.target_company_id.id)]):
                raise ValidationError(_('An enabled rule already exists for this company pair.'))

    def write(self, values):
        if 'target_partner_id' in values:
            raise AccessError(_('The target customer identity is computed from the company.'))
        immutable = {'source_company_id', 'target_company_id', 'purchase_journal_id', 'expense_account_id'}
        if immutable.intersection(values):
            self.env.cr.execute('SELECT id FROM account_move WHERE erb_intercompany_rule_id = ANY(%s) LIMIT 1', (self.ids,))
            if self.env.cr.fetchone():
                raise UserError(_('A used company pair cannot be retargeted; disable it and create another rule.'))
        return super().write(values)


class AccountMove(models.Model):
    _inherit = 'account.move'

    erb_intercompany_source_id = fields.Many2one('account.move', string='Automatic source invoice', readonly=True, copy=False, index=True, ondelete='restrict')
    erb_intercompany_rule_id = fields.Many2one('erb.intercompany.rule', string='Automatic company pair', readonly=True, copy=False, ondelete='restrict')
    erb_intercompany_snapshot = fields.Json(readonly=True, copy=False)
    erb_intercompany_counterpart_id = fields.Many2one('account.move', string='Automatic counterpart bill', readonly=True, copy=False, ondelete='set null')
    erb_intercompany_counterpart_ids = fields.One2many('account.move', 'erb_intercompany_source_id', string='Automatic counterpart bills', readonly=True, copy=False)
    _erb_unique_intercompany_source = models.Constraint('UNIQUE(erb_intercompany_source_id)', 'This source invoice already has an automatic counterpart.')

    @api.model_create_multi
    def create(self, values_list):
        if not _internal.get() and any(any(v.get(k) for k in ['erb_intercompany_source_id','erb_intercompany_rule_id','erb_intercompany_counterpart_id','erb_intercompany_counterpart_ids','erb_intercompany_snapshot']) for v in values_list):
            raise AccessError(_('Automatic intercompany links are managed by the application.'))
        return super().create(values_list)

    def write(self, values):
        if not _internal.get() and {'erb_intercompany_source_id','erb_intercompany_rule_id','erb_intercompany_counterpart_ids','erb_intercompany_counterpart_id','erb_intercompany_snapshot'}.intersection(values):
            raise AccessError(_('Automatic intercompany links cannot be edited manually.'))
        if values.get('state') in ('draft','cancel'):
            self._erb_guard_source()
        if values.get('state') == 'posted' and not _posting.get():
            for move in self:
                if move.erb_intercompany_source_id or (move.move_type in ('out_invoice','out_refund') and move._erb_rule()):
                    raise UserError(_('Use the native Post/Confirm action for automatic intercompany documents; direct state changes are blocked.'))
        return super().write(values)

    def _erb_rule(self):
        self.ensure_one()
        return self.env['erb.intercompany.rule'].search([('enabled','=',True),('source_company_id','=',self.company_id.id),('target_partner_id','=',self.partner_id.id)], limit=2)

    def _erb_check_target(self):
        for bill in self.filtered('erb_intercompany_source_id'):
            snapshot = bill.erb_intercompany_snapshot or {}
            self.env.cr.execute('SELECT state, company_id, partner_id FROM account_move WHERE id=%s', (bill.erb_intercompany_source_id.id,))
            source = self.env.cr.fetchone()
            # Check only source identity/state metadata; the receiving company
            # reviews the immutable copied invoice details, without obtaining
            # native read access to the source company's private ledger.
            if not source or source != ('posted', snapshot.get('source_company_id'), snapshot.get('source_partner_id')) or bill.company_id.id != snapshot.get('target_company_id') or bill.partner_id.id != snapshot.get('target_partner_id'):
                raise UserError(_('The automatic source must be posted and match the approved company pair.'))
            signature = [[l.name,l.quantity,l.price_unit,l.discount] for l in bill.invoice_line_ids if l.display_type == 'product']
            if bill.currency_id.id != snapshot.get('currency_id') or bill.amount_total != snapshot.get('amount_total') or bill.amount_tax or signature != snapshot.get('signature'):
                raise UserError(_('Counterpart lines and total must match the source invoice before Finance posts it.'))

    def _erb_create_counterpart(self, rule):
        self.ensure_one()
        target = rule.target_company_id
        if target not in self.env.user.company_ids:
            raise AccessError(_('You must be authorized for the target company before posting this intercompany invoice.'))
        if self.partner_id != target.partner_id:
            raise UserError(_('The invoice customer does not represent the approved target company.'))
        if self.move_type != 'out_invoice' or self.amount_total <= 0 or self.amount_tax or any(l.tax_ids for l in self.invoice_line_ids):
            raise UserError(_('Automatic intercompany billing currently supports positive untaxed service invoices only.'))
        if self.currency_id != self.company_id.currency_id or self.currency_id != target.currency_id:
            raise UserError(_('Use the shared base currency for automatic intercompany billing.'))
        self.env.cr.execute('SELECT id FROM account_move WHERE id=%s FOR UPDATE', (self.id,))
        # Same source record is both the concurrency lock and unique identity.
        existing = self.env['account.move'].with_context(allowed_company_ids=[target.id]).search([('erb_intercompany_source_id','=',self.id)])
        if existing:
            if existing.state == 'cancel':
                raise UserError(_('The counterpart was cancelled; create a new source invoice instead of silently recreating it.'))
            return existing
        lines = []
        for line in self.invoice_line_ids:
            if line.display_type != 'product':
                lines.append((0,0,{'display_type':line.display_type,'name':line.name}))
                continue
            if line.product_id.type != 'service' and line.product_id:
                raise UserError(_('Only service invoice lines are enabled for this automatic company pair.'))
            lines.append((0,0,{'name':line.name,'quantity':line.quantity,'price_unit':line.price_unit,'discount':line.discount,
                'account_id':rule.expense_account_id.id,'tax_ids':[(6,0,[])]}))
        token = _internal.set(True)
        try:
            bill = self.env['account.move'].with_company(target).with_context(allowed_company_ids=[target.id]).create({
                'company_id':target.id,'move_type':'in_invoice','partner_id':self.company_id.partner_id.id,
                'journal_id':rule.purchase_journal_id.id,'currency_id':self.currency_id.id,
                'ref':self.name,'invoice_origin':self.name,'invoice_date':self.invoice_date,'date':self.date,
                'invoice_date_due':self.invoice_date_due,'invoice_line_ids':lines,
                'erb_intercompany_source_id':self.id,'erb_intercompany_rule_id':rule.id,
                'erb_intercompany_snapshot':{'source_company_id':self.company_id.id,'source_partner_id':self.partner_id.id,
                    'target_company_id':target.id,'target_partner_id':self.company_id.partner_id.id,'currency_id':self.currency_id.id,
                    'amount_total':self.amount_total,'signature':[[l.name,l.quantity,l.price_unit,l.discount] for l in self.invoice_line_ids if l.display_type=='product']}})
            self.write({'erb_intercompany_counterpart_id':bill.id})
        finally:
            _internal.reset(token)
        if bill.state != 'draft' or bill.amount_total != self.amount_total:
            raise UserError(_('Counterpart totals differ; source posting was rolled back.'))
        return bill

    def _post(self, soft=True):
        if self.filtered(lambda m:m.reversed_entry_id and (m.reversed_entry_id.erb_intercompany_source_id or m.reversed_entry_id.erb_intercompany_counterpart_id)):
            raise UserError(_('Automatic intercompany refunds need a separately reviewed two-company workflow.'))
        self._erb_check_target()
        token = _posting.set(True)
        try:
            result = super()._post(soft=soft)
        finally:
            _posting.reset(token)
        for move in result.filtered(lambda m:m.move_type in ('out_invoice','out_refund') and not m.erb_intercompany_source_id):
            rules = move._erb_rule()
            if len(rules) > 1:
                raise UserError(_('Multiple automatic intercompany rules match; resolve the configuration first.'))
            if rules:
                move._erb_create_counterpart(rules)
        return result

    def _erb_guard_source(self):
        for move in self:
            # Only existence/state metadata is used here. Native record rules can
            # hide a target from a source-only selected-company context; that
            # must never permit unilateral source cancellation.
            self.env.cr.execute("SELECT id FROM account_move WHERE erb_intercompany_source_id=%s AND state != 'cancel' LIMIT 1", (move.id,))
            if self.env.cr.fetchone():
                raise UserError(_('Cancel or remove the target-company counterpart before resetting or cancelling its source.'))

    def unlink(self):
        self._erb_guard_source()
        return super().unlink()

    def button_draft(self):
        self._erb_guard_source()
        return super().button_draft()

    def button_cancel(self):
        self._erb_guard_source()
        return super().button_cancel()
