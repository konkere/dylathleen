![Dylath-Leen - A harbor for Linux applications](/.github/img/dylathleen-preview.png)

[Русская версия](README.ru.md) · [Changes](CHANGELOG.md) · [Contributing](CONTRIBUTING.md)

Dylath-Leen is an independently modified fork of [bauh](https://github.com/vinifmor/bauh) by Vinícius Moreira. Its native Python / Qt 5 desktop manages Flatpak, Snap, AppImage, binaries installed with [marcosnils/bin](https://github.com/marcosnils/bin), and third-party DEBs managed by [deb-get](https://github.com/wimpysworld/deb-get). APT and dpkg are outside its catalogue.

![Dylath-Leen in light, dark and Dracula themes with sample packages from all five backends and Picard selected in the inspector](.github/img/dylathleen-themes-en.gif)

## Install and run

Download the DEB from [GitHub Releases](https://github.com/konkere/dylathleen/releases/latest) into a directory containing only that Dylath-Leen package, then run `sudo apt install ./dylathleen_*_all.deb` there. To build the version in this checkout, follow the [local DEB build instructions](CONTRIBUTING.md#build-a-deb). Open **Dylath-Leen** from the desktop menu or run `dylathleen` as your regular user.

Use `dylathleen --offline` to open the local inventory, `dylathleen --settings` to open settings directly, or `dylathleen-tray` for update notifications. Configuration, installed AppImage data and caches use separate dylathleen directories. Install any AppImages previously managed by bauh that you want to manage in Dylath-Leen.

On XFCE/X11 the DEB starts `dylathleen-session` at login. It exits when there is no work. **Settings → General** controls the tray at login and background window icon support independently. Under **Settings → Updates**, choose whether background package checks start when you run `dylathleen-tray` or `dylathleen --tray` (the compatibility default), start at login, or stay off. Showing the tray automatically does not enable checks. Hiding it leaves independently scheduled checks running. The app no longer checks its own GitHub releases. APT and registered deb-get packages keep their normal update paths.

On desktops with a systemd user manager, a temporary service for each X11 session restarts after a crash even if the tray is hidden. Normal shutdown and logout leave it stopped. Four starts within a minute exhaust the automatic restart budget. After resolving the cause, run `dylathleen-session` from the affected desktop to start it again. Without a user manager, the launcher waits for the service and applies the same limit.

### Upgrading to 1.1.2

Finish any package operations, close the window and quit the tray. Install the DEB or upgrade through Cloudsmith APT. On XFCE/X11, save your work and log out and back in once to reload the session service and any tray set to start at login. Reopen Dylath-Leen and start `dylathleen-tray` if you normally run it manually.

**Refresh** now sends the full result to the running session service without a second network check. If the tray still reports an incomplete check, look in the inspector for sources that could not be checked. See the [1.1.2 release notes](https://github.com/konkere/dylathleen/releases/tag/v1.1.2).

### Upgrading from 1.1.0

On first launch after upgrading from 1.1.0, Dylath-Leen moves verified personal icons to `~/.dylathleen/icons` by default and updates the paths in menu entries it manages. If verification fails, the old files stay in place. Select the affected icons again.

To move personal icons later, change **Settings → General → User data directory** and save. Choose a directory you own that stays available at login. Only your account should have write access. Dylath-Leen leaves nonempty directories in place.

### Upgrading from 0.7.x

Finish any package operations and quit the window and tray. Install the new DEB over the existing package with the same APT command. If you already use the Cloudsmith repository, follow the update instructions below. Start Dylath-Leen again as your regular user. No reset or reimport of managed applications is needed.

On the first normal desktop launch, Dylath-Leen saves a copy of an existing `~/.config/dylathleen/config.yml` in `~/.local/share/dylathleen/preview-migration-v1/` before converting settings. Choose Light, Dark or Dracula under **Settings → Appearance**. External themes are no longer loaded.

### Optional Cloudsmith APT repository

These instructions are for Ubuntu 22.04, 24.04 and 26.04, and Debian 12 and 13 on amd64. The setup checks the repository key's fingerprint and uses `Signed-By` to scope trust to this APT source.

```bash
(
    set -eu
    . /etc/os-release
    case "$ID:$VERSION_CODENAME:$(dpkg --print-architecture)" in
        ubuntu:jammy:amd64|ubuntu:noble:amd64|ubuntu:resolute:amd64|debian:bookworm:amd64|debian:trixie:amd64) ;;
        *) exit 1 ;;
    esac

    sudo apt-get update
    sudo apt-get install ca-certificates curl gpg
    keydir=$(mktemp -d)
    trap 'rm -rf "$keydir"' EXIT
    export GNUPGHOME="$keydir"
    url=https://dl.cloudsmith.io/public/konkere/dylathleen
    curl -fsSL "$url/gpg.key" -o "$keydir/cloudsmith.key"
    gpg --batch --show-keys --with-colons "$keydir/cloudsmith.key" > "$keydir/key-info"
    test "$(awk -F: '$1=="pub" {print $5}' "$keydir/key-info" | wc -l)" -eq 1
    test "$(awk -F: '$1=="fpr" {print $10; exit}' "$keydir/key-info")" = F29DEDED8DD65CF6E6EA0A509766155A4B40E759
    gpg --batch --dearmor -o "$keydir/cloudsmith.gpg" "$keydir/cloudsmith.key"
    sudo install -D -m 0644 "$keydir/cloudsmith.gpg" /etc/apt/keyrings/dylathleen-cloudsmith.gpg
    sudo tee /etc/apt/sources.list.d/dylathleen-cloudsmith.sources >/dev/null <<EOF
Types: deb
URIs: $url/deb/$ID
Suites: $VERSION_CODENAME
Components: main
Architectures: amd64
Signed-By: /etc/apt/keyrings/dylathleen-cloudsmith.gpg
EOF
    sudo apt-get -o APT::Update::Error-Mode=any update
    sudo apt-get install dylathleen
)
```

To update, run `sudo apt-get update` and `sudo apt-get install --only-upgrade dylathleen`. If deb-get originally installed Dylath-Leen, APT can upgrade the same package in place. Use APT for subsequent Dylath-Leen updates and reinstalls so a deb-get recipe pointing at an older release cannot reinstall that version.

[![OSS hosting by Cloudsmith](https://img.shields.io/badge/OSS%20hosting%20by-cloudsmith-blue?logo=cloudsmith&style=flat-square)](https://cloudsmith.com)

Cloudsmith provides free hosting for the [Dylath-Leen package repository](https://app.cloudsmith.com/konkere/r/dylathleen).

## Using the main window

- Use the navigator to show all applications or filter by format. Search the application list and use the catalogue search to find software to install. If a saved inventory is available at launch, it is displayed for reference while the first refresh runs. Applications become actionable once the current inventory is available.
- Choose **Compact**, **Normal** or **Extended** from **View**. Extended adds an inspector with application details and actions for the current selection. Dylath-Leen remembers the installed list’s sorting and column widths.
- Mark the updates you want and review them in a single confirmation across formats. Selecting several rows also lets you mark applicable updates, clear their marks or review removal of the selected installed applications. The operation panel shows results and logs. During bulk updates it shows progress for the current package or group and for the entire queue. Transfer size and speed appear when the backend reports them.
- Open **Backend actions** in the navigator for common actions or select an individual backend. **Settings** has searchable sections, including **Appearance** for the Light, Dark and Dracula themes and **Backends** to enable or configure formats. A missing client has an installation guide where available.

## Application icons and names

Right-click an installed application and choose **Change icon**. In Extended view, open **Manage** in the inspector. The trash button beside it opens the removal confirmation.

Choose a suggested icon under **Found**, browse **System**, or open a static PNG or SVG under **From file** (up to 16 MiB and 4096×4096 pixels). You can also drop the file onto the inspector icon. Check the preview and save. Dylath-Leen keeps a copy for this installation, so you can move the original file. To undo the change, choose **Restore automatic selection** and save.

**Also use in the applications menu** is off by default. Select it to apply the icon to the menu entry as well. Clear it and save to restore the menu entry while keeping your icon in Dylath-Leen. If another program has edited the entry or the launcher is ambiguous, Dylath-Leen reports the conflict and leaves the entry alone.

On XFCE/X11, enable **Maintain window icons in the background** under **Settings → General**. The session service applies your choice directly to windows it can match to this installation using XRes 1.2. It works with the main window closed, the tray hidden and package checks off. If the application changes its icon again, the service keeps the application's choice.

The XFCE **Window Buttons** plugin shows one icon per group. The GTK fallback for new windows requires `gir1.2-gtk-3.0`, `gir1.2-wnck-3.0` and `libxres1`. A shared icon name or a pinned launcher can prevent that fallback. Check the inspector for details. If the panel still shows the previous icon after a reset, quit the application completely and reopen it.

For installed Flatpak and Snap applications, the table and inspector use a local application title when available. Sorting by **Name** follows the visible title. The package ID and launch command stay the same.

## AppImage

Update checks skip GitHub releases without AppImages and those offering only other architectures. Dylath-Leen applies your saved filename rule to the first relevant release. A missing or ambiguous match still requires review. The application list can fill in a missing description or publisher from a linked desktop entry or GitHub metadata.

Search uses a local SQLite snapshot of [AppImageHub](https://appimage.github.io/). The last good snapshot is searchable offline. Each installed x86-64 AppImage tracks its own publisher, release channel and filename rule independently of the catalogue. GitHub releases are fetched on demand. You can set `DYLATHLEEN_GITHUB_TOKEN` in the launching environment to increase the GitHub API allowance. The token is sent only to `api.github.com`.

If an AppImageHub entry lacks a usable source, its details explain what is missing. Choose **From source…** in the row or **Backend actions → AppImage → Install AppImage from a source**, then enter the publisher's GitHub repository or a direct HTTPS URL for the file. Use **Install AppImage file** to install a local copy. GitHub provides release history and downgrade candidates. Direct HTTPS sources can detect changes through a strong ETag or Last-Modified value and can be pinned by SHA-256. For detached OpenPGP verification, provide a trusted keyring and have `gpgv` available.

If a release no longer matches the saved filename rule or matches several files, use **Choose release or build variant** in the application row. Dylath-Leen displays the publisher, version, filename and verified architecture before asking you to confirm. The replacement and new rule are saved together. **Configure AppImage update source** lets you explicitly choose a source or channel. **Upgrade file** remains available for existing installations without a confirmed source. Existing Dylath-Leen installations retain their files and desktop integration during migration.

Open the operation details to follow the download and verification. Rollback confirmation shows the installed and target versions. The tray reports incomplete checks and highlights AppImages that need review. `dylathleen-cli updates --format json --with-status` includes the `incomplete` and `review_required` fields alongside `updates`.

In **Settings → Backends → AppImage**, change the directory for managed installations. Dylath-Leen moves the AppImages and their metadata, updates desktop launchers and command links, and keeps their update sources and preferences. Choose a directory that you own, with write access limited to your account, on a filesystem that allows execution. A conflict with an existing installation path stops the move. The AppImageHub snapshot uses an internal 60-minute refresh interval. The explicit catalogue refresh remains available.

## System service

The inspector shows the last attempt and the last complete check of all checkable installations. Unsupported installations, missing or disabled sources and pinned versions stay visible and do not block that timestamp. A failed check keeps the previous timestamp. In `dylathleen-cli updates --format json --with-status`, the optional `issues` list identifies affected installations, their status and the reason. A check mark after an update can confirm the installed build locally. Its tooltip tells you when the source has not been checked again. The tray keeps known updates visible during partial checks and reports a failed check separately.

The DEB includes the on-demand `dylathleend` service. Refresh checks system bin and deb-get alongside the user managers. An unavailable source leaves its last known data visible. Set the interval for periodic package checks in **Settings → Updates**. The default is 60 minutes and zero turns periodic checks off. The session service checks user managers and reads the system snapshot. The service checks system bin and deb-get on its own timer. Selected deb-get and system bin updates share one Polkit authorization. [Timer, credentials, system directories and security review](docs/system-service.md)

For SSH with X11 forwarding, connect with `ssh -X -t host` and run `dylathleen` in the foreground. If no graphical Polkit agent is available, look for the password prompt in the SSH terminal. [SSH authorization](docs/system-service.md#authorization-over-ssh)

## bin

The list uses local application descriptions when available. For supported project links, Dylath-Leen can fetch a missing description in the background and reuse it offline.

Install [marcosnils/bin](https://github.com/marcosnils/bin/releases) v0.29.4 or later and make it available in `PATH` or in one of the configured bin directories. Open **Backend actions → bin → Install from a repository (bin)** and enter the HTTPS repository URL. The dialog supports GitHub, Codeberg and GitLab release attachments for `owner/repo` URLs. Pick a release (the latest stable one is selected initially), a file for your OS and architecture, and, when prompted, the executable inside the archive. Sources, checksums and signatures are filtered out. GitLab assets exposed only through the package registry or release descriptions can be installed with the CLI.

Choose a user installation (`~/.local/bin` by default) or a system installation (`/usr/local/bin`). The table shows both scopes and exposes pin and unpin in the row menu. System entries appear automatically. If an unregistered binary matches the downloaded release, Dylath-Leen registers it in place. A different file is replaced only after confirmation. Release downloads run as the desktop user and dylathleend commits system changes after Polkit authorization.

Edit the directories in **Settings → Backends → bin** to move the files registered in each changed scope. The migration updates absolute paths and the CLI's default directory. A destination conflict or a locally replaced binary stops that scope's migration. If you change both fields, each scope is saved independently. Add the destination to your shell's `PATH` to launch commands by name after moving them.

The normal update view uses `bin update --dry-run`. Selecting an older release leaves it eligible for updates. Use **Pin version** to hold it. If bin cannot reuse the previous asset or archive member, Dylath-Leen asks for a new choice for the supported repository hosts. For other existing providers, update selection is limited to what bin can resolve without a prompt. Use the native CLI for provider-specific commands and unsupported archive layouts. Keep Dylath-Leen and the bin CLI from modifying the same registry concurrently.

## deb-get

Install deb-get separately. Open **Backend actions → deb-get → Browse the deb-get catalogue**, or enter `deb-get` in the main search box. The manager supports installation, selective and bulk upgrades, reinstall, remove and purge for deb-get applications. Use **Refresh deb-get catalogue** on a fresh installation. APT/PPA candidates are labelled as local index data. The update summary covers the selected recipes and new dependencies. For installation, reinstallation, removal and purge, review the individual APT plan. Use **Manage local deb-get recipes** or **Generate a deb-get recipe from releases** to work with local Bash recipes. [Details and manual checks](docs/deb-get.md)

If GitHub is unavailable during a background check, the service can use its last usable release metadata and marks candidates as **Cached update**. During the outage, a row without a known candidate shows **Check failed**. [Background checks and cache](docs/system-service.md#periodic-checks)

## Short launch commands for Flatpak and AppImage

Open **Short launch commands** in the settings of an installed Flatpak or AppImage. You can edit the suggested command name, choose `~/.local/bin` or `/usr/local/bin`, preview the path and script, and check PATH for terminal and Alt+F2 use. System-wide changes require authorization. Commands forward arguments and launch as the calling user even when Dylath-Leen is closed. A system-wide AppImage command is usable by the owner of the managed installation.

SSH X11 forwarding starts disabled. When enabled, it applies only when both `SSH_CONNECTION` and `DISPLAY` are set. Flatpak shares the network for that launch, which weakens its network isolation. Its permanent permissions stay unchanged. AppImage sets `GDK_BACKEND=x11` and `QT_QPA_PLATFORM=xcb`.

## Launch bin, deb-get and Snap applications

Right-click an installed application or open its row menu and select **Configure launch**. Set its arguments and choose **Automatic**, **Graphical application**, **Run in a terminal** or **Launch disabled**. For bin and deb-get, automatic mode follows a suitable desktop file and opens a terminal when it declares `Terminal=true`. Choose a desktop file if several match. If no suitable desktop file is available, select a mode yourself.

The bin dialog starts with the registered executable path. For deb-get, the executable field offers the candidates found among installed files and accepts a custom path. Launch settings are stored per user and survive application updates. Changing a bin installation directory also moves the launch profiles for that scope. Every launch uses your desktop user account, including for system installations.

For Snap, choose an interactive command from the package when several are available. Automatic mode uses the desktop entry or Snap metadata. If the result is inconclusive, choose graphical or terminal mode yourself. Console apps such as `btop` can open in a terminal, and services are omitted from the command list.

The **Information** action for installed deb-get applications shows the paths from dpkg, detected executables, the command with arguments and available desktop files. Use the eye icon to expand file lists and the copy buttons to copy paths or the command.

## Snap updates

Mark the available updates for the Snap packages you want to update, or choose **Update** in a row to update one package. Dylath-Leen respects **Ignore updates** and follows each installed snap's tracking channel. The main window and tray share update results from snapd, including new revisions with the same version. The window shows progress and refreshes the installed revision when snapd finishes.

If snapd becomes unavailable during an update, Dylath-Leen reconnects to the same change. **Stop observing** disconnects Dylath-Leen from the change. The operation may continue in snapd. To resume monitoring a pending change, choose **Backend actions → Snap → Observe pending Snap changes**.

**Choose a channel during installation** controls the choice offered when installing a snap. Use **Change channel** in the row menu to change the tracking channel of an installed snap.

To review unused Snap content components, open **Backend actions → Snap → Optional Snap cleanup**. An app removal can also offer cleanup of related components. Choose which eligible components to remove. Dylath-Leen checks dependencies before removing them.

## Flatpak

**Publisher** shows the developer from the installation's localized AppStream data or, for Flathub applications, cached or newly received Flathub metadata. If the name is missing, the publisher stays unknown. The inspector shows the remote under **Source**. A developer name alone does not grant a verification badge.

Use **Backend actions → Flatpak → Install file** to install a local `.flatpak` bundle or `.flatpakref` file. Choose the user or system installation and review the plan. System Flatpak operations use Flatpak’s own authorization policy. **Clean up unused Flatpak runtimes…** lets you review and select unused runtimes and extensions in the relevant installation.

For installed Snap and Flatpak components, **Uses** and **Used by** show dependencies when available. They open in the Extended inspector or next to the table in the other views. Flatpak dependency lists are scoped to the corresponding installation.

The inventory joins installed deployments to the remote update list by user/system scope, origin and typed ref (including architecture and branch). Flatpak supplies the installed version, active commit, target commit and the remote catalogue's release label. A changed commit with an unchanged reported version is a build update. An absent label, a failed catalogue refresh or a numerically older catalogue version yields an unknown target. A catalogue label is publisher metadata and can lag the actual commit. The displayed preview describes the last refresh. Flatpak resolves the transaction again when applying it.

## Formats and platform targets

The project targets Ubuntu 22.04, 24.04 and 26.04 and Debian 12 and 13. Flatpak requires version 1.12 or newer and a configured remote for catalogue search. Snap requires a running snapd and may prompt for sudo. Managed AppImages are x86-64. Network services, catalogue availability and desktop authorization affect individual transactions.

## Languages

English and Russian are the maintained interface languages. Catalan, Simplified Chinese, French, German, Italian, Portuguese, Spanish and Turkish build on translations inherited from bauh. Machine-assisted additions complete the string catalogues for the main interface, About, the tray and all five backends. These eight languages are marked as unreviewed in **Settings → General**. They have not received manual language review. Corrections from native speakers are welcome. [Translation guide](CONTRIBUTING.md#translations)

## License

The original Zlib notice by Vinícius Moreira is preserved. Dylath-Leen changes by Konkere use the same [license](LICENSE).
