"""Elasticsearch-style aggregations over the matched question set.

``/api/search`` computes a WHERE set (filters + the attempt that matched); these
helpers turn it into buckets and metrics. Field names are allowlisted so a column
can be interpolated safely, and every value stays a bound parameter.

Supported aggregations (ES names):

* ``terms`` — value buckets (``field``, ``size``); ``topics`` is unnested.
* ``histogram`` — numeric buckets (``field``, ``interval``, ``min_doc_count``).
* ``date_histogram`` — alias for a year histogram (``calendar_interval``).
* ``stats`` — count/min/max/avg/sum.
* ``cardinality`` — distinct count.
* ``range`` — ``ranges: [{from, to}]`` buckets.
* ``percentiles`` — ``percents`` values.
* ``filter`` — narrow the set (``filter``) with nested ``aggs``.

The response mirrors Elasticsearch's shape (``buckets`` / ``doc_count`` /
``values``), plus a human ``label`` next to each terms ``key``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import psycopg

#: Aggregatable columns. ``topics`` is special (a comma-separated list, unnested
#: exactly like the facets) and is handled separately.
FIELD_SQL: dict[str, str] = {
    "subject": "subject", "category": "category", "level": "level",
    "year": "NULLIF(year, 0)", "month": "month", "ptype": "ptype", "variant": "variant",
    "difficulty": "difficulty", "solution_method": "solution_method",
    "method": "solution_method", "answer_form": "answer_form",
    "source": "source", "points": "NULLIF(points, 0)",
}
#: ``year = 0`` and ``points = 0`` are the importers' "unknown" placeholders
#: (no exam task is worth 0 points; those rows failed to parse "(3 pkt)"). They
#: are mapped to NULL above so, as in OpenSearch, documents without a value are
#: left out of every aggregation instead of skewing stats/histograms toward 0.
#: ``difficulty`` is a real 0..4 scale (0 = "bardzo łatwe") and is kept as is.
#: Column expressions with a numeric type (histogram/stats/range/percentiles).
NUMERIC_FIELDS = frozenset({FIELD_SQL["year"], "difficulty", FIELD_SQL["points"]})
_TYPES = ("terms", "histogram", "date_histogram", "stats", "cardinality",
          "range", "percentiles", "filter")
_MAX_TERMS = 100
_MAX_BUCKETS = 500
_DEFAULT_PERCENTS = (1, 5, 25, 50, 75, 95, 99)
#: Per-request budget: each aggregation is at least one query over the matched
#: set (a full-table scan for an empty query), and /api/search is public.
MAX_AGGS = 10
MAX_DEPTH = 3
_MAX_LIST = 20


class AggError(ValueError):
    """Invalid aggregation request; surfaced by the API as HTTP 400."""


def _column(field: Any) -> str:
    if not isinstance(field, str) or field not in FIELD_SQL:
        raise AggError(f"unknown aggregation field {field!r}")
    return FIELD_SQL[field]


def _numeric_column(field: Any) -> str:
    column = _column(field)
    if column not in NUMERIC_FIELDS:
        raise AggError(f"field {field!r} is not numeric "
                       "(use one of ['difficulty', 'points', 'year'])")
    return column


def _bind(column: str, value: Any) -> Any:
    """Coerce a filter value to the column's type so the query can't fail."""
    if column in NUMERIC_FIELDS:
        return _num(value)
    return str(value)


def _num(value: Any) -> Any:
    if value is None:
        return None
    number = float(value)
    return int(number) if number.is_integer() else number


def _where(clauses: list[str]) -> str:
    return " AND ".join(clauses) if clauses else "TRUE"


def _terms(cur: psycopg.Cursor, clauses: list[str], values: list[Any],
           params: dict[str, Any], labeler: Callable[[str, Any], str] | None,
           ) -> dict[str, Any]:
    field = params.get("field")
    size = min(int(params.get("size", 20)), _MAX_TERMS)
    if field == "topics":
        cur.execute(
            "SELECT t.topic, count(*) FROM questions, "
            "LATERAL unnest(string_to_array(topics, ', ')) AS t(topic) "
            f"WHERE {_where(clauses)} AND topics IS NOT NULL AND topics <> '' "
            "GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT %s", [*values, size])
        return {"buckets": [{"key": key, "label": key, "doc_count": int(count)}
                            for key, count in cur.fetchall()]}
    column = _column(field)
    cur.execute(
        f"SELECT {column}, count(*) FROM questions "
        f"WHERE {_where(clauses)} AND {column} IS NOT NULL "
        "GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT %s", [*values, size])
    buckets = [{"key": value,
                "label": (labeler(field, value) if labeler else value),
                "doc_count": int(count)}
               for value, count in cur.fetchall()]
    return {"buckets": buckets}


def _calendar_interval(value: Any) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value or "1y").strip().lower()
    if text in ("year", "1y", "y"):
        return 1.0
    if text.endswith("y") and text[:-1].isdigit():
        return float(text[:-1])
    raise AggError(f"unsupported calendar_interval {value!r} (use e.g. '1y', '5y')")


def _histogram(cur: psycopg.Cursor, clauses: list[str], values: list[Any],
               params: dict[str, Any], *, calendar: bool = False) -> dict[str, Any]:
    column = _numeric_column(params.get("field", "year"))
    interval = (_calendar_interval(params.get("calendar_interval", "1y"))
                if calendar else float(params.get("interval", 1)))
    if interval <= 0:
        raise AggError("histogram interval must be > 0")
    min_doc_count = int(params.get("min_doc_count", 0))
    cur.execute(
        f"SELECT floor({column} / %s) * %s AS bucket, count(*) FROM questions "
        f"WHERE {_where(clauses)} AND {column} IS NOT NULL "
        "GROUP BY 1 ORDER BY 1 LIMIT %s",
        [interval, interval, *values, _MAX_BUCKETS])
    buckets = [{"key": _num(bucket), "doc_count": int(count)}
               for bucket, count in cur.fetchall() if int(count) >= min_doc_count]
    return {"buckets": buckets}


def _stats(cur: psycopg.Cursor, clauses: list[str], values: list[Any],
           params: dict[str, Any]) -> dict[str, Any]:
    column = _numeric_column(params.get("field"))
    cur.execute(
        f"SELECT count(*), min({column}), max({column}), avg({column}), sum({column}) "
        f"FROM questions WHERE {_where(clauses)} AND {column} IS NOT NULL", values)
    count, minimum, maximum, average, total = cur.fetchone()
    return {"count": int(count), "min": _num(minimum), "max": _num(maximum),
            "avg": (float(average) if average is not None else None),
            "sum": _num(total)}


def _cardinality(cur: psycopg.Cursor, clauses: list[str], values: list[Any],
                 params: dict[str, Any]) -> dict[str, Any]:
    field = params.get("field")
    if field == "topics":
        cur.execute(
            "SELECT count(DISTINCT t.topic) FROM questions, "
            "LATERAL unnest(string_to_array(topics, ', ')) AS t(topic) "
            f"WHERE {_where(clauses)} AND topics IS NOT NULL AND topics <> ''", values)
    else:
        column = _column(field)
        cur.execute(f"SELECT count(DISTINCT {column}) FROM questions "
                    f"WHERE {_where(clauses)}", values)
    return {"value": int(cur.fetchone()[0])}


def _range(cur: psycopg.Cursor, clauses: list[str], values: list[Any],
           params: dict[str, Any]) -> dict[str, Any]:
    column = _numeric_column(params.get("field"))
    ranges = params.get("ranges")
    if not isinstance(ranges, list) or not ranges or len(ranges) > _MAX_LIST:
        raise AggError(f"range agg needs 1-{_MAX_LIST} 'ranges'")
    buckets = []
    for spec in ranges:
        conditions, range_values = [], []
        if spec.get("from") is not None:
            conditions.append(f"{column} >= %s")
            range_values.append(_num(spec["from"]))
        if spec.get("to") is not None:
            conditions.append(f"{column} < %s")
            range_values.append(_num(spec["to"]))
        if not conditions:
            raise AggError("each range needs 'from' and/or 'to'")
        cur.execute(f"SELECT count(*) FROM questions WHERE {_where(clauses)} "
                    f"AND {' AND '.join(conditions)}", [*values, *range_values])
        key = (f"{spec.get('from', '*')}-{spec.get('to', '*')}")
        buckets.append({"key": key, "from": spec.get("from"), "to": spec.get("to"),
                        "doc_count": int(cur.fetchone()[0])})
    return {"buckets": buckets}


def _percentiles(cur: psycopg.Cursor, clauses: list[str], values: list[Any],
                 params: dict[str, Any]) -> dict[str, Any]:
    column = _numeric_column(params.get("field"))
    percents = [float(p) for p in (params.get("percents") or _DEFAULT_PERCENTS)]
    if len(percents) > _MAX_LIST:
        raise AggError(f"at most {_MAX_LIST} percents")
    # Elasticsearch uses 0-100; PostgreSQL percentile_cont wants 0-1 fractions.
    fractions = [min(max(p / 100.0, 0.0), 1.0) for p in percents]
    cur.execute(
        f"SELECT percentile_cont(%s) WITHIN GROUP (ORDER BY {column}) FROM questions "
        f"WHERE {_where(clauses)} AND {column} IS NOT NULL", [fractions, *values])
    result = cur.fetchone()[0] or []
    return {"values": {str(percent): (_num(value) if value is not None else None)
                       for percent, value in zip(percents, result, strict=False)}}


def _simple_conditions(spec: Any) -> tuple[list[str], list[Any]]:
    conditions: list[str] = []
    values: list[Any] = []
    for field, value in (spec or {}).items():
        column = _column(field)
        if isinstance(value, dict):
            for operator, symbol in (("gte", ">="), ("gt", ">"),
                                     ("lte", "<="), ("lt", "<")):
                if value.get(operator) is not None:
                    conditions.append(f"{column} {symbol} %s")
                    values.append(_bind(column, value[operator]))
            if value.get("eq") is not None:
                conditions.append(f"{column} = %s")
                values.append(_bind(column, value["eq"]))
        elif isinstance(value, list):
            if not value or len(value) > _MAX_LIST:
                raise AggError(f"filter list for {field!r} needs 1-{_MAX_LIST} values")
            placeholders = ", ".join(["%s"] * len(value))
            conditions.append(f"{column} IN ({placeholders})")
            values.extend(_bind(column, v) for v in value)
        else:
            conditions.append(f"{column} = %s")
            values.append(_bind(column, value))
    return conditions, values


def _filter(cur: psycopg.Cursor, clauses: list[str], values: list[Any],
            body: dict[str, Any], params: dict[str, Any],
            labeler: Callable[[str, Any], str] | None) -> dict[str, Any]:
    conditions, filter_values = _simple_conditions(params)
    sub_clauses = [*clauses, *conditions]
    sub_values = [*values, *filter_values]
    cur.execute(f"SELECT count(*) FROM questions WHERE {_where(sub_clauses)}", sub_values)
    result: dict[str, Any] = {"doc_count": int(cur.fetchone()[0])}
    sub_aggs = body.get("aggs")
    if sub_aggs:
        result.update(_run(cur, sub_clauses, sub_values, sub_aggs, labeler))
    return result


def _dispatch(cur: psycopg.Cursor, clauses: list[str], values: list[Any],
              body: dict[str, Any],
              labeler: Callable[[str, Any], str] | None) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise AggError("each aggregation must be an object")
    kind = next((name for name in _TYPES if name in body), None)
    if kind is None:
        raise AggError(f"unknown aggregation type in {sorted(body)}")
    params = body[kind]
    if kind == "terms":
        return _terms(cur, clauses, values, params, labeler)
    if kind == "histogram":
        return _histogram(cur, clauses, values, params)
    if kind == "date_histogram":
        return _histogram(cur, clauses, values, params, calendar=True)
    if kind == "stats":
        return _stats(cur, clauses, values, params)
    if kind == "cardinality":
        return _cardinality(cur, clauses, values, params)
    if kind == "range":
        return _range(cur, clauses, values, params)
    if kind == "percentiles":
        return _percentiles(cur, clauses, values, params)
    return _filter(cur, clauses, values, body, params, labeler)


def _budget(spec: Any, depth: int = 1) -> int:
    """Count aggregations in *spec* (nested ones included), enforcing the depth cap."""
    if not isinstance(spec, dict):
        raise AggError("aggs must be an object")
    if depth > MAX_DEPTH:
        raise AggError(f"aggregations nest at most {MAX_DEPTH} levels deep")
    total = 0
    for body in spec.values():
        total += 1
        if isinstance(body, dict) and body.get("aggs"):
            total += _budget(body["aggs"], depth + 1)
    return total


def _run(cur: psycopg.Cursor, clauses: list[str], values: list[Any],
         spec: Any, labeler: Callable[[str, Any], str] | None) -> dict[str, Any]:
    if not isinstance(spec, dict):
        raise AggError("aggs must be an object")
    return {name: _dispatch(cur, clauses, values, body, labeler)
            for name, body in spec.items()}


def run(cur: psycopg.Cursor, clauses: list[str], values: list[Any],
        spec: Any, labeler: Callable[[str, Any], str] | None = None) -> dict[str, Any]:
    """Run every aggregation in *spec* over the set matched by *clauses*."""
    if _budget(spec) > MAX_AGGS:
        raise AggError(f"at most {MAX_AGGS} aggregations per request")
    try:
        return _run(cur, clauses, values, spec, labeler)
    except (TypeError, ValueError, AttributeError) as exc:
        # Wrong-typed parameters (`"size": "x"`, `"terms": 5`, ...) are a bad
        # request, not a server error. AggError is a ValueError: re-raised as is.
        if isinstance(exc, AggError):
            raise
        raise AggError(f"invalid aggregation parameters: {exc}") from None
