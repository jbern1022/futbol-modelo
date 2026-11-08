"""
Every endpoint the public OpenAPI document lists must be reachable through the Next.js proxy, or be on an explicit
private list. Found 2026-10-13 (Notion "public read-only API"): /api/openapi.json documented 27 endpoints while
web/app/api/ proxied ten, so /api/calibration, /odds-comparison, /bankroll and others returned 404 to a public caller.

Static check: parses the @app.get/post decorators in api/main.py and looks for the matching
web/app/api/**/route.ts (a [param] directory stands in for {param}; /v1/X maps to /api/X).
"""
import glob
import os
import re

ROOT = os.path.join(os.path.dirname(__file__), "..")
API = os.path.join(ROOT, "api", "main.py")
WEB = os.path.join(ROOT, "web", "app", "api")

# Deliberately not proxied: service root and health (internal probes). Change this list on purpose, in review.
PRIVATE = {"/", "/health"}
# Served by a differently named proxy route.
ALIASES = {"/docs-public": "docs", "/v1/export/predictions.csv": "export"}


def _backend_routes() -> set[tuple[str, str]]:
    src = open(API).read()
    return {(m.group(1).upper(), m.group(2))
            for m in re.finditer(r'@app\.(get|post)\(\s*"([^"]+)"', src)}


def _proxy_dirs() -> set[str]:
    out = set()
    for f in glob.glob(os.path.join(WEB, "**", "route.ts"), recursive=True):
        rel = os.path.relpath(os.path.dirname(f), WEB)
        out.add("" if rel == "." else rel.replace(os.sep, "/"))
    return out


def _normalise(path: str) -> str:
    path = ALIASES.get(path, path)
    path = re.sub(r"^/v1/?", "", path).strip("/")
    return re.sub(r"\{[^}]+\}", "[]", path)


def test_every_backend_route_is_proxied_or_explicitly_private():
    proxied = {re.sub(r"\[[^\]]+\]", "[]", d) for d in _proxy_dirs()}
    missing = sorted(f"{method} {path}" for method, path in _backend_routes()
                     if path not in PRIVATE and _normalise(path) not in proxied)
    assert not missing, f"documented but not reachable through web/app/api: {missing}"


def test_private_list_only_names_real_routes():
    paths = {p for _, p in _backend_routes()}
    assert PRIVATE <= paths, f"stale entries in PRIVATE: {sorted(PRIVATE - paths)}"
