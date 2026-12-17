# OwO 3.0 — Environment-aware software management

## Checkpoint

The final known-working 2.6.4 nightly baseline is commit [4a3497d6def351659462b6db057d3068c1ee68d5](https://github.com/Phsphorus/OwO-Manager/commit/4a3497d6def351659462b6db057d3068c1ee68d5). The maintainer confirmed the Flatpak setup and both OwOffload/Host destination checks on the existing SteamOS machine. This is not a claim of a clean-machine or full regression pass. Intended prerelease tag: `v2.6.4-nightly-final`. A GitHub prerelease must be published against that exact commit, never against later 3.0 development source.

The main branch is the nightly channel; stable is an explicitly published and tested GitHub Release. Development uses 3.0.0 as its embedded version. The existing updater will not downgrade to 2.6.x or replace a same-version nightly with stable automatically; keep the 2.6.4 executable backup and configuration before testing.

## Product contract

Software first. Environments second. Containers invisible. The default workflow stays `owo install PACKAGE`, then launch by normal CLI or KDE. OwO shares compatible dependencies, resolves conflicts before destructive changes, and chooses another environment only when needed. Advanced users can opt into explicit isolation or inspect the placement decision. Host and Flatpak retain their existing semantics; no unintended host writes or local-storage fallback.

## Implementation gates

1. **Environment registry and identity** — separate registry scoped to the verified storage UUID, Podman graph and primary container name; explicit creation and execution; pending state on failed creation; legacy and isolated primary layouts retained. First code slice implements these pieces and explicit repository-package installation. No automatic application placement or export switch yet.
2. **Transaction journal and snapshots** — capture exact package state, environment image identity, launch metadata and registry generation before mutations; verify storage space and quiescence; restore to a separately staged container, validate it, and switch routes atomically. Exclude personal files and bind-mounted home by default; never imply a container image captures mounted application data. Second code slice implements explicit stopped-container snapshots with local image identity and package-inventory validation, and recovery into a new named environment. Sixth development slice adds opt-in automatic pre-mutation checkpoints for named lifecycle operations and a durable transaction journal. Atomic route switching and primary/experimental/Flatpak checkpoint integration remain pending. Refuse destructive cleanup without explicit confirmation.
3. **Environment-aware exports and lifecycle** — map a package and each CLI/KDE launcher to an immutable environment identity; handle collisions visibly; preserve unmanaged files, existing default exports and portable imports. Add environment update, uninstall and safe retirement; reconcile diagnostics without starting or deleting containers by default. Third code slice adds named-environment CLI and basic KDE routes, with exact identity checks, ownership digests and explicit collision handling; sixth slice integrates named update/removal and existing-owner routing; automatic route switching remains pending.
4. **Dependency planning** — use structured package-manager transaction resolution against each candidate's actual dependency state, including versioned provides, conflicts and removals. Prefer compatible existing environments; stage and verify an independent one when a genuine conflict requires it. Missing packages, network/authentication failures, unsupported architectures and build failures are not proof of a conflict. Do not solve conflicts with forced removals, disabled signatures or partial Arch upgrades. Fourth slice adds the advisory libalpm transaction planner and explicit experimental automatic placement. Default install behavior remains unchanged pending live tests and lifecycle/transaction integration.
5. **Portable environment bundles** — versioned manifest, OCI image, package inventory, route metadata and checksums; explicit configuration selection; verify architecture, host capabilities, archive bounds and integrity; require trust of executable content. Never include the entire home, secrets or arbitrary mounts by default. Fifth slice implements local snapshot-based `.owo` bundles with an explicit trust gate, strict outer and OCI archive validation, architecture and image identity checks, and staged named recovery. Container-local files can still contain secrets; sanitization and optional data selection remain pending.
6. **Compatibility and efficiency** — share base layers where practical; retention policy, free-space checks and recovery tests; test on legacy and clean SteamOS, NTFS image and native filesystems, with reboot/A/B persistence and missing-drive cases. No stable designation until these gates are validated.

## First-slice commands

```sh
owo env list
owo env create audio
owo env install audio vlc
owo env info audio
owo env run audio vlc
```

These are deliberately explicit development controls. A separate container provides package/dependency isolation, not a security boundary: Distrobox shares home and host resources. Explicit local snapshots and staged recovery into new environments are now implemented in the second development slice. Named environment CLI/KDE export routing is implemented in the third slice; automatic rollback, dependency-based placement, migration, removal and portable archives remain future gates.

### Snapshot development controls

```sh
owo env stop audio
owo snapshot create audio
owo snapshot list
owo snapshot info ID
owo snapshot restore ID recovered-audio
owo env run recovered-audio vlc
```

Snapshots are local container images, not portable or sanitized backups. Keep sufficient offload capacity and do not externally prune referenced images. Restore does not overwrite or reroute the source environment. Runtime validation is pending.

### Named environment routes

`owo env install NAME PACKAGE` automatically attempts CLI and basic KDE exports; `owo env export NAME` refreshes them explicitly. Existing commands are not replaced. Launchers are scoped to the environment's exact container ID. The primary export system remains unchanged; an alias collision can be bypassed with `owo env run NAME COMMAND`.

### Experimental dependency planning

`owo plan PACKAGE` uses cached repository metadata and reports additions/removals. `owo install --auto-isolate PACKAGE` refreshes metadata and evaluates compatible environments in an interactive terminal; only confirmed conflicts or planned removals advance placement. This is repository-only, requires Python and supported libalpm in candidate environments, and does not guarantee runtime compatibility or an atomic no-removal commit. Never retry a failed actual installation as though it were a conflict. Default automatic placement is not enabled yet.

### Portable bundles

`owo bundle export SNAPSHOT_ID FILE.owo`, `owo bundle inspect FILE.owo`, and `owo bundle import FILE.owo NAME --trust` provide the first versioned software-only transfer format. Import does not replace existing environments; exports are refreshed separately. Integrity checks are not source authentication. Live cross-machine tests, retention and transactional lifecycle integration remain pending.

### Lifecycle and transaction journal

Named lifecycle operations now share a journal, optional stopped-container recovery checkpoints, and export reconciliation. `owo env update NAME --checkpoint`, `owo env remove NAME --checkpoint PACKAGE`, `owo config checkpoints on`, `owo transaction list`, `owo transaction info ID`, and `owo update --all` are available. Batch updates are sequential; no silent application termination, automatic in-place rollback or snapshot pruning. Named experimental placement also uses the journal and refuses to run when mandatory checkpoints are enabled. Default primary behavior remains intact. Live tests and mandatory transaction enforcement remain development gates.

### Resource management

Native identity-checked environment and snapshot deletion, restartable deletion state, graph accounting (`owo storage`) and preview-first retention (`owo snapshot retain`) are implemented. Retention applies only to older checkpoints referenced by successful transactions, preserving manual snapshots and failed/pending recovery references. No global prune, implicit application stop, shared-home deletion or primary deletion.

Scoped conflict validation: `owo place NAME... [--new NAME] [--apply] -- PACKAGE...` allows preview or applied experimental placement exclusively within named candidates, without involving the primary environment. Live conflict and no-retry testing remains required.

### Daily-driver reliability hardening

Mandatory host-side transaction journals, pre-mutation barriers, explicit verification or staged recovery, primary checkpoints, minimum space/inode reserve, size-aware placement and before/after plan verification are implemented in nightly. Automatic placement is opt-in by configuration; no automatic in-place primary rollback, package-content transaction atomicity, or automatic snapshotting of active applications. Runtime validation remains required.

### Automatic NTFS growth

Default repository placement and NTFS-only grow-on-demand are implemented. Increment selection, physical reserve, mount and backing inode verification, preallocated extension, online loop/ext4 expansion and retryable journal are separate from package transactions. Native partitions are never resized. Real loop/NTFS integration is a release gate.

### Release candidate hardening

AUR approval before mutation, source provenance, explicit equal-version stable migration, verified manager executable rollback, and a temporary pretransaction removal guard are implemented; runtime integration testing remains mandatory. The guard does not guarantee an exact version commit. Snapshot route switching, independent clean installation and destructive recovery tests remain release gates.
