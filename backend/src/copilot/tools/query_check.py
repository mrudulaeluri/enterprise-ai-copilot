"""Lock 1 of the order tool: reads SQL with PostgreSQL's own parser and lets only plain questions
pass.

The SQL comes from a language model, so it is treated as hostile. Everything that is not listed here
is refused: kinds of statements, tables, functions, types, operators, and every part of the syntax.

What passes is not sent as it was written. The names of the tables are replaced by the views of the
role, which have only its columns and rows, and the text is written anew from the parsed query. So
comments and odd characters never reach the database. At the end the new text is parsed again and
has to mean exactly the same.
"""

from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import Any

from pglast import ast, enums, parse_sql
from pglast.error import Error as ParserError
from pglast.stream import RawStream

MAX_SQL_LENGTH = 4000
_MAX_GROWTH = 4096  # how many times longer than its parts a text may become
_MAX_TEXT = 1000

_TABLES_ONLY = "Only the tables customers, orders and refunds can be used."
_ONE_SELECT = "Send exactly one SELECT statement and nothing else."
_TODAY = "The clock does not help here. Today is December 15, 2026, so write dates as constants."
_NOT_SUPPORTED = "The query uses something that this tool does not support. Use a plain SELECT."

_FUNCTIONS = frozenset(
    {
        # totals
        *("count", "sum", "avg", "min", "max", "stddev", "stddev_samp", "stddev_pop", "variance"),
        *("var_samp", "var_pop", "bool_and", "bool_or", "every", "mode", "percentile_cont"),
        *("percentile_disc"),
        # windows
        *("row_number", "rank", "dense_rank", "percent_rank", "cume_dist", "ntile", "lag", "lead"),
        *("first_value", "last_value"),
        # numbers
        *("abs", "ceil", "ceiling", "floor", "round", "trunc", "mod", "sign", "sqrt", "power"),
        # texts
        *("lower", "upper", "initcap", "length", "char_length", "character_length", "btrim"),
        *("ltrim", "rtrim", "left", "right", "substr", "substring", "position", "strpos"),
        *("split_part", "starts_with", "concat", "concat_ws"),
        # times
        *("date_trunc", "date_part", "extract", "timezone", "age", "make_date", "to_char"),
        *("to_date", "to_timestamp"),
    }
)
_TYPES = frozenset(
    {
        *("text", "varchar", "bpchar", "bool", "int2", "int4", "int8", "numeric", "float4"),
        *("float8", "date", "timestamp", "timestamptz", "time", "interval"),
    }
)
_OPERATORS = frozenset(
    {
        *("+", "-", "*", "/", "%", "^", "=", "<>", "!=", "<", "<=", ">", ">=", "||"),
        *("~~", "!~~", "~~*", "!~~*"),  # LIKE and ILIKE
    }
)
_KINDS = frozenset(
    {
        enums.A_Expr_Kind.AEXPR_OP,
        enums.A_Expr_Kind.AEXPR_OP_ANY,
        enums.A_Expr_Kind.AEXPR_OP_ALL,
        enums.A_Expr_Kind.AEXPR_DISTINCT,
        enums.A_Expr_Kind.AEXPR_NOT_DISTINCT,
        enums.A_Expr_Kind.AEXPR_NULLIF,
        enums.A_Expr_Kind.AEXPR_IN,
        enums.A_Expr_Kind.AEXPR_LIKE,
        enums.A_Expr_Kind.AEXPR_ILIKE,
        enums.A_Expr_Kind.AEXPR_BETWEEN,
        enums.A_Expr_Kind.AEXPR_NOT_BETWEEN,
        enums.A_Expr_Kind.AEXPR_BETWEEN_SYM,
        enums.A_Expr_Kind.AEXPR_NOT_BETWEEN_SYM,
    }
)
_SUBQUERIES = frozenset(
    {
        enums.SubLinkType.EXISTS_SUBLINK,
        enums.SubLinkType.ALL_SUBLINK,
        enums.SubLinkType.ANY_SUBLINK,
        enums.SubLinkType.EXPR_SUBLINK,
    }
)
_CLOCK_WORDS = frozenset({"now", "today", "tomorrow", "yesterday"})

# PostgreSQL reads o.f as f(o) if the row o has no column f and the function f takes any row. So
# these are refused as names, because each other name in a query has to be a column or given by the
# query. A test compares the list with the functions of the server.
ROW_FUNCTIONS = frozenset(
    {
        *(
            "any_out",
            "any_value",
            "anycompatible_out",
            "anycompatiblenonarray_out",
            "anyelement_out",
            "anynonarray_out",
        ),
        *("array_agg", "hash_record", "json_agg", "json_agg_strict", "json_build_array"),
        *("json_build_object", "jsonb_agg", "jsonb_agg_strict", "jsonb_build_array"),
        *("jsonb_build_object", "num_nonnulls", "num_nulls", "pg_collation_for"),
        *("pg_column_compression", "pg_column_size", "pg_column_toast_chunk_id"),
        *("pg_restore_attribute_stats", "pg_restore_relation_stats", "pg_typeof", "quote_literal"),
        *("quote_nullable", "record_out", "record_send", "row_to_json", "to_json", "to_jsonb"),
    }
)
ANSWER = "the_rows"  # the name that the tool itself gives to the whole query


class QueryRefusedError(Exception):
    """The text is for the model and says nothing that it may not know. The reason is for the
    log."""

    def __init__(self, message: str, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


def check_query(text: str, tables: Mapping[str, Sequence[str]], schema: str) -> str:
    """The SQL to run, which reads only the views in this schema.

    tables has the columns that the role may read. Raises QueryRefusedError for anything else than
    one plain SELECT on these tables.
    """
    if len(text) > MAX_SQL_LENGTH:
        raise QueryRefusedError("The query is too long.", "too long")
    if any((ord(c) < 32 and c not in "\t\n\r") or 0xD800 <= ord(c) <= 0xDFFF for c in text):
        raise QueryRefusedError(_NOT_SUPPORTED, "control character")
    try:
        query = _only_select(text)
        _Check(tables, schema).run(query)
        written = str(RawStream()(query))
        if _meaning(_only_select(written)) != _meaning(query):
            raise QueryRefusedError(_NOT_SUPPORTED, "the new text would mean something else")
    except RecursionError:
        raise QueryRefusedError("The query is too complicated.", "nested too deeply") from None
    return written


def _only_select(text: str) -> ast.SelectStmt:
    try:
        statements = parse_sql(text)
    except ParserError as error:
        raise QueryRefusedError("The SQL has a syntax error.", f"syntax: {error}") from None
    if len(statements) != 1:
        raise QueryRefusedError(_ONE_SELECT, f"{len(statements)} statements")
    statement = statements[0].stmt
    if not isinstance(statement, ast.SelectStmt):
        raise QueryRefusedError(_ONE_SELECT, type(statement).__name__)
    return statement


def _parts(node: ast.Node) -> Iterator[tuple[str, Any]]:
    for name in node:
        value = getattr(node, name)
        if value is not None:
            yield name, value


# Where something stands in the text, and whether it was written as a call or with words.
_NO_MEANING = {
    *("location", "stmt_location", "stmt_len", "rexpr_list_start", "rexpr_list_end"),
    *("funcformat", "list_start", "list_end"),
}


def _meaning(value: Any) -> Any:
    if isinstance(value, ast.Node):
        parts = [(k, _meaning(v)) for k, v in _parts(value) if k not in _NO_MEANING]
        return type(value).__name__, parts
    if isinstance(value, tuple | list):
        return [_meaning(item) for item in value]
    return value


def _names(strings: Sequence[Any] | None) -> list[str]:
    return [str(item.sval) if isinstance(item, ast.String) else "*" for item in strings or ()]


def _is_star(node: ast.Node) -> bool:
    """Whether this is * or o.* in a list of columns."""
    if not isinstance(node, ast.ResTarget) or not isinstance(node.val, ast.ColumnRef):
        return False
    names = _names(node.val.fields)
    return names[-1] == "*" and len(names) <= 2


class _Check:
    def __init__(self, tables: Mapping[str, Sequence[str]], schema: str) -> None:
        self._tables = tables
        self._schema = schema
        self._joined = [0]  # for each SELECT that is open, how many texts it joins
        self._growth = 1
        self._given: set[str] = set()  # names that the query gives itself
        self._sources: set[str] = set(tables)  # those of tables and subqueries
        self._alone: set[str] = set()  # columns that are written without a table
        self._used: list[str] = []
        self._rules: dict[type, Callable[[Any, frozenset[str]], None]] = {
            ast.A_ArrayExpr: self._array,
            ast.A_Const: self._constant,
            ast.A_Expr: self._operator,
            ast.Alias: self._alias,
            ast.ColumnRef: self._column,
            ast.CommonTableExpr: self._alias,
            ast.FuncCall: self._function,
            ast.JoinExpr: self._join,
            ast.RangeVar: self._table,
            ast.ResTarget: self._alias,
            ast.SelectStmt: self._fine,
            ast.SortBy: self._sort,
            ast.SubLink: self._subquery,
            ast.TypeName: self._type,
            ast.WindowDef: self._alias,
            **dict.fromkeys(
                (
                    *(ast.A_Star, ast.BoolExpr, ast.Boolean, ast.BooleanTest, ast.CaseExpr),
                    *(ast.CaseWhen, ast.CoalesceExpr, ast.Float, ast.GroupingFunc),
                    *(ast.GroupingSet, ast.Integer, ast.MinMaxExpr, ast.NullTest),
                    *(ast.RangeSubselect, ast.String, ast.TypeCast),
                ),
                self._fine,
            ),
        }

    def run(self, query: ast.SelectStmt) -> None:
        """WITH is only possible in front of everything, so each name in it counts from there on."""
        known: frozenset[str] = frozenset()
        if query.withClause is not None:
            if query.withClause.recursive:
                raise QueryRefusedError(_NOT_SUPPORTED, "WITH RECURSIVE")
            for part in query.withClause.ctes or ():
                self._visit(part, known)
                if part.ctename in self._tables:
                    raise QueryRefusedError(
                        "Give a WITH query another name than that of a table.", "WITH hides a table"
                    )
                known |= {part.ctename}
        for name, value in _parts(query):
            if name != "withClause":
                self._visit(value, known)
        self._grow()
        if self._alone & self._sources:
            # A whole row as one value. It is no secret, but as a text it could grow without limit.
            raise QueryRefusedError(
                "Name single columns, and give no column the name of a table or subquery.",
                f"whole row {sorted(self._alone & self._sources)}",
            )
        columns = {column for names in self._tables.values() for column in names}
        for name in self._used:
            if name not in columns and name not in self._given:
                raise QueryRefusedError(
                    "A column in the query does not exist. Use only those in the description.",
                    f"column {name!r}",
                )

    def _visit(self, value: Any, known: frozenset[str]) -> None:
        if isinstance(value, tuple | list):
            for item in value:
                self._visit(item, known)
        elif isinstance(value, ast.Node):
            rule = self._rules.get(type(value))
            if rule is None:
                raise QueryRefusedError(_NOT_SUPPORTED, type(value).__name__)
            rule(value, known)
            is_select = isinstance(value, ast.SelectStmt)
            if is_select:
                self._joined.append(0)
            for name, part in _parts(value):
                if name == "val" and _is_star(value):
                    continue
                self._visit(part, known)
            if is_select:
                self._grow()

    def _fine(self, node: ast.Node, known: frozenset[str]) -> None:
        pass

    def _table(self, node: ast.RangeVar, known: frozenset[str]) -> None:
        if node.catalogname is None and node.schemaname is None and node.relname in known:
            return
        if (
            node.catalogname is not None
            or node.schemaname not in (None, "ops")
            or node.relname not in self._tables
        ):
            place = ".".join(filter(None, (node.catalogname, node.schemaname, node.relname)))
            raise QueryRefusedError(_TABLES_ONLY, f"table {place!r}")
        node.schemaname = self._schema

    def _column(self, node: ast.ColumnRef, known: frozenset[str]) -> None:
        names = _names(node.fields)
        if len(names) > 2:
            raise QueryRefusedError("Write columns as table.column.", f"column {names}")
        if names[-1] == "*":  # Those in a list of columns never come here, see _visit.
            raise QueryRefusedError("Name single columns instead of *.", "whole row with *")
        self._used.append(names[-1])
        if len(names) == 1:
            self._alone.add(names[0])

    def _join(self, node: ast.JoinExpr, known: frozenset[str]) -> None:
        self._used += _names(node.usingClause)
        if node.join_using_alias is not None:
            raise QueryRefusedError(_NOT_SUPPORTED, "name for USING")

    def _alias(self, node: ast.Node, known: frozenset[str]) -> None:
        names: list[str] = []
        for part in ("aliasname", "name", "ctename"):
            if (name := getattr(node, part, None)) is not None:
                names.append(name)
        for part in ("colnames", "aliascolnames"):
            names += _names(getattr(node, part, None))
        for name in names:
            if name in ROW_FUNCTIONS or name == ANSWER:
                raise QueryRefusedError("Use another name after AS.", f"the name {name!r}")
        self._given.update(names)
        if isinstance(node, ast.Alias | ast.CommonTableExpr):
            self._sources.add(names[0])

    def _function(self, node: ast.FuncCall, known: frozenset[str]) -> None:
        names = _names(node.funcname)
        # The parser itself writes some with the schema, for example EXTRACT and AT TIME ZONE.
        if len(names) == 2 and names[0] == "pg_catalog":
            names = names[1:]
        arguments = len(node.args or ())
        if names in (["now"], ["clock_timestamp"]) or (names == ["age"] and arguments != 2):
            raise QueryRefusedError(_TODAY, f"function {names}")
        if len(names) != 1 or names[0] not in _FUNCTIONS or node.func_variadic:
            raise QueryRefusedError(
                "The query uses a function that this tool does not support.", f"function {names}"
            )
        if names[0] in ("concat", "concat_ws"):
            self._joined[-1] += 2 * arguments  # twice, for the separators

    def _grow(self) -> None:
        """A text that is joined with itself in one subquery after the other would fill the memory.

        One SELECT makes a text at most as many times longer as it has texts to join.
        """
        self._growth *= 1 + self._joined.pop()
        if self._growth > _MAX_GROWTH:
            raise QueryRefusedError("The query joins too many texts.", "growing text")

    def _operator(self, node: ast.A_Expr, known: frozenset[str]) -> None:
        names = _names(node.name)
        if node.kind not in _KINDS:
            raise QueryRefusedError(_NOT_SUPPORTED, f"{node.kind!r}")
        written = {"BETWEEN", "NOT BETWEEN", "BETWEEN SYMMETRIC", "NOT BETWEEN SYMMETRIC"}
        if len(names) != 1 or names[0] not in _OPERATORS | written:
            raise QueryRefusedError(_NOT_SUPPORTED, f"operator {names}")
        if names[0] == "||":
            self._joined[-1] += 1

    def _type(self, node: ast.TypeName, known: frozenset[str]) -> None:
        names = _names(node.names)
        if len(names) == 2 and names[0] == "pg_catalog":
            names = names[1:]
        if len(names) != 1 or names[0] not in _TYPES or node.setof or node.pct_type:
            raise QueryRefusedError(
                "The query uses a type that this tool does not support.", f"type {names}"
            )
        lengths = [getattr(getattr(item, "val", None), "ival", None) for item in node.typmods or ()]
        if names[0] in ("bpchar", "varchar") and any(
            length is None or length > _MAX_TEXT for length in lengths
        ):
            raise QueryRefusedError(_NOT_SUPPORTED, f"type {names[0]} with {lengths}")

    def _constant(self, node: ast.A_Const, known: frozenset[str]) -> None:
        if isinstance(node.val, ast.String) and str(node.val.sval).strip().lower() in _CLOCK_WORDS:
            raise QueryRefusedError(_TODAY, f"the time {node.val.sval!r}")

    def _array(self, node: ast.A_ArrayExpr, known: frozenset[str]) -> None:
        """Only lists of constants. An array of arrays could grow like a text."""
        for item in node.elements or ():
            inner = item.arg if isinstance(item, ast.TypeCast) else item
            if not isinstance(inner, ast.A_Const):
                raise QueryRefusedError(_NOT_SUPPORTED, "array of something else than constants")

    def _subquery(self, node: ast.SubLink, known: frozenset[str]) -> None:
        if node.subLinkType not in _SUBQUERIES:
            raise QueryRefusedError(_NOT_SUPPORTED, f"{node.subLinkType!r}")
        if any(name not in _OPERATORS for name in _names(node.operName)):
            raise QueryRefusedError(_NOT_SUPPORTED, f"operator {_names(node.operName)}")

    def _sort(self, node: ast.SortBy, known: frozenset[str]) -> None:
        if node.useOp:
            raise QueryRefusedError(_NOT_SUPPORTED, "ORDER BY USING")
