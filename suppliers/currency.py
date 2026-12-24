from .models import SUPPLIER_CURRENCIES


SUPPLIER_CURRENCY_CODES = frozenset(code for code, _ in SUPPLIER_CURRENCIES)


def supplier_currency(supplier, shown=None):
    code = supplier.currency
    if code not in SUPPLIER_CURRENCY_CODES:
        raise ValueError("Önce tedarikçi kartında para birimini seçin.")
    if shown and shown != code:
        raise ValueError("Tedarikçinin para birimi değişmiş. Tutarı kontrol edip yeniden girin.")
    return code


def supplier_cash_target(supplier, cashbook, currency, shown=None):
    if supplier is None:
        return cashbook, currency
    return "WHOLESALE", supplier_currency(supplier, shown)
