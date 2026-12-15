from pathlib import Path

import pytest


SOURCE = Path("order.py")


def test_invoice_compiles():
    compile(SOURCE.read_bytes(), SOURCE.name, "exec")


@pytest.fixture
def invoice_total():
    try:
        code = compile(SOURCE.read_bytes(), SOURCE.name, "exec")
    except SyntaxError:
        pytest.skip("Invoice behavior can only be checked once the module compiles.")
    namespace = {}
    exec(code, namespace)
    return namespace["invoice_total"]


def test_invoice_adds_shipping(invoice_total):
    assert invoice_total(4200, 500) == 4700


def test_invoice_with_free_shipping(invoice_total):
    assert invoice_total(4200, 0) == 4200
