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


def _check_tool():
    import importlib.util

    spec = importlib.util.spec_from_file_location("check_mac_min_os", ROOT / "tools" / "check_mac_min_os.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _macho(major: int, minor: int) -> bytes:
    """A 64-bit Mach-O header with one LC_BUILD_VERSION command."""
    import struct

    cmd = struct.pack("<IIIIII", 0x32, 24, 1, (major << 16) | (minor << 8), 0, 0)
    return struct.pack("<IIIIIIII", 0xFEEDFACF, 0x0100000C, 0, 6, 1, len(cmd), 0, 0) + cmd


def _fake_app(tmp_path, claimed: str, parts: dict) -> str:
    import plistlib

    contents = tmp_path / "Test.app" / "Contents"
    (contents / "Frameworks").mkdir(parents=True)
    with open(contents / "Info.plist", "wb") as f:
        plistlib.dump({"LSMinimumSystemVersion": claimed}, f)
    for rel, data in parts.items():
        (contents / rel).parent.mkdir(parents=True, exist_ok=True)
        (contents / rel).write_bytes(data)
    return str(tmp_path / "Test.app")


def test_mac_check_catches_an_app_that_claims_too_old_a_macos(tmp_path):
    tool = _check_tool()
    app = _fake_app(
        tmp_path,
        "11.0",
        {
            "MacOS/XeroForm": _macho(11, 0),
            "Frameworks/pyclipr/pyclipr.so": _macho(15, 0),
            "Frameworks/shiboken6/Shiboken.abi3.so": _macho(26, 0),  # stamped too new upstream
            "Resources/notes.txt": b"not a binary",
        },
    )
    assert tool.required_macos(app)[:2] == ((15, 0), "Frameworks/pyclipr/pyclipr.so")
    assert tool.main(["check", app]) == 1
    ok = _fake_app(tmp_path / "ok", "15.0", {"Frameworks/pyclipr/pyclipr.so": _macho(15, 0)})
    assert tool.main(["check", ok]) == 0


def test_mac_release_checks_the_macos_the_app_claims():
    spec = (ROOT / "packaging" / "xeroform.spec").read_text(encoding="utf-8")
    assert re.search(r'^MAC_MIN_OS = "15\.0"$', spec, re.M)
    assert '"LSMinimumSystemVersion": MAC_MIN_OS' in spec
    release = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert 'python tools/check_mac_min_os.py "dist/Tenth Slicer.app"' in release


def test_mac_signing_runs_only_with_its_secrets():
    import plistlib

    yaml = pytest.importorskip("yaml")
    release = yaml.safe_load((ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8"))
    build = release["jobs"]["build"]
    for name in ("MACOS_CERT_P12", "MACOS_SIGN_ID", "NOTARY_KEY_P8", "NOTARY_KEY_ID", "NOTARY_ISSUER"):
        assert build["env"][name] == "${{ secrets.%s }}" % name
    steps = {s.get("name"): s for s in build["steps"]}
    sign = next(s for n, s in steps.items() if n and n.startswith("Sign the app"))
    notarize = next(s for n, s in steps.items() if n and n.startswith("Notarize"))
    assert "env.MACOS_CERT_P12 != ''" in sign["if"] and "env.NOTARY_KEY_P8 != ''" in notarize["if"]
    assert "--options runtime" in sign["run"] and "packaging/entitlements.plist" in sign["run"]
    assert "notarytool submit" in notarize["run"] and "stapler staple" in notarize["run"]
    names = [s.get("name") or "" for s in build["steps"]]
    # signed before the smoke test, and the zip is made after stapling
    assert names.index(sign["name"]) < names.index("Check the build starts and slices (macOS)")
    assert names.index(notarize["name"]) < names.index("Zip the app (macOS, for the one-line installer)")
    with open(ROOT / "packaging" / "entitlements.plist", "rb") as f:
        assert plistlib.load(f)["com.apple.security.cs.allow-unsigned-executable-memory"] is True
