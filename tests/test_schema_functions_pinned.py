"""
A trigger function whose body names a futbol table without a schema prefix only works while the session's
search_path happens to include futbol. Two such functions were found on 2026-11-08 (check_governance_event
and enforce_pre_kickoff in schema.sql): a database rebuilt from the repo, or any session with the default
search_path, failed with 'relation ... does not exist'. Production's versions pin the path or qualify the name.

Static check on sql/schema.sql and sql/migrations/*.sql: every plpgsql function that reads or writes a table
must either declare SET search_path or qualify every table it names with `futbol.`.
"""
import glob
import os
import re

ROOT = os.path.join(os.path.dirname(__file__), "..")
FILES = [os.path.join(ROOT, "sql", "schema.sql"), *sorted(glob.glob(os.path.join(ROOT, "sql", "migrations", "*.sql")))]


def _strip(sql: str) -> str:
    return re.sub(r"/\*.*?\*/", "", re.sub(r"--[^\n]*", "", sql), flags=re.S)


def _tables() -> set[str]:
    out = set()
    for f in ("schema.sql", "features.sql"):
        text = _strip(open(os.path.join(ROOT, "sql", f)).read())
        out |= {m.group(1).lower() for m in re.finditer(
            r"CREATE\s+(?:TABLE|(?:OR\s+REPLACE\s+)?(?:MATERIALIZED\s+)?VIEW)\s+(?:IF\s+NOT\s+EXISTS\s+)?"
            r"(?:futbol\.)?([A-Za-z_][A-Za-z0-9_]*)", text, re.I)}
    return out


def _functions(sql: str):
    pat = re.compile(r"CREATE\s+(?:OR\s+REPLACE\s+)?FUNCTION\s+(?:futbol\.)?(\w+)\s*\((.*?)\$\$(.*?)\$\$(.*?);",
                     re.S | re.I)
    for m in pat.finditer(sql):
        header = sql[m.start():m.start(3)]
        yield m.group(1), header + m.group(4), m.group(3)


def test_functions_pin_search_path_or_qualify_tables():
    tables = _tables()
    bad = []
    for path in FILES:
        sql = _strip(open(path).read())
        for name, header, body in _functions(sql):
            if re.search(r"SET\s+search_path", header, re.I):
                continue
            for m in re.finditer(r"\b(?:FROM|JOIN|INTO|UPDATE)\s+(?!futbol\.)([a-z_][a-z0-9_]*)\b", body, re.I):
                if m.group(1).lower() in tables:
                    bad.append(f"{os.path.basename(path)}: {name} names table '{m.group(1)}' unqualified "
                               f"with no SET search_path")
    assert not bad, "\n".join(sorted(set(bad)))
