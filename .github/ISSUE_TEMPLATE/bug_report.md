---
name: Bug report
about: Report a reproducible problem in Dylath-Leen
title: ''
labels: ''
assignees: ''
---

**What happened?**

List the steps to reproduce the issue, the expected result and the actual result.

**Environment**

- Dylath-Leen version (`dylathleen --version`) and installation method or source commit
- Linux distribution and version, desktop environment and session type (X11 or Wayland)
- Backend (AppImage, Flatpak, Snap, bin or deb-get), application name and relevant versions
- When relevant, installation scope, source or channel. For Flatpak, include the ref and commits if shown. For Snap, include the revision.
- For display issues, include language, theme, view, screen resolution and scaling.

**Diagnostics**

Run `dylathleen --logs 2>&1 | tee dylathleen.log` as your regular user and reproduce the problem. Include the relevant output or operation log after removing credentials and private details. See the [contribution guide](https://github.com/konkere/dylathleen/blob/main/CONTRIBUTING.md#report-a-bug).
