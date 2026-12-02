"""
k8s/cronjobs.yaml: the nightly refresh must not let one failing step stop the
rest (Todoist 6hm4gJcHXMhfqVcf), and ops/deploy.sh must patch every CronJob
in the manifest (a missing one silently stays on a stale :latest image, which
happened twice before).
"""
import os
import re
import stat
import subprocess

import yaml

ROOT = os.path.join(os.path.dirname(__file__), "..")


def _cronjobs() -> dict:
    with open(os.path.join(ROOT, "k8s", "cronjobs.yaml")) as f:
        docs = [d for d in yaml.safe_load_all(f) if d and d.get("kind") == "CronJob"]
    return {d["metadata"]["name"]: d for d in docs}


def _script(name: str) -> str:
    c = _cronjobs()[name]["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]
    return c["args"][0]


def _run_nightly(tmp_path, fail_on: str | None, job: str = "futbol-nightly-refresh"):
    """Run the manifest's shell block with `python` replaced by a recorder."""
    fake = tmp_path / "python"
    log = tmp_path / "calls.log"
    fake.write_text(
        "#!/bin/sh\n"
        f'echo "$*" >> {log}\n'
        'case "$*" in *"$FAIL_ON"*) [ -n "$FAIL_ON" ] && exit 3;; esac\n'
        "exit 0\n")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "FAIL_ON": fail_on or ""}
    r = subprocess.run(["/bin/sh", "-c", _script(job)], env=env,
                       capture_output=True, text=True, cwd=ROOT)
    return r, log.read_text().splitlines() if log.exists() else []


def test_all_steps_run_and_exit_zero_when_nothing_fails(tmp_path):
    r, calls = _run_nightly(tmp_path, None)
    assert r.returncode == 0, r.stderr
    assert len(calls) == 11
    assert calls[-1].endswith("compute_team_ratings.py")
    # fresh fixture statuses must land before the feature rebuild reads them
    idx = {n: next(i for i, c in enumerate(calls) if n in c) for n in ("refresh_team_fixtures", "rebuild_features")}
    assert idx["refresh_team_fixtures"] < idx["rebuild_features"]


def test_one_failing_league_does_not_stop_later_steps(tmp_path):
    r, calls = _run_nightly(tmp_path, "--league EPL")
    assert r.returncode != 0                      # the Job still reports failure
    assert "STEP FAILED" in r.stderr and "EPL" in r.stderr
    assert len(calls) == 11                       # every step still ran
    assert any("rebuild_features" in c for c in calls)
    assert any("compute_team_ratings" in c for c in calls)
    assert any("--league LA_LIGA" in c for c in calls)


def test_deploy_script_patches_every_cronjob():
    deploy = open(os.path.join(ROOT, "ops", "deploy.sh")).read()
    patched = set(re.findall(r'patch_cronjob "([^"]+)"', deploy))
    assert set(_cronjobs()) <= patched, f"not patched by deploy.sh: {set(_cronjobs()) - patched}"


def test_patched_container_names_match_manifest():
    deploy = open(os.path.join(ROOT, "ops", "deploy.sh")).read()
    pairs = dict(re.findall(r'patch_cronjob "([^"]+)"\s+"([^"]+)"', deploy))
    for name, cj in _cronjobs().items():
        container = cj["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]["name"]
        assert pairs[name] == container, f"{name}: deploy.sh uses {pairs[name]!r}, manifest has {container!r}"


def test_auto_slate_runs_every_league_when_nothing_fails(tmp_path):
    r, calls = _run_nightly(tmp_path, None, job="futbol-auto-slate")
    assert r.returncode == 0, r.stderr
    assert len(calls) == 7                      # the freshness gate plus six slate steps
    assert "wait_for_pipeline_success" in calls[0]


def test_a_failing_nfl_slate_does_not_skip_the_bundesliga_slate(tmp_path):
    """Found 2026-12-02: generate_nfl_slate failed daily (dead schedule URL) and, joined by &&, took the
    Bundesliga slate down with it for five days."""
    r, calls = _run_nightly(tmp_path, "generate_nfl_slate", job="futbol-auto-slate")
    assert r.returncode != 0                    # the Job still reports failure
    assert "STEP FAILED" in r.stderr and "generate_nfl_slate" in r.stderr
    assert any("--league BUNDESLIGA" in c for c in calls)
    assert len(calls) == 7                      # every step still ran


def test_a_stale_ratings_gate_still_stops_every_slate(tmp_path):
    r, calls = _run_nightly(tmp_path, "wait_for_pipeline_success", job="futbol-auto-slate")
    assert r.returncode != 0
    assert len(calls) == 1                      # nothing is slated on stale ratings


# ---- futbol-auto-grade: grading must not depend on one sport's slate (found 2026-12-02) -----------------

def test_auto_grade_gates_on_the_nightly_refresh_not_on_any_sport_slate():
    """It used to wait for nfl_slate, so the NFL outage (11-28..12-01) blocked grading of every league for four
    days. The real upstream dependency is ingestion, whose last step is compute_team_ratings."""
    script = "\n".join(ln for ln in _script("futbol-auto-grade").splitlines() if not ln.strip().startswith("#"))
    assert "nfl_slate" not in script and "nba_slate" not in script
    assert "--job compute_team_ratings" in script


def test_auto_grade_runs_when_everything_succeeds(tmp_path):
    r, calls = _run_nightly(tmp_path, None, job="futbol-auto-grade")
    assert r.returncode == 0, r.stderr
    assert [c.split()[0].split("/")[-1] for c in calls] == [
        "wait_for_pipeline_success.py", "auto_grade.py", "simulate_bankroll.py"]


def test_a_timed_out_gate_still_grades_but_the_job_fails_loudly(tmp_path):
    """auto_grade skips predictions whose stats are not ingested yet and retries them next run, so grading
    early only delays. Grading must not be held hostage by the gate, but the failure must stay visible."""
    r, calls = _run_nightly(tmp_path, "wait_for_pipeline_success", job="futbol-auto-grade")
    assert r.returncode != 0
    assert "STEP FAILED" in r.stderr and "wait_for_pipeline_success" in r.stderr
    assert any("auto_grade.py" in c for c in calls) and any("simulate_bankroll.py" in c for c in calls)


def test_a_failing_grader_does_not_skip_the_bankroll_simulation(tmp_path):
    r, calls = _run_nightly(tmp_path, "auto_grade", job="futbol-auto-grade")
    assert r.returncode != 0
    assert any("simulate_bankroll.py" in c for c in calls)


def test_nfl_injury_recheck_job_applies_and_is_patched_by_deploy_sh():
    script = _script("futbol-nfl-injury-recheck")
    assert "scripts/recheck_nfl_injuries.py" in script and "--apply" in script
    deploy = open(os.path.join(ROOT, "ops", "deploy.sh")).read()
    assert 'patch_cronjob "futbol-nfl-injury-recheck" "nfl-injury-recheck"' in deploy
