"""CI security gates (.woodpecker.yml): bandit against a reviewed baseline, gitleaks with one allowlisted path,
and a non-blocking pip-audit. These tests keep the gates from being quietly weakened (a step dropped, made
non-blocking, the build decoupled from it, or the allowlist widened)."""
import json
import os
import re

import yaml

ROOT = os.path.join(os.path.dirname(__file__), "..")


def _steps() -> dict:
    with open(os.path.join(ROOT, ".woodpecker.yml")) as f:
        return yaml.safe_load(f)["steps"]


def test_bandit_and_gitleaks_are_blocking_and_gate_the_image_build():
    steps = _steps()
    for name in ("bandit", "gitleaks"):
        assert name in steps, f"{name} step missing"
        assert steps[name].get("failure") != "ignore", f"{name} must block, not be ignored"
    assert {"test", "bandit", "gitleaks"} <= set(steps["build"]["depends_on"])


def test_bandit_uses_the_baseline_and_a_real_severity_floor():
    cmd = " ".join(_steps()["bandit"]["commands"])
    assert "-b .bandit-baseline.json" in cmd
    assert "-ll" in cmd and "-ii" in cmd          # medium+ severity, medium+ confidence
    assert all(d in cmd for d in ("src", "scripts", "api"))


def test_dependency_audit_is_advisory_so_a_new_advisory_cannot_redden_unrelated_pushes():
    step = _steps()["dependency-audit"]
    assert step.get("failure") == "ignore"
    assert "pip-audit" in " ".join(step["commands"])


def test_gitleaks_image_is_pinned_not_latest():
    image = _steps()["gitleaks"]["image"]
    assert re.search(r":v\d+\.\d+\.\d+$", image), image


def test_bandit_baseline_is_valid_and_holds_only_the_reviewed_rules_and_no_high_severity():
    with open(os.path.join(ROOT, ".bandit-baseline.json")) as f:
        results = json.load(f)["results"]
    assert results, "baseline empty: regenerate it (bandit ... -f json -o .bandit-baseline.json)"
    # Reviewed 2026-12-02: B608 (f-string SQL built from fixed allowlists, values parameterized) and B108 (hard-coded
    # temp paths). A baseline entry for any other rule means someone accepted a new class of finding: review it.
    assert {r["test_id"] for r in results} <= {"B608", "B108"}
    assert all(r["issue_severity"] != "HIGH" for r in results)


def test_gitleaks_allowlist_is_exactly_the_sealed_secret_path():
    import tomllib
    with open(os.path.join(ROOT, ".gitleaks.toml"), "rb") as f:
        cfg = tomllib.load(f)
    assert cfg["extend"]["useDefault"] is True
    paths = [p for al in cfg["allowlists"] for p in al.get("paths", [])]
    assert len(paths) == 1 and "futbol-secrets" in paths[0] and "sealed" in paths[0]
    assert not any(al.get("regexes") or al.get("stopwords") for al in cfg["allowlists"])


def test_the_allowlisted_file_really_is_a_sealed_secret_of_ciphertext():
    """If someone replaces it with a plain Secret the allowlist would hide real values."""
    with open(os.path.join(ROOT, "k8s", "futbol-secrets.sealed.yaml")) as f:
        doc = yaml.safe_load(f)
    assert doc["kind"] == "SealedSecret"
    assert doc["spec"]["encryptedData"] and not doc.get("data") and not doc.get("stringData")
    assert all(v.startswith("Ag") and len(v) > 400 for v in doc["spec"]["encryptedData"].values())
