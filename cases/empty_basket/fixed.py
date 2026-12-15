def average_item_price(prices_cents: list[int]) -> int:
    if not prices_cents:
        return 0
    return sum(prices_cents) // len(prices_cents)
