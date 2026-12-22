import os
import sys
from unittest.mock import MagicMock

import pytest


class FakeState:
    def __init__(self, initial):
        self._state = dict(initial)

    def get(self, key, default=None):
        return self._state.get(key, default)

    def update(self, values):
        self._state.update(values)


@pytest.fixture
def run_setup(mocker, tmp_path_factory):
    # the pages subclass these, so they must be real classes
    class Component:
        pass

    class HasGutterIcons:
        pass

    class ConfirmationPage:
        pass

    mocker.patch.dict(
        "sys.modules",
        {
            "pitop.common.state_manager": MagicMock(),
            "pitop.system.pitop": MagicMock(),
            "pt_miniscreen": MagicMock(),
            "pt_miniscreen.components": MagicMock(),
            "pt_miniscreen.components.confirmation_page": MagicMock(
                ConfirmationPage=ConfirmationPage
            ),
            "pt_miniscreen.components.mixins": MagicMock(HasGutterIcons=HasGutterIcons),
            "pt_miniscreen.components.progress_bar": MagicMock(),
            "pt_miniscreen.components.right_gutter": MagicMock(),
            "pt_miniscreen.core": MagicMock(),
            "pt_miniscreen.core.component": MagicMock(Component=Component),
            "pt_miniscreen.core.components": MagicMock(),
            "pt_miniscreen.core.utils": MagicMock(),
            "pt_miniscreen.utils": MagicMock(),
        },
    )
    for name in [m for m in sys.modules if m.startswith("pi_top_usb_setup.pages")]:
        sys.modules.pop(name)
    from pi_top_usb_setup.pages import run_setup as module

    mocker.patch.object(module, "resume_automatic_updates")
    mocker.patch.object(module, "restart_service_and_skip_user_confirmation_dialog")
    mocker.patch.object(module, "get_package_version", return_value="1.0")
    mocker.patch.object(module, "SystemUpdater")
    module.SystemUpdater.return_value.space_needed.return_value = 0
    mocker.patch.object(module, "drive_has_enough_free_space", return_value=True)
    mocker.patch.object(module, "get_linux_distro", return_value="bookworm")
    mocker.patch.object(
        module, "REBOOT_REQUIRED_FILE", str(tmp_path_factory.mktemp("run") / "reboot")
    )
    yield module
    for name in [m for m in sys.modules if m.startswith("pi_top_usb_setup.pages")]:
        sys.modules.pop(name)


@pytest.fixture
def page(run_setup, tmp_path):
    page = run_setup.RunSetupPage.__new__(run_setup.RunSetupPage)
    page.state = FakeState(
        {"run_state": run_setup.RunStates.INIT, "error": run_setup.AppErrors.NONE}
    )
    page.paused_automatic_updates = False
    page.update_requires_reboot = False
    page.unsupported_os = False
    page.on_complete = MagicMock()
    page.core_operations = MagicMock(requires_reboot=False)
    # a bundle that was already extracted on the USB drive
    page.extracted_fs = MagicMock(directory=str(tmp_path / "sda1"))
    page.mount_point_operations = MagicMock(usb_drive_is_present=False)
    page._should_run = lambda stage: stage == run_setup.ConfigFileKeys.INSTALL_UPDATE
    page._extract_file = MagicMock()
    page._wait_text = run_setup.TextWithDots("Please wait")
    page._other_update_text = run_setup.TextWithDots("Finishing another update")
    yield page


def message(page):
    return page.on_complete.call_args.args[0]["message"]


def test_resumes_automatic_updates_after_a_successful_update(run_setup, page):
    page.run_setup()

    run_setup.resume_automatic_updates.assert_called_once()
    assert message(page).startswith("Device setup is complete!")


def test_resumes_automatic_updates_after_a_failed_update(run_setup, page):
    run_setup.SystemUpdater.return_value.upgrade.side_effect = Exception("boom")

    page.run_setup()

    run_setup.resume_automatic_updates.assert_called_once()
    assert "E2" in message(page)


def test_resumes_after_a_later_stage_fails(run_setup, page):
    page._should_run = lambda stage: stage in (
        run_setup.ConfigFileKeys.INSTALL_UPDATE,
        run_setup.ConfigFileKeys.RUN_SCRIPTS,
    )
    page.core_operations.run_scripts.side_effect = Exception("boom")

    page.run_setup()

    run_setup.resume_automatic_updates.assert_called_once()
    assert "E7" in message(page)


def test_restarting_app_leaves_resuming_to_the_new_instance(run_setup, page):
    run_setup.get_package_version.side_effect = ["1.0", "2.0"]

    page.run_setup()

    run_setup.restart_service_and_skip_user_confirmation_dialog.assert_called_once()
    run_setup.resume_automatic_updates.assert_not_called()
    page.on_complete.assert_not_called()


def test_no_resume_when_the_bundle_has_no_repository(run_setup, page):
    run_setup.SystemUpdater.side_effect = run_setup.NotAnAptRepository("none")

    page.run_setup()

    run_setup.resume_automatic_updates.assert_not_called()
    assert message(page).startswith("Device setup is complete!")


def test_no_resume_when_updates_are_disabled(run_setup, page):
    page._should_run = lambda stage: False

    page.run_setup()

    run_setup.SystemUpdater.assert_not_called()
    run_setup.resume_automatic_updates.assert_not_called()


def test_waiting_for_another_update_is_shown(page):
    page.state.update({"waiting_for_other_update": True})
    assert page._text().startswith("Finishing another update")

    page.state.update({"waiting_for_other_update": False})
    assert page._text().startswith("Please wait")


def test_waiting_text_wins_over_the_remove_drive_hint(run_setup, page):
    page.mount_point_operations.usb_drive_is_present = True
    page.state.update(
        {
            "run_state": run_setup.RunStates.UPDATING_SYSTEM,
            "waiting_for_other_update": True,
        }
    )

    assert page._text().startswith("Finishing another update")


def test_on_waiting_updates_the_page_state(run_setup, page):
    seen = []

    def update():
        seen.append(page._text())
        run_setup.SystemUpdater.call_args.kwargs["on_waiting"](True)
        seen.append(page._text())

    run_setup.SystemUpdater.return_value.update.side_effect = update

    page.run_setup()

    assert seen[0].startswith("Please wait")
    assert seen[1].startswith("Finishing another update")


def test_restart_passes_the_directory_the_new_instance_can_use(run_setup, page):
    run_setup.get_package_version.side_effect = ["1.0", "2.0"]

    page.run_setup()

    run_setup.restart_service_and_skip_user_confirmation_dialog.assert_called_once_with(
        mount_point=page.extracted_fs.directory
    )
    page.core_operations.cleanup.assert_not_called()


@pytest.fixture
def extraction_dir(run_setup, page):
    from pi_top_usb_setup.file_structure import create_extraction_dir

    directory = create_extraction_dir()
    page.extracted_fs.directory = directory
    yield directory
    os.rmdir(directory)


def test_extracted_bundle_is_deleted_when_setup_ends(run_setup, page, extraction_dir):
    page.run_setup()

    page.core_operations.cleanup.assert_called_once()


def test_extracted_bundle_is_deleted_after_a_failure(run_setup, page, extraction_dir):
    run_setup.SystemUpdater.return_value.upgrade.side_effect = Exception("boom")

    page.run_setup()

    page.core_operations.cleanup.assert_called_once()
    assert "E2" in message(page)


def test_restart_keeps_the_extracted_bundle(run_setup, page, extraction_dir):
    run_setup.get_package_version.side_effect = ["1.0", "2.0"]

    page.run_setup()

    page.core_operations.cleanup.assert_not_called()


def test_bundle_on_the_usb_drive_is_never_deleted(run_setup, page):
    page.run_setup()

    page.core_operations.cleanup.assert_not_called()


def finish(page):
    return page.on_complete.call_args.args[0]


def test_kernel_update_asks_for_a_restart(run_setup, page):
    def upgrade():
        open(run_setup.REBOOT_REQUIRED_FILE, "w").close()

    run_setup.SystemUpdater.return_value.upgrade.side_effect = upgrade

    page.run_setup()

    assert finish(page) == {
        "message": "Device setup is complete! Remove the USB drive, then press any button to restart.",
        "requires_reboot": True,
    }


def test_no_restart_when_nothing_needs_it(run_setup, page):
    page.run_setup()

    assert finish(page) == {
        "message": "Device setup is complete! Remove the USB drive, then press any button to exit.",
        "requires_reboot": False,
    }


def test_failed_update_never_restarts(run_setup, page):
    open(run_setup.REBOOT_REQUIRED_FILE, "w").close()
    page.core_operations.requires_reboot = True
    run_setup.SystemUpdater.return_value.upgrade.side_effect = Exception("boom")

    page.run_setup()

    assert finish(page) == {
        "message": run_setup.UPDATE_ERROR_MESSAGE,
        "requires_reboot": False,
    }


def test_restart_still_offered_when_a_later_stage_fails(run_setup, page):
    page._should_run = lambda stage: stage in (
        run_setup.ConfigFileKeys.INSTALL_UPDATE,
        run_setup.ConfigFileKeys.RUN_SCRIPTS,
    )
    run_setup.SystemUpdater.return_value.upgrade.side_effect = lambda: open(
        run_setup.REBOOT_REQUIRED_FILE, "w"
    ).close()
    page.core_operations.run_scripts.side_effect = Exception("boom")

    page.run_setup()

    assert finish(page) == {
        "message": "A setup script failed (E7). Contact support. Press any button to restart.",
        "requires_reboot": True,
    }


def test_not_enough_space_for_the_upgrade_stops_before_it(run_setup, page):
    run_setup.SystemUpdater.return_value.space_needed.return_value = 900 * 10**6
    run_setup.drive_has_enough_free_space.return_value = False

    page.run_setup()

    run_setup.drive_has_enough_free_space.assert_called_once_with(
        drive="/", space=900 * 10**6 + run_setup.UPGRADE_SPACE_MARGIN
    )
    run_setup.SystemUpdater.return_value.upgrade.assert_not_called()
    assert message(page).startswith("SD card is too full (E1).")


def test_pi_top_os_3_gets_the_other_settings_then_is_told_to_reinstall(run_setup, page):
    run_setup.get_linux_distro.return_value = "bullseye"
    page._should_run = lambda stage: stage in (
        run_setup.ConfigFileKeys.INSTALL_UPDATE,
        run_setup.ConfigFileKeys.INSTALL_NETWORK,
    )

    page.run_setup()

    run_setup.SystemUpdater.return_value.update.assert_not_called()
    run_setup.SystemUpdater.return_value.upgrade.assert_not_called()
    run_setup.resume_automatic_updates.assert_not_called()
    page.core_operations.set_network.assert_called_once()
    assert finish(page) == {
        "message": run_setup.UNSUPPORTED_OS_MESSAGE,
        "requires_reboot": False,
    }


def test_pi_top_os_3_drive_with_nothing_for_it_just_applies_settings(run_setup, page):
    # e.g. Further's Wi-Fi download, which only carries pi-topOS 4 packages
    run_setup.get_linux_distro.return_value = "bullseye"
    run_setup.SystemUpdater.side_effect = run_setup.NotAnAptRepository("none")
    page._should_run = lambda stage: stage in (
        run_setup.ConfigFileKeys.INSTALL_UPDATE,
        run_setup.ConfigFileKeys.INSTALL_NETWORK,
    )

    page.run_setup()

    page.core_operations.set_network.assert_called_once()
    assert message(page).startswith("Device setup is complete!")


def test_every_error_has_a_message_with_its_code(run_setup):
    for error in run_setup.AppErrors:
        text = run_setup.finish_message(error, restart=False)
        if error == run_setup.AppErrors.NONE:
            assert text.startswith("Device setup is complete!")
        else:
            assert f"(E{error.value})" in text
