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


class InvalidDesign(RoleBackendError):
    pass


def materialize_suite(output: Path, design: dict) -> Path:
    try:
        target = design["target"]
        protections = design["protections"]
        if not isinstance(protections, list) or len(protections) != len(PROTECTIONS):
            raise ValueError
        examples = []
        for example in (target, *protections):
            subtotal = example["subtotal_cents"]
            rate = example["discount_percent"]
            total = example["expected_cents"]
            if type(subtotal) is not int or not 0 <= subtotal <= 1_000_000:
                raise ValueError
            if rate is not None and (type(rate) is not int or not 0 <= rate <= 100):
                raise ValueError
            oracle_rate = 10 if rate is None else rate
            if type(total) is not int or total != subtotal - subtotal * oracle_rate // 100:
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
