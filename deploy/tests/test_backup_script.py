# Tests for deploy/online/backup.sh (spec 15b, R7 and R8): the settings, the file names,
# and which files are deleted. Small stand-ins take the place of pg_dump and pg_restore;
# the real programs are used by deploy/online_check.py.
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "online" / "backup.sh"

# The script runs in a Linux container. A Mac's date and head have other options.
pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="needs Linux's date and head")

# The last argument of the script's pg_dump call is --file=<path>.
GOOD_DUMP = 'for last; do :; done\necho data > "${last#--file=}"\n'
FAILING_DUMP = GOOD_DUMP + "exit 1\n"


def name_of(hours_ago: float) -> str:
    when = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
    return when.strftime("finsight_app-%Y%m%d-%H%M%S.dump")


class Backups:
    def __init__(self, folder: Path) -> None:
        self.folder = folder / "backups"
        self.programs = folder / "programs"
        self.folder.mkdir()
        self.programs.mkdir()
        self.settings = {}
        self.write_program("pg_dump", GOOD_DUMP)
        self.write_program("pg_restore", "exit 0\n")

    def write_program(self, name: str, text: str) -> None:
        path = self.programs / name
        path.write_text("#!/bin/sh\n" + text)
        path.chmod(0o755)

    def add(self, name: str) -> str:
        (self.folder / name).write_text("old data")
        return name

    def names(self) -> list[str]:
        return sorted(path.name for path in self.folder.iterdir())

    def environment(self) -> dict[str, str]:
        path = f"{self.programs}:{os.environ['PATH']}"
        return {"PATH": path, "BACKUP_INSIDE_FOLDER": str(self.folder), **self.settings}

    def healthy(self) -> subprocess.CompletedProcess:
        command = ["sh", str(SCRIPT), "healthy"]
        return subprocess.run(
            command, env=self.environment(), capture_output=True, text=True, timeout=10
        )

    # Runs the script until it has settled (it then waits), stops it, and gives its output.
    def run_for_a_moment(self) -> str:
        process = subprocess.Popen(
            ["sh", str(SCRIPT)], env=self.environment(), text=True, start_new_session=True,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        time.sleep(1.5)
        assert process.poll() is None, "the script ended by itself"
        os.killpg(process.pid, 15)
        output = process.communicate(timeout=10)[0]
        assert process.returncode == 0, "it must stop at once and without an error"
        return output


@pytest.fixture
def backups(tmp_path) -> Backups:
    return Backups(tmp_path)


def test_the_first_backup_is_made_at_once_for_its_owner_only(backups):
    output = backups.run_for_a_moment()
    names = backups.names()
    assert len(names) == 1, output
    assert names[0] in (name_of(0), name_of(1 / 3600), name_of(2 / 3600), name_of(3 / 3600))
    assert (backups.folder / names[0]).stat().st_mode & 0o777 == 0o600
    assert f"saved {names[0]}" in output


def test_a_restart_adds_none_while_the_newest_is_new_enough(backups):
    kept = backups.add(name_of(23))
    backups.run_for_a_moment()
    assert backups.names() == [kept]


def test_a_new_one_is_made_when_the_newest_is_old_enough(backups):
    old = backups.add(name_of(25))
    backups.run_for_a_moment()
    assert len(backups.names()) == 2
    assert old in backups.names()


def test_only_the_oldest_backups_are_deleted_and_no_other_file(backups):
    backups.settings["BACKUP_KEEP"] = "2"
    oldest = backups.add(name_of(75))
    older = backups.add(name_of(50))
    newest = backups.add(name_of(25))
    others = [
        backups.add("notes.txt"),
        backups.add("finsight_app-20200101-000000.dump.copy"),
        backups.add("my-finsight_app-20200101-000000.dump"),
    ]
    backups.run_for_a_moment()
    left = backups.names()
    assert oldest not in left and older not in left
    assert newest in left
    assert set(others) <= set(left)
    assert len(left) == 5


# A server whose clock was once wrong: that file must not stop the backups, and must not
# push out the good ones.
def test_a_name_from_the_future_is_ignored(backups):
    backups.settings["BACKUP_KEEP"] = "1"
    future = backups.add(name_of(-1000))
    output = backups.run_for_a_moment()
    assert len(backups.names()) == 2, output
    assert future in backups.names()
    assert output.count("saved") == 1
    assert backups.healthy().returncode == 0


@pytest.mark.parametrize("broken", ["pg_dump", "pg_restore"])
def test_a_failed_backup_keeps_the_old_ones_and_gets_no_name(backups, broken):
    backups.settings["BACKUP_KEEP"] = "1"
    kept = [backups.add(name_of(50)), backups.add(name_of(30))]
    backups.write_program(broken, FAILING_DUMP if broken == "pg_dump" else "exit 1\n")
    output = backups.run_for_a_moment()
    assert output.count("FAILED") == 1, output
    assert backups.names() == sorted(kept + ["unfinished.part"])
    assert backups.healthy().returncode == 1


@pytest.mark.parametrize("hours, code", [(None, 1), (1, 0), (24.9, 0), (25.1, 1)])
def test_healthy_means_the_newest_is_new_enough(backups, hours, code):
    if hours is not None:
        backups.add(name_of(hours))
    assert backups.healthy().returncode == code


@pytest.mark.parametrize("name, most", [("BACKUP_EVERY_HOURS", 168), ("BACKUP_KEEP", 365)])
@pytest.mark.parametrize("value", ["0", "-1", "1.5", "daily", "007", "too many", "99999999999999999999"])
def test_a_wrong_setting_stops_the_start(backups, name, most, value):
    backups.settings[name] = value
    result = backups.healthy()
    assert result.returncode == 1
    assert f"{name} must be a whole number from 1 to {most}" in result.stderr


@pytest.mark.parametrize("name, most", [("BACKUP_EVERY_HOURS", 168), ("BACKUP_KEEP", 365)])
def test_the_largest_setting_is_accepted_and_one_more_is_not(backups, name, most):
    backups.add(name_of(1))
    backups.settings[name] = str(most)
    assert backups.healthy().returncode == 0
    backups.settings[name] = str(most + 1)
    assert "must be a whole number" in backups.healthy().stderr
