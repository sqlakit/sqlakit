"""Ask for an estimated plan, keeping the driver's parameter binding."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
from sqlalchemy.ext.compiler import compiles

if TYPE_CHECKING:
    from sqlalchemy.orm import Session
    from sqlalchemy.sql.compiler import SQLCompiler


class _Explain(sa.Executable, sa.ClauseElement):
    inherit_cache = False

    def __init__(self, query: sa.Select[Any]) -> None:
        self.query = query


@compiles(_Explain)
def _compile(element: _Explain, compiler: SQLCompiler, **kw: Any) -> str:  # noqa: ANN401
    dialect = compiler.dialect.name
    if dialect not in {"sqlite", "mysql", "mariadb", "postgresql"}:
        message = f"explain() does not support {dialect}"
        raise NotImplementedError(message)
    prefix = "EXPLAIN QUERY PLAN " if dialect == "sqlite" else "EXPLAIN "
    return prefix + compiler.process(element.query, **kw)


def explain(session: Session, query: sa.Select[Any]) -> str:
    lines: list[str] = []
    result = session.connection().execute(
        _Explain(query), execution_options={"sqlakit_plan": lines}
    )
    if result.dialect.name in {"mysql", "mariadb"}:
        lines.append(" | ".join(result.keys()))
    lines.extend(" | ".join(map(str, row)) for row in result)
    return "\n".join(lines)
