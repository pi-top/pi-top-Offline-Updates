import os
from pathlib import Path
from tempfile import gettempdir

import pytest


@pytest.fixture
def file_structure():
    from pi_top_usb_setup import file_structure as module

    yield module


@pytest.fixture
def extracted(tmp_path):
    """A bundle extracted into tmp_path, as UsbSetupStructure expects it"""
    setup_folder = tmp_path / "pi-top-usb-setup"
    setup_folder.mkdir()
    (setup_folder / "pi-top_config.json").write_text("{}")
    yield tmp_path


def test_extraction_dir_is_recognised(file_structure):
    directory = file_structure.create_extraction_dir()
    try:
        assert Path(directory).parent == Path(gettempdir())
        assert file_structure.is_extraction_dir(directory)
    finally:
        os.rmdir(directory)


@pytest.mark.parametrize(
    "directory",
    [
        # USB drives are mounted in the temp dir by the udev handler
        os.path.join(gettempdir(), "sda1"),
        # extraction dirs of older versions
        os.path.join(gettempdir(), "tmpab12cd34"),
        os.path.join(gettempdir(), "pt-usb-setup-x", "nested"),
        "/media/pi/pt-usb-setup-drive",
        gettempdir(),
    ],
)
def test_other_directories_are_never_extraction_dirs(file_structure, directory):
    assert not file_structure.is_extraction_dir(directory)


def test_resolve_directory_keeps_a_valid_directory(file_structure, extracted):
    assert file_structure.UsbSetupStructure.resolve_directory(str(extracted)) == str(
        extracted
    )


def test_resolve_directory_accepts_the_setup_folder_older_versions_pass(
    file_structure, extracted
):
    setup_folder = str(extracted / "pi-top-usb-setup")

    assert not file_structure.UsbSetupStructure.is_valid_directory(setup_folder)
    assert file_structure.UsbSetupStructure.resolve_directory(setup_folder) == str(
        extracted
    )


def test_resolve_directory_leaves_unrelated_paths_alone(file_structure, tmp_path):
    other = tmp_path / "pi-top-usb-setup"
    other.mkdir()

    assert file_structure.UsbSetupStructure.resolve_directory(str(other)) == str(other)
    assert file_structure.UsbSetupStructure.resolve_directory(str(tmp_path)) == str(
        tmp_path
    )


def test_resolve_directory_only_steps_up_from_the_setup_folder(
    file_structure, extracted
):
    other = extracted / "files"
    other.mkdir()

    assert file_structure.UsbSetupStructure.resolve_directory(str(other)) == str(other)
