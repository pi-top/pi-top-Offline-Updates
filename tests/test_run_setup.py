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
def run_setup(mocker):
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
    yield module
    for name in [m for m in sys.modules if m.startswith("pi_top_usb_setup.pages")]:
        sys.modules.pop(name)


@pytest.fixture
def page(run_setup):
    page = run_setup.RunSetupPage.__new__(run_setup.RunSetupPage)
    page.state = FakeState(
        {"run_state": run_setup.RunStates.INIT, "error": run_setup.AppErrors.NONE}
    )
    page.paused_automatic_updates = False
    page.on_complete = MagicMock()
    page.core_operations = MagicMock(requires_reboot=False)
    page.extracted_fs = MagicMock()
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
