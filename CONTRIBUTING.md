# Contributing to Dylath-Leen

## Report a bug

Search [existing issues](https://github.com/konkere/dylathleen/issues) before opening a [bug report](https://github.com/konkere/dylathleen/issues/new/choose). Describe the shortest steps to reproduce the issue, starting from the relevant application state. Include the expected result and what happened.

- Give the Dylath-Leen version from `dylathleen --version` and how you installed it. For a source checkout, give the commit and use `/usr/bin/python3 -m dylathleen.app --version`.
- Include the Linux distribution and version, desktop environment and session type (X11 or Wayland). For a display issue, include the interface language, theme, view, screen resolution and scaling.
- Name the backend (AppImage, Flatpak, Snap, bin or deb-get), application, installed and target versions, and the backend client version if available. Include the source or tracking channel where relevant. For Flatpak, give the installation scope, origin and ref, with commits if shown. For Snap, include the revision and channel.
- For GUI diagnostics, launch a fresh instance as your regular user and reproduce the issue.

  ```sh
  dylathleen --logs 2>&1 | tee dylathleen.log
  ```

  From a source checkout, replace `dylathleen` with `/usr/bin/python3 -m dylathleen.app`. For package operations, include the relevant part of the operation log as well. Review attachments and redact credentials, private URLs and identifying paths before posting.

## Propose a change or open a pull request

Open an issue for a feature proposal and describe the use case, affected backends and expected behavior. Discuss significant changes to the interface, package operations or architecture before implementing them.

Keep pull requests focused. Explain what changes and why, link the relevant issue if there is one, and list the tests you ran and their results. For a visible change, include a screenshot or short recording and note the language, theme and scaling used. Update the public documentation when usage changes.

Use [PEP 8](https://peps.python.org/pep-0008/) and follow the conventions in the surrounding code. Keep Python 3.10 and Qt 5/PyQt5 compatibility for Ubuntu 22.04. Add or update a regression test for behavior changes when applicable.

Update [the English changelog](CHANGELOG.md) and [the Russian changelog](CHANGELOG.ru.md) together in the same commit. Keep release versions, dates, sections, entries and technical references in sync. Leave the date open in both languages until the release date is set. Keep the inherited bauh history in the English file only.

## Set up the checkout and run from source

On a development system running Ubuntu 22.04, install the distribution packages and use the system Python. PyQt5, D-Bus and Flatpak introspection bindings come from APT.

```sh
sudo apt-get update
sudo apt-get install git dpkg-dev xz-utils flake8 fonts-dejavu-extra \
    python3 python3-pyqt5 libqt5svg5 python3-requests python3-urllib3 \
    python3-colorama python3-yaml python3-packaging python3-dbus \
    python3-gi gir1.2-gdkpixbuf-2.0 librsvg2-common gir1.2-flatpak-1.0 flatpak
git clone https://github.com/konkere/dylathleen.git
cd dylathleen
```

Run these commands from the checkout as your regular user in a graphical session.

```sh
/usr/bin/python3 -m dylathleen.app --offline
/usr/bin/python3 -m dylathleen.app --settings
/usr/bin/python3 -m dylathleen.cli.app --help
```

Use `/usr/bin/python3 -m dylathleen.app --tray` to start the tray. The source GUI uses the same user profile as the installed standard package. Use a disposable user or VM to test settings or real package operations separately. For native integration tests, install the candidate DEB and the client for the relevant backend in the test guest. The DEB supplies the system service, D-Bus policy, Polkit actions and timer.

## Run tests

From the repository root, run the unit tests and the same lint checks as CI.

```sh
QT_QPA_PLATFORM=offscreen /usr/bin/python3 -m unittest discover
flake8 --select=E9,F821,F822,F823 dylathleen tests packaging
```

For GUI changes, also check the affected screens in a graphical session across the three built-in themes and relevant views, languages, screen sizes and scaling settings. Offscreen tests complement checks in an X11 session. Run package install, remove, authorization and service-lifecycle tests in a disposable environment. Use a booted systemd VM for timer and service-lifecycle checks.

The [Build and test workflow](.github/workflows/ci.yml) runs on pull requests, pushes to `main` and manual dispatch. It checks repeatable DEB builds with SHA-256, installs and tests the package on Ubuntu 22.04/24.04/26.04 and Debian 12/13, and checks D-Bus activation, native bin and deb-get on Ubuntu 22.04, Flatpak transactions and the system service lifecycle. The build job attaches the DEB and its checksum.

## Build a DEB

The DEB builder does not require a wheel. To check Python package metadata separately, run `python -m pip wheel --no-deps --wheel-dir dist .` in a fresh virtual environment without system site packages. Reading the project metadata requires setuptools 61 or newer.

Run the builder from the checkout as your regular user. It reads the version from `packaging/control` and checks it against the application version.

```sh
./packaging/build-deb
version=$(sed -n 's/^Version: //p' packaging/control)
package="dist/dylathleen_${version}_all.deb"
dpkg-deb --info "$package"
sha256sum "$package"
```

The optional argument to `build-deb` sets the output directory. With the same sources and `SOURCE_DATE_EPOCH` (which has a fixed default), a repeated build should produce identical bytes. To test the installed package, run `sudo apt install "./$package"` in the disposable guest if you built it there. If you copied the DEB into the guest, give APT its local path. This DEB installs the standard `dylathleen` package. Verify the installed version with `dylathleen --version`.

## Translations

English (`en`) and Russian (`ru`) are maintained. The translations based on bauh for `ca`, `de`, `es`, `fr`, `it`, `pt`, `tr` and `zh` have full string coverage after machine-assisted additions. They are marked as unreviewed in the language picker and await manual language review. Corrections from native speakers are welcome.

Edit the language file in the directory that owns the string. The files are UTF-8 text with one `key=value` entry per line and a two-letter lowercase filename with no extension.

| Strings | Directory |
| --- | --- |
| Main window and settings | [`dylathleen/view/resources/locale/`](dylathleen/view/resources/locale/) |
| About dialog | [`dylathleen/view/resources/locale/about/`](dylathleen/view/resources/locale/about/) |
| Tray | [`dylathleen/view/resources/locale/tray/`](dylathleen/view/resources/locale/tray/) |
| AppImage | [`dylathleen/gems/appimage/resources/locale/`](dylathleen/gems/appimage/resources/locale/) |
| Flatpak | [`dylathleen/gems/flatpak/resources/locale/`](dylathleen/gems/flatpak/resources/locale/) |
| Snap | [`dylathleen/gems/snap/resources/locale/`](dylathleen/gems/snap/resources/locale/) |
| bin | [`dylathleen/gems/bin/resources/locale/`](dylathleen/gems/bin/resources/locale/) |
| deb-get | [`dylathleen/gems/debget/resources/locale/`](dylathleen/gems/debget/resources/locale/) |

Use the English file in that directory as the key reference. When adding, renaming or deleting a key, update the corresponding files for all ten languages. Keep keys unique and preserve substitution fields such as `{}`, `{path}` and `%s`. Keep the order of anonymous fields, and preserve HTML tags, escaped newlines and keyboard mnemonics where present. Keep each entry on one line and avoid extra equals signs because the loader splits on `=`. Run `/usr/bin/python3 -m unittest tests.view.test_localization` to check the catalogues.

Select the language in **Settings → General**, restart, and check the affected screens, including the tray or About dialog when those files change. Verify placeholders with real values and check that longer text fits at the applicable scales. Identify any machine-assisted text in the pull request and say which strings received native-speaker review. Discuss adding a language to the chooser before expanding the current set.
