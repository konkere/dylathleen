# Dylath-Leen system service

The DEB installs dylathleend and its activation, policy and timer files. Launch the desktop application as your regular user. Opening or refreshing the installed list reads both bin registries and the native deb-get registrations. User bin commands and release downloads run in the desktop account. The system service commits the selected artifact. AppImage, Flatpak and Snap continue to use their own managers.

The system snapshot lives in `/var/lib/dylathleen/inventory.json`. Readers can open it when the service is offline. The daemon replaces it atomically after inventory and after transactions. Each refresh rereads local state. Network results can be reused for five minutes when the installed versions, system bin entries and selected recipes match. A failed source keeps the last candidate for the same installation and marks the row stale. A changed installation invalidates its old candidate. The interactive native catalogue refresh remains available for fetching new recipe definitions.

## Authorization over SSH

Connect with `ssh -X -t host` and run `dylathleen` in the foreground as your regular user. Dylath-Leen registers `pkttyagent` on the SSH host as a fallback for the graphical Polkit agent. If the fallback handles authorization, enter the password in the SSH terminal. Closing the GUI ends the terminal agent.

If authorization fails, the GUI reports a missing TTY or `pkttyagent` when applicable. A Polkit denial stops the bin or deb-get update queue without another password prompt. An individual package update error is reported and the queue continues.

## Periodic checks

Choose **Settings → General → Update check interval**. The default is 60 minutes. Zero disables periodic checks, and positive values can range from 5 through 10080 minutes. On a systemd host with the DEB installed, the configured system timer determines the interval for every desktop account. Changing it requires Polkit authorization. The running tray reads the new value within five seconds, or after the check already in progress. Source installs without the system timer use the local setting. Older tray-only settings yield to the shared default or the configured system timer.

The `dylathleen-refresh.timer` unit checks system bin and deb-get even when the GUI and tray are closed. The default hourly calendar timer catches up after downtime. The tray checks user bin, AppImage, Flatpak and Snap and reads the service snapshot for system bin and deb-get. The bin, GitHub release and Snap update caches use the configured interval. The tray and main window share Snap candidates from snapd. A changed installation revision or tracking channel clears the associated cache match. The AppImageHub catalogue keeps its separate 60-minute lifetime. Manual operations, including successive deb-get checks, remain available.

Dylath-Leen applies selected Snap updates on the snaps' existing tracking channels and reads operation progress and the resulting revisions from local snapd. Snap's automatic refresh schedule remains under snapd control.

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
| Bin | Polkit-protected install, update, pin, unpin, remove or directory migration |
| DebGet | Polkit-protected native package or catalogue operation with a validated package list |
| Recipe | Polkit-protected local recipe editing, history and restore |
| ConfigureTimer | Polkit-protected interval change or disable |

The timer service submits an online refresh. If a transaction is running, the daemon queues one refresh and starts it when the transaction finishes. Requests share the job number and any online request enables network checks for that job. The timer service reports that the request was accepted. Read `GetOperation` for the final outcome.

The service validates the bus-assigned unique sender name with Polkit. It serializes system jobs, retains 32 recent operation states in memory, and exits after about a minute without work. A private Unix socket carries the deb-get token, progress, APT plan and responses. Closing the window after confirming a plan leaves the service in charge of the approved transaction. Further prompts require a connected client and expire after three minutes.

### Security review

- **Input to root.** Executable paths and the service environment are fixed. Native operations require an executable `/usr/bin/deb-get` on a root-controlled path with no symlinks. The helper accepts package upgrades without a version or digest allowlist. The installed guard is copied into an owner-only transaction directory on the package filesystem. Each guard must successfully execute a probe using the transaction's Python helper. The native command search path contains a single private directory. It includes each guarded program once and excludes the system APT binaries under those names. Missing, inaccessible or non-executable guards stop the transaction before the native command starts.
- **APT scope.** The helper validates registered names, the package identity of downloaded DEBs, action-specific arguments and the simulated removals. The live pre-dpkg hook checks removals again. The user must approve the plan. Bulk upgrade uses `--dg-only`. Explicit native update keeps `DISABLE_APT=y` and `DEBGET_CACHE_RTN=0`. Each guarded package mutation requires the pre-dpkg hook. The private search path routes native APT calls through the guard. A private `APT_CONFIG` also rejects direct APT index updates and dpkg invocations from APT when they inherit the native process environment. The guard starts authorized APT commands with its own environment. An authorized Bash recipe, its child programs and DEB maintainer scripts run with root privileges and can replace their environment or invoke dpkg directly. Review and trust these inputs before authorizing execution.
- **Background execution.** A transient systemd service gets a dynamic UID, a private tmpfs cache and a read-only working copy of the selected recipes and registrations. The worker uses `deb-get show`, local APT candidate lookup and bin dry runs. In the Bash process that runs `show`, calls to `sudo` run as the same dynamic UID, including writes to the private cache. The real sudo and doas binaries are hidden, and `NoNewPrivileges` remains enabled. Its filesystem view includes distribution programs, CA certificates, DNS configuration, local APT index data and dpkg status. Network sockets are restricted to IPv4 and IPv6. Source lookups can contact network endpoints accessible to the machine. The worker has CPU-time-independent wall-clock, task, memory and output limits. The daemon accepts only known installed keys and bounded version strings as returned data. It compares the inventory and recipe fingerprint again before publishing.
- **Credentials.** The background credential is read by the broker. It sends authenticated requests only to the fixed HTTPS GitHub API origin, disables redirects and bounds the response size. The worker receives filtered release metadata. The public snapshot excludes credentials, unknown bin fields and URLs containing credentials or query strings. Transaction diagnostics travel on the private socket with the supplied token redacted.
- **System bin.** The daemon accepts sealed artifact descriptors, verifies the expected registry entry and SHA-256, and preserves the native helper's locking, ownership, path and rollback checks. New destinations can use `/usr/local/bin` or `/opt/<directory>/bin`. Matching unmanaged executables are registered in place. A different file requires explicit confirmation bound to its SHA-256. Updates to an existing HTTPS source keep its origin and, on supported forges, its repository. To replace a repository, explicitly remove the registered application and authorize a new installation. Background checks only report versions. The system bin executable remains on its validated filesystem when exposed read-only to the worker, including after migration. Existing system registry directories remain eligible. Administrators may allow additional absolute directory paths, one per line in the root-controlled file `/etc/dylathleen/bin-directories`.
- **Package lifecycle.** Upgrades reload unit metadata and keep the running service and its active child alive. The private helper and guard copies survive unpack. Package removal stops the timer. Purging removes the service snapshot and the interval override created by the service. User launch profiles and manager settings are stored separately.

The integration harnesses are destructive to their test guest. Run `packaging/check-backend.py` only in a disposable Jammy container and `packaging/check-system-service.py` only in a disposable systemd VM with the previous and candidate Dylath-Leen DEBs and upstream deb-get 0.4.7 and 0.4.8 DEBs. These versions are regression fixtures. The harnesses cover authorization, native package and bin transactions, guard failures, self-update, stale checks and timer configuration.
