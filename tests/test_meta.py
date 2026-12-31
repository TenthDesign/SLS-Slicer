"""Project metadata: one version number, license files present."""

import importlib.metadata
import pathlib
import re

import pytest

import xeroform

ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_version_has_one_source():
    assert importlib.metadata.version("xeroform") == xeroform.__version__


def test_license_files():
    assert "MIT License" in (ROOT / "LICENSE").read_text(encoding="utf-8")
    notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    assert "LGPL-3.0" in notices and "PySLM" in notices


def test_changelog_has_this_version():
    assert f"## {xeroform.__version__} " in (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")


def test_macos_release_uses_the_app_the_spec_builds():
    spec = (ROOT / "packaging" / "xeroform.spec").read_text(encoding="utf-8")
    app = re.search(r'BUNDLE\(.*?name="([^"]+\.app)"', spec, re.S).group(1)
    exe = re.search(r'EXE\(.*?name="([^"]+)"', spec, re.S).group(1)
    release = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert app == "Tenth Slicer.app"
    assert f'"dist/{app}/Contents/MacOS/{exe}" --smoke-test' in release
    assert f'dmgbuild -s packaging/dmg/settings.py -D app="dist/{app}"' in release
    for name in ("settings.py", "background.png", "background@2x.png"):
        assert (ROOT / "packaging" / "dmg" / name).is_file()
    assert f'--keepParent "dist/{app}"' in release
    assert "dist/XeroForm.app" not in release
    # the Mac installer unpacks the same app
    installer = (ROOT / "install" / "install-mac.sh").read_text(encoding="utf-8")
    assert f'"$tmp/unpacked/{app}"' in installer and "XeroForm.app" not in installer
    check = (ROOT / ".github" / "workflows" / "install-test.yml").read_text(encoding="utf-8")
    assert check.count(f"/{app}/Contents/MacOS/{exe}") == 2 and "XeroForm.app" not in check


def test_workflows_are_valid_yaml():
    yaml = pytest.importorskip("yaml")
    for path in (ROOT / ".github" / "workflows").glob("*.yml"):
        assert "jobs" in yaml.safe_load(path.read_text(encoding="utf-8")), path.name
