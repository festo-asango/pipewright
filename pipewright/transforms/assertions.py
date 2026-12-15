"""In-pipeline assertions that stop a run when data looks wrong."""

from __future__ import annotations

from typing import Any

from ..core.errors import TransformError
from ..core.registry import TRANSFORMS
from ..core.schema import Schema
from ..core.table import Table
from .base import TableTransform, check_fraction, check_int
from .exprs import resolve


@TRANSFORMS.register("assert_rows", aliases=("expect_rows",))
class AssertRows(TableTransform):
    """Pass the table through unchanged if its row count is within bounds.

    With ``where`` the bounds apply to the number of rows matching the
    condition; ``min_fraction``/``max_fraction`` bound their share of all
    rows instead.  Violations raise :class:`TransformError` whose details
    hold the observed counts.

    Options:
        min_rows / max_rows / exact: bounds on the (matching) row count.
        where: optional condition selecting the rows to count.
        min_fraction / max_fraction: bounds on matching rows / all rows.
        message: custom text prepended to the error message.
    """

    name = "assert_rows"

    def __init__(
        self,
        min_rows: int | None = None,
        max_rows: int | None = None,
        exact: int | None = None,
        where: Any = None,
        min_fraction: float | None = None,
        max_fraction: float | None = None,
        message: str | None = None,
    ) -> None:
        self.min_rows = check_int(min_rows, "min_rows", allow_none=True)
        self.max_rows = check_int(max_rows, "max_rows", allow_none=True)
        self.exact = check_int(exact, "exact", allow_none=True)
        if self.exact is not None and (self.min_rows is not None or self.max_rows is not None):
            raise TransformError("assert_rows takes 'exact' or 'min_rows'/'max_rows', not both")
        if self.min_rows is not None and self.max_rows is not None and self.min_rows > self.max_rows:
            raise TransformError("assert_rows 'min_rows' must not exceed 'max_rows'")
        self.where = resolve(where, option="where") if where is not None else None
        self.min_fraction = check_fraction(min_fraction, "min_fraction") if min_fraction is not None else None
        self.max_fraction = check_fraction(max_fraction, "max_fraction") if max_fraction is not None else None
        if (self.min_fraction is not None or self.max_fraction is not None) and self.where is None:
            raise TransformError("assert_rows fraction bounds need a 'where' condition")
        if all(v is None for v in (self.min_rows, self.max_rows, self.exact, self.min_fraction, self.max_fraction)):
            raise TransformError("assert_rows needs at least one bound")
        self.message = message

    def check(self, table: Table) -> list[str]:
        """Return a description of every violated bound (empty if all hold)."""
        if self.where is not None:
            condition = self.where.bind(table.schema)
            count = sum(1 for index, row in enumerate(table.rows) if condition.test(row, index))
            subject = f"rows matching {condition.describe()!r}"
        else:
            count = table.num_rows
            subject = "rows"
        problems = []
        if self.exact is not None and count != self.exact:
            problems.append(f"expected exactly {self.exact} {subject}, found {count}")
        if self.min_rows is not None and count < self.min_rows:
            problems.append(f"expected at least {self.min_rows} {subject}, found {count}")
        if self.max_rows is not None and count > self.max_rows:
            problems.append(f"expected at most {self.max_rows} {subject}, found {count}")
        share = count / table.num_rows if table.num_rows else 0.0
        if self.min_fraction is not None and share < self.min_fraction:
            problems.append(f"expected at least {self.min_fraction:.1%} {subject}, found {share:.1%}")
        if self.max_fraction is not None and share > self.max_fraction:
            problems.append(f"expected at most {self.max_fraction:.1%} {subject}, found {share:.1%}")
        return problems

    def process(self, table: Table, ctx: Any = None) -> Table:
        problems = self.check(table)
        if problems:
            text = "; ".join(problems)
            if self.message:
                text = f"{self.message}: {text}"
            raise TransformError(f"assert_rows failed: {text}", details={"rows": table.num_rows, "problems": problems})
        return table

    def output_schema(self, input_schema: Schema) -> Schema:
        if self.where is not None:
            self.where.bind(input_schema)
        return input_schema
