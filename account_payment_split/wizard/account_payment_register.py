from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools.float_utils import float_compare, float_is_zero,float_round



class AccountPaymentRegister(models.TransientModel):
    _inherit = 'account.payment.register'

    split_line_ids = fields.One2many(
        'account.payment.register.split',
        'wizard_id',
        string='Payment Split Lines',
    )
    can_split_payment = fields.Boolean(
        compute='_compute_can_split_payment',
    )
    use_custom_rate = fields.Boolean(
        string='Use Custom Exchange Rate',
    )
    custom_rate = fields.Float(
        string='Custom Rate',
        digits=(12, 6),
        help='Exchange rate: 1 Payment Currency = X Invoice/Company Currency',
    )

    @api.depends('can_edit_wizard', 'can_group_payments', 'group_payment', 'line_ids')
    def _compute_can_split_payment(self):
        for wizard in self:
            moves = wizard.line_ids.mapped('move_id')
            wizard.can_split_payment = (
                len(moves) > 1
                and wizard.group_payment
                and len(wizard.line_ids.mapped('partner_id')) == 1
            )

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        if 'line_ids' in res and res.get('group_payment', True):
            # Se inicializan las líneas tras crear el wizard o mediante onchange
            pass
        return res

    @api.onchange('line_ids', 'group_payment', 'currency_id', 'payment_date',
                  'use_custom_rate', 'custom_rate')
    def _onchange_populate_split_lines(self):
        if not self.can_split_payment:
            self.split_line_ids = [(5, 0, 0)]
            return

        if not self.split_line_ids:
            commands = []
            for aml in self.line_ids:
                residual = abs(aml.amount_residual_currency) if aml.currency_id == aml.move_id.currency_id else abs(aml.amount_residual)
                commands.append((0, 0, {
                    'move_line_id': aml.id,
                    'amount_residual': residual,
                }))
            self.split_line_ids = commands

        # Recalcular monto a pagar por defecto al total (comportamiento inicial)
        for line in self.split_line_ids:
            line._compute_amount_due_payment_currency()
            if not line.amount_to_pay or self.use_custom_rate:
                line.amount_to_pay = line.amount_due_payment_currency

        self.amount = sum(self.split_line_ids.mapped('amount_to_pay'))

    @api.onchange('split_line_ids')
    def _onchange_split_line_ids(self):
        if self.can_split_payment and self.split_line_ids:
            self.amount = sum(self.split_line_ids.mapped('amount_to_pay'))

    def _create_payments(self):
        if self.can_split_payment and self.split_line_ids:
            # Validación: impedir sobrepagos si así se requiere
            for line in self.split_line_ids:
                if line.amount_to_pay < 0:
                    raise UserError(_("Payment split amounts cannot be negative."))
                if line.line_status == 'over':
                    raise UserError(_(
                        "The amount to pay for invoice %s exceeds its remaining due amount.",
                        line.move_id.name,
                    ))
            total_split = sum(self.split_line_ids.mapped('amount_to_pay'))
            if float_compare(total_split, self.amount, precision_rounding=self.currency_id.rounding) != 0:
                raise UserError(_("The sum of split lines must match the total payment amount."))

        return super()._create_payments()

    def _reconcile_payments(self, to_process, edit_mode=False):
        """Sobrescribe la conciliación para aplicar el monto exacto por cada factura
        y llenar automáticamente los montos manuales de ITAdmin (facturas.pago)."""
        if not (self.can_split_payment and self.split_line_ids):
            return super()._reconcile_payments(to_process, edit_mode=edit_mode)

        for vals in to_process:
            payment = vals['payment']
            if not payment.move_id:
                raise UserError(_(
                    "El pago %s no tiene asiento contable. Configura una cuenta de recibos/pagos "
                    "pendientes en el método de pago del diario para usar Payment Split.",
                    payment.name,
                ))

            payment_counterpart_line = payment.move_id.line_ids.filtered(
                lambda l: l.account_id.account_type in ('asset_receivable', 'liability_payable')
                and not l.reconciled
            )[:1]

            if not payment_counterpart_line:
                continue

            partial_vals_list = []
            cdfi_split_data = []

            for split_line in self.split_line_ids:
                if float_is_zero(split_line.amount_to_pay, precision_rounding=self.currency_id.rounding):
                    continue

                inv_line = split_line.move_line_id
                if split_line.line_status == 'full' and split_line.invoice_currency_id == self.company_currency_id:
                    amount_company = abs(inv_line.amount_residual)
                elif self.currency_id == self.company_currency_id:
                    amount_company = split_line.amount_to_pay
                elif self.use_custom_rate and self.custom_rate:
                    amount_company = self.company_currency_id.round(
                        split_line.amount_to_pay * split_line.effective_rate
                    )
                else:
                    amount_company = self.currency_id._convert(
                        split_line.amount_to_pay,
                        self.company_currency_id,
                        self.company_id,
                        self.payment_date,
                    )

                is_inbound = payment.payment_type == 'inbound'
                debit_line = inv_line if is_inbound else payment_counterpart_line
                credit_line = payment_counterpart_line if is_inbound else inv_line

                # Monto aplicado expresado en moneda de la factura (MonedaDR)
                if split_line.line_status == 'full':
                    amount_paid_inv_curr = split_line.amount_residual
                elif split_line.invoice_currency_id == self.currency_id:
                    amount_paid_inv_curr = split_line.amount_to_pay
                elif self.use_custom_rate and self.custom_rate:
                    amount_paid_inv_curr = split_line.invoice_currency_id.round(
                        split_line.amount_to_pay * split_line.effective_rate
                    )
                else:
                    amount_paid_inv_curr = self.currency_id._convert(
                        split_line.amount_to_pay,
                        split_line.invoice_currency_id,
                        self.company_id,
                        self.payment_date,
                    )

                debit_amount_curr = amount_paid_inv_curr if is_inbound else split_line.amount_to_pay
                credit_amount_curr = split_line.amount_to_pay if is_inbound else amount_paid_inv_curr

                partial_vals_list.append({
                    'debit_move_id': debit_line.id,
                    'credit_move_id': credit_line.id,
                    'amount': min(
                        amount_company,
                        abs(inv_line.amount_residual),
                        abs(payment_counterpart_line.amount_residual),
                    ),
                    'debit_amount_currency': debit_amount_curr,
                    'credit_amount_currency': credit_amount_curr,
                    'debit_currency_id': debit_line.currency_id.id,
                    'credit_currency_id': credit_line.currency_id.id,
                })

                cdfi_split_data.append({
                    'invoice': inv_line.move_id,
                    'imp_saldo_ant': split_line.amount_residual,
                    'imp_pagado': amount_paid_inv_curr,
                    'amount_to_pay': split_line.amount_to_pay,
                })

            if partial_vals_list:
                self.env['account.partial.reconcile'].create(partial_vals_list)
                self._populate_cdfi_manual_partials(payment, cdfi_split_data)

    def _populate_cdfi_manual_partials(self, payment, cdfi_split_data):
        """Llena automáticamente manual_partials y partials_payment_ids (facturas.pago)
        para el módulo cdfi_invoice de ITAdmin."""
        if 'facturas.pago' not in self.env or payment.payment_type != 'inbound':
            return

        partials_commands = [(5, 0, 0)]
        for item in cdfi_split_data:
            invoice = item['invoice']
            # Refrescar widget de pagos tras la conciliación para contar la parcialidad exacta
            invoice.invalidate_recordset(['invoice_payments_widget'])
            widget = invoice.invoice_payments_widget or {}
            parcialidad = sum(
                1 for line in widget.get('content', [])
                if not line.get('is_exchange', False)
            ) or 1

            imp_saldo_ant = float_round(item['imp_saldo_ant'], precision_digits=2)
            imp_pagado = float_round(item['imp_pagado'], precision_digits=2)

            # EquivalenciaDR según SAT Pagos 2.0 e ITAdmin (MonedaDR / MonedaP)
            if invoice.currency_id == payment.currency_id:
                equivalenciadr = 1.0
            else:
                equivalenciadr = float_round(
                    item['imp_pagado'] / item['amount_to_pay'],
                    precision_digits=10,
                )

            partials_commands.append((0, 0, {
                'facturas_id': invoice.id,
                'parcialidad': parcialidad,
                'imp_saldo_ant': imp_saldo_ant,
                'imp_pagado': imp_pagado,
                'equivalenciadr': equivalenciadr,
            }))

        payment_vals = {
            'manual_partials': True,
            'partials_payment_ids': partials_commands,
        }
        # Aprovechamos para asignar la forma de pago del diario si viene vacía
        if not payment.forma_pago_id and payment.journal_id.forma_pago_id:
            payment_vals['forma_pago_id'] = payment.journal_id.forma_pago_id.id

        payment.write(payment_vals)

    @api.onchange('amount')
    def _onchange_amount_distribute_split(self):
        """Si el usuario cambia el Importe manualmente, lo distribuye en las líneas."""
        if not (self.can_split_payment and self.split_line_ids):
            return

        total_split = sum(self.split_line_ids.mapped('amount_to_pay'))
        # Solo redistribuir si el importe realmente difiere de la suma actual
        if float_compare(total_split, self.amount, precision_rounding=self.currency_id.rounding) == 0:
            return

        remaining = self.amount
        for line in self.split_line_ids:
            if remaining <= 0:
                line.amount_to_pay = 0.0
            else:
                to_assign = min(remaining, line.amount_due_payment_currency)
                line.amount_to_pay = to_assign
                remaining -= to_assign

    def _create_payments(self):
        if self.can_split_payment and self.split_line_ids:
            for line in self.split_line_ids:
                if line.amount_to_pay < 0:
                    raise UserError(_("Los montos divididos no pueden ser negativos."))
                if line.line_status == 'over':
                    raise UserError(_(
                        "El monto a pagar para la factura %s excede su saldo pendiente.",
                        line.move_id.name,
                    ))

            total_split = sum(self.split_line_ids.mapped('amount_to_pay'))
            if float_compare(total_split, self.amount, precision_rounding=self.currency_id.rounding) > 0:
                raise UserError(_(
                    "La suma de los montos asignados a las facturas (%(split)s) "
                    "no puede exceder el importe del pago (%(amount)s).",
                    split=total_split,
                    amount=self.amount,
                ))

        return super()._create_payments()