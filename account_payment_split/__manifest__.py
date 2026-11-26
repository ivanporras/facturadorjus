{
    'name': 'Account Payment Split',
    'version': '20.0.1.0.0',
    'category': 'Accounting/Accounting',
    'summary': 'Specify exact payment amounts per invoice in multi-invoice payments',
    'author': 'Ivan Porras',
    'license': 'LGPL-3',
    'depends': ['account'],
    'data': [
        'security/ir.access.csv',
        'views/account_payment_register_views.xml',
    ],
    'installable': True,
    'application': False,
}