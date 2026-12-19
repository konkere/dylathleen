# deb-get

Dylath-Leen uses the package-provided `/usr/bin/deb-get`. The service checks the executable's ownership and permissions and validates APT operations as they are requested. Updating deb-get does not require updating Dylath-Leen. Install deb-get separately and open Dylath-Leen as a regular user. If you use a saved list of enabled managers, enable **deb-get** under Settings → Backends.

## Catalogue and updates

- Open **Backend actions → deb-get → Browse the deb-get catalogue** for the local catalogue, or search for `deb-get` from the main window to use the standard table, filters and sorting. **Refresh deb-get catalogue** populates the catalogue on a new installation. The catalogue reads the manifest and static recipe fields locally. Fields calculated by Bash can be resolved on demand from the row menu. The installed list joins deb-get's `/etc/deb-get/installed` with dpkg status for those registered names.
- Refresh the main installed list to check registered packages. The system service runs background checks without a Polkit prompt. Its unprivileged worker evaluates a private recipe snapshot and retains stale results when sources fail. The optional **Check deb-get updates** action runs the authorized native update. [System service](system-service.md)
- APT and PPA rows display the candidate from **local APT indexes**, which can be outdated. A targeted upgrade can refresh the repository for its recipe. **Upgrade all deb-get applications** checks the available registered updates and shows the list for confirmation. The main window's upgrade button uses the selected rows across managers. For downloadable DEBs, the service refreshes the selected recipes' release metadata before upgrading. It verifies the installed versions with dpkg before reporting an upgrade.
- The upgrade summary authorizes the listed deb-get recipes and any new dependencies APT resolves for them. The service records the simulated plan and rejects changes to other installed packages. For installation, reinstallation, removal and purge, review the individual APT resolver plan. Use **Purge** while the package is still registered if you also want to remove its package configuration. Interactive licence questions from deb-get still require a GUI confirmation. APT/debconf run noninteractively and apply the existing configuration when dpkg would otherwise ask how to handle a modified file.
- After successful package changes, search uses the system service's new inventory. **Information** and **Configure launch** show executable paths from the installed package's dpkg file list.
- **View last deb-get log** opens the last operation saved to the Dylath-Leen cache. Commands already running in APT finish before cancellation can take effect. After a native update, the operation stays open until deb-get finishes writing both supported-app cache lists.

The privileged helper runs the package-provided executable directly with `DISABLE_APT=y`. The native update also sets `DEBGET_CACHE_RTN=0`. The child processes use an APT guard that rejects system-wide APT updates and upgrades and strips automatic removal. The native command inherits an APT configuration that blocks direct updates and commits that bypass the guard. The pre-dpkg hook validates the package changes again just before dpkg runs.

The optional GitHub token comes from `DEBGET_TOKEN` or the original user's `~/.config/deb-get/github-token`. The file must be a regular file owned by that user and private to them. The helper supplies the token to the GitHub API via a temporary private wget configuration.

## Recipes

Manage recipes from **Backend actions → deb-get → Manage local deb-get recipes**. The local catalogue lives in `/etc/deb-get/99-local.d/`. The editor always shows a red Bash execution warning. Reading, importing, editing, syntax checking and saving recipes are text operations. ShellCheck is offered when installed. **Resolve recipe version and download** is a separate action that calls deb-get after confirmation because resolving can execute the recipe. Privileged native catalogue refreshes, checks and upgrades can execute recipes from all configured catalogues, including local ones. The transaction guard is not a sandbox for arbitrary Bash or for package maintainer scripts.

Saving a revision uses atomic replacement and detects changes made since the editor opened. A previous version is preserved under `/etc/deb-get/dylathleen-backups/`. Restore by selecting a revision from the recipe manager. Export adds a new file to the chosen directory. Deleting a recipe leaves the installed application on disk. When the last recipe is deleted, a subsequent native update may drop the registration. Removing an override can change the effective recipe at the next check. If an official recipe appears, compare the two in the recipe manager before using **Switch to the official recipe**.

The generator reads recent stable GitHub and GitLab releases and presents DEB candidates by platform. Choose one per supported platform. It inspects downloaded DEBs with `dpkg-deb` and validates SHA-256 when provided by the API or a checksum file. Review the distribution, codename, architecture, filename and version transformation. The generated Bash uses native release helpers and requires an unambiguous match in the selected release. The generated recipe is editable and is saved only after confirmation. Install the application separately.

GitLab generation supports release links with HTTPS DEB URLs. The native GitLab helper resolves the project's latest release. If that release has only a pre-release candidate or its filenames no longer fit the recipe, resolution fails until a matching release appears or you adjust the recipe. Advanced recipes with dynamic metadata may display fewer fields in the static catalogue.

## Manual verification

Use a disposable machine with deb-get installed.

- Start Dylath-Leen after upgrading from the previous stable release and verify the saved theme, locale, filters and manager settings. Open the application once without deb-get to verify graceful absence.
- Compare the GUI's installed entries with `deb-get list --include-unsupported --installed`. Browse the catalogue and filter by source. Check a direct DEB and an APT/PPA entry for distinct version labels.
- Review and cancel one APT plan. Install and reinstall a test app, then try removal and purge on two disposable packages. Confirm that unrelated automatically installed packages remain.
- Refresh the installed list as a regular user and verify that GitHub and direct-download updates appear without a Polkit prompt. Select deb-get and another registered package, confirm their shared summary and check both results in the operation output.
- Check updates, then try a selected update and a bulk update. Verify that an unavailable API or an APT lock is reported and review the operation log.
- Import a recipe, verify the red warning, run Bash syntax checking and save it. Edit and restore a saved revision. Compare a local override with an official recipe and switch only after inspecting the diff.
- Generate Dylath-Leen's universal recipe and TurboJedi's platform-specific recipe. Check a GitLab project with DEB release links. Save a recipe and resolve it separately before installing.

Use the **Check deb-get updates** action for an immediate native check. In **Settings → Updates**, set the periodic interval shared with the system service.
