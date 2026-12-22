import subprocess
import sys
from unittest.mock import MagicMock, call

import pytest

HOLD_LOCK = (
    "import fcntl, sys, time\n"
    "f = open(sys.argv[1], 'a')\n"
    "fcntl.lockf(f, fcntl.LOCK_EX)\n"
    "print('locked', flush=True)\n"
    "time.sleep(60)\n"
)


@pytest.fixture
def system_updater():
    from pi_top_usb_setup import system_updater as module

    yield module


@pytest.fixture
def lock_file(tmp_path, mocker, system_updater):
    path = tmp_path / "lock-frontend"
    path.touch()
    mocker.patch.object(
        system_updater, "APT_LOCKS", (str(tmp_path / "missing"), str(path))
    )
    yield path


@pytest.fixture(autouse=True)
def no_service_calls(system_updater, mocker):
    mocker.patch.object(system_updater, "systemctl")
    mocker.patch.object(system_updater, "run_command", return_value="inactive\n")


@pytest.fixture
def held_lock(lock_file):
    # fcntl locks are per process, so the lock has to be held by another one
    holder = subprocess.Popen(
        [sys.executable, "-c", HOLD_LOCK, str(lock_file)],
        stdout=subprocess.PIPE,
        text=True,
    )
    assert holder.stdout.readline().strip() == "locked"
    yield holder
    holder.kill()
    holder.wait()


def test_apt_is_not_locked_when_no_one_holds_the_locks(system_updater, lock_file):
    assert system_updater.apt_is_locked() is False


def test_apt_is_locked_when_another_process_holds_a_lock(system_updater, held_lock):
    assert system_updater.apt_is_locked() is True


def test_make_way_for_update_returns_at_once_without_reporting_when_free(
    system_updater, lock_file
):
    on_waiting = MagicMock()

    system_updater.make_way_for_update(on_waiting=on_waiting)

    on_waiting.assert_not_called()


def test_make_way_for_update_reports_waiting_until_the_other_update_ends(
    system_updater, held_lock, mocker
):
    on_waiting = MagicMock()
    mocker.patch.object(
        system_updater.time,
        "sleep",
        side_effect=lambda _: (held_lock.kill(), held_lock.wait()),
    )

    system_updater.make_way_for_update(on_waiting=on_waiting)

    assert on_waiting.call_args_list == [call(True), call(False)]


def test_make_way_for_update_stops_unattended_upgrade_again_while_waiting(
    system_updater, held_lock, mocker
):
    sleeps = []

    def sleep(_):
        sleeps.append(1)
        if len(sleeps) == 3:
            held_lock.kill()
            held_lock.wait()

    mocker.patch.object(system_updater.time, "sleep", side_effect=sleep)

    system_updater.make_way_for_update()

    pkill = call(
        "pkill --signal SIGTERM -f /usr/bin/unattended-upgrade", timeout=5, check=False
    )
    # once when pausing, then after every wait
    pkills = [c for c in system_updater.run_command.call_args_list if c == pkill]
    assert len(pkills) == 4


def test_make_way_for_update_waits_while_apt_daily_upgrade_runs(
    system_updater, lock_file, mocker
):
    states = iter(["activating\n", "deactivating\n", "inactive\n"])
    system_updater.run_command.side_effect = lambda cmd, **_: (
        next(states) if "is-active" in cmd else ""
    )
    mocker.patch.object(system_updater.time, "sleep")
    on_waiting = MagicMock()

    system_updater.make_way_for_update(on_waiting=on_waiting)

    # busy while activating and deactivating, done once inactive
    assert on_waiting.call_args_list == [call(True), call(False)]
    assert system_updater.time.sleep.call_count == 1
    assert next(states, None) is None


def test_make_way_for_update_gives_up_after_the_timeout(
    system_updater, held_lock, mocker
):
    mocker.patch.object(system_updater.time, "sleep")
    on_waiting = MagicMock()

    with pytest.raises(Exception, match="still running"):
        system_updater.make_way_for_update(on_waiting=on_waiting, timeout=-1)

    assert on_waiting.call_args_list == [call(True), call(False)]


def test_pause_stops_automatic_updates_and_signals_unattended_upgrade(
    system_updater, mocker
):
    systemctl = system_updater.systemctl
    run_command = system_updater.run_command

    system_updater.pause_automatic_updates()

    assert systemctl.call_args_list == [
        call("stop", "pt-unattended-upgrades"),
        call("stop", "apt-daily"),
    ]
    run_command.assert_called_once_with(
        "pkill --signal SIGTERM -f /usr/bin/unattended-upgrade",
        timeout=5,
        check=False,
    )


@pytest.mark.parametrize(
    "state, started", [("enabled", True), ("disabled", False), (None, False)]
)
def test_resume_only_starts_automatic_updates_if_enabled(
    system_updater, mocker, state, started
):
    systemctl = mocker.patch.object(system_updater, "systemctl", return_value=state)

    system_updater.resume_automatic_updates()

    assert (call("start", "pt-unattended-upgrades") in systemctl.call_args_list) is (
        started
    )


@pytest.fixture
def updater(system_updater, tmp_path, mocker):
    (tmp_path / "Packages").touch()
    mocker.patch.object(system_updater, "make_way_for_update")
    process = mocker.patch.object(system_updater, "Process")
    process.return_value.run.return_value = 0
    yield system_updater.SystemUpdater(apt_repository=str(tmp_path)), process


def commands(process):
    return [c.args[0] for c in process.call_args_list]


def test_update_makes_way_and_repairs_dpkg_before_apt(system_updater, updater):
    instance, process = updater

    instance.update()

    system_updater.make_way_for_update.assert_called()
    assert commands(process)[0] == "dpkg --configure -a --force-confdef --force-confold"
    assert commands(process)[1].startswith("apt-get update ")
    assert commands(process)[2].startswith("apt-get install -f -y --no-remove ")
    assert 'Dir::Etc::sourceparts="-"' in commands(process)[2]


@pytest.mark.parametrize(
    "method, args", [("update", ()), ("upgrade_package", ("x",)), ("upgrade", ())]
)
def test_apt_commands_wait_for_the_lock_and_keep_old_conffiles(
    system_updater, updater, method, args
):
    instance, process = updater

    getattr(instance, method)(*args)

    apt_cmd = commands(process)[-1]
    # every apt command makes way first; update() also does before dpkg
    expected = 3 if method == "update" else 1
    assert system_updater.make_way_for_update.call_count == expected
    assert "-o DPkg::Lock::Timeout=600" in apt_cmd
    assert '-o Dpkg::Options::="--force-confold"' in apt_cmd
    assert '-o Dpkg::Options::="--force-confdef"' in apt_cmd
    assert 'Dir::Etc::sourceparts="-"' in apt_cmd


def test_update_carries_on_when_dpkg_configure_fails(system_updater, updater):
    instance, process = updater
    process.return_value.run.side_effect = [1, 0, 0]

    instance.update()

    assert commands(process)[1].startswith("apt-get update ")
    assert commands(process)[2].startswith("apt-get install -f -y ")


def test_failed_command_raises(updater):
    instance, process = updater
    process.return_value.run.return_value = 100

    with pytest.raises(Exception, match="exited with code '100'"):
        instance.upgrade()


@pytest.mark.parametrize(
    "line, expected",
    [
        (
            "After this operation, 1567 MB of additional disk space will be used.",
            1567 * 10**6,
        ),
        ("After this operation, 12.5 kB of additional disk space will be used.", 12500),
        (
            "After this operation, 1,234 kB of additional disk space will be used.",
            1234000,
        ),
        (
            "After this operation, 2.1 GB of additional disk space will be used.",
            2.1 * 10**9,
        ),
        ("After this operation, 512 B of additional disk space will be used.", 512),
        ("After this operation, 210 MB disk space will be freed.", 0),
        ("0 upgraded, 0 newly installed, 0 to remove and 0 not upgraded.", 0),
    ],
)
def test_parse_space_needed(system_updater, line, expected):
    output = (
        f"Reading package lists...\n{line}\nDo you want to continue? [Y/n] N\nAbort.\n"
    )
    assert system_updater.parse_space_needed(output) == int(expected)


def test_space_needed_reads_all_of_apts_answer(system_updater, updater, mocker):
    instance, process = updater
    run = mocker.patch.object(system_updater.subprocess, "run")
    run.return_value.stdout = (
        "After this operation, 300 MB of additional disk space will be used.\n"
        "Do you want to continue? [Y/n] N\nAbort.\n"
    )
    run.return_value.returncode = 1

    assert instance.space_needed() == 300 * 10**6
    system_updater.make_way_for_update.assert_called_once()
    argv = run.call_args.args[0]
    assert argv[:3] == ["apt-get", "dist-upgrade", "--assume-no"]
    assert "Dir::Etc::sourceparts=-" in argv
    assert "Dpkg::Options::=--force-confold" in argv
    assert run.call_args.kwargs["env"]["LC_ALL"] == "C"
    process.assert_not_called()
