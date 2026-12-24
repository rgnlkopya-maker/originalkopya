CURRENCY_CODES = {"TRY", "USD", "EUR", "GBP"}

def card_currency(customer, shown=None):
    if customer is None or customer.currency not in CURRENCY_CODES:
        raise ValueError("Müşteri kartından para birimini bir kez seçin.")
    if shown and shown != customer.currency:
        raise ValueError("Para birimi müşteri kartıyla uyuşmuyor. Tutarı kontrol edin ve ekranı yenileyin.")
    return customer.currency

def choose_currency(customer, raw):
    """Caller uses a row lock for existing cards. A confirmed value never changes."""
    raw = (raw or "").strip().upper()
    if customer.currency:
        if raw and raw != customer.currency:
            raise ValueError("Müşterinin para birimi kilitli; değiştirilemez.")
        return customer.currency
    if raw not in CURRENCY_CODES:
        raise ValueError("TL, USD, EUR veya GBP para birimi seçin.")
    return raw
