"""The package-manager templates in packaging/ and the script that fills them for a release (invented checksums)."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
VERSION = "9.8.7"


def _module():
    script = REPO / "scripts" / "fill_package_manifests.py"
    spec = importlib.util.spec_from_file_location("fill_package_manifests", script)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _sums(module, version: str = VERSION, skip: str = "") -> str:
    lines = []
    for index, pattern in enumerate(module.ASSETS.values()):
        name = pattern.format(version=version)
        if name != skip:
            lines.append(f"{hashlib.sha256(name.encode()).hexdigest()}  {name}")
        lines.append(f"{format(index, '064x')}  Heliox-OS_{version}_other-{index}.bin")
    return "\n".join(lines) + "\n"


def test_every_template_has_only_known_placeholders_and_the_current_asset_names() -> None:
    module = _module()
    known = {"VERSION", module.LICENSE_PLACEHOLDER, *module.ASSETS}
    used: set[str] = set()
    for path in module.templates(module.TEMPLATES):
        text = path.read_text(encoding="utf-8")
        used.update(module.PLACEHOLDER.findall(text))
        assert "0.2.0" not in text and "Heliox OS_" not in text, path  # the stale version and file names
        assert ":no_check" not in text and "'SKIP'" not in text and "python@" not in text, path
        assert "System Control Agent" not in text, path
    assert used == known


def test_asset_names_are_the_ones_the_release_requires() -> None:
    """release.yml refuses to publish without each kind; the bundle names come from productName "Heliox-OS"."""
    module = _module()
    release = (REPO / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    product = json.loads((REPO / "tauri-app" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
    for pattern in module.ASSETS.values():
        name = pattern.format(version=VERSION)
        assert name.startswith(product["productName"] + "_")
        suffix = re.escape(Path(name).suffix)
        assert f"require_assets '{suffix}$'" in release


def test_filled_from_a_sums_file(tmp_path: Path) -> None:
    module = _module()
    sums = tmp_path / "SHA256SUMS.txt"
    sums.write_text(_sums(module), encoding="utf-8")
    license_file = tmp_path / "LICENSE"
    license_file.write_bytes(b"MIT License\r\nline two\r\n")

    out = tmp_path / "out"
    assert (
        module.main(["--version", VERSION, "--sums", str(sums), "--out", str(out), "--license", str(license_file)]) == 0
    )

    installer = (out / "winget" / "VyomKulshrestha.HelioxOS.installer.yaml").read_text(encoding="utf-8")
    setup = f"Heliox-OS_{VERSION}_x64-setup.exe"
    assert f"download/v{VERSION}/{setup}" in installer
    assert hashlib.sha256(setup.encode()).hexdigest() in installer
    cask = (out / "homebrew" / "heliox-os.rb").read_text(encoding="utf-8")
    for arch in ("aarch64", "x64"):
        assert hashlib.sha256(f"Heliox-OS_{VERSION}_{arch}.dmg".encode()).hexdigest() in cask
    pkgbuild = (out / "aur" / "PKGBUILD").read_text(encoding="utf-8")
    assert f"pkgver={VERSION}" in pkgbuild
    assert hashlib.sha256(b"MIT License\nline two\n").hexdigest() in pkgbuild  # as git stores it, LF
    for path in out.rglob("*"):
        if path.is_file():
            assert not module.PLACEHOLDER.search(path.read_text(encoding="utf-8")), path


def test_filled_from_the_release_files(tmp_path: Path) -> None:
    module = _module()
    assets = tmp_path / "assets"
    assets.mkdir()
    for pattern in module.ASSETS.values():
        (assets / pattern.format(version=VERSION)).write_bytes(b"invented " + pattern.encode())
    out = tmp_path / "out"
    assert module.main(["--version", VERSION, "--assets", str(assets), "--out", str(out)]) == 0
    deb = assets / f"Heliox-OS_{VERSION}_amd64.deb"
    assert module.sha256_of(deb) in (out / "aur" / "PKGBUILD").read_text(encoding="utf-8")


def test_a_missing_asset_writes_nothing(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    module = _module()
    missing = f"Heliox-OS_{VERSION}_x64.dmg"
    sums = tmp_path / "SHA256SUMS.txt"
    sums.write_text(_sums(module, skip=missing), encoding="utf-8")
    out = tmp_path / "out"
    assert module.main(["--version", VERSION, "--sums", str(sums), "--out", str(out)]) == 1
    assert missing in capsys.readouterr().err
    assert not out.exists()


def test_a_malformed_sum_or_version_is_refused(tmp_path: Path) -> None:
    module = _module()
    with pytest.raises(module.ManifestError):
        module.read_sums("not-a-digest  Heliox-OS_1.0.0_amd64.deb\n")
    with pytest.raises(module.ManifestError):
        module.values_for("v1.0", {}, REPO / "LICENSE")


def test_an_unknown_placeholder_is_refused(tmp_path: Path) -> None:
    module = _module()
    templates = tmp_path / "templates" / "aur"
    templates.mkdir(parents=True)
    (templates / "PKGBUILD").write_text("pkgver=@VERSION@\nsha=@SHA256_SOMETHING_ELSE@\n", encoding="utf-8")
    with pytest.raises(module.ManifestError, match="SHA256_SOMETHING_ELSE"):
        module.fill_all(tmp_path / "templates", {"VERSION": VERSION})
