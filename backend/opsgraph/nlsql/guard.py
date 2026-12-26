"""SQL guardrails: the model's SQL is untrusted input.

Layers of defence, outermost first:
  1. the prompt tells the model to refuse unsafe requests (cheap, NOT a control)
  2. this module parses the SQL and rejects anything that is not a single,
     read-only SELECT over the allowlisted analytics views          <- here
  3. the connection logs in as opsgraph_reader: SELECT on analytics.* only
  4. the session is read-only with a statement timeout
Layer 2 gives a clear message to the user; layers 3-4 hold even if 2 has a bug.
"""

from __future__ import annotations

from dataclasses import dataclass

import sqlglot
from sqlglot import exp

ALLOWED_SCHEMA = "analytics"
ALLOWED_TABLES = {"suppliers", "awards", "agencies", "risk_signals", "supplier_names"}

# Statement / clause types that must never appear anywhere in the tree.
FORBIDDEN_NODES: tuple[type[exp.Expression], ...] = tuple(
    getattr(exp, n)
    for n in (
        "Insert",
        "Update",
        "Delete",
        "Drop",
        "Create",
        "Alter",
        "Command",
        "Into",
        "Copy",
        "Merge",
        "Grant",
        "Transaction",
        "Commit",
        "Rollback",
        "Set",
        "Use",
        "TruncateTable",
        "Lock",
        "LoadData",
        "Pragma",
    )
    if hasattr(exp, n)
)

# Functions are ALLOWLISTED, not denylisted: Postgres has too many functions that run SQL passed as a
# string (ts_stat, ts_rewrite, query_to_xml...), read tables by name (table_to_xml...), read settings or
# files, or build huge values (repeat, lpad). Names are sqlglot's normalised keys: typed functions use the
# lowercased class name (e.g. date_trunc -> "timestamptrunc"); unknown functions use their own name.
ALLOWED_FUNCTIONS = frozenset(
    {
        # boolean connectors and conditionals (sqlglot models these as functions)
        "and",
        "or",
        "not",
        "case",
        "if",
        "coalesce",
        "nullif",
        "greatest",
        "least",
        "exists",
        # aggregates
        "count",
        "sum",
        "avg",
        "min",
        "max",
        "stddev",
        "variance",
        "corr",
        "mode",
        "percentilecont",
        "arrayagg",
        "groupconcat",
        "logicaland",
        "logicalor",
        # window functions
        "rownumber",
        "rank",
        "denserank",
        "percentrank",
        "cumedist",
        "ntile",
        "lag",
        "lead",
        "firstvalue",
        "lastvalue",
        # numbers
        "abs",
        "round",
        "floor",
        "ceil",
        "trunc",
        "sign",
        "sqrt",
        "pow",
        "ln",
        "log",
        "exp",
        "widthbucket",
        "cast",
        "tonumber",
        # text (bounded output only: no repeat/lpad/rpad)
        "lower",
        "upper",
        "initcap",
        "length",
        "octet_length",
        "trim",
        "substring",
        "left",
        "right",
        "concat",
        "replace",
        "translate",
        "reverse",
        "splitpart",
        "strposition",
        "startswith",
        "regexplike",
        "regexpreplace",
        "md5",
        "format",
        "stringtoarray",
        "arraytostring",
        "arraysize",
        "explode",
        # dates
        "currentdate",
        "currenttimestamp",
        "localtimestamp",
        "date",
        "extract",
        "timestamptrunc",
        "datebin",
        "age",
        "timetostr",
        "strtodate",
        "datefromparts",
        "justifydays",
    }
)


# Bare keywords that Postgres evaluates as session values; sqlglot parses some of them as plain columns.
SESSION_KEYWORDS = frozenset(
    {"user", "current_user", "session_user", "current_role", "current_catalog", "current_schema"}
)


def _func_key(node: exp.Func) -> str:
    return node.name.lower() if isinstance(node, exp.Anonymous) else node.key


@dataclass
class GuardResult:
    ok: bool
    sql: str = ""  # rewritten, schema-qualified, LIMITed SQL (when ok)
    reason: str = ""  # why it was refused (when not ok)


def _refuse(reason: str) -> GuardResult:
    return GuardResult(False, reason=reason)


def check_sql(sql: str, max_rows: int = 200) -> GuardResult:
    sql = (sql or "").strip().rstrip(";").strip()
    if not sql:
        return _refuse("empty SQL")
    try:
        statements = [s for s in sqlglot.parse(sql, read="postgres") if s is not None]
    except sqlglot.errors.SqlglotError as e:  # ParseError and TokenError (e.g. an unclosed quote)
        return _refuse(f"could not parse SQL: {str(e).splitlines()[0]}")
    if len(statements) != 1:
        return _refuse(f"exactly one statement allowed, got {len(statements)}")
    tree = statements[0]

    if not isinstance(tree, exp.Query):
        return _refuse(f"only SELECT queries are allowed, got {type(tree).__name__.upper()}")
    for node in tree.walk():
        if isinstance(node, FORBIDDEN_NODES):
            return _refuse(f"forbidden clause: {type(node).__name__.upper()}")
        if isinstance(node, exp.Func) and _func_key(node) not in ALLOWED_FUNCTIONS:
            label = node.name.lower() if isinstance(node, exp.Anonymous) else node.sql_name().lower()
            return _refuse(f"function not allowed: {label}")
        if (
            isinstance(node, exp.Column)
            and not node.table
            and isinstance(node.this, exp.Identifier)
            and not node.this.quoted
            and node.name.lower() in SESSION_KEYWORDS
        ):
            return _refuse(f"session value not allowed: {node.name.lower()}")
        # SELECT ... FOR UPDATE takes row locks: not read-only in spirit.
        if isinstance(node, exp.Lock):
            return _refuse("row locking (FOR UPDATE/SHARE) not allowed")
        # LATERAL is only allowed around a subquery; `LATERAL some_name` would read a table the walk below
        # never sees as a Table node.
        if isinstance(node, exp.Lateral) and not isinstance(node.this, exp.Subquery | exp.Query):
            return _refuse("LATERAL is only allowed with a subquery")

    cte_names = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    tables = []
    for t in tree.find_all(exp.Table):
        name, schema = t.name.lower(), (t.db or "").lower()
        if t.catalog:
            return _refuse(f"cross-database reference not allowed: {t.sql()}")
        if not schema and name in cte_names:
            continue
        if schema not in ("", ALLOWED_SCHEMA) or name not in ALLOWED_TABLES:
            return _refuse(f"table not allowed: {t.sql()} (allowed: {', '.join(sorted(ALLOWED_TABLES))})")
        t.set("db", exp.to_identifier(ALLOWED_SCHEMA))  # pin the schema; search_path can't redirect it
        tables.append(name)
    if not tables:  # CTE-only queries (WITH x AS (SELECT 1) ...) read no analytics data at all
        return _refuse("query must read from at least one analytics table")

    # Row limit: clamp an existing LIMIT, or add one. We ask for max_rows + 1 so the
    # caller can tell the user the answer was truncated.
    cap = max_rows + 1
    limit = tree.args.get("limit")
    current = None
    if limit is not None:
        lit = limit.expression if isinstance(limit, exp.Limit) else limit
        if isinstance(lit, exp.Literal) and lit.is_int:
            current = int(lit.this)
        elif isinstance(lit, exp.Null) or (isinstance(lit, exp.Var) and lit.name.upper() == "ALL"):
            current = None  # LIMIT ALL / LIMIT NULL mean "no limit": clamp like a query without one
        else:
            return _refuse("LIMIT must be a plain integer")
    tree = tree.limit(min(current, cap) if current is not None else cap)  # type: ignore[assignment]
    return GuardResult(True, tree.sql(dialect="postgres"))
