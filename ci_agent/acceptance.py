from pathlib import Path

from replay_pytest import PROTECTIONS as EXISTING_PROTECTIONS, TARGET as EXISTING_TARGET, TEST_FILE

from .roles import RoleBackendError


TARGET = "test_regression"
PROTECTIONS = {"test_preserve_1", "test_preserve_2"}
ROUNDING_CHECKS = {
    "test_fractional_discount_rounds_down": (117, 15, 100),
    "test_fractional_discount_on_small_subtotal": (2, 99, 1),
}
EXISTING = EXISTING_PROTECTIONS | {EXISTING_TARGET} | ROUNDING_CHECKS.keys()
REFERENCE_INPUTS = {
    EXISTING_TARGET: (10_000, 0),
    "test_missing_discount_keeps_default": (10_000, None),
    "test_explicit_discount_is_applied": (10_000, 25),
}


class InvalidDesign(RoleBackendError):
    pass


def materialize_suite(output: Path, design: dict, *, derive_expected: bool = False) -> Path:
    try:
        target = design["target"]
        if derive_expected and isinstance(target, list) and len(target) == 1:
            target = target[0]
        protections = design["protections"]
        if not isinstance(protections, list) or len(protections) != len(PROTECTIONS):
            raise ValueError
        examples = []
        for example in (target, *protections):
            if derive_expected and "input" in example:
                example = example["input"]
            subtotal = example["subtotal_cents"]
            rate = example["discount_percent"]
            if type(subtotal) is not int or not 0 <= subtotal <= 1_000_000:
                raise ValueError
            if rate is not None and (type(rate) is not int or not 0 <= rate <= 100):
                raise ValueError
            oracle_rate = 10 if rate is None else rate
            expected = subtotal - subtotal * oracle_rate // 100
            total = expected if derive_expected else example["expected_cents"]
            if type(total) is not int or total != expected:
                raise ValueError
            examples.append((subtotal, rate, total))
        if len({example[:2] for example in examples}) != len(examples):
            raise ValueError
    except (KeyError, TypeError, ValueError) as error:
        raise InvalidDesign("Expected one target and two distinct protection examples with correct integer results.") from error

    output.parent.mkdir()
    tests = [TEST_FILE.read_text(encoding="utf-8").rstrip()]
    named_examples = dict(zip((TARGET, *sorted(PROTECTIONS)), examples, strict=True))
    for name, (subtotal, rate, total) in {**named_examples, **ROUNDING_CHECKS}.items():
        tests.append(f"def {name}():\n    assert discounted_total({subtotal}, {rate!r}) == {total}\n")
    output.write_text("\n\n".join(tests), encoding="utf-8")
    return output
