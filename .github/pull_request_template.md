## Summary

<!-- Briefly describe what this PR does and why -->

Closes #<issue_number>

---

## Type of change

- [ ] Bug fix
- [ ] New feature / enhancement
- [ ] Documentation update
- [ ] Tests / CI
- [ ] Performance improvement
- [ ] Refactor (no functional change)
- [ ] Marketplace plugin submission
- [ ] Catch pack, face or other data-only extension ([docs/EXTENDING.md](../docs/EXTENDING.md))

---

## Changes made

<!-- List the key files/modules changed and what was done -->

-
-

---

## How to test

<!-- Step-by-step instructions to verify this PR works correctly -->

1.
2.
3.

---

## Checklist

- [ ] I have read the [CONTRIBUTING.md](../CONTRIBUTING.md)
- [ ] My code follows the existing code style
- [ ] I have added/updated tests where applicable
- [ ] All relevant tests pass (`pytest`; frontend `check`, `test:static`, `test:unit`, build, and visual tests as applicable)
- [ ] I have updated documentation if needed
- [ ] I assessed README, Architecture, Security, IPC, and marketplace documentation for execution/intelligence/security changes
- [ ] I have tested on at least one platform (Windows / macOS / Linux)

### Marketplace plugin submissions

- [ ] The plugin returns real results or clear errors, never fabricated success
- [ ] I documented credentials, external services, and side effects
- [ ] The manifest declares exact filesystem, network, process, credential, clipboard, device, retention, and destructive capabilities
- [ ] I tested every declared tool
- [ ] I ran `python scripts/validate_marketplace.py --write`
- [ ] I committed the refreshed `plugins/registry.json` hashes

---

## Screenshots / recordings (if UI change)

<!-- Drag and drop a screenshot or screen recording here -->

---

## GSSoC declaration

- [ ] This contribution is made under the GSSoC 2026 program
- [ ] I have not plagiarised code from other repositories
