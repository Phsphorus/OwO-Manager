# OwO Manager

The planned 3.2 rebrand and security work is documented in [SteamOS Desktop Extensions / spm](docs/SPM_3_2.md). The proposed security modes and KDE Discover integration are not implemented. This independent project is not an official Valve product.

A SteamOS package manager that installs Arch packages and external Linux software in user-selected storage, while preserving the stock read-only operating system. Licensed under [Apache-2.0](LICENSE).

**Development notice:** `main` is now the 3.0.0 development line, not a stable release. The last working 2.6.4 nightly checkpoint is [`4a3497d6def3`](https://github.com/Phsphorus/OwO-Manager/commit/4a3497d6def351659462b6db057d3068c1ee68d5), verified on the original SteamOS installation for Flatpak setup and both storage destinations. It was not a fully regression-tested stable release. See [the 3.0 plan](OWO_3.md).

`owo replication self-test MOUNT [REPLICA]` exercises the copy primitives using small synthetic files in newly created temporary directories on the selected writable mounted filesystem or two distinct writable mounted filesystems. It checks no-overwrite behavior, image exclusion, checksum verification, repeatability, single-file selection, and resuming an artificially interrupted file copy with an in-memory test journal. It removes only its own identified test files and reports any temporary directory it cannot remove. It does not remount a read-only disk or test full-volume copying, concurrent writers, actual process crashes, or failover.

Nightly includes experimental `owo replication copy-missing SOURCE REPLICA --apply`: it writes new regular files to a verified writable replica, checks copied bytes with SHA-256, and never intentionally overwrites or deletes existing entries. The source may be read-only; the replica must be writable. It excludes the active image by inode, refuses nested mounts and checks open mount identities. This is only a partial online bulk copy: existing regular files are compared by size and SHA-256 while differing or non-regular entries are left untouched; symlinks and other non-regular source entries are skipped, file ownership/permissions/timestamps and hardlink relationships are not preserved, and the image is not copied. A running source is not a consistent snapshot and the result cannot be promoted. At least 2 GiB of free space is reserved on the destination. Interruption can leave new files and temporary files behind. `owo replication jobs` and `owo replication resume ID --apply` provide a user-owned recovery journal and identity-checked rescan; they do not fence other writers. Metadata exports include these journals, but staged extraction does not install or validate them for live recovery. This operation writes data and requires separate real NTFS3 testing before use on irreplaceable data.

Experimental `owo replication copy-snapshot SOURCE REPLICA RELATIVE_FILE [--to DESTINATION] [--manifest FILE] --apply` uses the same checks and recovery journal to copy one separately prepared regular file to a new path on the replica. Its source may be a different filesystem from the active image, which must still be observable for exclusion. Without `--to`, the relative source path is used. If supplied, the image manifest's expected size and checksum are pinned in the job and must match before publication and on resume. It refuses the active image and existing targets. The manifest is not authenticated, and it does not create a snapshot, establish filesystem consistency, or enable failover; real two-drive testing remains necessary. See [replication design and status](docs/REPLICATION.md).

`owo storage metadata export FILE` creates a private archive of visible OwO configuration, registries, transaction/growth and replication job journals, rootless Podman storage configuration and `/etc/fstab` under OwO's operation lock. Versions 1 and 2 archives remain readable. `owo storage metadata inspect FILE` checks its per-file checksums; `owo storage metadata unpack FILE NEW_DIRECTORY` extracts validated metadata to a new staging directory without installing it. The archive may contain sensitive paths, package data and filesystem credentials from fstab. It does not include the software image, app data, system mount units, the privileged host helper or an automatic restoration procedure, and it is not a complete backup. Keep the archive separate from the drive being moved. `owo storage metadata compare FILE` reports differences without restoring them. `owo storage metadata plan FILE IMAGE` also compares a selected image signature with the archive's configured filesystem UUID. A match does not prove image integrity, authoritative status, or readiness for activation; neither command changes state.

`owo storage metadata restore-file FILE ENTRY --apply` restores one explicitly selected missing user-owned file from a trusted metadata archive to its normal location. Use `owo storage metadata inspect FILE` to list entry names. It never overwrites a differing file, accepts an identical existing file on retry, validates supported journal formats, and uses the OwO operation and replication locks. It does not restore `/etc/fstab`, install mount units, verify a copied image, or restore the rest of the archive automatically. An interrupted process can leave an `.owo-restore-*` temporary file; inspect it before removal. Archive checksums are not signatures, so select a backup you trust and verify its storage paths against the intended system.

`owo storage metadata restore-all FILE --apply` restores all captured user-owned metadata from a trusted archive. It preflights every file and refuses to overwrite different existing metadata or merge uncaptured transaction and replication records. A durable journal pins the archive contents; if interrupted, rerun the command with the same archive, or an identical copy at another path. `owo storage metadata restore-status` shows the original archive path and recovery instructions. Until the restore completes, OwO blocks its normal operations; the standard SteamOS updater remains available with a compatibility warning. If necessary, `owo storage metadata restore-abandon --keep-files` clears the journal and keeps every file already restored, which can leave a partial set. Files are installed one by one using exclusive atomic publication. A crash may leave private `.owo-restore-*` temporary files for inspection. `/etc/fstab`, software data, mount units and root helpers are not restored by this command.


`owo storage adopt inspect PATH` inventories a user-selected mounted directory or image, including an externally assembled RAID volume. For image files, it probes the filesystem signature and reports visible host-side recovery journals. It does not adopt the storage, verify filesystem integrity, alter mounts, or change settings. Whole-storage migration and adoption remain unimplemented; `.owo` bundles cover individual environment snapshots, not shared home, bind mounts, or Flatpak data.

`owo storage image-manifest create IMAGE MANIFEST` records the size and checksum of an image into a new private manifest; `owo storage image-manifest verify IMAGE MANIFEST` compares a later copy without needing the original present. These commands read the full image, can take hours, and never mount or modify it. A matching checksum is evidence of matching observed bytes, not proof of an offline-consistent filesystem, authenticity, authority, or readiness to activate. Keep the manifest separately and use it only with sources you trust.

The nightly build includes `owo replication inspect SOURCE_MOUNT REPLICA_MOUNT`, a read-only inventory of two mounted filesystems and the active software image when detectable. It does not register disks, copy or delete files, switch mounts, or enable failover. See [replication design and status](docs/REPLICATION.md). `owo replication compare SOURCE_MOUNT REPLICA_MOUNT` uses host rsync in mandatory dry-run/checksum mode to report prospective differences and deletions, excluding the identified active software-image path. It copies and deletes nothing. It rejects nested mounts and rechecks identities afterward. It can take many hours and produce a large list; live files may change, special files and metadata are not fully compared, and its output cannot authorize a real sync or failover. The comparison requires host rsync.


## Install

SteamOS 3.5+ with working Python 3, Bash, Podman, Distrobox and util-linux is required. From a reviewed checkout or downloaded source archive:

```sh
bash install.sh
```

Open a new terminal, then run `owo` or `owo install htop`. OwO asks one setup question: **Offload directory:**. Enter a mounted writable absolute directory (or `~/path`), such as `/run/media/deck/FilesA/db/Software/Software/Linux`. OwO creates an exclusive `OwO` subdirectory, saves the chosen path and volume identity, initializes its own rootless Podman storage, and creates an Arch Distrobox named `owo-arch`. Subsequent commands do not ask again. An interrupted container download can be retried with `owo setup` or another install command.

- ext4, btrfs and XFS: software resides directly in the selected `OwO` directory. No administrator authorization is needed for storage setup.
- NTFS (ntfs3/ntfs-3g): OwO creates an initially allocated 32 GiB `OwO/Software.img` and formats that new file as ext4, using `mkfs.ext4` and `blkid`. Administrator authentication is required to configure an on-demand systemd mount at `/var/mnt/owo-UID`, using `nosuid,nodev`. Only choose a trusted local drive. Never replace or externally edit a mounted image. Image expansion for new installations is not yet automated.
- The selected backing filesystem must already be mounted at the same location. If a removable or desktop-mounted disk is absent after reboot, mount it normally first. OwO verifies its identity and refuses to fall back to the system SSD. OwO does not format drives, overwrite an existing `OwO` directory, rewrite fstab, or move existing Podman containers.

This is a development implementation: new-machine runtime tests on SteamOS (including NTFS loop mounts, KDE exports, and A/B update persistence) remain necessary. Missing prerequisites are reported instead of automatically unlocking or replacing host packages. Unconfigured `owo help`, `owo version`, `owo config` and `owo status` do not provision storage. A first `owo` without arguments in a terminal, `owo setup`, or an installation command starts setup.

## Commands

```sh
owo setup
owo install gcc
owo install --host PACKAGE # optional native helper
owo install --offload PACKAGE
owo install aur:NAME
owo install ./app.pkg.tar.zst
owo install ./app.AppImage
owo build ./PKGBUILD
owo import NAME ./binary
owo uninstall PACKAGE
owo update
owo shell
owo run COMMAND
owo status
owo config
owo config auto-update off
owo config auto-update on
owo self-update
owo self-update nightly
owo doctor
owo doctor --repair
owo logs 50
owo version
```

Package files and build inputs are installed into the chosen storage. AUR and local build recipes execute user-level code with access to the shared home directory: inspect recipes and their sources before approving. Applications are exported where possible; AppImages run with host compatibility requirements. The optional `--host` native SteamOS operations (`-C:` remains a compatibility alias) require the existing privileged `/home/.pkg-host/hostctl` helper; core setup does not install it or create a host package restoration service; Flatpak integration is explicitly enabled with `owo flatpak setup`. The core container setup needs none of those.

## Existing pkg/OwO installations and development

A recognized pkg 2.2 installation is backed up and replaced with a compatibility symlink to `owo`; its existing mounts, container, package registry, and exports are retained. Existing OwO installations can be explicitly updated from a reviewed development checkout using `bash install.sh --dev`. This backs up the previous executable, preserves its configuration, and disables automatic manager updates. Do not remove your existing storage configuration to try first-run setup on a live installation.

## Updates and release policy

Automatic manager checks are enabled by default, once per 24 hours when running a package-changing command. There is no background updater. `owo config auto-update off` prevents automatic checks and replacement; `owo self-update` is an explicit request even with auto-updates off. `owo update` still updates Arch packages. Configuration lives at `~/.config/owo/config.json`; new installs also use a private `~/.config/owo/storage.conf` instead of changing the default Podman storage configuration.

The updater accepts only a higher stable `vMAJOR.MINOR.PATCH` GitHub Release from `Phsphorus/OwO-Manager` with exactly one uploaded asset named `owo`, matching size, GitHub SHA-256 digest, Python syntax, and embedded version. It backs up the previous executable to `~/.local/bin/owo.previous`, then atomically replaces it. Offline failures do not block normal package operations. HTTPS and GitHub release metadata are the trust root, not independent release signing.

### Nightly development updates

`owo self-update nightly` explicitly downloads `owo` from the current `main` commit, even when `auto-update` is off. It pins the commit before fetching the file, verifies its Git blob hash, validates the repository identifier, Python syntax and version, refuses lower versions, and supports changed source with an unchanged version number. It uses the same atomic replacement and `owo.previous` backup as stable updates. `owo self-update` (or `owo self-update stable`) still selects published stable releases. Nightly updates never change the auto-update setting and are never automatically selected; use `owo config auto-update off` to prevent stable updates replacing your development copy. Both channels trust GitHub and HTTPS, not independent cryptographic signatures. Nightly source may be less tested than a release.

`owo self-update check stable` and `owo self-update check nightly` check the selected channel without installing a candidate or changing update settings. These checks use the same GitHub/HTTPS trust source and are not independent release signatures.

`owo system-update compatibility` gives an advisory warning or error with specific observations and next steps. Optionally pass `--baseline FILE` to compare a previously saved inspection; without a baseline it does not claim that SteamOS changed. `owo system-update log` prints the same diagnostic report; add `--save /absolute/path/report.json` to create a private file without overwriting an existing file. The report is a current, limited inspection, not a complete historical log or a guarantee that its suggested steps identify the root cause. The user remains free to use the standard SteamOS updater; these commands neither start nor prevent an OS update.

`owo system-update prompt --preview` opens a manually invoked KDE dialog if `kdialog` and a desktop session are available. Its check action checks stable or nightly without installing; its log action displays findings when an error is reported. Selecting Continue explains how to return to the standard SteamOS updater; it does not initiate an update. This preview is not connected to SteamOS update events and may not be present on all desktops.

`owo system-update start` opens the same compatibility dialog with a working Continue action. After the user chooses Continue, it invokes the root-owned `/usr/bin/atomupd-manager update` through SteamOS's standard update daemon, with updater progress and any authorization prompts in the terminal. SteamOS determines whether an update is available and whether a reboot is required; OwO does not automatically reboot or report that an update was installed based solely on the manager's exit status. Checking OwO releases can optionally install an available stable or nightly update after confirmation, then reopens the dialog using the updated executable. Cancel, checking OwO releases, and viewing the report do not start an OS update. `owo system-update install-launcher` adds a user-owned **SteamOS Update (Desktop Extensions)** application-menu entry, without replacing an existing entry. It opens a terminal for the standard updater's progress. This is an additional update entry point: updates started through Steam Settings or other tools do not pass through this dialog.

The preview's Steam icon is adapted from [Simple Icons](https://simpleicons.org/) (CC0 1.0); its question mark indicates an extension compatibility question, not a confirmed SteamOS failure. Steam is a Valve trademark; this project is not affiliated with Valve.

`owo system-update rehearsal start` saves a private, user-owned baseline of the current boot ID, RAUC slot identity and update-path fingerprint. `owo system-update rehearsal status` compares live observations with that baseline across processes or reboots. It refuses to replace an existing baseline and reports recovery as blocked. These records are only a diagnostic rehearsal: they are not a privileged update transaction, do not establish staging success, and do not install an update hook or block SteamOS updates. Both commands may activate the RAUC service and require complete RAUC and systemd inspection.

`owo system-update readiness` gathers diagnostic evidence from the real RAUC client (`rauc status --output-format=json`), systemd metadata and the current boot ID, and reports missing recovery evidence. It exits nonzero because real recovery and enforcement are not implemented. The status query and read-only D-Bus `Operation` property query can activate the RAUC service. The operation is a momentary observation, not a lock or proof that an update is safe. After the status query, the report attempts to inspect the running service's bounded command line and reports whether an explicit RAUC configuration argument was observed. Only conventional configuration paths are identified; other argument values are hidden. Permission errors, process changes, ambiguous arguments or unavailable data are reported as unavailable. This is not an executable attestation and does not prove which configuration was loaded. The command does not install updates, change slots or invoke handlers. Its denial does not prevent SteamOS from updating.

The separately invoked update-inspection comparison reports whether live argument observations were comparable; older baselines may not contain them. It reports a partial match when live observations or hidden argument values cannot be compared. Nonstandard configuration paths and option values are intentionally not compared or disclosed. Rehearsal baselines still fingerprint file and unit metadata only; they do not include live process arguments. On the observed SteamOS build, the stock wrapper can select a custom RAUC configuration via its environment, and the stock pre-install handler stops active timers. Future integration must account for the effective service configuration, preserve the user's choice to use Valve's updater, and verify cleanup if a chained stock handler fails; current diagnostic commands do none of those things automatically.

The inspection also reports the status and entry count of the root-owned `/run/rauc/active-timers` marker when safely readable. Its presence could mean an update is in progress or cleanup is incomplete; its absence does not prove that timers are running. `owo system-update timers` can separately list the recorded timer names and their observed systemd states; names can reveal local configuration if the output is shared. It refuses incomplete or changing marker data. Neither command changes the marker or timer states, and the observations do not establish that an update is idle or authorize restarting timers.

The nightly build includes `owo system-update self-test`. It runs a simulated update coordinator against temporary on-disk journals, covering successful staging, a rejected safety check, a failing fake handler, and interruption recovery. It reports the simulated event histories and removes the temporary files. This is a development test only: it does not intercept or block real SteamOS updates, install a RAUC hook, rename an account, or verify that an update or account migration is safe. `owo system-update inspect` and `owo account preflight NEW_NAME` provide read-only inventories.


Users upgrading from 2.3 or 2.4 need to install the new manager once from a reviewed checkout with `bash install.sh --dev` before the nightly command is available. This preserves the existing configuration and explicitly disables automatic stable updates.

### Diagnostics and local logs

`owo doctor` checks the configuration, package registry, expected filesystem, container storage, container state, package database (`pacman -Dk`), tracked packages and registered desktop launchers. On legacy installs it also checks the compatibility symlink and optional native host restoration timer. It may trigger an existing automount while checking the filesystem, but does not start containers or rebuild launchers without `--repair`.

`owo doctor --repair` can regenerate a missing private storage configuration after verifying the original filesystem and container directory, start an existing stopped container, refresh managed package exports, and restore a missing legacy `pkg` symlink. It backs up the existing export registry before refreshing it. It never formats or replaces drives, creates a replacement container, reinstalls missing packages, rewrites fstab, deletes Pacman locks, or performs automatic privileged repairs. Missing or damaged storage, database corruption, imported standalone application files, and broken system mount units may require manual recovery. A failed check exits nonzero. These are infrastructure diagnostics, not a full filesystem integrity check.

`owo logs` shows the last 50 operation events; `owo logs N` accepts 1–500. The local JSON Lines history at `~/.local/state/pkg/operations.jsonl` persists across terminal sessions and reboots, with one 4 MiB rotated backup. Entries include UTC time, action, version, process ID, elapsed time, completion or failure, package-name targets where applicable, and successful update provenance. Arbitrary paths, application-launch arguments, subprocess output, and environment variables are not recorded. Nothing is uploaded. An unmatched start event can indicate interruption or a crash; see the original terminal output or retained build logs for detailed errors.

### Maintainer release workflow

1. Run `python3 -m unittest -v test_updater.py test_setup.py test_doctor.py test_ntsync.py test_storage.py test_progress.py test_exports.py test_flatpak.py test_env.py test_snapshot.py test_routes.py test_planner.py test_bundle.py test_lifecycle.py` and `bash -n install.sh`.
2. Test the clean-machine storage initialization and existing-install migration on actual SteamOS. Verify package installation, exports, reboot, and A/B behavior before distributing.
3. Commit reviewed source, create a stable GitHub Release with the matching version tag, and attach the actual `owo` executable as the `owo` asset (not a ZIP). The main branch alone is never used for automatic updates. Nightly updates are explicitly requested.

Rollback: disable automatic updates and restore the previous executable atomically with no operation running. Do not remove storage directories or mounted images during rollback. For an interrupted first-run before configuration was saved, inspect the newly created `OwO` directory and any mount units rather than rerunning over unknown data.

## Host NTSync compatibility (2.6)

OwO checks the host and unprivileged container user can open `/dev/ntsync` before installing Wine, Wine Staging, yabridge, yabridgectl, winetricks or ntsync-autoload, and before upgrading containers that already have these packages or `owo-host-ntsync`. If `pacman -T NTSYNC-MODULE` is unsatisfied, OwO creates a metadata-only local package `owo-host-ntsync` inside the selected container. This avoids pulling an Arch kernel that the container cannot boot. Existing providers are respected. No signature policy, host module, permissions, device passthrough or kernel is changed. `owo doctor` reports device access and dependency status; repair does not fabricate a provider.

If access is missing, fix host support or container device exposure before retrying. The check is targeted, not a general dependency resolver: unrelated packages that transitively introduce Wine and arbitrary AUR recipes may still need an explicit `owo install wine` first. Native `--host` operations are unchanged.

## Shared application storage (2.6.1)

Run `owo storage-path` to print a verified writable absolute path usable on both the SteamOS host and the OwO container. OwO checks the configured filesystem UUID and compares device and inode identity as the unprivileged container user; it does not confuse the Podman storage directory with the application-data root. For the legacy `/mnt/Linux` layout on SteamOS, the canonical path is normally `/var/mnt/Linux`. If the legacy alias is missing inside the container, OwO attempts to add a non-overwriting symlink only when `/mnt` is a root-owned directory on the container's own overlay. Existing files, symlinks and mounts are never replaced. No host mount or root changes are made. Normal package operations and `owo doctor --repair` also attempt the alias repair; plain `owo doctor` reports without repairing. The canonical path remains usable if the legacy alias cannot safely be created. Custom storage locations are verified without creating arbitrary aliases; if they are not exposed at a common path, OwO reports the problem instead of recreating the container. No arbitrary command arguments are rewritten.

Example: `DATA=$(owo storage-path) && mkdir -p "$DATA/Audio"`.

### 2.6.2

Recognizes native overlay and FUSE overlayfs container roots for the legacy alias repair. A missing or conflicting optional legacy alias produces a warning, not a failed doctor check, when the common storage path is verified. Failure to verify shared storage remains an error.

### 2.6.3 — Operation progress

Storage-path lookup, package preparation, export scanning, desktop export, KDE cache rebuilding and manual updates report their current stage on stderr, with a five-second elapsed-time heartbeat for slow stages. Export scanning prints real package counts. `owo storage-path` still prints only the verified path on stdout and avoids Distrobox entry when the existing container is already running. Waiting messages do not imply that the underlying process is making forward progress, and long operations are not automatically killed.

### Flatpak / Discover destinations (development)

For an existing offloaded user Flatpak repository, run:

```bash
owo flatpak setup
owo flatpak status
owo flatpak install org.videolan.VLC
owo flatpak install --host org.videolan.VLC
owo flatpak install --offload org.videolan.VLC
```

Discover displays the user Flathub source as **OwOffload (user)** and the system source as **Host**. Choose OwOffload as the default source in Discover Settings if it is not already selected. Host verification recognizes both a native /var repository and SteamOS's stock /home/.steamos/offload/var/lib/flatpak bind mount; both CLI destinations delegate to native Flatpak; `--offload` is explicit, and `--host` selects the native system installation. The old `-C:` flag is accepted for compatibility; conflicting flags are rejected for Arch and Flatpak commands. User application data under `~/.var/app` is unchanged.

Existing legacy bind mounts are reused after verifying the filesystem UUID and directory identity. On a fresh isolated installation, explicit `owo flatpak setup` can provision a persistent systemd bind automount for an absent or empty user repository, create the user Flathub remote if missing, and apply the two titles. The root-owned empty mountpoint and source UUID dependency are intended to prevent accidental fallback. This requires administrator approval and an existing Host Flathub remote. Populated local repositories are not automatically migrated; no original files are removed. Existing mount units and fstab are not overwritten. Review mount and A/B update behavior on actual SteamOS before relying on it. Discover itself relies on the native mount infrastructure, not the OwO command guard.

`owo flatpak status` verifies both destinations. Once configured, `owo doctor` checks their storage identities, without performing privileged repairs. Flatpak operations participate in the local operation lock and log. No package database or Discover backend is replaced.

### 2.6.4 — Incremental export reconciliation

Normal package operations read installed package versions once and cache per-package export inventories in the existing registry, scoped to the exact container ID and storage. New or version-changed tracked packages are scanned together in one container call. Local archive/recipe reinstalls and explicit `owo export PACKAGE` invalidate the affected package entries even at the same version. Unchanged owned desktop launchers are skipped when their saved fingerprint and current file digest match; missing or changed managed launchers are reconciled and unmanaged collisions remain untouched. Removed packages are excluded from the desired export set. KDE's cache is refreshed only when desktop entries change or a full rebuild is requested. The first run after upgrade populates the cache and refreshes managed launchers once. `owo sync-exports` and `owo doctor --repair` deliberately rebuild the inventory and launchers from scratch; use these after externally reinstalling a package at the same version or editing its installed files outside OwO. No new host packages or privileges are needed.


### 3.0.0 development — environment engine, first slice

After updating a working installation, `owo env list` shows the existing primary environment and any registered named environments. `owo env create audio` provisions an additional independent Arch Distrobox in the verified existing rootless Podman graph; `owo env install audio vlc` installs repository packages there, and `owo env run audio vlc` launches them explicitly. `owo env info audio` reports the recorded identity and tracked packages. Named environments do not alter the primary package registry or export cache. All named operations verify the graph root and exact container ID; a failed create is left pending for inspection, not silently adopted or erased. These environments share the usual Distrobox home and host resources: dependency isolation, not a security sandbox. Automatic dependency-based placement, in-place rollback, portability and most lifecycle commands are not implemented yet. Existing `owo install`, `owo run`, Flatpak and host operations remain unchanged. Treat this as a development build until the test suite and real SteamOS tests pass.


### 3.0.0 development — local snapshots

Close applications in a named environment before running `owo env stop NAME` (this explicitly stops its container). Use `owo snapshot create NAME`, `owo snapshot list`, `owo snapshot info ID`, and `owo snapshot restore ID NEW_ENV`. `owo snapshot create` defaults to the primary environment, which must also be stopped. A conservative writable-layer free-space estimate is checked; it is not a reservation or exact image size. Podman commits a local image with volumes excluded, verifies image identity and queries the package inventory without host mounts or network. Recovery uses a new named environment and compares the complete installed package-version inventory after Distrobox initialization. If the inventory differs, recovery remains pending and is not launchable via OwO. Original environments and launchers are not switched, removed or overwritten. Shared home, bind mounts and Flatpak data are outside the snapshot. Container-local files and image configuration may contain sensitive material; snapshots are local, not sanitized or shareable backups. A pending image or environment requires manual inspection; deletion, retention, automatic checkpoints, atomic route switches and portable archives remain future work. Real SteamOS and Podman tests are required.


### 3.0.0 development — named environment application routes

Installing repository packages with `owo env install NAME PACKAGE...` now reconciles the named environment's tracked package executables and ordinary desktop entries. `owo env export NAME` explicitly refreshes them (including after staged snapshot recovery). CLI aliases use `~/.local/bin` and KDE launchers use the existing user application directory, with exact container-ID checks at launch. Existing primary or native CLI commands take precedence; another environment cannot overwrite a registered or unowned alias. Use `owo env run NAME COMMAND` when an alias collides. Named desktop entries keep their normal display names and unique file IDs; duplicate display names may occur. D-Bus activation, desktop actions, host working directories and absolute container icon paths are not exported; basic desktop metadata and Exec field codes are preserved. No existing primary export files are migrated or modified. A modified/unregistered launcher is left untouched; inspect it manually if a previous export was interrupted. Automatic dependency placement, route switching on rollback and integrated removal are still pending. Test on real KDE/Distrobox before relying on these routes.


### 3.0.0 development — dependency placement experiment

`owo plan PACKAGE...` prepares a full-upgrade libalpm transaction against the primary environment's cached repositories without installing or refreshing packages. `owo plan --env NAME PACKAGE...` evaluates a named environment. It requires `/usr/bin/python` and supported libalpm 15/16 inside that environment. It reports exact additions, removals or a conservative failure; unsupported config, virtual/group targets, missing metadata and ambiguous unsatisfied dependencies do not trigger automatic isolation. The planner is advisory and does not download packages or validate file conflicts, installation scripts, signatures of package payloads, or runtime ABI compatibility.

`owo install --auto-isolate PACKAGE...` is an opt-in, interactive repository-only experiment. It refreshes metadata, prefers an existing package owner or the primary compatible environment, then compatible registered environments; only a confirmed dependency conflict or planned removal can advance to another candidate. It creates at most one new environment per invocation, with a minimum free-space check and Python bootstrap if needed. Pacman executes a normal interactive full upgrade against the refreshed databases and still enforces its own signature and transaction policy. Review all actual Pacman prompts; the advisory planner is not an atomic guarantee against external package changes or new removals during execution. Failed execution is not retried elsewhere. No AUR, local archive, virtual/group or NTSync target support in the experiment yet. Existing install behavior remains unchanged by default. Integrated update/removal, automatic checkpoints, mandatory no-removal enforcement and portable bundles remain pending. Live libalpm and SteamOS testing are required before enabling this by default.


### 3.0.0 development — portable environment bundles

Create a stopped-environment snapshot first (`owo env stop NAME`, `owo snapshot create NAME`). Export an existing verified snapshot with `owo bundle export SNAPSHOT_ID FILE.owo`; inspect with `owo bundle inspect FILE.owo`; recover into a new named environment with `owo bundle import FILE.owo NAME --trust`. Run `owo env export NAME` separately to publish launchers. The uncompressed version-1 bundle contains exactly `manifest.json` and an OCI `image.tar`, with SHA-256, image identity, platform, full package versions and tracked packages. Import validates outer and OCI integrity, checks architecture, space, image-tag collisions and restored inventory; it never intentionally replaces existing environments. Export requires destination hard-link support for exclusive atomic publication. Existing snapshots are not deleted. Checksums detect corruption, not authenticity: only import bundles from trusted sources, because images execute code and can contain container-local secrets or configuration. Home and mounted volumes are not intentionally included; no sanitization guarantee, application-data backup, cross-architecture emulation or automatic launcher replacement is provided. Space estimates are not exact; actual decompressed layers can be much larger. Live Podman OCI archive compatibility and SteamOS testing remain required.


### 3.0.0 development — lifecycle and recovery journal

`owo env update NAME` and `owo env remove NAME PACKAGE...` manage named environments, while `owo env install NAME PACKAGE...` now records a durable operation journal. Only explicitly tracked packages can be removed, using normal non-cascade pacman removal. Ordinary `owo install` and `owo remove` route a batch of already tracked named packages to their single owner; ambiguous or mixed ownership is refused. New packages still use the primary installation by default, unless experimental placement is explicitly requested. `owo update --all` updates primary then named environments in order, after checking all named identities; it stops on failure, not atomically across the entire batch. Plain `owo update` remains primary-only.

For named mutations, `owo env stop NAME` followed by `owo env update NAME --checkpoint` (or `install/remove NAME --checkpoint PACKAGE...`) creates a verified software checkpoint automatically before the package transaction. `owo config checkpoints on` makes this mandatory for the named lifecycle path; default off. OwO will not automatically stop applications or prune snapshots. With checkpoints enabled, batch updates of named environments are refused; stop and update each separately. Experimental automatic placement is refused when mandatory checkpoints are enabled; primary operations and Flatpak are not covered by the named checkpoint setting yet. Inspect `owo transaction list`, `owo transaction info ID`, and `owo transaction diff ID` for exact pre-transaction inventory, resulting inventory when available, outcome and recovery snapshot. Failed or interrupted operations are not retried or rolled back automatically; restore into a new environment with the recorded snapshot ID. Journals live in local OwO state, not the portable bundle. The package database check is not a runtime smoke test. Snapshot retention, automatic route switching and end-to-end validation remain pending.


#### Planner compatibility correction

The live SteamOS test exposed a removed libalpm list accessor and a minimal Arch environment without Python. The planner now reads the documented public `alpm_list_t` structure and treats a missing `/usr/bin/python` as a blocked prerequisite, not a package conflict. Prepare the named environment explicitly with `owo env install NAME python` (normal full package upgrade and tracked installation) before retrying `owo plan --env NAME PACKAGE`. Planning itself does not install Python. The updated binding still requires live verification.


### 3.0.0 development — resource management

`owo storage` reports filesystem free space, Podman graph accounting, registered named-container writable-layer sizes and logical snapshot image sizes. Shared layers mean these figures are not additive and are not guaranteed reclaimed bytes. `owo env stop NAME` then `owo env delete NAME` removes only a stopped, registered container by immutable identity and its digest-matching launchers. The primary container, shared home, snapshots and volumes are not deleted. `owo snapshot delete ID` removes a verified registered tag without force or pruning, refusing images used by existing containers. Completed transaction references require `--history`; pending/failed transaction recovery points are retained. Both deletion commands confirm interactively or accept `--yes`. Interrupted deletion retains a non-launchable `deleting` record, and repeating the command resumes only if the recorded resource is absent or still has the original identity. Missing ready or incomplete pending resources require manual inspection. Transaction records are preserved. Existing exported `.owo` files are not deleted.

`owo config snapshot-keep N` sets the retention count (default 3, range 1–1000) per original container identity. `owo snapshot retain` previews old successful-transaction checkpoints; `owo snapshot retain --keep N --apply` applies the policy after confirmation. Manual snapshots, incomplete/failed/pending recovery points and images with dependent containers are protected. Retention is deliberately invoked by the user, not automatic on install. No global prune or deletion of other Podman resources is performed.


#### Controlled conflict placement test

`owo place NAME... [--new NAME] [--apply] -- PACKAGE...` evaluates only explicitly named environments; default is excluded. Without `--apply`, it uses cached repository databases and previews placement, including whether a new candidate would be necessary. With `--apply`, it refreshes the candidate databases and performs the normal interactive installation in a compatible environment, optionally creating exactly one explicitly named new environment after confirmed incompatibility. It rejects primary ownership, ambiguous ownership, missing prerequisites, NTSync targets, mandatory checkpoints and unrelated planner errors. The planner remains advisory: review pacman prompts and decline unexpected removals. For a controlled live test, create a disposable environment, install Python and a repository package with a verified declared conflict against a second package, run `owo plan --env NAME SECOND`, then `owo place NAME --new OTHER -- SECOND`. Only if it reports a confirmed conflict and previews OTHER should you repeat with `--apply`. Inspect both packages in their respective environments and delete only the test environments afterward.


#### Named launch PATH correction

Live Vim/GVim conflict placement passed installation but exposed a shared-home command recursion: a bare `owo env run NAME gvim` could find the exported host wrapper inside Distrobox. Named `env run` and `env-exec` now resolve bare commands using container system executable directories only, with arguments passed unchanged. Use an explicit path for scripts or programs outside those directories. Existing absolute-path wrappers remain compatible. The primary legacy `owo run` behavior is unchanged.


### Nightly reliability protection

Primary repository installs, removals, updates, orphan removal, local/AUR builds and named package mutations write a durable pre-mutation inventory journal. New pending/failed transactions block later mutations of the same container ID until reviewed. `owo transaction verify ID` checks the unlocked database, consistency and package file existence; changed inventories require explicit `--accept`, and missing tracked packages are not silently accepted. `owo transaction recover ID NEW_ENV` restores a recorded checkpoint to a separate environment, never overwriting the primary. Journaling is not file-content rollback. Older failed logs remain historical. Minimum offload reserve is 512 MiB, host journal reserve 32 MiB, plus free inode checks. `owo config checkpoints on` now also requires full checkpoints for primary mutations: stop the selected environment before mutating. Automatic placement and mandatory checkpoints cannot yet be combined. Full snapshots need sufficient space; no fallback when checkpoint creation fails.


`owo config auto-isolate on` enables dependency-aware placement for ordinary exact repository installs. The default is off for compatibility until the daily-driver path is validated. `--primary` explicitly chooses the direct protected repository install (cannot duplicate a named owner), `--auto-isolate` enables placement for a single install. Local/AUR and NTSync targets use direct protection. Missing Python or unrelated planner errors stop placement rather than creating another environment. Prepare a missing primary planner with `owo install --primary python`. The planner now estimates full download plus installed bytes for additions/upgrades, with a 512 MiB reserve; automatic placement checks exact before and after inventories. These are conservative estimates, not a guarantee against hook/build expansion or competing external writes. Actual pacman decisions are still interactive and not enforced atomically before commit; decline unexpected removals. Full checkpoints and auto-isolation are intentionally not composable yet; explicit primary or named stopped mutations support required snapshots.

`owo doctor` reports unresolved protected transactions and incomplete named environments when transaction history exists. Recovery commands do not remove pacman locks or reinstall missing files. An unchanged inventory is not proof that every installed file is byte-identical; recovery verification also checks package file existence. Use a full checkpoint or independent backup when file-content restoration is required.


### Automatic placement and NTFS image growth

Automatic dependency-aware repository installation is now enabled by default for configurations without an explicit `auto_isolate` setting. Existing explicit off/on preferences are respected; `owo config auto-isolate off` opts out. A missing Python runtime is prepared through an interactive, journaled prerequisite installation. NTSync targets, local packages and recipes retain the direct path. `owo config auto-grow off` disables new automatic image growth. Native ext4/Btrfs/XFS filesystems are never resized.

On a verified mounted ext4 `Software.img` backed by NTFS, OwO checks physical drive capacity before growing. The smallest sufficient increment is selected from 8, 16, 32, 64, 128, 256 and 512 GiB, including ext4 overhead; at least 2 GiB of backing-drive space is reserved. Image growth is allocated, not just sparse truncation. The root helper rechecks mount/UUID, backing inode and loop identity, opens the file with the invoking user's permissions, extends it, updates the existing loop capacity and grows ext4 online. No formatting, shrinking, partition changes, or unmounting. A persistent host-side resize journal records the exact target size before allocation; retries resume the same target rather than allocating a second increment. `owo storage grow 20` previews the growth needed to have 20 GiB available; `owo storage grow 20 --apply` applies it (administrator authorization may be required). Ordinary operations grow only when their storage preflight requires it. Explicitly disabled automatic growth prevents new allocations but an already-pending resize can be resumed.

Full libalpm plans use the package download and installed sizes. Direct installs and updates use a compressed-size estimate with a 4x multiplier; arbitrary AUR build output, Flatpak transactions managed outside OwO, and concurrent external writes cannot be predicted reliably. The resize helper must pass real NTFS/loop testing before stable. Maintain an independent backup of Software.img before deliberately exercising growth.

A manual `owo storage grow GiB --apply` remains available when automatic growth is disabled. If full checkpoints are enabled, that policy takes priority over the default automatic placement and uses the direct stopped-environment path. OwO-managed offloaded Flatpak installs perform the minimum reserve check; Flatpak's full runtime download/install size is not yet predicted. The native host Flatpak target is unchanged.

Interrupted growth resumes by appending only beyond the existing backing-file EOF. If allocation was incomplete despite the file reaching its target length, OwO refuses to overwrite existing extents and requests manual inspection rather than guessing.


### AUR discovery and recovery verification

When a repository install cannot find a target, OwO queries the official AUR RPC v5 metadata endpoint and shows up to eight exact quoted `aur:NAME` options and an example install command. It never installs suggestions or executes a recipe during discovery. `owo search --aur NAME` performs the same read-only lookup without opening the container. Explicit AUR installs look up the case-sensitive package name, clone its package base, and show its recipe for interactive review before package mutation. Split recipes can build multiple package archives; OwO selects and installs only the exact requested output, rejecting missing or ambiguous outputs. Build dependencies may still be installed or upgraded after approval, and other recipe files also need review. The `aur:` prefix is case-insensitive; the package name is not. AUR connection failures never trigger automatic placement or installation. If makepkg reports an unknown public-key ID after an approved AUR recipe, OwO can match the ID to a unique full primary fingerprint in that recipe's generated metadata, try keys.openpgp.org and then keyserver.ubuntu.com in separate isolated temporary keyrings, and ask before importing it to the build user's GPG keyring. A key-fetch or listing failure can trigger fallback; a mismatched or malformed fingerprint stops immediately. Independently verify the fingerprint with the publisher; the recipe and keyserver are not independent proof of identity. The keyring may be shared with the host. OwO retries once using normal signature and checksum verification; it never skips those checks. Unknown subkey IDs that cannot be matched directly to a declared primary fingerprint require manual investigation.


For environments intentionally stripped of manual pages, documentation or translation catalogs, `owo transaction verify ID --allow-missing-docs` explicitly permits missing files only under `/usr/share/man/`, `/usr/share/doc/`, `/usr/share/info/`, `/usr/share/gtk-doc/html/` and locale `.mo` catalogs. It uses pacman's quiet missing-file listing, rejects other errors or paths, records the allowed count in the journal, and still requires database integrity, identical inventory unless `--accept` is separately supplied, and all required tracked packages. Strict verification remains the default. This exception does not establish that missing documentation was intentionally stripped or validate file contents.


### Release hardening

Repository installation/update and archive installation now use a private, per-invocation pacman pre-transaction removal guard. The normal configured hook directories and signatures are retained. If pacman prepares a package removal, the guard aborts rather than silently removing another package. Deliberate removal uses the existing explicit remove commands; repository transitions that require removal need manual review. This is a package-name removal guard, not an exact-version atomic commit guarantee, and makepkg dependency transactions are not covered. Real conflict testing is required.

Explicit AUR installs now clone and display the exact recipe before package mutation or checkpoint creation, using host git for metadata/checkout only. The approved recipe is copied into the container, checked by SHA-256, then built there. This is not a security sandbox; recipes and other source files can access shared home. Host git is required. `owo provenance` reports explicit-install source and recorded version, with unknown for older packages; AUR records include the reviewed Git commit. It is not a complete dependency audit. `owo self-update stable` explicitly accepts an equal-version stable asset, while automatic checks never replace equal versions. `owo self-update rollback` restores a digest-verified previous executable from a compatible major version with confirmation; it does not roll back configuration, packages or storage. Older backups without metadata cannot be automatically restored.

Existing packages that do not change version under `--needed` retain their prior provenance or remain unknown, rather than being relabeled as repository installs. A first update from a pre-hardening executable does not create verified rollback metadata because the previous updater performed the installation; the following update establishes that record.
