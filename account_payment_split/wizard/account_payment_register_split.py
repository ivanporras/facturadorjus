from odoo import api, fields, models
from odoo.tools.float_utils import float_compare


class AccountPaymentRegisterSplit(models.TransientModel):
    _name = 'account.payment.register.split'
    _description = 'Payment Register Split Line'

    wizard_id = fields.Many2one(
        'account.payment.register',
        required=True,
        ondelete='cascade',
    )
    move_line_id = fields.Many2one(
        'account.move.line',
        string='Journal Item',
        required=True,
        readonly=True,
    )
    move_id = fields.Many2one(
        related='move_line_id.move_id',
        string='Invoice',
        readonly=True,
    )
    invoice_date_due = fields.Date(
        related='move_id.invoice_date_due',
        readonly=True,
    )
    invoice_currency_id = fields.Many2one(
        related='move_id.currency_id',
        readonly=True,
    )
    payment_currency_id = fields.Many2one(
        related='wizard_id.currency_id',
        readonly=True,
    )
    company_currency_id = fields.Many2one(
        related='wizard_id.company_currency_id',
        readonly=True,
    )
    amount_residual = fields.Monetary(
        string='Amount Due (Invoice)',
        currency_field='invoice_currency_id',
        readonly=True,
    )
    amount_due_payment_currency = fields.Monetary(
        string='Amount Due (Payment Currency)',
        currency_field='payment_currency_id',
        compute='_compute_amount_due_payment_currency',
    )
    amount_to_pay = fields.Monetary(
        string='Amount to Pay',
        currency_field='payment_currency_id',
    )
    effective_rate = fields.Float(
        string='Effective Rate',
        digits=(12, 12),
        compute='_compute_effective_rate',
    )
    line_status = fields.Selection(
        selection=[
            ('partial', 'Partial'),
            ('full', 'Full'),
            ('over', 'Overpayment'),
        ],
        compute='_compute_line_status',
    )

    @api.depends('amount_residual', 'wizard_id.currency_id', 'wizard_id.payment_date',
                 'wizard_id.use_custom_rate', 'wizard_id.custom_rate')
    def _compute_amount_due_payment_currency(self):
        for line in self:
            wizard = line.wizard_id
            if line.invoice_currency_id == line.payment_currency_id:
                line.amount_due_payment_currency = line.amount_residual
            elif wizard.use_custom_rate and wizard.custom_rate:
                # Asume tasa expresada como: 1 moneda de pago = custom_rate moneda de factura
                raw_amount = line.amount_residual / wizard.custom_rate
                line.amount_due_payment_currency = line.payment_currency_id.round(raw_amount)
            else:
                line.amount_due_payment_currency = line.invoice_currency_id._convert(
                    line.amount_residual,
                    line.payment_currency_id,
                    wizard.company_id,
                    wizard.payment_date or fields.Date.context_today(self),
                )

    @api.depends('amount_to_pay', 'amount_due_payment_currency', 'payment_currency_id')
    def _compute_line_status(self):
        for line in self:
            cmp = float_compare(
                line.amount_to_pay,
                line.amount_due_payment_currency,
                precision_rounding=line.payment_currency_id.rounding,
            )
            if cmp < 0:
                line.line_status = 'partial'
            elif cmp > 0:
                line.line_status = 'over'
            else:
                line.line_status = 'full'

    @api.depends('amount_to_pay', 'amount_residual', 'wizard_id.use_custom_rate',
                 'wizard_id.custom_rate', 'line_status')
    def _compute_effective_rate(self):
        """Aplica el ajuste de tasa efectiva para el redondeo inteligente en pagos totales."""
        for line in self:
            if line.invoice_currency_id == line.payment_currency_id or not line.amount_to_pay:
                line.effective_rate = 1.0
                continue

            base_rate = (
                line.wizard_id.custom_rate
                if line.wizard_id.use_custom_rate and line.wizard_id.custom_rate
                else (line.amount_residual / line.amount_due_payment_currency if line.amount_due_payment_currency else 1.0)
            )

            # Edge case: pago total con diferencia menor a medio centavo convertido
            converted_back = line.invoice_currency_id.round(line.amount_to_pay * base_rate)
            diff = abs(line.amount_residual - converted_back)
            half_cent_threshold = (line.payment_currency_id.rounding / 2.0) * base_rate

            if line.line_status == 'full' and diff <= half_cent_threshold:
                line.effective_rate = line.amount_residual / line.amount_to_pay
            else:
                line.effective_rate = base_rate