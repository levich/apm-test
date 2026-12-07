"""Exercise update orchestration without touching Docker, systemd or real data."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
STUB = r'''
import json
import os
import sys
from pathlib import Path

name, *args = sys.argv
name = Path(name).name
log = Path(os.environ["UPDATE_TEST_LOG"])
event = [name, *args]
with log.open("a") as stream:
    stream.write(json.dumps(event) + "\n")
events = [json.loads(line) for line in log.read_text().splitlines()]
failure = json.loads(os.environ.get("UPDATE_TEST_FAIL", "[]"))
if failure and any(event[i:i + len(failure)] == failure for i in range(len(event))):
    raise SystemExit(42)
if name == "sudo":
    if args != ["-v"]:
        os.execvp(args[0], args)
elif name == "docker":
    if args[0] == "compose":
        if "ps" in args:
            print(args[-1] + "-container")
        elif args[-2:] == ["manager", "backup"]:
            print("/srv/apm/exports/old-version.apm")
        elif "--entrypoint" in args:
            assert "--no-build" not in args, "compose run has no --no-build option"
            # The backup must use the installed image instead of its mutable tag.
            overrides = [args[i + 1] for i, arg in enumerate(args) if arg == "-f"]
            assert 'image: "sha256:installed-manager"' in Path(overrides[-1]).read_text()
            assert "build: !reset null" in Path(overrides[-1]).read_text()
            if os.environ.get("UPDATE_TEST_TRIAL_RACE") and sum(
                "--entrypoint" in event for event in events
            ) == 2:
                raise SystemExit("Active safe apply")
    elif args[0] == "inspect":
        print("sha256:installed-" + args[-1].removesuffix("-container"))
elif name == "git":
    if args[0] == "status":
        print(os.environ.get("UPDATE_TEST_DIRTY", ""), end="")
    elif args[0] == "rev-parse":
        print("old-commit")
'''


@pytest.fixture
def updater(tmp_path):
    checkout = tmp_path / "checkout with spaces"
    scripts = checkout / "scripts"
    scripts.mkdir(parents=True)
    for name in ("update.sh", "update-existing.sh", "update-local.sh"):
        shutil.copyfile(SCRIPTS / name, scripts / name)
    binary_dir = tmp_path / "bin"
    binary_dir.mkdir()
    for name in ("docker", "systemctl", "sudo", "uv", "git"):
        executable = binary_dir / name
        executable.write_text(f"#!{sys.executable}\n{STUB}")
        executable.chmod(0o755)
    logfile = tmp_path / "events.jsonl"

    def run(script="update-existing.sh", *args, shell="sh", **overrides):
        env = {**os.environ, "PATH": f"{binary_dir}:{os.environ['PATH']}", "UPDATE_TEST_LOG": str(logfile)}
        env.update(overrides)
        result = subprocess.run(
            [shell, str(scripts / script), *args], cwd=tmp_path, env=env,
            capture_output=True, text=True, timeout=30,
        )
        events = [json.loads(line) for line in logfile.read_text().splitlines()] if logfile.exists() else []
        assert not (checkout / ".apm-update.lock").exists()
        for event in events:
            if event[:2] == ["docker", "compose"] and "run" in event:
                files = [event[i + 1] for i, value in enumerate(event) if value == "-f"]
                assert not Path(files[-1]).exists(), "Temporary image override must be cleaned up"
        return result, events

    return run


def index(events, *sequence):
    return next(
        i for i, event in enumerate(events)
        if any(event[j:j + len(sequence)] == list(sequence) for j in range(len(event)))
    )


@pytest.mark.parametrize("shell", ["sh", "bash"])
def test_existing_update_backup_precedes_every_version_change(updater, shell):
    result, events = updater("update-existing.sh", "--ref", "main", shell=shell)
    assert result.returncode == 0, result.stderr
    backup = index(events, "manager", "backup")
    assert index(events, "stop", "worker", "manager") < backup
    assert index(events, "systemctl", "stop", "apm-agent", "apm-safety-watchdog") < backup
    assert backup < index(events, "git", "fetch", "--no-tags", "origin", "main")
    assert backup < index(events, "git", "merge", "--ff-only", "FETCH_HEAD")
    assert backup < index(events, "build", "manager") < index(events, "uv", "sync")
    assert "--reinstall-package" in events[index(events, "uv", "sync")]
    assert index(events, "uv", "sync") < index(events, "systemctl", "start", "apm-agent", "apm-safety-watchdog")
    assert index(events, "systemctl", "start") < index(events, "up", "-d", "--no-build")
    assert any("/health/ready" in argument for event in events for argument in event)
    compose_events = [event for event in events if event[:2] == ["docker", "compose"]]
    assert all(event[2:6] == ["--env-file", ".env.existing", "-f", "compose.existing.yaml"] for event in compose_events)
    assert not any("angie" in event for event in events), "System Angie must stay running in B"
    assert any(event[:4] == ["docker", "image", "tag", "sha256:installed-manager"] for event in events)
    for event in compose_events:
        if "run" in event:
            assert {"--no-deps", "--pull", "never"} <= set(event)
            assert "--build" not in event


@pytest.mark.parametrize("shell", ["sh", "bash"])
@pytest.mark.parametrize("script", ["update.sh", "update-local.sh"])
def test_managed_and_local_keep_their_storage_profile(updater, script, shell):
    result, events = updater(script, shell=shell)
    assert result.returncode == 0, result.stderr
    assert index(events, "stop", "angie") < index(events, "manager", "backup")
    assert index(events, "manager", "backup") < index(events, "build", "manager") < index(events, "build", "angie")
    assert not any(event[0] in ("systemctl", "uv", "git") for event in events)
    assert any(event[:4] == ["docker", "image", "tag", "sha256:installed-angie"] for event in events)
    for event in events:
        if event[:2] == ["docker", "compose"]:
            assert ("compose.local.yaml" in event) == (script == "update-local.sh")
            assert "compose.existing.yaml" not in event
            assert "down" not in event


def test_extended_builds_base_before_extended_and_keeps_analytics(updater):
    result, events = updater(
        "update.sh", "--extended", "--analytics", "--angie-image", "licensed-or-local:version",
    )
    assert result.returncode == 0, result.stderr
    builds = [event for event in events if "build" in event]
    assert len(builds) == 3
    assert builds[0][-2:] == ["build", "manager"]
    assert builds[1][-4:] == ["build", "--build-arg", "ANGIE_IMAGE=licensed-or-local:version", "angie"]
    assert "compose.extended.yaml" not in builds[1]
    assert builds[2][-2:] == ["build", "angie"]
    assert "compose.extended.yaml" in builds[2]
    assert index(events, "stop", "goaccess") < index(events, "manager", "backup")
    assert "compose.analytics.yaml" in events[index(events, "up", "-d")]


@pytest.mark.parametrize("failure", [
    ["manager", "backup"], ["git", "fetch"], ["git", "merge"], ["build", "manager"], ["uv", "sync"],
])
def test_failure_never_starts_partially_updated_services(updater, failure):
    result, events = updater(
        "update-existing.sh", "--ref", "main", UPDATE_TEST_FAIL=json.dumps(failure),
    )
    assert result.returncode != 0
    assert "Обновление прервано" in result.stderr
    assert not any("up" in event or "start" in event for event in events)
    if failure == ["manager", "backup"]:
        assert not any("fetch" in event or "build" in event or "sync" in event for event in events)


def test_trial_started_during_preflight_keeps_watchdog_running(updater):
    result, events = updater(UPDATE_TEST_TRIAL_RACE="1")
    assert result.returncode != 0
    assert not any(event[:2] == ["systemctl", "stop"] for event in events)
    assert not any("backup" in event or "build" in event for event in events)


@pytest.mark.parametrize("failure", [["--entrypoint", "python"], ["systemctl", "cat"]])
def test_failed_preflight_leaves_running_services_alone(updater, failure):
    result, events = updater(UPDATE_TEST_FAIL=json.dumps(failure))
    assert result.returncode != 0
    assert not any("stop" in event or "build" in event for event in events)


def test_dirty_checkout_rejects_ref_before_stopping_anything(updater):
    result, events = updater("update-existing.sh", "--ref", "main", UPDATE_TEST_DIRTY=" M local-file\n")
    assert result.returncode != 0
    assert "чистый checkout" in result.stderr
    assert not any("stop" in event or "fetch" in event for event in events)


def test_failed_readiness_is_not_reported_as_success(updater):
    result, _ = updater(UPDATE_TEST_FAIL=json.dumps(["exec", "-T", "manager"]))
    assert result.returncode != 0
    assert "Обновление завершено" not in result.stdout


@pytest.mark.parametrize("args", [
    ("--variant", "z"), ("--variant", "b", "--extended"), ("--variant", "c", "--analytics"),
    ("--wait-timeout", "00"), ("--wait-timeout", "-1"), ("--ref",), ("--ref", "--invalid"),
])
def test_invalid_arguments_have_no_side_effects(updater, args):
    result, events = updater("update.sh", *args)
    assert result.returncode != 0
    assert not events


def test_local_wrapper_cannot_be_switched_to_production(updater):
    result, events = updater("update-local.sh", "--variant", "a")
    assert result.returncode != 0
    assert not events
