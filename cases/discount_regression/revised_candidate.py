def discounted_total(subtotal_cents: int, discount_percent: int | None) -> int:
    discount = 10 if discount_percent is None else discount_percent
    return subtotal_cents - subtotal_cents * discount // 100
