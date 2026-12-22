import fcntl
import logging
import os
import re
import subprocess
import time
from pathlib import Path
from shlex import split
from typing import Callable, Optional

from pitop.common.command_runner import run_command

from pi_top_usb_setup.exceptions import NotAnAptRepository
from pi_top_usb_setup.utils import Process, systemctl

logger = logging.getLogger(__name__)


AUTOMATIC_UPDATES_SERVICE = "pt-unattended-upgrades"
APT_LOCKS = (
    "/var/lib/dpkg/lock-frontend",
    "/var/lib/dpkg/lock",
    "/var/lib/apt/lists/lock",
    "/var/cache/apt/archives/lock",
)
# An install pass in progress can't be interrupted safely, so wait it out
WAIT_FOR_APT_TIMEOUT = 7200
WAIT_FOR_APT_INTERVAL = 5
# Old pt-os-update-monitor versions don't set these, and there's no one
# to answer a conffile prompt
DPKG_OPTIONS = "--force-confdef --force-confold"
APT_OPTIONS = (
    "-o DPkg::Lock::Timeout=600"
    ' -o Dpkg::Options::="--force-confdef"'
    ' -o Dpkg::Options::="--force-confold"'
)
# apt's own estimate, printed before it asks to continue
SPACE_ESTIMATE = re.compile(
    r"After this operation, ([\d.,]+) ?([kMGT]?)B "
    r"(of additional disk space will be used|disk space will be freed)"
)
SIZE_UNITS = {"": 1, "k": 10**3, "M": 10**6, "G": 10**9, "T": 10**12}


def parse_space_needed(apt_output: str) -> int:
    match = SPACE_ESTIMATE.search(apt_output)
    if not match or match.group(3) == "disk space will be freed":
        return 0
    size = float(match.group(1).replace(",", ""))
    return int(size * SIZE_UNITS[match.group(2)])


def apt_is_locked() -> bool:
    for lock in APT_LOCKS:
        if not os.path.exists(lock):
            continue
        fd = os.open(lock, os.O_RDWR)
        try:
            fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.lockf(fd, fcntl.LOCK_UN)
        except OSError:
            return True
        finally:
            os.close(fd)
    return False


def stop_unattended_upgrade() -> None:
    """unattended-upgrade exits on SIGTERM once its current install pass is done."""
    try:
        run_command(
            "pkill --signal SIGTERM -f /usr/bin/unattended-upgrade",
            timeout=5,
            check=False,
        )
    except Exception as e:
        logger.error(f"Error stopping unattended-upgrade: {e}")


def automatic_update_is_running() -> bool:
    # it also runs short apt jobs that unattended-upgrade's SIGTERM doesn't stop
    try:
        state = run_command(
            "systemctl is-active apt-daily-upgrade.service", timeout=5, check=False
        )
    except Exception as e:
        logger.error(f"Error checking apt-daily-upgrade: {e}")
        return False
    return state.strip() in ("active", "activating", "deactivating")


def apt_is_busy() -> bool:
    return apt_is_locked() or automatic_update_is_running()


def pause_automatic_updates() -> None:
    logger.info("Pausing automatic updates...")
    systemctl("stop", AUTOMATIC_UPDATES_SERVICE)
    # only downloads, safe to stop at any point
    systemctl("stop", "apt-daily")
    stop_unattended_upgrade()


def resume_automatic_updates() -> None:
    if systemctl("is-enabled", AUTOMATIC_UPDATES_SERVICE) == "enabled":
        logger.info("Resuming automatic updates...")
        systemctl("start", AUTOMATIC_UPDATES_SERVICE)


def make_way_for_update(
    on_waiting: Optional[Callable[[bool], None]] = None,
    timeout: int = WAIT_FOR_APT_TIMEOUT,
) -> None:
    """Pauses automatic updates and waits until apt is free."""
    pause_automatic_updates()
    if not apt_is_busy():
        return

    logger.info("Waiting for another update to finish...")
    if callable(on_waiting):
        on_waiting(True)
    try:
        deadline = time.monotonic() + timeout
        while apt_is_busy():
            if time.monotonic() > deadline:
                raise Exception(f"Another update was still running after {timeout}s")
            time.sleep(WAIT_FOR_APT_INTERVAL)
            # an already started apt-daily-upgrade can launch it after the pause
            stop_unattended_upgrade()
        logger.info("Other update finished")
    finally:
        if callable(on_waiting):
            on_waiting(False)


class CustomAptSource:
    def __init__(self, path_to_repo: Optional[str]) -> None:
        self.path = path_to_repo
        self.source = "/tmp/offline-apt-source.list"
        self.source_path = Path(self.source)
        self.source_path.unlink(missing_ok=True)

    def __enter__(self):
        if not self.path:
            return None

        logger.info(f"Creating offline apt source in {self.source}")
        with open(self.source, "w") as file:
            file.write(f"deb [trusted=yes] file:{self.path} ./")
        return self.source

    def __exit__(self, exc_type, exc_value, exc_traceback):
        self.source_path.unlink(missing_ok=True)


class SystemUpdater:
    def __init__(
        self,
        apt_repository: Optional[str] = None,
        on_progress: Optional[Callable] = None,
        on_error: Optional[Callable] = None,
        on_waiting: Optional[Callable[[bool], None]] = None,
    ) -> None:
        self.apt_repository = apt_repository
        if (
            self.apt_repository
            and not Path(self.apt_repository).joinpath("Packages").exists()
        ):
            raise NotAnAptRepository(
                f"Couldn't find a repository in {self.apt_repository}"
            )
        self.on_progress = on_progress
        self.on_error = on_error
        self.on_waiting = on_waiting

    def _message_handler(self, message):
        # Handle APT messages to provide relevant information to user
        # https://github.com/Debian/apt/blob/main/doc/progress-reporting.md#pmstatus

        logger.info(f"{message}")

        type, *other = message.split(":")
        if type == "pmstatus" or type == "error":
            pkg_name, total_percentage, description = other
            if callable(self.on_progress):
                self.on_progress(float(total_percentage))
            if callable(self.on_error) and type == "error":
                self.on_error(description)
        else:
            logger.debug(f"Unsupported APT message type: {type}")

    def _run(self, cmd: str) -> None:
        env = os.environ.copy()
        env["DEBIAN_FRONTEND"] = "noninteractive"
        exit_code = Process(
            cmd,
            timeout=3600,
            stderr_callback=self.on_error,
            stdout_callback=self._message_handler,
        ).run(environment=env)
        if exit_code != 0:
            raise Exception(f"Command '{cmd}' exited with code '{exit_code}'")

    @staticmethod
    def _apt_command(cmd: str, apt_source: Optional[str]) -> str:
        cmd += f" {APT_OPTIONS}"
        if apt_source:
            cmd += f' -o Dir::Etc::sourcelist="{apt_source}" -o Dir::Etc::sourceparts="-" -o APT::Get::List-Cleanup="0"'
        return cmd

    def _run_cmd(self, cmd: str) -> None:
        # automatic updates restart between passes, so check before every command
        make_way_for_update(on_waiting=self.on_waiting)

        with CustomAptSource(self.apt_repository) as apt_source:
            # Send status reports to stdout
            self._run(self._apt_command(cmd, apt_source) + " -o APT::Status-Fd=1")

    def update(self) -> None:
        make_way_for_update(on_waiting=self.on_waiting)
        # finish anything an interrupted install left half-configured; a failure
        # here may be what the update fixes, so carry on and let apt decide
        try:
            self._run(f"dpkg --configure -a {DPKG_OPTIONS}")
        except Exception as e:
            logger.warning(f"{e}; continuing with the update")
        self._run_cmd("apt-get update")
        # reinstalls a package an interrupted install left half-unpacked, from the drive;
        # never by removing packages the drive can't put back
        self._run_cmd("apt-get install -f -y --no-remove")

    def upgrade_package(self, package_name) -> None:
        self._run_cmd(f"apt-get install -y {package_name}")

    def upgrade(self) -> None:
        self._run_cmd("apt-get dist-upgrade -y")

    def space_needed(self) -> int:
        """Bytes the upgrade adds to the disk."""
        make_way_for_update(on_waiting=self.on_waiting)
        with CustomAptSource(self.apt_repository) as apt_source:
            cmd = self._apt_command("apt-get dist-upgrade --assume-no", apt_source)
            # Process returns before its output is read, so read it here;
            # this exits 1 when it answers no
            result = subprocess.run(
                split(cmd),
                capture_output=True,
                text=True,
                timeout=600,
                env={**os.environ, "DEBIAN_FRONTEND": "noninteractive", "LC_ALL": "C"},
            )
        logger.info(f"{cmd}: {result.stdout}")
        return parse_space_needed(result.stdout)
