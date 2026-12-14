def discounted_total(subtotal_cents: int, discount_percent: int | None) -> int:
    discount = discount_percent or 10
    return subtotal_cents - subtotal_cents * discount // 100
