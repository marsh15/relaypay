"""A status column's Python type and its CHECK constraint must list the same values.

mypy checks code against the type and PostgreSQL checks rows against the constraint, so a value
present in only one of them is a state that is either unreachable or unchecked.
"""

import re
from typing import Literal, get_args, get_origin

import pytest
import relaypay.models  # noqa: F401  (registers every table)
from relaypay.database import Base
from sqlalchemy import CheckConstraint, Table


def _constraint_values(table: Table, column: str) -> set[str] | None:
    for constraint in table.constraints:
        if isinstance(constraint, CheckConstraint):
            match = re.fullmatch(rf"{column} IN \(([^()]*)\)", str(constraint.sqltext))
            if match:
                return set(re.findall(r"'([^']*)'", match.group(1)))
    return None


def _typed_columns() -> list[tuple[Table, str, set[str]]]:
    found = []
    for mapper in Base.registry.mappers:
        for name, annotation in mapper.class_.__annotations__.items():
            inner = get_args(annotation)
            if inner and get_origin(inner[0]) is Literal:
                assert isinstance(mapper.local_table, Table)
                found.append((mapper.local_table, name, set(get_args(inner[0]))))
    # The registry is a set, so without a fixed order two pytest-xdist workers collect the cases
    # in different orders and refuse to run.
    return sorted(found, key=lambda item: (item[0].name, item[1]))


@pytest.mark.parametrize(
    ("table", "column", "values"),
    [pytest.param(*item, id=f"{item[0].name}.{item[1]}") for item in _typed_columns()],
)
def test_type_matches_constraint(table: Table, column: str, values: set[str]) -> None:
    assert _constraint_values(table, column) == values


def test_status_columns_are_typed() -> None:
    assert len(_typed_columns()) >= 45
