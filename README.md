# OwO Manager

A SteamOS package manager that installs Arch packages and external Linux software in user-selected storage, while preserving the stock read-only operating system. Licensed under [Apache-2.0](LICENSE).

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
owo version
```

Package files and build inputs are installed into the chosen storage. AUR and local build recipes execute user-level code with access to the shared home directory: inspect recipes and their sources before approving. Applications are exported where possible; AppImages run with host compatibility requirements. The original optional `-C:` native SteamOS operations require the existing privileged `/home/.pkg-host/hostctl` helper; fresh setup does not install it, reconfigure Flatpak, or create a host package restoration service. The core container setup needs none of those.

## Existing pkg/OwO installations and development

A recognized pkg 2.2 installation is backed up and replaced with a compatibility symlink to `owo`; its existing mounts, container, package registry, and exports are retained. Existing OwO installations can be explicitly updated from a reviewed development checkout using `bash install.sh --dev`. This backs up the previous executable, preserves its configuration, and disables automatic manager updates. Do not remove your existing storage configuration to try first-run setup on a live installation.

## Updates and release policy

Automatic manager checks are enabled by default, once per 24 hours when running a package-changing command. There is no background updater. `owo config auto-update off` prevents automatic checks and replacement; `owo self-update` is an explicit request even with auto-updates off. `owo update` still updates Arch packages. Configuration lives at `~/.config/owo/config.json`; new installs also use a private `~/.config/owo/storage.conf` instead of changing the default Podman storage configuration.

The updater accepts only a higher stable `vMAJOR.MINOR.PATCH` GitHub Release from `Phsphorus/OwO-Manager` with exactly one uploaded asset named `owo`, matching size, GitHub SHA-256 digest, Python syntax, and embedded version. It backs up the previous executable to `~/.local/bin/owo.previous`, then atomically replaces it. Offline failures do not block normal package operations. HTTPS and GitHub release metadata are the trust root, not independent release signing.

### Maintainer release workflow

1. Run `python3 -m unittest -v test_updater.py test_setup.py` and `bash -n install.sh`.
2. Test the clean-machine storage initialization and existing-install migration on actual SteamOS. Verify package installation, exports, reboot, and A/B behavior before distributing.
3. Commit reviewed source, create a stable GitHub Release with the matching version tag, and attach the actual `owo` executable as the `owo` asset (not a ZIP). The main branch alone is never used for automatic updates.

Rollback: disable automatic updates and restore the previous executable atomically with no operation running. Do not remove storage directories or mounted images during rollback. For an interrupted first-run before configuration was saved, inspect the newly created `OwO` directory and any mount units rather than rerunning over unknown data.
