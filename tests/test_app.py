import configparser
import os
import sys
from unittest.mock import MagicMock

import pytest
from click.testing import CliRunner


class BaseApp:
    def __init__(self, *args, **kwargs):
        pass


class DeviceNotFoundError(Exception):
    pass


@pytest.fixture
def app_module(mocker):
    mocker.patch.dict(
        "sys.modules",
        {
            "pitop.system.pitop": MagicMock(),
            "pt_miniscreen.core": MagicMock(App=BaseApp),
            "pt_miniscreen.utils": MagicMock(),
            "pi_top_usb_setup.root": MagicMock(),
        },
    )
    sys.modules.pop("pi_top_usb_setup.app", None)
    from pi_top_usb_setup import app as module

    yield module
    sys.modules.pop("pi_top_usb_setup.app", None)


def test_app_raises_miniscreen_unavailable_when_the_miniscreen_cannot_open(
    app_module,
):
    app_module.Pitop.side_effect = DeviceNotFoundError("SPI device not found")

    with pytest.raises(app_module.MiniscreenUnavailable, match="SPI device not found"):
        app_module.UsbSetupApp()


def test_app_uses_the_miniscreen_when_it_opens(app_module):
    miniscreen = MagicMock()
    app_module.Pitop.return_value = MagicMock(miniscreen=miniscreen)

    assert app_module.UsbSetupApp().miniscreen is miniscreen


class MiniscreenUnavailable(Exception):
    pass


class Exited(Exception):
    pass


@pytest.fixture
def main_module(mocker, tmp_path):
    app = MagicMock(MiniscreenUnavailable=MiniscreenUnavailable)
    mocker.patch.dict(
        "sys.modules",
        {
            "click_logging": MagicMock(
                simple_verbosity_option=lambda logger: lambda f: f
            ),
            "pi_top_usb_setup.app": app,
            "pitop.common.command_runner": MagicMock(),
        },
    )
    sys.modules.pop("pi_top_usb_setup.__main__", None)
    from pi_top_usb_setup import __main__ as module

    mocker.patch.object(module.UsbSetupStructure, "resolve_directory", lambda p: p)
    mocker.patch.object(
        module.UsbSetupStructure, "is_valid_directory", return_value=True
    )
    mocker.patch.object(module, "pause")
    mocker.patch.object(module.os, "_exit", side_effect=Exited)
    yield module, str(tmp_path)
    sys.modules.pop("pi_top_usb_setup.__main__", None)


def test_main_exits_with_the_retry_code_when_the_miniscreen_cannot_open(main_module):
    module, folder = main_module
    module.UsbSetupApp.side_effect = MiniscreenUnavailable("SPI device not found")

    result = CliRunner().invoke(module.main, [folder, "--skip-dialog"])

    assert isinstance(result.exception, Exited)
    module.os._exit.assert_called_once_with(module.EXIT_RETRY)


def test_main_starts_the_app_when_the_miniscreen_opens(main_module):
    module, folder = main_module

    result = CliRunner().invoke(module.main, [folder])

    assert result.exception is None
    module.UsbSetupApp.return_value.start.assert_called_once()
    module.os._exit.assert_not_called()


def test_service_restarts_only_on_the_retry_code(main_module):
    module, _ = main_module
    unit = configparser.ConfigParser(interpolation=None, strict=False)
    unit.read(
        os.path.join(os.path.dirname(__file__), "..", "debian", "pt-usb-setup@.service")
    )

    assert unit["Service"]["Restart"] == "no"
    assert unit["Service"]["RestartForceExitStatus"] == str(module.EXIT_RETRY)
    assert int(unit["Unit"]["StartLimitBurst"]) > 1
