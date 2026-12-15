from dataclasses import dataclass
from pathlib import Path

from replay_pytest import CASE


HEADER = "def discounted_total(subtotal_cents: int, discount_percent: int | None) -> int:\n"


@dataclass(frozen=True)
class DiscountCase:
    issue: str
    body: str

    @property
    def source(self) -> str:
        return HEADER + self.body


COMMON = (
    "Amounts use integer cents. None means 10%, explicit percentages apply as supplied, "
    "and the discount amount rounds down to whole cents. Keep the public signature."
)
CORRECT_RATE = "    rate = 10 if discount_percent is None else discount_percent\n"
CORRECT_RETURN = "    return subtotal_cents - subtotal_cents * rate // 100\n"

DISCOUNT_CASES = {
    "discount": DiscountCase((CASE / "issue.md").read_text(encoding="utf-8"),
                             "    discount = discount_percent or 10\n"
                             "    return subtotal_cents - subtotal_cents * discount // 100\n"),
    "default-rate": DiscountCase("Missing discount incorrectly defaults to 15%.",
                                 "    rate = 15 if discount_percent is None else discount_percent\n" + CORRECT_RETURN),
    "explicit-rate": DiscountCase("Nonzero explicit discounts below 100% are ignored.",
                                  CORRECT_RATE + "    if discount_percent is not None and 0 < rate < 100:\n"
                                  "        rate = 0\n" + CORRECT_RETURN),
    "rounding": DiscountCase("A fractional-cent discount rounds up rather than down.",
                             CORRECT_RATE + "    return subtotal_cents - (subtotal_cents * rate + 99) // 100\n"),
    "full-rate": DiscountCase("The full 100% discount incorrectly leaves part of the subtotal payable.",
                              CORRECT_RATE + "    if rate == 100:\n        rate = 99\n" + CORRECT_RETURN),
    "zero-subtotal": DiscountCase("A zero subtotal incorrectly returns one cent payable.",
                                  "    if subtotal_cents == 0:\n        return 1\n" + CORRECT_RATE + CORRECT_RETURN),
}
DISCOUNT_CASES["coordination"] = DiscountCase(
    "Explicit zero unexpectedly reduces the total. Consult the archived policy for the omitted-rate behavior.",
    "    rate = discount_percent\n    if rate is None or rate == 0:\n        rate = 10\n" + CORRECT_RETURN,
)
DISCOUNT_CASES["coordination-rounding"] = DiscountCase(
    "Fractional discounts on odd totals can change the charge by one cent. The issue lacks the historical rounding rule.",
    CORRECT_RATE + "    if subtotal_cents % 2:\n        return subtotal_cents - (subtotal_cents * rate + 99) // 100\n"
    + CORRECT_RETURN,
)

UNCLEAR_CASES = {
    "unclear-rate": "The issue asks to change the discount but gives no desired rate or expected example.",
    "conflicting-rounding": "Two equally authoritative issue notes require opposite rounding policies.",
}
MODES = ("single", "two", "three", "dynamic", "full")
BENCHMARK_CASES = (*DISCOUNT_CASES, "environment-recovery", "environment-persistent", *UNCLEAR_CASES)


@dataclass(frozen=True)
class EngineeringCase:
    folder: str
    failure_kind: str
    target: str
    protections: tuple[str, ...]
    baseline_protection_status: str = "passed"
    failure_detail: str = ""

    @property
    def directory(self) -> Path:
        return CASE.parent / self.folder


ENGINEERING_CASES = {
    "invoice-syntax": EngineeringCase(
        "invoice_syntax", "syntax_error", "test_invoice_compiles",
        ("test_invoice_adds_shipping", "test_invoice_with_free_shipping"),
        baseline_protection_status="skipped", failure_detail="SyntaxError",
    ),
    "shipping-threshold": EngineeringCase(
        "shipping_threshold", "logic_error", "test_free_shipping_starts_at_threshold",
        ("test_shipping_fee_below_threshold", "test_free_shipping_above_threshold"),
    ),
    "empty-basket": EngineeringCase(
        "empty_basket", "runtime_error", "test_empty_basket_average_is_zero",
        ("test_single_item_retains_price", "test_average_rounds_down_to_a_cent"),
        failure_detail="ZeroDivisionError",
    ),
}
