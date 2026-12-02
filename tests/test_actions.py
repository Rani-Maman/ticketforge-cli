import pytest

from ticketforge.actions import Input
from ticketforge.cli import parse_params
from ticketforge.errors import ValidationError


def test_number_input_validation():
    spec = Input("limit", "Limit", type="number", default=20, min_value=1, max_value=100)
    assert spec.parse("") == 20
    assert spec.parse("5") == 5
    with pytest.raises(ValidationError, match="whole number"):
        spec.parse("five")
    with pytest.raises(ValidationError, match="at most"):
        spec.parse("1000")


def test_choice_is_case_insensitive():
    spec = Input("state", "State", type="choice", choices=("open", "closed"))
    assert spec.parse("OPEN") == "open"
    with pytest.raises(ValidationError, match="one of"):
        spec.parse("merged")


def test_parse_params():
    assert parse_params(["a=1", "q=x=y"]) == {"a": "1", "q": "x=y"}
    with pytest.raises(ValidationError):
        parse_params(["oops"])
