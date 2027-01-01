"""deploy/push.sh and deploy/pi-env-push.sh: arguments, and nothing reaches a Pi after a typo.
ssh and rsync are stand-ins on the PATH that only write down their arguments."""

import os
import subprocess
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parent.parent / "deploy"
# "cat" answers with the .env the Pi already has, so pi-env-push.sh finds nothing to write.
STUB = """#!/bin/sh
echo "$(basename "$0") $*" >> "$LOG"
case "$*" in *"cat "*.env*) echo "A=1" ;; esac
"""


def run(tmp_path, script, *args, **env):
    for name in ("ssh", "rsync"):
        stub = tmp_path / name
        stub.write_text(STUB)
        stub.chmod(0o755)
    log = tmp_path / "log"
    log.write_text("")
    source = tmp_path / "source.env"
    source.write_text("A=1\n")
    clean = {k: v for k, v in os.environ.items() if k not in ("ZIEL", "PFAD", "QUELLE")}
    result = subprocess.run(
        ["bash", str(DEPLOY / script), *args],
        env=clean
        | {
            "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
            "LOG": str(log),
            "QUELLE": str(source),
            "SPRACHKURS_ALT_OK": "1",
            "SPRACHKURS_QUELLE": str(tmp_path),
        }
        | env,
        capture_output=True,
        text=True,
        timeout=60,
        stdin=subprocess.DEVNULL,
    )
    return result, log.read_text()


def test_push_ziel_argument_wins_over_the_variable(tmp_path):
    result, calls = run(tmp_path, "push.sh", "--ziel", "other.invalid", ZIEL="wrong.invalid")
    assert result.returncode == 0, result.stderr
    assert "systemctl restart home-mcp" in calls
    assert all("other.invalid" in call for call in calls.splitlines() if call.startswith("rsync"))
    assert "wrong.invalid" not in calls and "raspi-agent.local" not in calls


def test_push_without_arguments_goes_to_raspi_agent(tmp_path):
    result, calls = run(tmp_path, "push.sh")
    assert result.returncode == 0, result.stderr
    assert "raspi-agent.local" in calls


@pytest.mark.parametrize("args", [("--zeil", "x"), ("--ziel",), ("--ziel", "--x"), ("x",)])
def test_push_wrong_arguments_stop_before_the_first_ssh(tmp_path, args):
    result, calls = run(tmp_path, "push.sh", *args)
    assert result.returncode == 2
    assert calls == ""


@pytest.mark.parametrize(
    "args, env, target",
    [
        ((), {}, "raspi-agent.local cat rundfunk/.env"),
        (("--ja",), {}, "raspi-agent.local cat rundfunk/.env"),
        (("--ziel", "pi.invalid:/tmp/x/.env", "--ja"), {}, "pi.invalid cat /tmp/x/.env"),
        ((), {"ZIEL": "pi.invalid:/tmp/x/.env"}, "pi.invalid cat /tmp/x/.env"),
    ],
)
def test_env_push_target(tmp_path, args, env, target):
    result, calls = run(tmp_path, "pi-env-push.sh", "rundfunk", *args, **env)
    assert result.returncode == 0, result.stderr
    assert target in calls
    assert "nichts geschrieben" in result.stdout


@pytest.mark.parametrize(
    "args",
    [
        (),
        ("rundfunk", "--jaa"),
        ("rundfunk", "--ziel"),
        ("rundfunk", "--ziel", "pi.invalid"),
        ("rundfunk", "--ziel", "--ja"),
    ],
)
def test_env_push_wrong_arguments_stop_before_the_first_ssh(tmp_path, args):
    result, calls = run(tmp_path, "pi-env-push.sh", *args)
    assert result.returncode == 2
    assert calls == ""


@pytest.mark.parametrize("target", ["pi.invalid", ":/tmp/x", "pi.invalid:"])
def test_env_push_rejects_a_bad_target_variable(tmp_path, target):
    result, calls = run(tmp_path, "pi-env-push.sh", "rundfunk", "--ja", ZIEL=target)
    assert result.returncode == 2
    assert calls == ""
