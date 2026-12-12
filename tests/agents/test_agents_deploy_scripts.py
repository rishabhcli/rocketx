"""The deploy scripts keep the runbook's invariants (research/06 §9 Option A; research/10 §7)."""
import pathlib
import subprocess

ROOT = pathlib.Path(__file__).resolve().parents[2]
PROVISION = (ROOT / "deploy" / "provision.sh").read_text()
REDEPLOY = (ROOT / "deploy" / "redeploy.sh").read_text()


def test_scripts_parse():
    for name in ("provision.sh", "redeploy.sh", "exec.sh"):
        subprocess.run(["bash", "-n", str(ROOT / "deploy" / name)], check=True)


def test_redeploy_invariants():
    for flag in ("--revisions-mode single", "--min-replicas 1 --max-replicas 1", "--cpu 1.0 --memory 2.0Gi",
                 "--ingress external --target-port 8080", "DISPATCH_ENABLED=0", "--platform linux/amd64",
                 "prompt_release --sync-from-repo --activate-pinned", "secretref:spacerace-token", "secretref:db-url"):
        assert flag in REDEPLOY, flag
    assert "DISPATCH_ENABLED=1" not in REDEPLOY  # the CP3 handover flips it by hand, never a redeploy
    assert "traffic" not in REDEPLOY


def test_provision_matches_option_a():
    for flag in ("--tier Burstable --sku-name Standard_B1ms", "--storage-size 32 --version 16", "--sku Basic",
                 "--public-access 0.0.0.0", "chmod 600"):
        assert flag in PROVISION, flag


def test_no_secret_is_echoed_or_traced():
    for script in (PROVISION, REDEPLOY):
        assert "set -x" not in script
        for line in script.splitlines():
            if line.strip().startswith(("echo", "printf", "step")):
                for secret in ("PG_PASS", "DB_URL", "TOKEN", "API_KEY"):
                    assert f"${secret}" not in line and "${" + secret not in line, line


def test_exec_wrapper_gives_a_tty_and_the_app_path():
    ex = (ROOT / "deploy" / "exec.sh").read_text()
    assert "env PYTHONPATH=/app" in ex and "script -q" in ex
    assert 'exec.sh" python -m tools.prompt_release --sync-from-repo --activate-pinned' in REDEPLOY


def test_image_carries_the_catalog_the_twin_reads():
    # simulator-specs/ is gitignored and .dockerignored, but ground_segment/twin/api.py looks spaceports up in
    # simulator-specs/catalog.json (cwd /app); without it G1/G2, the CAL-n replay and twin_run all fail on Azure
    from ground_segment.twin.api import CATALOG_CANDIDATES
    assert f"/app/{CATALOG_CANDIDATES[0]}" in REDEPLOY
    assert "/v1/catalog" in REDEPLOY and "earth_spaceports" in REDEPLOY  # fetched, and checked before the push
    assert REDEPLOY.index("/v1/catalog") < REDEPLOY.index("docker push")
