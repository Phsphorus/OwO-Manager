# OwO Manager — 2.3.0

A user-level package manager for a SteamOS installation with an HDD-backed Arch Distrobox. Based on pkg 2.2. This release adds the OwO name and a stable release updater.

## Install / migrate

Finish any active `pkg` command first. Extract this repository and run `bash install.sh` **without sudo**. For development, run `bash install.sh --dev` instead. A recognized pkg 2.2 installation is backed up and replaced with a compatibility symlink to `owo`. Existing package and export records, applications, and host restoration units retain their original paths. There is no disk repartitioning or root unlock.

Prerequisites: SteamOS; Python 3, Podman, Distrobox, Bash, util-linux; an `arch-apps` container and an existing ext4 volume at `/mnt/Linux` with `/Containers/storage` bind-mounted to `~/.local/share/containers/storage`. The installer detects the actual volume UUID. Optional native host operations require the pre-existing `/home/.pkg-host/hostctl` helper; this release does **not** provision the storage layout, host service, containers, or Flatpak bind mounts on a clean machine. This is not yet a universal SteamOS installer. The original registry paths are intentionally retained for compatibility.

```sh
owo install gcc
owo install aur:NAME
owo install ./app.pkg.tar.zst
owo install ./app.AppImage
owo build ./PKGBUILD
owo uninstall PACKAGE
owo config
owo config auto-update off
owo config auto-update on
owo self-update
owo version
```

## Update policy

Automatic manager checks are enabled by default, once per 24 hours when running a package-changing command. No background service, checks on program launch, or checks from `owo run`/`owo shell`. Development mode (`owo config auto-update off`) prevents automatic checks and replacement. `owo self-update` explicitly requests a check even with auto-updates off. `owo update` still updates Arch packages in development mode. Configuration lives at `~/.config/owo/config.json`. Existing `pkg` exports resolve to the same manager through the symlink.

The updater retrieves the latest stable GitHub Release from `Phsphorus/OwO-Manager`. It accepts only a higher `vMAJOR.MINOR.PATCH` tag with exactly one uploaded asset named `owo`, matching size, GitHub SHA-256 digest, Python syntax and embedded version. It backs up the previous executable to `~/.local/bin/owo.previous`, then atomically replaces the user-level manager. Offline/network failures do not block normal package operations. No sudo or remote shell installer. HTTPS and GitHub release metadata are the trust root; this does not protect against a compromised maintainer account. Signed releases/independent signature verification and schema migration across major versions are future work. Review release changes before publishing.

## Release workflow (maintainers)

1. Upload or commit `owo`, `install.sh`, `README.md` and `test_updater.py` to the repository. Choose a license before broad distribution.
2. Run `python3 -m unittest -v test_updater.py` and `bash -n install.sh`.
3. Create a GitHub Release with tag `v2.3.0` and attach the actual **`owo` file** (not a ZIP). Mark as latest, not pre-release.
4. Future releases: change `VERSION` in `owo`, test, commit, tag with matching version, and attach the new file. The `main` branch is never used by the automatic updater. Enable immutable releases in GitHub settings if available.

For local development, keep automatic updates disabled and edit the source in a checkout. To manually deploy a reviewed local change after checking syntax, back up the installed file and atomically replace it using `install` into a temporary file and `mv` in the same directory, with no package operation running.

## Rollback

Disable auto-updates (`owo config auto-update off`), then copy the saved `owo.previous` over the installed manager via a temporary file and atomic rename. Do not restore an older executable while an operation is running. The pre-migration `pkg.pre-owo.*` backup can also restore the original manager if needed; older launchers depend on the compatibility path.
