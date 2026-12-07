# Dylath-Leen system service

The DEB installs dylathleend and its activation, policy and timer files. Launch the desktop application as your regular user. Opening or refreshing the installed list reads both bin registries and the native deb-get registrations. User bin commands and release downloads run in the desktop account. The system service commits the selected artifact. AppImage, Flatpak and Snap continue to use their own managers.

The system snapshot lives in `/var/lib/dylathleen/inventory.json`. Readers can open it when the service is offline. The daemon replaces it atomically after inventory and after transactions. Each refresh rereads local state. Network results can be reused for five minutes when the installed versions, system bin entries and selected recipes match. A failed source keeps the last candidate for the same installation and marks the row stale. A changed installation invalidates its old candidate. The interactive native catalogue refresh remains available for fetching new recipe definitions.

## Authorization over SSH

Connect with `ssh -X -t host` and run `dylathleen` in the foreground as your regular user. Dylath-Leen registers `pkttyagent` on the SSH host as a fallback for the graphical Polkit agent. If the fallback handles authorization, enter the password in the SSH terminal. Closing the GUI ends the terminal agent.

If authorization fails, the GUI reports a missing TTY or `pkttyagent` when applicable.

## Selected updates

The main window shows one confirmation for the selected updates across package managers. deb-get and system bin share one Polkit check. It runs before any package is updated. The broker binds the authorization to the selected targets and to the caller's private D-Bus connection. It allows each target to start once and discards the authorization when the selection is exhausted, the connection closes or one hour elapses. If the authorization expires during a long download, the next system write requests fresh Polkit authorization for the remaining targets and reuses the downloaded file. An authorization denial stops the selection. An individual package error is reported and independent updates can continue.

bin runs a short information or registry command for up to 60 seconds. Installations and updates can run as long as bin or its children keep reading data or writing files. A period of 180 seconds without I/O stops the staged process. **Cancel** stops bin and its child process group before the staged file replaces the installed executable. A system write that has already started can finish, and Dylath-Leen reloads the installed state when the update operation ends.

Snap uses its own sudo check. The GUI uses the password during the current upgrade, including optional disk trim. Flatpak uses its own system helper and Polkit actions, and groups selected refs by installation. The system service's authorization covers deb-get and system bin. Flatpak may therefore request independent authorization for its system operations. Native licence questions and choices such as a changed bin release asset still require an explicit answer.

## Periodic checks

Choose **Settings → General → Update check interval**. The default is 60 minutes. Zero disables periodic checks, and positive values can range from 5 through 10080 minutes. On a systemd host with the DEB installed, the configured system timer determines the interval for every desktop account. Changing it requires Polkit authorization. The running tray reads the new value within five seconds, or after the check already in progress. Source installs without the system timer use the local setting. Older tray-only settings yield to the shared default or the configured system timer.

The `dylathleen-refresh.timer` unit checks system bin and deb-get even when the GUI and tray are closed. The default hourly calendar timer catches up after downtime. The tray checks user bin, AppImage, Flatpak and Snap and reads the service snapshot for system bin and deb-get. The bin, GitHub release and Snap update caches use the configured interval. The tray and main window share Snap candidates from snapd. A changed installation revision or tracking channel clears the associated cache match. The AppImageHub catalogue keeps its separate 60-minute lifetime. Manual operations, including successive deb-get checks, remain available.

Dylath-Leen applies selected Snap updates on the snaps' existing tracking channels and follows each change ID until snapd reports a result. It reconnects when snapd becomes unavailable and checks for overlapping changes before submitting another refresh. **Cancel** stops observation. The Snap change can continue, and **Observe pending Snap changes** reconnects to its saved ID. Snap's automatic refresh schedule remains under snapd control.

The same interval can be set via D-Bus. The reply contains the operation number.
```sh
busctl call ru.konkere.DylathLeen1 /ru/konkere/DylathLeen1 ru.konkere.DylathLeen1 ConfigureTimer u 120
```

The foreground deb-get transaction can use the desktop user's existing GitHub token. For scheduled checks an administrator can place a dedicated read-only GitHub credential in `/etc/dylathleen/github-token`. The file must belong to root with mode 0600 and root-controlled parent directories. The daemon supplies release metadata to recipes using a literal GitHub repository and the native default or latest release selector. Dynamic selectors and other hosting services use their native anonymous network requests inside the worker. System bin dry runs use a root-controlled, publicly executable bin from `/usr/local/bin`, `/usr/bin` or its registered system location after migration.

## Service interface and trust boundaries

The system bus name and interface are `ru.konkere.DylathLeen1`, with object path `/ru/konkere/DylathLeen1`. Use `busctl introspect` for the installed method signatures.

| Method | Access and behavior |
| --- | --- |
| GetInventory | Public bin fields, installed deb-get versions, update candidates and stale keys |
| Refresh | Local inventory, with an optional unprivileged network check. Requests share a refresh job, which can wait for an active transaction |
| GetOperation | Operation kind, status and a public diagnostic for a returned operation number |
| BeginUpgrade | One Polkit check for the specified deb-get names and system bin registry keys |
| Bin | Polkit-protected install, update, pin, unpin, remove or directory migration. Selected upgrades use BeginUpgrade on the same connection |
| DebGet | Polkit-protected native package or catalogue operation. Selected upgrades use BeginUpgrade on the same connection |
| Recipe | Polkit-protected local recipe editing, history and restore |
| FlatpakLauncher | Polkit-protected save, removal or cleanup of generated Flatpak commands in `/usr/local/bin` |
| ConfigureTimer | Polkit-protected interval change or disable |

The timer service submits an online refresh. If a transaction is running, the daemon queues one refresh and starts it when the transaction finishes. Requests share the job number and any online request enables network checks for that job. The timer service reports that the request was accepted. Read `GetOperation` for the final outcome.

The service validates the bus-assigned unique sender name with Polkit. It serializes system jobs, retains 32 recent operation states in memory, and exits after about a minute without work. A private Unix socket carries the deb-get token, progress, APT plan and responses. Closing the window after confirming a plan leaves the service in charge of the approved transaction. Further prompts require a connected client and expire after three minutes.

### Security review

- **Input to root.** Executable paths and the service environment are fixed. Native operations require an executable `/usr/bin/deb-get` on a root-controlled path with no symlinks. The helper accepts package upgrades without a version or digest allowlist. The installed guard is copied into an owner-only transaction directory on the package filesystem. Each guard must successfully execute a probe using the transaction's Python helper. The native command search path contains a single private directory. It includes each guarded program once and excludes the system APT binaries under those names. Missing, inaccessible or non-executable guards stop the transaction before the native command starts.
- **APT scope.** The helper validates registered names, downloaded DEB identities, action-specific arguments and simulated changes. The selected-upgrade confirmation covers upgrades of selected packages and installation of new dependencies. The pre-dpkg hook rechecks the affected packages and versions before execution. Other APT mutations still require individual plan approval. Native commands use `DISABLE_APT=y`. The private search path routes APT calls through the guard, and a private `APT_CONFIG` blocks direct APT index updates and commits when they inherit the native environment. Authorized Bash recipes and DEB maintainer scripts run with root privileges and can replace their environment or invoke dpkg directly. Review and trust these inputs before authorizing execution.
- **Background execution.** A transient systemd service gets a dynamic UID, a private tmpfs cache and a read-only working copy of the selected recipes and registrations. The worker uses `deb-get show`, local APT candidate lookup and bin dry runs. In the Bash process that runs `show`, calls to `sudo` run as the same dynamic UID, including writes to the private cache. The real sudo and doas binaries are hidden, and `NoNewPrivileges` remains enabled. Its filesystem view includes distribution programs, CA certificates, DNS configuration, local APT index data and dpkg status. Network sockets are restricted to IPv4 and IPv6. Source lookups can contact network endpoints accessible to the machine. The worker has CPU-time-independent wall-clock, task, memory and output limits. The daemon accepts only known installed keys and bounded version strings as returned data. It compares the inventory and recipe fingerprint again before publishing.
- **Credentials.** The background credential is read by the broker. It sends authenticated requests only to the fixed HTTPS GitHub API origin, disables redirects and bounds the response size. The worker receives filtered release metadata. The public snapshot excludes credentials, unknown bin fields and URLs containing credentials or query strings. Transaction diagnostics travel on the private socket with the supplied token redacted.
- **System bin.** The daemon accepts sealed artifact descriptors, verifies the expected registry entry and SHA-256, and preserves the native helper's locking, ownership, path and rollback checks. New destinations can use `/usr/local/bin` or `/opt/<directory>/bin`. Matching unmanaged executables are registered in place. A different file requires explicit confirmation bound to its SHA-256. Updates to an existing HTTPS source keep its origin and, on supported forges, its repository. To replace a repository, explicitly remove the registered application and authorize a new installation. Background checks only report versions. The system bin executable remains on its validated filesystem when exposed read-only to the worker, including after migration. Existing system registry directories remain eligible. Administrators may allow additional absolute directory paths, one per line in the root-controlled file `/etc/dylathleen/bin-directories`.
- **Flatpak commands.** The service validates the command name and exact Flatpak ref, derives the creator from the bus, and generates a POSIX script for `/usr/bin/flatpak`. The client supplies neither a destination path nor script text. The executable runs with the invoking user's permissions. Creation checks for conflicts with installed commands. Edit and removal require the original creator, the current revision, and intact ownership metadata and checksum. Cleanup after Flatpak removal requires authorization for the system directory. For a shared system deployment the service also checks that the exact ref is absent before pruning matching intact commands. User deployments are scoped to the caller's commands.
- **Package lifecycle.** Upgrades reload unit metadata and keep the running service and its active child alive. The private helper and guard copies survive unpack. Package removal stops the timer. Purging removes the service snapshot and the interval override created by the service. User launch profiles and manager settings are stored separately.

The integration harnesses are destructive to their test guest. Run `packaging/check-backend.py` only in a disposable Jammy container and `packaging/check-system-service.py` only in a disposable systemd VM with the previous and candidate Dylath-Leen DEBs and upstream deb-get 0.4.7 and 0.4.8 DEBs. These versions are regression fixtures. The harnesses cover authorization, native package and bin transactions, guard failures, self-update, stale checks and timer configuration.
