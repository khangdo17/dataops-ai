#!/usr/bin/env python3
"""Schema + API-contract drift check (docs/SYSTEM_DESIGN.md §16.2).

Run with the backend environment, after `alembic upgrade head`, with DATABASE_URL set:
    uv run --project backend python tools/drift/check_drift.py

Fails (exit 1) on any mismatch, in either direction:
  * schema: migrated DB vs docs/schema/entities.json
  * contract: FastAPI OpenAPI vs docs/schema/endpoints.json (and that each endpoint is
    mentioned in the doc it names)
Advisory-lint by design: it explains drift, it does not decide which side is right.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
TYPE_FAMILY = {
    "uuid": "uuid", "text": "text", "varchar": "text", "boolean": "boolean",
    "timestamptz": "timestamptz", "timestamp": "timestamp",
}


def _family(sa_type, udt: str | None = None) -> str:
    # Extension types (pgvector `vector`, `tsvector`) reflect as NullType; fall back to the
    # catalog's udt_name so they are still compared, not skipped.
    if type(sa_type).__name__ == "NullType" and udt:
        return udt.lower()
    name = sa_type.compile(dialect=__import__("sqlalchemy.dialects.postgresql", fromlist=["dialect"]).dialect()).lower()
    name = name.split("(")[0].strip()
    if name.startswith("timestamp") and "with time zone" in name:
        return "timestamptz"
    return TYPE_FAMILY.get(name, name)


def check_schema() -> list[str]:
    from sqlalchemy import create_engine, inspect, text

    spec = json.loads((REPO / "docs/schema/entities.json").read_text())
    url = os.environ.get("DATABASE_URL")
    if not url:
        return ["DATABASE_URL is not set; cannot introspect the migrated schema"]
    engine = create_engine(url)
    insp = inspect(engine)
    errs: list[str] = []
    actual = set(insp.get_table_names()) - set(spec["ignored_tables"])
    expected = set(spec["tables"])
    for t in sorted(actual - expected):
        errs.append(f"schema: table '{t}' exists in migrations but is not documented in entities.json")
    for t in sorted(expected - actual):
        errs.append(f"schema: table '{t}' is documented but missing from the migrated database")
    for t in sorted(actual & expected):
        want = spec["tables"][t]
        cols = {c["name"]: c for c in insp.get_columns(t)}
        with engine.connect() as _c:
            udts = dict(_c.execute(text(
                "select column_name, udt_name from information_schema.columns "
                "where table_schema = current_schema() and table_name = :t"), {"t": t}).all())
        for c in sorted(set(cols) - set(want["columns"])):
            errs.append(f"schema: {t}.{c} exists in migrations but is not documented")
        for c in sorted(set(want["columns"]) - set(cols)):
            errs.append(f"schema: {t}.{c} is documented but missing from migrations")
        for c in sorted(set(cols) & set(want["columns"])):
            w = want["columns"][c]
            fam = _family(cols[c]["type"], udts.get(c))
            if fam != w["type"]:
                errs.append(f"schema: {t}.{c} type is {fam}, documented {w['type']}")
            if cols[c]["nullable"] != w["nullable"]:
                errs.append(f"schema: {t}.{c} nullable={cols[c]['nullable']}, documented {w['nullable']}")
        if insp.get_pk_constraint(t)["constrained_columns"] != want["primary_key"]:
            errs.append(f"schema: {t} primary key differs from documented {want['primary_key']}")
        uniq = {tuple(u["column_names"]) for u in insp.get_unique_constraints(t)}
        uniq |= {tuple(i["column_names"]) for i in insp.get_indexes(t) if i.get("unique")}
        for u in want["unique"]:
            if tuple(u) not in uniq:
                errs.append(f"schema: {t} missing documented unique constraint/index on {u}")
        fks = {(tuple(f["constrained_columns"]), f["referred_table"]) for f in insp.get_foreign_keys(t)}
        wfks = {(tuple(f["columns"]), f["references"]) for f in want["foreign_keys"]}
        for f in sorted(fks - wfks):
            errs.append(f"schema: {t} has undocumented foreign key {f}")
        for f in sorted(wfks - fks):
            errs.append(f"schema: {t} missing documented foreign key {f}")
        indexed = {tuple(i["column_names"]) for i in insp.get_indexes(t)}
        for ix in want.get("indexed", []):
            if tuple(ix) not in indexed:
                errs.append(f"schema: {t} missing documented index on {ix}")
    return errs


def check_contract() -> list[str]:
    sys.path.insert(0, str(REPO / "backend"))
    os.environ.setdefault("APP_ENV", "test")
    os.environ.setdefault("JWT_SECRET", "drift-check-only-secret-0123456789abcdef")
    from dataops_ai.api.app import create_app  # noqa: PLC0415

    spec = json.loads((REPO / "docs/schema/endpoints.json").read_text())
    openapi = create_app().openapi()
    ignored = set(spec["ignored_openapi_paths"])
    actual = {
        (m.upper(), p)
        for p, ops in openapi["paths"].items()
        if p not in ignored
        for m in ops
        if m in {"get", "post", "put", "patch", "delete"}
    }
    expected = {(e["method"], e["path"]) for e in spec["endpoints"]}
    errs = [f"contract: {m} {p} is served but not documented in endpoints.json" for m, p in sorted(actual - expected)]
    errs += [f"contract: {m} {p} is documented but not served by the app" for m, p in sorted(expected - actual)]
    for e in spec["endpoints"]:
        text = (REPO / e["doc"]).read_text()
        tail = e["path"].removeprefix("/api/v1")
        if tail not in text:
            errs.append(f"contract: {e['path']} is not mentioned in {e['doc']}")
    return errs


def main() -> int:
    errs = check_schema() + check_contract()
    for e in errs:
        print(e)
    print(f"drift check: {len(errs)} mismatch(es)")
    return 1 if errs else 0


if __name__ == "__main__":
    sys.exit(main())
