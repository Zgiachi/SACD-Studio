"""
Pytest fixtures bridging standalone test scripts (test_v120.py, test_v130.py, test_v140.py)
into standard pytest execution without altering direct script invocation.
"""

import shutil
from pathlib import Path

import pytest


def pytest_configure(config):
    config.addinivalue_line("filterwarnings", "ignore::pytest.PytestReturnNotNoneWarning")


@pytest.fixture
def tmp(tmp_path: Path) -> Path:
    return tmp_path


@pytest.fixture(scope="session")
def iso_path(tmp_path_factory) -> str:
    import test_v120

    base = tmp_path_factory.mktemp("v120_iso_session")
    return test_v120.test_3_gapless_crossfade_pregap_and_iso_authoring(base)


@pytest.fixture(scope="session")
def _hot_2048_iso_template(tmp_path_factory) -> str:
    import test_v120

    base = tmp_path_factory.mktemp("v120_hot_iso")
    return test_v120.test_5_true_peak_clip_guard_and_loudness(base)


@pytest.fixture
def src_2048_iso(tmp_path: Path, _hot_2048_iso_template: str) -> str:
    dst = tmp_path / "hot_src_2048.iso"
    shutil.copyfile(_hot_2048_iso_template, dst)
    return str(dst)


@pytest.fixture(scope="session")
def iso_2064_path(tmp_path_factory, _hot_2048_iso_template: str) -> str:
    import test_v120

    base = tmp_path_factory.mktemp("v120_2064_session")
    src_copy = base / "hot_for_2064.iso"
    shutil.copyfile(_hot_2048_iso_template, src_copy)
    return test_v120.test_7_inplace_editor_and_2064_converter(base, str(src_copy))
