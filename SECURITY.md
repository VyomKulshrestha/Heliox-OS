# Security policy

## Reporting a vulnerability

**Do not open a public issue for a security problem.** A public issue shows the problem to everyone before a fix
exists.

Report it privately: [Report a vulnerability](https://github.com/VyomKulshrestha/Heliox-OS/security/advisories/new)
(Security tab → Advisories → Report a vulnerability). Only you and the maintainer can see the report. The discussion,
any private fix and the published advisory, with credit to you if you want it, all happen in that draft advisory.

If you cannot use GitHub, write to the maintainer, [@VyomKulshrestha](https://github.com/VyomKulshrestha), at the
email address on that GitHub profile, and say the message is a security report. Leave exploit details out of an
unencrypted first message; the conversation then moves to a private advisory.

Please include where the problem is, the steps to reproduce it, what an attacker could do with it (for example run
code without an approval, read a file a plugin did not declare, or skip a check), and a fix if you have one.

## Supported versions

| Version | Gets security fixes |
| --- | --- |
| The latest release | Yes: fixes go into `main` and ship in the next release |
| `main` | Yes |
| Older releases | No; update to the latest release |

## What happens after you report

| When | What |
| --- | --- |
| Within 48 hours | The report is acknowledged |
| Within 7 days | Severity is assessed and the problem confirmed or explained |
| Within 30 days | A fix is written and tested |
| Within 45 days | The fix is released |
| After the release | Public disclosure, coordinated with you |

Please give a reasonable window for the fix before going public, do no more than needed to show the problem, and do
not access or change other people's data.

| Severity | Examples |
| --- | --- |
| Critical | Remote code execution, full system compromise |
| High | Sandbox escape, privilege escalation, plugin permission bypass, an action running without the approval it needs |
| Medium | Information disclosure, partial access-control bypass |
| Low | Minor issues with limited real-world impact |

## Scope

In scope: the daemon (`daemon/pilot`), the desktop app (`tauri-app`), the WebSocket connection between them, permission
tiers and approvals, the sandbox and code execution, plugin loading and the marketplace's capability, signature and
catalog checks, the local MCP bridge, Air Handoff, gesture cursor control, the neural intent research path, and
assistance co-adaptation. A capability, broker, signature, catalog or approval bypass is in scope even when a
third-party plugin triggers it.

Out of scope: bugs only in a third-party plugin's own logic, vulnerabilities in upstream dependencies (report them to
their maintainers), and social engineering.

## How Heliox is built to be safe

The design (what runs by itself and what asks, what is isolated, the permission tiers, undo, receipts, and the limits
of each feature) is in [docs/SECURITY_DESIGN.md](docs/SECURITY_DESIGN.md). How to check that a download is the file the
release workflow built (checksums and build attestations) is in [docs/RELEASE_SIGNING.md](docs/RELEASE_SIGNING.md).

## Acknowledgements

People who report vulnerabilities responsibly are credited in the release notes, unless they prefer not to be.
