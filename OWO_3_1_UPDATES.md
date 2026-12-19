# OwO 3.1: SteamOS update coordination

Status: research and design. No update interception, account renaming, or recovery service is implemented by this document.

## Objective

Allow a managed account customization to survive supported SteamOS updates without losing access to the user's account, OwOffload, or container data. Preserve UID, GID, home, and subordinate ID ranges initially. Do not rename an account with live processes or sessions.

## Evidence and limits

The upstream atomupd-daemon provides the system D-Bus service com.steampowered.Atomupd1. Its StartUpdate handler authorizes a request and starts steamos-atomupd-client as a subprocess. The daemon is a long-lived D-Bus service: a systemd ExecStartPre hook would execute when the daemon starts, not before every update request. UpdateStatus signals report progress; they are observations, not a synchronous preparation gate. The upstream source is not proof of the exact behavior or unit names of every installed SteamOS build.

The SteamOS RAUC update stages an image to an alternate slot; a full workflow must track staging, first boot, rollback to the previous slot, and update failure. Existing evidence does not establish a supported universal host pre-update hook. Do not assume RAUC bundle hooks are host-controlled or safe to replace.

Sources:
- https://github.com/evlaV/atomupd-daemon/blob/main/atomupd-daemon/au-atomupd1-impl.c
- https://github.com/evlaV/atomupd-daemon/blob/main/atomupd-daemon/atomupd.service.in
- https://github.com/evlaV/atomupd-daemon/blob/main/atomupd-daemon/com.steampowered.Atomupd1.xml
- https://www.collabora.com/news-and-blog/news-and-events/steamos-3-6-how-the-steam-deck-atomic-updates-are-improving.html

## Candidate approaches to verify

1. Investigate an officially supported host pre-apply mechanism on the exact SteamOS release. It must gate every supported UI and CLI update path. Discover behavior before implementing.
2. If no such hook exists, explore an explicit OwO-controlled maintenance workflow. A user-initiated update through OwO can serialize preparation, quiescence and the supported SteamOS update API. It cannot promise interception of Steam UI, direct root commands, or other callers without an independently verified enforcement mechanism.
3. Independently investigate a root-owned early-boot reconciliation service before graphical login. Verify ordering, persistent storage, system update preservation, slot rollback, and failure recovery on disposable VMs. A boot hook alone cannot guarantee pre-update preparation.

D-Bus observation alone is advisory; an update might start before an observer acts. Do not use polkit rules as transaction hooks, or assume they intercept root/direct RAUC paths. Do not modify Valve's updater, block updates, change polkit, or install hooks until the design and recovery have been validated.

## Requirements before an account migration can be enabled

- Record original and desired name, UID/GID, home, primary group and subordinate mappings; validate uniqueness and account policy, including uppercase support.
- Identify system and user processes, lingering services and containers, and require a verified quiescent maintenance session. Never silently kill applications.
- Preserve existing offload mount identities and Podman mappings; avoid storage migration. Check SDDM overrides, polkit, devkit and helper behavior without replacing unrelated settings.
- Journal each transition durably using root-owned state independent of the account and use an exclusive lock. Avoid saving passwords, tokens or shadow contents in logs.
- Check recovery access before mutation; implement explicit idempotent rollback and interrupted-state handling. Never assume two files can be changed atomically as a group.
- Model no-update, failed staging, interrupted staging, reboot, first boot, rollback to the previous slot, incompatible new OS, and missing storage. Resume safely or stop with a recoverable actionable state.
- Validate package updates and system startup with test doubles first, then disposable SteamOS VMs and failure injection. Record exact build and update entry points covered. Only then offer a test on a real workstation.
- Surface supported and unsupported update paths. Do not claim automatic interception or compatibility without end-to-end evidence.

## Current implementation

The account preflight command is a read-only inventory and does not authorize a migration. It does not yet inspect effective SDDM precedence, all sessions, storage safety, account lifecycle or update hooks.

## RAUC host pre-install handler: candidate discovered

RAUC documents a system-side `[handlers] pre-install=` program. It is invoked once the bundle is mounted and the target group is selected, before installation; a failing or non-zero handler aborts installation. This is a promising synchronous denial point for transactions that actually use the configured RAUC service. It is not a guarantee that every privileged update method, other system configuration, or future SteamOS release goes through it.

A historical SteamOS 3.5.5 report shows SteamOS already configured `/usr/lib/rauc/pre-install.sh` and `post-install.sh`. That is evidence for that reported build only; the effective SteamOS 3.9.8 configuration and invocation path remain unverified. A candidate must preserve Valve's existing pre-install behavior, arguments, environment, exit status and ordering. It must fail closed on a missing or changed original handler and must not introduce recursion. OwO must never silently overwrite the original.

RAUC selects the first available system configuration from its configuration search path, and the service must be restarted to pick up changes. A copied `/etc/rauc/system.conf` can mask later system changes. SteamOS image changes and A/B slot transitions make safe preservation and reconciliation nontrivial. Do not install, modify, copy or restart any RAUC configuration in production based on this finding.

A pre-install check cannot safely rename an actively logged-in account merely because RAUC called it. Preparation must happen earlier in a separate quiescent maintenance session. The handler may only permit a preprepared, validated transaction bound to the specific update and system state; stale, missing, unreadable or unrecognized state must deny. Authoritative transaction identity, concurrent requests, replay prevention, power failure and recovery behavior are still open design work.

Validation gates: disposable SteamOS build matching the target; verify active config and service; normal Steam UI, CLI and direct RAUC invocations; fail/abort and original handler failure; preservation of post-install/bootloader/slots; updates, reboot, rollback and handler persistence. Also identify privileged bypasses and state their coverage explicitly. Until then no interception or update safety guarantee is implemented.

References:
- https://rauc.readthedocs.io/en/latest/using.html
- https://rauc.readthedocs.io/en/stable/reference.html
- https://github.com/ValveSoftware/SteamOS/issues/1206

## SteamOS 3.9.8 observed scripts

A user's read-only inventory of SteamOS build 20261208.2 reported RAUC 1.15.2-1.1 and steamos-customizations-jupiter 3.9.20261021.1-1. Its systemd override starts `/usr/lib/rauc/rauc-override.sh`. The wrapper determines the boot slot and can pass an explicit RAUC configuration when `STEAMOS_CUSTOM_RAUC_CONF` is set; its environment may also set a custom store path. Consequently, a comparison of default candidate files is not evidence of the actual configuration used by a future update.

The supplied stock pre-install script removes update-reboot markers and stops active systemd timers, recording them under `/run/rauc/active-timers`. The supplied post-install script attempts to start the recorded timers, updates the inactive slot's boot and var state, and performs the var synchronization. A failure or interruption after the stock pre-install handler begins can therefore leave side effects even if the update fails. Do not assume that post-install will always run, and do not automatically restart timers without a separately verified recovery design.

The post-install script reformats and syncs the inactive slot's var partition. A future persistent OwO journal needs verified placement and lifecycle across slot sync, boot, rollback and disk failure; merely choosing a path under /var does not establish persistence. Stock behavior, its error handling and existing environment must remain intact. Do not install a wrapper or modify RAUC configuration based on this observation alone.
