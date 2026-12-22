"""Fill the package-manager manifests in packaging/ for one release, from the release's own files.

    python scripts/fill_package_manifests.py --version 0.17.0 --sums SHA256SUMS.txt --out filled/
    python scripts/fill_package_manifests.py --version 0.17.0 --assets release-files/ --out filled/

The templates in packaging/ hold placeholders (``@VERSION@`` and ``@SHA256_...@``). Each checksum comes from the
release's checksum file (``sha256sum`` format, as the release workflow publishes it) or is computed from the release
files in a folder; the licence's comes from the repository's LICENSE. A missing asset, a malformed checksum or a
placeholder left over stops the script with an error, and nothing is written: a checksum is never guessed. The
script writes files only; it submits nothing to any package registry.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = REPO_ROOT / "packaging"
TEMPLATE_DIRS = ("winget", "homebrew", "aur")

# Each placeholder and the release asset whose SHA-256 fills it. The names are the ones the release builds
# (tauri.conf.json's productName "Heliox-OS"; release.yml requires each kind before it publishes).
ASSETS = {
    "SHA256_WINDOWS_SETUP": "Heliox-OS_{version}_x64-setup.exe",
    "SHA256_MACOS_ARM": "Heliox-OS_{version}_aarch64.dmg",
    "SHA256_MACOS_INTEL": "Heliox-OS_{version}_x64.dmg",
    "SHA256_LINUX_DEB": "Heliox-OS_{version}_amd64.deb",
}
LICENSE_PLACEHOLDER = "SHA256_LICENSE"
PLACEHOLDER = re.compile(r"@([A-Z0-9_]+)@")
VERSION = re.compile(r"^\d+\.\d+\.\d+$")
DIGEST = re.compile(r"^[0-9a-f]{64}$")


class ManifestError(Exception):
    """A release file, a checksum or a placeholder is missing or wrong; nothing was written."""


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def read_sums(text: str) -> dict[str, str]:
    """``sha256sum`` lines (``<digest>  <name>`` or ``<digest> *<name>``) as {file name: digest}."""
    sums: dict[str, str] = {}
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        parts = line.split(maxsplit=1)
        if len(parts) != 2 or not DIGEST.match(parts[0].lower()):
            raise ManifestError(
                f"line {number} of the checksum file is not '<sha256>  <file name>': {line!r}"
            )
        name = parts[1].strip().lstrip("*")
        sums[Path(name).name] = parts[0].lower()
    return sums


def license_digest(license_path: Path) -> str:
    """The licence as git stores it (LF line endings), which is what the tag's raw file serves."""
    return hashlib.sha256(license_path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def values_for(version: str, sums: dict[str, str], license_path: Path) -> dict[str, str]:
    if not VERSION.match(version):
        raise ManifestError(f"version must look like 1.2.3, not {version!r}")
    values = {"VERSION": version, LICENSE_PLACEHOLDER: license_digest(license_path)}
    missing = []
    for placeholder, pattern in ASSETS.items():
        name = pattern.format(version=version)
        digest = sums.get(name)
        if digest is None:
            missing.append(name)
        else:
            values[placeholder] = digest
    if missing:
        raise ManifestError("no checksum for " + ", ".join(missing))
    return values


def fill(text: str, values: dict[str, str], source: str) -> str:
    unknown = sorted({name for name in PLACEHOLDER.findall(text) if name not in values})
    if unknown:
        raise ManifestError(f"{source}: no value for {', '.join(unknown)}")
    return PLACEHOLDER.sub(lambda match: values[match.group(1)], text)


def templates(root: Path) -> list[Path]:
    found = [
        path
        for folder in TEMPLATE_DIRS
        for path in sorted((root / folder).glob("*"))
        if path.is_file()
    ]
    if not found:
        raise ManifestError(f"no templates under {root}")
    return found


def fill_all(root: Path, values: dict[str, str]) -> dict[str, str]:
    """Every template filled, keyed by its path under ``root``; raises before anything is written."""
    filled = {}
    for path in templates(root):
        relative = path.relative_to(root).as_posix()
        filled[relative] = fill(path.read_text(encoding="utf-8"), values, relative)
    return filled


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--version", required=True, help="the release's version, without the v")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--sums", type=Path, help="the release's SHA256SUMS file")
    source.add_argument("--assets", type=Path, help="a folder holding the release's files")
    parser.add_argument("--out", type=Path, required=True, help="where the filled manifests go")
    parser.add_argument("--templates", type=Path, default=TEMPLATES)
    parser.add_argument("--license", type=Path, default=REPO_ROOT / "LICENSE")
    args = parser.parse_args(argv)

    try:
        if args.sums is not None:
            sums = read_sums(args.sums.read_text(encoding="utf-8"))
        else:
            sums = {
                path.name: sha256_of(path)
                for path in sorted(args.assets.iterdir())
                if path.is_file()
            }
        filled = fill_all(args.templates, values_for(args.version, sums, args.license))
    except (ManifestError, OSError) as exc:
        print(f"fill_package_manifests: {exc}", file=sys.stderr)
        return 1
    for relative, text in filled.items():
        target = args.out / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(text.encode("utf-8"))
        print(f"wrote {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
