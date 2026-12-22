# Checking a download, and what signing still needs

## What each release publishes for checking

From the release after v0.16.0 on, the release workflow (`.github/workflows/release.yml`) adds:

- **`SHA256SUMS.txt`**, attached to the release: the SHA-256 of every file the release holds. The `publish-release`
  job writes it from the release's own files just before publishing. If that step fails, the release still
  publishes, without the file, and the job's log says why.
- **Build-provenance attestations** for every file in `SHA256SUMS.txt`, made by the `attest` job after publication
  with GitHub's `actions/attest`. An attestation says which workflow run, at which commit, produced the file.
- **A software bill of materials** (SPDX JSON) for the source at the release's tag, made by `anchore/sbom-action` in
  the same job, kept as a workflow artifact and attested for the release's files.

The `attest` job runs only after the release is published and cannot stop or change it: if GitHub's attestation
service or the SBOM tool is unavailable, that job fails on its own and the release is unaffected.

To check a file you downloaded:

```bash
# the checksum (macOS: shasum -a 256 -c)
sha256sum -c SHA256SUMS.txt --ignore-missing

# where it was built (needs the GitHub CLI)
gh attestation verify Heliox-OS_<version>_amd64.deb --repo VyomKulshrestha/Heliox-OS
```

On Windows, `Get-FileHash .\Heliox-OS_<version>_x64-setup.exe` prints the SHA-256 to compare with the file's line.

A matching checksum and attestation say the file is the one this repository's release workflow built. They are not
a code signature: Windows and macOS do not read them, and they still warn about the installers as below.

## Windows: SignPath

**Today:** the installers are not signed with a trusted certificate. Windows SmartScreen shows "Windows protected
your PC" (More info, then Run anyway), and the install prompt says "Publisher: Unknown". On Windows 11 with Smart App
Control on, an unsigned app is blocked. [FIRST_RUN.md](FIRST_RUN.md#what-an-unsigned-build-asks-of-the-person)
describes each step.

**What is needed:** the SignPath Foundation's production certificate for the project and a valid `release-signing`
policy in SignPath, plus the repository secret `SIGNPATH_API_TOKEN` (already used by the test-signing workflow).

**The switch:** the repository variable `WINDOWS_RELEASE_SIGNING`, set to `signpath` (Settings > Secrets and
variables > Actions > Variables). With it set, the `sign-windows` job signs the setup program and the MSI, checks
Windows trusts both, and attaches only the signed pair; without a valid signature the release stops. The full list
of conditions is in [WINDOWS_SIGNING.md](WINDOWS_SIGNING.md#production-cutover).

## macOS: Developer ID and notarisation

**Today:** the app is ad-hoc signed and not notarised. On macOS 15 and later, opening it the first time needs System
Settings > Privacy & Security > Open Anyway, and permission grants can stop applying after an update
([FIRST_RUN.md](FIRST_RUN.md#what-an-unsigned-build-asks-of-the-person)). Homebrew disables casks whose app fails
Gatekeeper, so `packaging/homebrew/heliox-os.rb` cannot be submitted until this is done.

**What is needed:**

- a paid Apple Developer Program membership (a free account cannot notarise);
- a "Developer ID Application" certificate, exported as a `.p12`;
- notarisation credentials: an Apple ID with an app-specific password and the team ID, or an App Store Connect API
  key.

**Where it goes:** there is no switch for macOS yet, and the workflow holds no Apple credential
(`daemon/tests/test_release_preflight.py` checks that). Tauri signs and notarises during the build when these
variables are set, so the change is in the `build-tauri` job's "Build and stage release artifacts" step, for the two
macOS legs only, from repository secrets: `APPLE_CERTIFICATE`, `APPLE_CERTIFICATE_PASSWORD`,
`APPLE_SIGNING_IDENTITY`, and either `APPLE_ID`, `APPLE_PASSWORD` and `APPLE_TEAM_ID` or `APPLE_API_ISSUER`,
`APPLE_API_KEY` and `APPLE_API_KEY_PATH` (Tauri's guide: https://v2.tauri.app/distribute/sign/macos/). The same change
updates that test and should add a check of the notarisation (`spctl --assess` and `xcrun stapler validate` on the
built app) before the disk images are attached.

## Linux

The .deb, .rpm and AppImage are not signed. Package managers install the .deb and .rpm without asking; `SHA256SUMS.txt`
and the attestations above are how to check them.
