# Package-manager manifests

Templates for three package managers. None of them is submitted anywhere yet; the README's install section says
what works today.

| Manager | Files | Built from | Before it can be submitted |
| --- | --- | --- | --- |
| winget | `winget/VyomKulshrestha.HelioxOS*.yaml` (version, installer, en-US locale) | `Heliox-OS_<version>_x64-setup.exe` | A production-signed setup program, so SmartScreen does not stop the install ([WINDOWS_SIGNING.md](../docs/WINDOWS_SIGNING.md)) |
| Homebrew cask | `homebrew/heliox-os.rb` | `Heliox-OS_<version>_aarch64.dmg` and `_x64.dmg` | A notarised app: Homebrew disables casks whose app fails Gatekeeper ([RELEASE_SIGNING.md](../docs/RELEASE_SIGNING.md)) |
| AUR | `aur/PKGBUILD` (`heliox-os-bin`) | `Heliox-OS_<version>_amd64.deb` and the tag's `LICENSE` | Nothing from the project; someone with an AUR account publishes it |

The templates hold `@VERSION@` and `@SHA256_...@` placeholders. `scripts/fill_package_manifests.py` fills them for
one release from the release's `SHA256SUMS.txt` (or from a folder holding the release files) and stops with an error,
writing nothing, when a file or a checksum is missing:

```bash
python scripts/fill_package_manifests.py --version 0.17.0 --sums SHA256SUMS.txt --out filled/
```

After each release the release workflow runs it and keeps the result as the workflow artifact
`package-manifests-<version>` (the `attest` job in `.github/workflows/release.yml`). Neither the workflow nor the
script sends anything to any registry. `daemon/tests/test_package_manifests.py` checks the templates and the script.
