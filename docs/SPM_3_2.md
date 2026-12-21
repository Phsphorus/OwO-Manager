# SteamOS Desktop Extensions / spm: 3.2 direction

This is a development plan, not a description of shipped protections. SteamOS Desktop Extensions is an independent project and is not an official Valve product. OwO 3.1 remains the current nightly; the 3.0 stable release remains unchanged. The planned `spm` command must preserve existing `owo` commands, data, launchers and rollback behavior. Check for an existing command before creating an alias; never overwrite an unrelated executable.

## Security modes

* **Compatibility:** existing Distrobox integration, including shared-home access. Dependency isolation is not a security boundary.
* **Balanced:** intended private application homes, separately isolated builds and explicitly granted host directories and credentials.
* **Strict:** intended minimal host access, network controls, enforceable permissions, authenticated sources and hardened execution.

Balanced and Strict must not be selectable or advertised as protecting a user until their actual boundaries are implemented and tested. A permission is meaningful only when the launch path enforces it; if a desktop stack, device, host socket or application bypasses a boundary, report that limitation and refuse a stronger mode rather than silently downgrade. X11 access, host D-Bus and GPU devices can weaken isolation. Existing application environments need an explicit migration and compatibility strategy; merely changing labels must not change or erase their data.

## Work and acceptance requirements

1. **Isolated AUR builders.** Use a disposable rootless builder without the real home, personal mounts, SSH or GPG credentials, or host container socket. Use a separate build keyring, explicitly scoped mounts and reduced privileges; enforce and test resource limits. Allow network only during a defined fetch stage where feasible, then build offline. Review and verify inputs and outputs, preserve normal signature verification and treat built packages as untrusted at runtime. Failure, cancellation and cleanup must be recoverable without deleting unrelated data. Tests must attempt access to host secrets and mounts, exercise network boundaries and limits, and cover interruption and cleanup.
2. **Complete recipe review.** Identify the entire checked-out recipe tree, including install scripts, patches and helper files, and present meaningful changes since an approved revision. Bind approval to the exact complete inputs actually built, rejecting changes and unsafe file types. A trustworthy recipe does not make downloaded source or a built application trustworthy.
3. **Host privilege boundary.** Replace generated arbitrary unit content passed from an unprivileged manager with a small root-owned helper with fixed operations. Independently validate caller, paths, mounts, ownership and arguments; generate any units in the privileged boundary. Test symlinks, races, invalid requests, rollback and partial failures. Existing `/home/.pkg-host/hostctl` is an optional separate helper; its presence alone is not proof of its integrity.
4. **Authentic releases and images.** Design signed-release verification with an independently provisioned trust root, explicit bootstrap and key rotation/revocation, including rollback protection and recovery. Never generate or distribute a purported developer signing key from a build job. Define image publisher identity and a verifiable provenance policy rather than trusting mutable tags. Until deployed, current updater checksums detect corruption but do not authenticate the publisher independently of the release channel.
5. **Runtime permissions and recovery.** Provide inspectable per-application grants and enforce them at each launch; default to no access where feasible. Portals and a Wayland-first integration should be evaluated with explicit fallbacks. Independently protected backups and restore drills must remain separate from snapshots on the same storage. Include negative security tests and report what was actually verified.

## Desktop integration

Investigate a real KDE Discover backend through its supported extension mechanisms, including transaction authorization, progress, cancellation, errors, reviews and recovery. Discover must not call an interactive terminal-oriented flow behind the user's back or bypass AUR review, signing decisions or transaction barriers. A separate desktop application may provide a usable interface while a compatible backend is researched; do not call it Discover integration. Keep the CLI as a supported interface, and ensure both interfaces use the same policy and transaction layer.

## 3.1 dependencies

Replication promotion/failback, storage adoption, account migration and enforced SteamOS update interception are not complete. Existing RAUC readiness is diagnostic only and does not deny an operating-system update. Do not claim that security modes or desktop integration solve these outstanding problems. Ship changes incrementally only with truthful capability reporting, and keep 3.0 stable frozen until an independently verified release is explicitly made.
