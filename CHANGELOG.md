---
title: Changelog
permalink: /CHANGELOG/
---

[Documentation index]({{ site.baseurl }}{% link index.md %})

## [Unreleased]

## [2.1.7] - 2026-12-19 @ 11:27

### Summary

Inventory and application scans now clear a host's stale deployment when they
confirm the installation directory is gone. Other hosts and backups are preserved.

### Fixed

- Remove the uninstalled application's directory targets, listener declarations,
  and database client links from active inventory. Disable its directory backup
  schedules and remove their cron entries. Keep existing deployments on read
  errors or invalid metadata.
- Log backup submission failures with the target ID and underlying exception in
  the service journal, without exposing database details in HTTP responses.
- Document the 2.1.5 backup schema prerequisite: existing installations missing
  `Backup.sourcePaths` reject new attempts and need a separate, history-preserving
  schema repair; upgrading does not alter existing tables.

## [2.1.6] - 2026-12-06 @ 14:04

### Fixed

- Show Caddy backup components directly under each host, removing the redundant
  nested Caddy group and application count from its host headings.

## [2.1.5] - 2026-12-06 @ 10:54

### Summary

Back up Caddy configuration and customized systemd definitions as two separate
component archives through the existing filesystem backup pipeline.

### Added

- Add a collapsed Caddy backup panel with independent `conf` and `systemd`
  scheduling, manual backups, status, and history through the existing controls.
- Discover Caddy's systemd fragment and drop-ins without requiring a running
  service. Preserve component identities and policies across release/path changes.
- Extend the shared archive helper to selected files/directories, preserving
  original locations and snapshotting the selected paths before execution.

### Changed

- Set the discovered software name to Caddy while keeping it out of manual
  application discovery. Keep its executable deployment separate from backups.
- Name the two archives with `caddy-conf` and `caddy-systemd`; preserve existing
  application directory archive filenames, layout, and Backup Vault behavior.

### Documentation

- Document Caddy backup sources, archive layout, permissions, discovery failure
  behavior, and the fresh-schema source-path snapshot field.

## [2.1.4] - 2026-12-06 @ 10:20

### Summary

Discover installed Caddy releases during normal inventory scans, including stopped
servers, using the existing software deployment model and displays.

### Added

- Collect Caddy's release and executable path through the host command interface
  without requiring manual application registration or changing its service.
- Share matching releases across hosts, preserve deployment identity across
  upgrades, and retain previous inventory when collection fails.

### Documentation

- Document Caddy discovery's model mapping, scan scope, and PATH-based detection.
- Default project work to the existing `/opt/dev/cmdb` checkout; create a Git
  worktree only when explicitly requested.

## [2.1.3] - 2026-12-06 @ 10:07

### Changed

- Standardize machine environment labels as Unclassified, Development, Quality
  Assurance, and Production, with definitions in `DLabel.ENVIRONMENTS` shared by
  the dropdown and inventory box headings. Preserve stored environment values.

## [2.1.2] - 2026-12-06 @ 09:43

### Fixed

- Check IP-level reachability after ARP discovery so responding hosts such as
  Bingo are not marked offline solely because an ARP probe received no response.
  Keep ARP-only responders and MAC addresses, limit fallback probes to inventoried
  hosts within scope, share the existing discovery timeout, and preserve stored
  status when discovery is incomplete.
- Use IP-level probes for raw and OS follow-up scans so implicit ARP discovery
  does not reject an already-discovered host.

## [2.1.1] - 2026-11-15 @ 15:40

### Summary

Kernel patching keeps the current kernel plus one previous version to limit
space used in `/boot`, using APT's kernel-only cleanup and DNF's two-version limit.

### Changed

- Use Debian's default two-kernel retention and enable kernel-only automatic
  removal after kernel updates, leaving unrelated unused packages alone.
- Set Fedora kernel updates to `installonly_limit=2`; other patching does not
  change kernel retention or run kernel cleanup.

### Documentation

- Record the commands, backup reference, and verification results for the
  authorized Neuromancer database repair under 2.1.0.

## [2.1.0] - 2026-11-15 @ 15:07

### Summary

Separate kernel patching with reboot verification from other patching without a
reboot, and support both Debian and Fedora hosts with independent cron schedules.

### Added

- Per-host kernel and other patch policies, Patch Now actions, queue deduplication,
  status, and patch-type reporting; both schedules start disabled.
- Fedora DNF update and package-health checks alongside Debian APT support.
- Regression coverage for package filtering, reboot behavior, separate schedules,
  cron rollback, API validation, and fresh-schema queue constraints.

### Changed

- Exclude kernel packages from other patching and limit kernel jobs to installed
  kernel families and their required dependencies.
- Remove broad Debian autoremove from patch jobs to keep cleanup outside the
  selected patch scope; old kernels require separate administrator cleanup.
- Store patch type on jobs and schedules in fresh schemas; existing schemas are
  not migrated automatically under the initial development policy.

### Production schema repair

Applied on Neuromancer after the 2.1.0 upgrade retained the old `Patch` and
`PatchSchedule` tables. `CREATE TABLE IF NOT EXISTS` did not add `patchType`,
so both patching API endpoints returned HTTP 503 while `/health` remained 200.
This was an explicitly authorized one-time production repair, not an automatic
installer migration. The SQL was first tested locally against the old schema
with synthetic records, including both reboot constraints and separate schedules.

The existing backup stayed on Neuromancer at
`/imports/disk1/backups/neuromancer/db/cmdb/mariadb-neuromancer-cmdb-2026-11-15_17:00:01.dump`.
It contained both patch tables and a dump-completion marker. Its SHA-256 was
`c514cccddcd400182571e2ae748d87280b1336e5cd724c060fbaaa20cd0be7d3`.

The following repair commands ran through SSH from Sally as the FreeIPA `codex`
account, using its existing Kerberos ticket and noninteractive sudo. They apply
once to the pre-2.1.0 table layout; do not rerun them after the columns exist.
The temporary defaults classify all legacy jobs and schedules as `kernel`,
preserving their reboot behavior and existing schedule IDs and cron entries.
Historical jobs included other package updates before the split. Other patching
remains disabled until configured separately. The defaults are then removed so
new records must explicitly select their patch type.

```sh
sudo -n -u codex -H -- ssh -o BatchMode=yes -o StrictHostKeyChecking=yes neuromancer.lab.osoyalce.com /bin/sh -s <<'REMOTE'
set -eu
backup=/imports/disk1/backups/neuromancer/db/cmdb/mariadb-neuromancer-cmdb-2026-11-15_17:00:01.dump
sudo -n test -s "$backup"
active_jobs=$(sudo -n mariadb --no-defaults --protocol=socket --user=root --database=cmdb --batch --skip-column-names --execute="SELECT COUNT(*) FROM Patch WHERE status IN ('queued','patching','rebooting')")
[ "$active_jobs" = 0 ] || { printf 'Active patch jobs: %s; wait before repairing.\n' "$active_jobs" >&2; exit 1; }
sudo -n systemctl stop cmdb-server.service
sudo -n systemctl stop cmdb-patch.service
sudo -n mariadb --no-defaults --protocol=socket --user=root --database=cmdb <<'SQL'
SET SESSION lock_wait_timeout = 15;

ALTER TABLE Patch
    ADD COLUMN patchType VARCHAR(16) CHARACTER SET utf8mb4
        COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'kernel' AFTER machine,
    DROP CONSTRAINT Patch_reboot_ck,
    ADD CONSTRAINT Patch_type_ck CHECK (BINARY patchType IN ('kernel','other')),
    ADD CONSTRAINT Patch_reboot_ck CHECK (
        (patchType='other' AND rebootOn IS NULL AND status<>'rebooting') OR
        (patchType='kernel' AND (status NOT IN ('rebooting','succeeded') OR
            (startedOn IS NOT NULL AND rebootOn IS NOT NULL AND bootId IS NOT NULL)))),
    ADD CONSTRAINT Patch_success_ck CHECK (
        status<>'succeeded' OR (startedOn IS NOT NULL AND bootId IS NOT NULL));
ALTER TABLE Patch ALTER COLUMN patchType DROP DEFAULT;

ALTER TABLE PatchSchedule
    ADD COLUMN patchType VARCHAR(16) CHARACTER SET utf8mb4
        COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'kernel' AFTER machine,
    DROP INDEX PatchSchedule_machine_uq,
    ADD UNIQUE KEY PatchSchedule_machine_type_uq (machine, patchType),
    ADD CONSTRAINT PatchSchedule_type_ck CHECK (BINARY patchType IN ('kernel','other'));
ALTER TABLE PatchSchedule ALTER COLUMN patchType DROP DEFAULT;
SQL
sudo -n systemctl start cmdb-patch.service
sudo -n systemctl start cmdb-server.service
sudo -n systemctl is-active cmdb-server.service cmdb-patch.service
sudo -n mariadb --no-defaults --protocol=socket --user=root --database=cmdb <<'SQL'
SELECT patchType, status, COUNT(*) AS jobs FROM Patch GROUP BY patchType, status;
SELECT patchType, enabled, COUNT(*) AS schedules FROM PatchSchedule GROUP BY patchType, enabled;
SELECT TABLE_NAME, COLUMN_NAME, IS_NULLABLE, COLUMN_DEFAULT, COLLATION_NAME
FROM information_schema.COLUMNS
WHERE TABLE_SCHEMA='cmdb' AND TABLE_NAME IN ('Patch','PatchSchedule') AND COLUMN_NAME='patchType';
SELECT INDEX_NAME, NON_UNIQUE, GROUP_CONCAT(COLUMN_NAME ORDER BY SEQ_IN_INDEX) AS columnsInIndex
FROM information_schema.STATISTICS
WHERE TABLE_SCHEMA='cmdb' AND TABLE_NAME='PatchSchedule' AND INDEX_NAME='PatchSchedule_machine_type_uq'
GROUP BY INDEX_NAME, NON_UNIQUE;
SQL
for endpoint in health api/patching/hosts api/patching/report; do
    code=$(curl --noproxy '*' --silent --show-error --max-time 15 --output /dev/null --write-out '%{http_code}' "http://127.0.0.1:14444/$endpoint")
    printf '%s HTTP %s\n' "$endpoint" "$code"
    [ "$code" = 200 ]
done
sudo -n systemctl show cmdb-server.service cmdb-patch.service --property=Id,ActiveState,SubState,ExecMainStatus
REMOTE
```

Both services restarted successfully. The repair retained all 23 historical
jobs (14 failed and nine successful) and all seven enabled schedules. `/health`,
`/api/patching/hosts`, and `/api/patching/report` each returned HTTP 200 after
the repair. API response bodies were discarded during verification.

## [2.0.2] - 2026-11-15 @ 05:45

### Summary

Expose SSH host-key changes that prevent inventory refreshes, including after
reinstalling a machine with Fedora. A muted amber machine border marks the
stored warning until SSH access succeeds.

### Added

- Record host-key mismatches in scan status and machine inventory; show their
  explanation in machine details and preserve the amber border during selection.
- Cover Fedora release collection and replacement of an existing Debian
  deployment without affecting other machines sharing that software definition.

### Fixed

- Verify agent SSH access by both hostname and resolved IPv4 addresses during
  IPA setup/checks, detecting stale IP trust entries used by the scanner.
- Document verified host-key replacement for machines that have been reinstalled.

## [2.0.1] - 2026-11-14 @ 17:45

### Fixed

- Bootstrap the local service account and SSH key during IPA setup so a fresh
  deployment does not require an earlier installation to create the key.
- Wait for SSSD to load newly created IPA SSH/sudo policy before replacing
  a local agent account.
- Accept both Debian and Fedora capitalization in effective SSH configuration
  output when verifying IPA public-key access.
- Clarify that the deployment operator, host SSH authentication, and IPA
  administrative ticket are separate; document SSH-agent use for remote setup.

## [2.0.0] - 2026-11-14 @ 16:16

### Changed

- Use FreeIPA-managed `cmdbagent` for host access, with passwordless sudo for
  MariaDB setup/deletion, patching, and reboots. Keep the local `cmdb` daemon unchanged.
- Remove local agent provisioning and legacy account-transition tooling.

### One-time setup

Run `scripts/setup-ipa-agent.py` on **Neuromancer, the CMDB server**, from a
separate checkout containing this change. Use your normal administrator login,
the system `/usr/bin/python3` with the FreeIPA client installed, and the existing
CMDB key at `/var/lib/cmdb/.ssh/id_ed25519`. The private key stays on Neuromancer.
The local `cmdb` service account is retained.

Preview the migration without executing commands:

```sh
/usr/bin/python3 scripts/setup-ipa-agent.py --ssh-user nadim
```

The default targets are Bingo, Islands, Kermit, Neuromancer, Paris, Phoebe,
Sally, and Wintermute in `lab.osoyalce.com`. `nadim` is an example administrator
login; choose an existing account with SSH access and passwordless `sudo -n`
on every target. Administrator SSH host keys must already be trusted. Each host
must already be enrolled in IPA and have SSSD, its SSH-key and sudo helpers,
OpenSSH server, and Python 3 installed. The script checks these prerequisites
before creating directory objects or changing host configuration.

Pause CMDB schedules and let active backup, discovery, and patch jobs finish.
The script refuses to remove a local agent account while it has running
processes. Obtain Linux sudo access and a separate IPA administrator ticket,
then apply:

```sh
sudo -v
kinit admin
/usr/bin/python3 scripts/setup-ipa-agent.py --ssh-user nadim --apply
```

Run the script as your administrator login, without putting `sudo` before
Python: it uses your Kerberos ticket for IPA and elevates individual Linux
commands. It creates or updates:

- IPA user `cmdbagent`, with `/bin/sh`, `/home/cmdbagent`, and the existing CMDB
  public key. Existing IPA UID/GID and other public keys are preserved.
- Host group `cmdb-agent-hosts`, containing the selected hosts.
- HBAC rule `cmdb-agent-access`, permitting `sshd`, `sudo`, and `sudo-i` for
  `cmdbagent` on that host group.
- Sudo rule `cmdb-agent-root`, permitting all commands as root without a password
  (`!authenticate`), scoped to `cmdbagent` and that host group.

On each target it configures SSSD SSH/sudo responders, IPA sudo policy lookup,
and OpenSSH's `sss_ssh_authorizedkeys` lookup. It preserves other SSSD settings
and existing NSS sources. Hosts managed by authselect must already have sudo
lookup enabled; if preflight reports it missing, run this on that host first:

```sh
sudo authselect enable-feature with-sudo
```

The script backs up changed configuration, local account records, and the old
agent home under a private, root-owned
`/var/backups/cmdb-ipa-agent/<timestamp>/` directory on each host. It verifies
the qualified IPA identity, public key, and noninteractive root sudo before
removing a same-name local account/group and creating the IPA user's local
home. It then tests SSH from the local `cmdb` service account with the existing
private key. A failed SSH syntax check restores the configuration files;
other completed steps are retained. Correct the reported problem and rerun
`--apply`; existing objects created by the script are reused. Conflicting
same-name IPA rules are rejected for inspection.

Files outside the old agent home retain their existing numeric ownership.
The script reports each removed account's UID/GID. Reconcile any old-agent-owned
backup directories and files on the storage server before resuming backups;
the script does not recursively change ownership on shared storage.

After cutting the release, deploy from the released checkout and verify again:

```sh
sudo scripts/upgrade.sh
/usr/bin/python3 scripts/setup-ipa-agent.py --ssh-user nadim --check
```

Upgrade provisions local MariaDB socket access and the `cmdb` to `cmdbagent`
sudo rule; discovery provisions remote MariaDB socket access. `--check` verifies
the existing directory policy, host integration, CMDB-key logins, and local
`cmdb` to `cmdbagent` to root access without changing configuration or accounts.
Resume schedules after these checks pass.

For a smaller initial rollout, provide explicit enrolled FQDNs, including the
CMDB server, and repeat the same host list with `--apply` and `--check`:

```sh
/usr/bin/python3 scripts/setup-ipa-agent.py --ssh-user nadim \
  --hosts neuromancer.lab.osoyalce.com bingo.lab.osoyalce.com
```

When expanding the rollout, include every host already in the script's host
group. It refuses to silently remove existing host membership.

## [1.14.2] - 2026-11-06 @ 19:28

### Changed

- Prefix new directory-backup filenames with `files-`, matching the `mariadb-`
  prefix used for database dumps.

## [1.14.1] - 2026-11-06 @ 19:00

### Summary

Bound automatic unclassified-device captures to 30 seconds and scan common TCP
ports with lightweight service detection so transient devices do not hold up
inventory for minutes.

### Changed

- Replace all-port, exhaustive version, OS, default-script, and traceroute scanning with
  the 1,000 most common TCP ports, lightweight service probes, and one retry.
- Keep DNS resolution disabled and apply the same 30-second limit to the Nmap
  host scan and subprocess wait, removing the additional 30-second grace period.
- Capture interactive output and five-second progress updates so interrupted
  scans can retain early port observations instead of only a scan header.

## [1.14.0] - 2026-11-06 @ 18:48

### Summary

Capture comprehensive IP-only Nmap evidence for responding unclassified devices
before OS and SSH inventory, so their details remain available after they leave
the network.

### Added

- Store raw scan output in the machine's `RawScanData` tagged value and expose a
  `raw scan data` link in its details sidebar, opening a plain-text output page.
- Scan all TCP ports with service/version detection, OS detection, default
  scripts, and traceroute, without DNS resolution, bounded to five minutes per host.
- Preserve existing captures on scan failures or offline discovery; retain partial
  output when no previous capture exists and report incomplete scans in Status Messages.

### Changed

- Delete captured evidence when assigning dev, qa, or prod, and prevent in-flight
  scans from restoring evidence after classification or machine deletion.
- Use `LONGTEXT` for tagged values in fresh schemas to retain large scan output.

## [1.13.0] - 2026-11-04 @ 03:28

### Summary

Persist machine reachability as the `IsOnline` tagged value collected during
network, single-machine, and application scans. Show up/down through muted green
or red outer machine borders, retaining status across restarts and cron scans.

### Changed

- Update existing machines that do not respond within a successful scan's scope,
  refreshing the existing last-updated time with each online observation.
- Use detected applications as evidence a host is online; fall back to one Nmap
  check per machine when none is detected. Failed checks preserve prior status.
- Preserve the status border when selected and use normal machine/software
  backgrounds without adding fields to the details panel.

## [1.12.0] - 2026-11-04 @ 02:53

### Summary

Adopt BMForge's canonical MariaDB manager with CMDB-owned configuration,
standard collations, and strict SQL mode. Report readiness through `/health`
and keep inventory updates atomic while simplifying request, discovery, and
backup handling.

### Changed

- Release active backup targets even when recording completion fails, so a later
  request can start a new attempt.
- Centralize bounded JSON request reading and return HTTP 408 consistently for
  body-read timeouts; use connection contexts for deterministic cleanup.
- Limit backup and patch lookups to the requested target, reuse database rows in
  backup responses, and parse application constants once per discovery read.
- Validate database credentials when loaded rather than for every connection.
- Remove unused application record classes, the version helper, label entries, and the
  obsolete backup frequency field; cron expressions determine scheduling.
- Copy the pinned canonical `DbMgr` unchanged and resolve application connection
  settings through `connect_database()` for HTTP, background jobs, and tooling.
- Keep gateway environment updates inside the caller's inventory transaction,
  preventing nested transactions from committing an incomplete batch.
- Exercise the canonical constructor directly in database integration tests,
  including rollback after a gateway inventory failure.
- Replace the separate HTTP-only `/health` and database `/ready` probes with
  one `/health` endpoint reporting component states and HTTP 503 on a database
  failure; update deployment checks to use it.
- Set `STRICT_ALL_TABLES,NO_ENGINE_SUBSTITUTION` explicitly on each application
  database connection.
- Pin the database and all table defaults, remove binary/ASCII column overrides,
  and set the application connection collation explicitly.
- Keep exact MariaDB catalog identity and policy/status/checksum validation
  explicit under the new case-insensitive text collation.
- Exercise Unicode round trips and cross-database joins against disposable
  MariaDB schemas.

### Added

- Attach pinned BMForge HTTP, MariaDB, visualization, GitHub Pages, and RCA
  skills with a project-local manager and lock file.

## [1.11.1] - 2026-10-26 @ 05:48

This release is named for the element **Iodine (I)**. Iodine is needed to make 
thyroid hormones, which help regulate metabolism.

### Changed

- Indent each level of the Application and Databases backup hierarchies,
  including expanded tables, to make nesting easier to follow.

- Restore Added and Changed changelog categories for entries from 0.15.1 onward.

## [1.11.0] - 2026-10-24 @ 21:31

This release is named for the element **Manganese (Mn)**. Manganese is vital to steelmaking because it helps remove unwanted oxygen and sulfur.

### Added

- Delete confirms removal of the machine and its deployed components, cleans up
  owned database inventory and scheduled jobs, and refreshes the graph. Preserve
  other machines, shared software definitions, and saved backup history and files.

### Changed

- Place Re-Scan, Update, and Delete together below the Inventory machine details.

## [1.10.0] - 2026-10-23 @ 16:26

This release is named for the element **Magnesium (Mg)**. Burning magnesium emits a brilliant white light once used in photographic flash powder.

### Added

- Add Network between Inventory and Applications in the navigation. Its Ports
  section starts expanded and reports stored listener declarations by Host,
  Application, Service Name, and Port Number, with sortable headings and a
  second header row of wildcard filters defaulting to `*`.

## [1.9.0] - 2026-10-23 @ 04:47

This release is named for the element **Sodium (Na)**. Sodium reacts vigorously with water, releasing heat and hydrogen gas.

### Added

- Discover literal `CMDB_NETWORK` declarations during application scans. Store
  each listener tuple as a TaggedValue on a dedicated `Network listeners`
  DeployedComponent, linked to the application through DeployedComponentsUsage.
  Reuse deployment identities across upgrades, keep hosts' tags separate, and
  refresh valid declarations while preserving prior tags after invalid reads.
  Existing CWM tables provide storage; listener deployments are excluded from
  directory backups and the general software display.

## [1.8.1] - 2026-10-22 @ 05:11

This release is named for the element **Fluorine (F)**. Fluorine is the most electronegative element, meaning it attracts shared electrons more strongly than any other.

### Changed

- Prefill Patching's Cron Schedule with Mondays at 1 p.m. when no schedule is
  saved, preserving saved values and leaving scheduling disabled by default.

## [1.8.0] - 2026-10-22 @ 04:40

This release is named for the element **Oxygen (O)**. Oxygen makes up nearly half of Earth's crust by mass, mostly bound into minerals.

### Added

- Make Host Name editable in machine details and save it alongside the environment
  with Update, now below the values table. Successful SSH discovery continues to
  replace the saved hostname with the host-reported value.

## [1.7.0] - 2026-10-22 @ 03:19

This release is named for the element **Nitrogen (N)**. Nitrogen makes up about 78% of Earth's atmosphere, yet most organisms cannot use it directly from the air.

### Added

- Capture machine, source, and software details on each backup attempt. Backup
  Vault uses these historical values and retains records when their inventory
  targets are deleted, without changing the core CWM schema.

## [1.6.0] - 2026-10-21 @ 04:56

This release is named for the element **Carbon (C)**. Carbon can form both diamond, one of the hardest natural materials, and graphite, which is soft enough to write with.

### Added

- Identify the default gateway during network discovery, assign it the uppercase
  fallback hostname `GATEWAY`, and classify it as Production. Successful SSH
  discovery replaces the fallback with the reported hostname.

- Add a `CMDB_NETWORK` app developer guide covering literal declarations,
  runtime wiring, production overrides, and checks, with network discovery
  explicitly marked as coming.

### Changed

- Extract application discovery settings into individual `CMDB_*` developer
  references, linked from an App discovery settings guide.

## [1.5.0] - 2026-10-20 @ 17:59

The **XMM-Newton** release is named for the *ESA X-ray space observatory*.

### Added

- Declare CMDB's `cmdb` database in `DCMDB.CMDB_DATABASES`.
- Declare the HTTP listener in `DCMDB.CMDB_NETWORK` and use it for server
  defaults and installation health checks.
- Create `conf/cmdb.json` for production network overrides, preserve it during
  upgrades, and add `scripts/restart.sh` to validate and apply changes.

## [1.4.1] - 2026-10-10 @ 09:41

The **Maryam** release is dedicated to [Maryam Mirzakhani](https://en.wikipedia.org/wiki/Maryam_Mirzakhani).

### Changed

- Label the application backup panel Application and show host counts in
  parentheses, such as Wintermute (1).

## [1.4.0] - 2026-10-10 @ 09:34

This release is dedicated to [Louise Hay](https://en.wikipedia.org/wiki/Louise_Hay).

### Added

- Add a collapsed Applications panel above Databases for declared application
  directories and databases, with per-target scheduling and Backup Now controls.
  Archive directories as gzip tarballs under `<host>/files/`, show them in the
  Backup Vault, and preserve archives and history when an application is removed.
  Declared databases share existing policies and keep their `<host>/db/` paths.

- Add Delete to every Backup Vault row with Cancel / Delete confirmation,
  removing the selected dump and its record, including records for missing files.

### Changed

- Make the Databases panel collapsible and closed by default, matching Backup Vault.

- Rename the Backups page's Live Databases section to Databases.

## [1.3.1] - 2026-10-10 @ 08:24

The **Karen** is dedicated to [Karen Uhlenbeck](https://en.wikipedia.org/wiki/Karen_Uhlenbeck).

### Changed

- Keep MariaDB client providers out of the Inventory Component table while
  showing the application's database names above it.

## [1.3.0] - 2026-10-10 @ 08:15

The **Julia** release is dedicated to [Julia Robinson](https://en.wikipedia.org/wiki/Julia_Robinson).

### Added

- Show an application's discovered database names above its Component table in
  the Inventory detail sidebar, comma-separated when more than one is present.

- Discover literal `CMDB_DATABASES` declarations, refresh same-machine MariaDB
  inventory, and connect matching catalogs through a MariaDB Client DataProvider
  and ProviderConnection. Reuse client identities across scans and upgrades;
  application deletion preserves the server and backup history.

### Changed

- Store MariaDB database inventory as relational Catalogs in the fresh schema.

## [1.2.0] - 2026-10-10 @ 07:41

The **Hilda** release is dedicated to [Hilda Geiringer](https://en.wikipedia.org/wiki/Hilda_Geiringer).

### Added

- Add Discovery to the right of Backups with an enabled flag, cron schedule,
  Update, and Scan Now. Periodic discovery runs independently through cron;
  the web worker scans only on explicit requests, with no startup or interval scan.

- Discover optional literal `CMDB_COMPONENTS` declarations in application constants
  and store named Components with per-machine DeployedComponents for persistent
  filesystem data. Resolve relative paths from the app installation, reuse
  records across scans, and preserve deployment IDs across release changes.

### Changed

- Show named deployed components in application details with a Component / Path
  table, linked directory names, and full paths on hover. Group components under
  their app instead of displaying duplicate applications in Inventory.

- Select Inventory applications independently, highlight the selected software,
  and show only its details. Deselecting closes the sidebar.

- Hide the Inventory details sidebar when the selected machine is deselected.

## [1.1.2] - 2026-10-07 @ 06:16

### Changed

- Keep inventory machine and software selection available while a scan runs,
  so stored details can be inspected without waiting for scan completion.

## [1.1.1] - 2026-10-05 @ 17:30

### Changed

- Standardize the release script with reusable project settings, an interactive
  release confirmation, and colorized `[ PASSED ]`, `[ FAIL ]`, and `[ WARNING ]`
  progress messages. Set `CMDB_CODENAME` from the supplied release message.

- Sort Inventory applications alphabetically, keeping the OS first and MariaDB
  second when present.

- Display the Software System type `application` as `Application` in registered
  applications and Inventory details.

## [1.1.0] - 2026-10-05 @ 03:34

### Added

- Read optional `CMDB_TYPE`, `CMDB_SUBTYPE`, `CMDB_SUPPLIER`, and `CMDB_CODENAME`
  literal strings alongside application `VERSION` during discovery. Store them
  through CWM SoftwareSystem and TaggedValue, preserve omitted metadata, and
  keep classified applications discoverable on later scans.

- Automatically prune SoftwareSystems without deployed components and their
  unused Components after every workload; report each removal in Status Messages.

### Changed

- Replace the combined scanner activities with InventoryCoordinator and five
  observation sources under `cmdb/activity/sources/`. Workloads run sequentially
  through a FIFO queue, with persistence owned by the coordinator.
- Queue application discovery when an application is added, protecting the new
  definition until its discovery attempt completes.
- Wait for Add Application discovery and pruning before refreshing both application tables,
  and report the outcome of the requested scan when later requests are running.

## [1.0.9] - 2026-10-04 @ 05:47

## [1.0.7] - 2026-10-03 @ 17:43

### Changed

- Use regular font weight for application labels inside Inventory machine boxes.

## [1.0.5] - 2026-10-03 @ 13:10

### Changed

- Rename the Inventory Refresh button to Re-Scan Network.

## [1.0.4] - 2026-10-03 @ 13:06

### Changed

- Keep Inventory Refresh working when an application is deleted during discovery:
  skip the removed definition instead of crashing the scanner, and lock existing
  definitions while recording their deployments.

## [1.0.3] - 2026-10-03 @ 07:20

### Changed

- Compact Inventory machine and application nodes using a shared size based on
  the widest displayed label plus padding; reduce spacing inside machine groups.

## [1.0.2] - 2026-10-03 @ 07:06

### Changed

- Reduce Inventory application label font size to 16px to match machine labels.

## [1.0.1] - 2026-10-03 @ 07:04

### Changed

- Reduce Inventory machine label font size from 24px to 16px.

## [1.0.0] - 2026-10-03 @ 06:57

### Changed

- Group Inventory machines into stacked, collapsible Production, Quality Assurance,
  Development, and Unclassified boxes with machine counts and responsive grids.
  Saving a machine environment moves it into its new group immediately.

## [0.15.14] - 2026-10-02 @ 18:35

### Changed

- Make Deployed Applications and Registered Applications collapsible, initially
  showing only their heading titles. Expand a heading to access its table and controls.

## [0.15.13] - 2026-10-02 @ 18:19

### Changed

- Rename the constants module and class to `DCMDB`, and move the project version
  into its literal `VERSION` constant so CMDB can discover its own installation.
  Update imports, installation tooling, and releases to use the new version source.

## [0.15.12] - 2026-10-02 @ 18:07

### Added

- Add a confirmed Delete action to each Registered Applications row. Remove the
  selected definition and its application deployments from CMDB, then refresh
  both tables. Preserve MariaDB backup history and files, disable its backup
  schedules, and reuse retained database inventory when rediscovered.

## [0.15.11] - 2026-10-02 @ 17:41

### Changed

- Rename the Add Application panel to Registered Applications and list every
  stored SoftwareSystem above an inline Application Name field and Add Application
  button. Refresh the registered table after adding an application.

## [0.15.10] - 2026-10-02 @ 05:58

### Added

- Add Size after Filename in Backup Vault, displaying recorded backup sizes
  in human-readable units such as KB and MB.

- Add a machine environment dropdown (Unclassified, Prod, QA, DEV) and an
  Update button beside Re-Scan in selected inventory machine details. Save
  `DeploymentEnvironment` as a TaggedValue on the machine's ModelElement,
  updating or creating it for dev, qa, and prod, and deleting it for Unclassified.
  Load saved classifications when selecting machines and show save results.

### Changed

- Split Backup Vault's backup timestamp into Date and Time columns, and add
  per-column text filters below the headings with a Clear filters button.

- Make the entire Backup Vault collapsible, initially showing only its title row
  with the most recent successful backup time right aligned in `YYYY-MM-DD HH:MM` format.

- Hide Backup Vault's Status column until Scan Filesystem is clicked, and hide
  it again when the table refreshes.

- Leave missing values and unchecked filesystem statuses blank in Backup Vault.

- Report `Scan complete` when scanning finishes, keeping individual application
  read failures in status history without failing the overall scan.

## [0.15.8] - 2026-10-01 @ 05:19

### Added

- Report `Inventory scan complete` when an inventory scan finishes successfully.

### Changed

- Detect installed applications using only their `D`-prefixed constants files
  (such as `DMyCount.py`).

## [0.15.7] - 2026-10-01 @ 05:07

### Changed

- Use unqualified, lowercase hostnames in application scan status messages when
  available, falling back to the IP address for unnamed hosts.

- Display Status Messages in a table with Timestamp, Source, and Message columns,
  recording each entry's time and showing it as `YYYY-MM-DD HH:MM:SS` in local time.

## [0.15.6] - 2026-10-01 @ 04:52

### Changed

- Increase inventory graph labels to 24px bold, use blue for machine selection,
  and give application boxes a lighter shade of their machine's background.

## [0.15.5] - 2026-10-01 @ 04:44

### Changed

- Give the inventory graph its own box and show selected machine details in a
  separate box on the left, stacked above the graph on narrow screens.

- Apply MyCount’s warm dark application theme to CMDB panels, tables, controls,
  navigation, status messages, and inventory graph states.

## [0.15.3] - 2026-10-01 @ 04:35

### Changed

- Changed the app's default background color to black.
- Applied a Mondrian color theme with red, yellow, blue, and warm white accents
  across navigation, controls, panels, and inventory graph states.

## [0.15.1] - 2026-10-01 @ 04:28

### Added

- Log application scan results as one-line status messages with host, application,
  and detected version, or a brief missing/read-failure outcome.
- Include the calling module's name in each status message's `source` field
  and display it before the message in the Status Messages box.
- Add a shared Status Messages box to all CMDB screens with five visible lines,
  scrollable history, and live scan updates. Keep history in server memory and
  clear it on restart.

## [0.15.0] - 2026-10-01 @ 03:42

### Added

- Discover manually added applications during inventory scans using
  `/opt/prod/<lowercase-name>/<lowercase-name>/constants/<Name>.py` and a literal
  `VERSION`; show detected deployments in Inventory and Applications.
- Add Re-Scan Applications to check application installations on inventoried
  hosts through the existing scanner worker.

- Add `DCmdb.BASE_INSTALL_DIR` with the value `/opt/prod`.

- Add an Add Application panel beneath Deployed Applications, saving a named
  SoftwareSystem without a host or deployment.

## [0.14.2] - 2026-09-30 @ 19:27

### Changed

- Make the CMDB logo and favicon background transparent.

## [0.14.1] - 2026-09-30 @ 19:22

### Added

- Added a logo.

### Changed

- Use cmdb.png as the application header logo and favicon, and as the
  documentation site's logo and favicon; include the image in service deployments.

- Make the Applications table's Install Directory heading sort ascending or
  descending like the other columns.

## [0.14.0] - 2026-09-30 @ 19:01

### Changed

- Simplify Applications to one table with Host, Application, Version, and Install
  Directory, with reversible sorting on the first three column headings.

- Remove the coding guidelines' restriction on assistant Git operations and
  release scripts, allowing them within the authorized workflow.

## [0.13.6] - 2026-09-30 @ 18:53

### Added

- Add an Expand All / Collapse All toggle to Deployed Applications, keeping its
  label synchronized with individual machine sections and resetting on page load.

## [0.13.5] - 2026-09-30 @ 18:48

### Added

- Add Applications navigation between Inventory and Patching, with a Deployed
  Applications table showing existing software deployments grouped by machine
  in the same collapsible layout as Live Databases.

- Add Re-Scan beneath the selected inventory machine's header to refresh that
  host through discovery, OS detection, and SSH inventory, retaining selection.

## [0.13.4] - 2026-09-29 @ 05:19

### Changed

- Simplify patching uptime to a single unit: seconds, minutes, hours, or days,
  with one decimal place for hours and days.

## [0.13.2] - 2026-09-29 @ 04:47

### Changed

- Show machines absent from the latest successful discovery in muted red, including
  their software boxes; selection retains the orange border.
- Match selected inventory machine borders to the page's orange border color.
- Use one per-host Status cell for the latest patch, schedule, or uptime message. New
  messages replace it immediately; unchanged polling does not restore old results.

## [0.13.1] - 2026-09-28 @ 19:37

### Changed

- Move Live Databases backup messages into a Status column beside Actions.

## [0.13.0] - 2026-09-28 @ 19:25

### Added

- Add confirmed database deletion to Live Databases, protecting cmdb and system
  databases, disabling its schedule, and retaining backup history and files.

### Changed

- Move Update beside Cron Schedule in an unlabeled column; retain Actions for
  Backup Now and Delete.

## [0.12.7] - 2026-09-28 @ 19:07

### Added

- Add the same 20-character Cron Schedule field to Live Databases. Backup schedules
  now save their own cron expressions, defaulting to daily at noon.

### Upgrade instructions

Before upgrading an existing installation, run once in the CMDB database:

```sql
ALTER TABLE BackupSchedule
    ADD COLUMN expression VARCHAR(255) NOT NULL DEFAULT '0 12 * * *';
```

Existing schedules retain daily noon timing. Fresh installations need no manual change.

### Changed

- Use one 20-character-wide text box under Cron Schedule, with a single header
  row. Keep Machine, Uptime, and Enabled on one line and let Status wrap.

## [0.12.5] - 2026-09-28 @ 18:58

## [0.12.3] - 2026-09-28 @ 18:53

### Changed

- Align all Debian host column headers along the bottom of one row, with Schedule
  alone above its five fields.
- Keep Debian host Machine, Uptime, and Enabled headers and cells on one line,
  allowing Status to wrap into the remaining space.
- Show cron field labels once in a shared second header row, with each host's
  dropdowns aligned beneath them.

## [0.12.2] - 2026-09-28 @ 18:47

### Changed

- Run apt-get autoremove after patch upgrades and before rebooting; stop before
  reboot if package cleanup fails.
- Replace the patch cron text field with five labeled dropdowns and remove the
  explanatory text. Existing backend validation handles invalid selections.

## [0.12.0] - 2026-09-28 @ 18:33

### Added

- Add per-host patch scheduling with Enabled, a five-field cron expression, and
  Update. Cron queues jobs independently of the web service using the existing
  patch runner; disabling removes the cron entry.
- Add PatchSchedule storage, created by the normal installer.

### Changed

- Refresh uptime automatically when the Patching page opens, retaining manual refresh.

## [0.11.4] - 2026-09-28 @ 18:14

### Added

- Add Uptime to Debian Hosts and a bottom-left Refresh Uptime button that reads
  current uptime through SSH without storing it in the database.

## [0.11.3] - 2026-09-28 @ 18:02

### Changed

- Update patching status and report cells in place while polling, preserving rows
  and visible results during requests to prevent flicker.

## [0.11.2] - 2026-09-28 @ 17:53

### Changed

- Remove stored apt output from patch jobs and Patch Report; retain status, timing,
  and errors. Remove the Patch output column from the schema.

### Upgrade instructions

After upgrading the application, run this once in the existing CMDB database to
remove the old apt output column and its stored contents:

```sql
ALTER TABLE Patch DROP COLUMN output;
```

Fresh installations already omit this column and need no manual change.

## [0.11.1] - 2026-09-28 @ 17:46

### Changed

- Simplify Debian Hosts to Machine, Actions, and Status columns.
- Add a separate Patch Report panel with the most recent 100 runs, elapsed time,
  outcomes, errors, and expandable package output.

## [0.11.0] - 2026-09-28 @ 17:23

### Added

- Add Patching with Debian hosts and Patch Now, backed by an independent runner
  that records updates, reboots every successfully patched host, and verifies
  its return. Resume reboot verification after the CMDB host itself restarts.

## [0.10.4] - 2026-09-28 @ 16:25

### Changed

- Move Scan Filesystem to the bottom-left corner of the Backup Vault panel.
- Move Refresh and its timestamp inside the inventory panel, below the machine view.
- Match Backup Vault's Scan Filesystem and Delete Record buttons to Inventory's
  Refresh button styling.

## [0.10.3] - 2026-09-28 @ 16:19

### Changed

- Show filenames in Backup Vault with the configured backup directory above the table.
- Add Scan Filesystem to mark recorded dumps Found or Missing without checksum checks.
  Missing rows offer Delete Record, which rechecks absence and removes only the record.

## [0.10.1] - 2026-09-28 @ 16:04

### Changed

- Store new database dumps in `<host>/db/<database>/`, creating the directory
  as needed and keeping temporary files alongside the final dump.
- Remove the Frequency column from Live Databases; scheduled backups remain
  fixed to daily at noon.

## [0.10.0] - 2026-09-28 @ 15:57

### Added

- Enable Update to persist backup settings and manage daily noon cron entries
  through python-crontab, preserving unrelated jobs. Disabling removes the cron
  entry; retention is saved without deleting files.
- Add the independent venv-based cmdb-backup.py runner, using shared backup code
  to execute and record jobs without the web service. Install cron support and
  give the service account read access to its database configuration.

### Changed

- Stop marking running backups failed when the web service restarts or reads
  backup records, since jobs can now run independently under cron.

## [0.9.11] - 2026-09-28 @ 15:27

### Changed

- Combine the application and view names into one heading: CMDB Inventory or
  CMDB Backups, with matching text sizes.

## [0.9.10] - 2026-09-28 @ 15:24

### Added

- Show Inventory beneath the CMDB subtitle on the homepage, matching the Backups
  heading's size and placement.

### Changed

- Move the Backups heading into the CMDB title box below the subtitle, preserving
  its size and removing its separate box.

## [0.9.9] - 2026-09-28 @ 15:19

### Changed

- Split the Backups view into separate Backups, Live Databases, and Backup Vault
  boxes, with the backup files table inside Backup Vault.
- Replace the Backup Files FQDN column with Filename, showing the full path
  using the configured backup directory and each recorded dump pathname.

## [0.9.8] - 2026-09-28 @ 15:13

### Added

- Show Elapsed Time (`HH:MM:SS`) for backup files, measured from the CMDB job's
  start through completion, including queue time and preparation.
- Add a Backup Files table beneath Live Databases, showing successful backups
  newest first with backup time, machine, database, and FQDN. Refresh it after
  a manual backup completes.

### Changed

- Use “Processing backup job...” while a backup is starting or running.
- Simplify dump filenames to `YYYY-MM-DD_HH:MM:SS`, removing fractional seconds
  and the attempt-ID suffix.

## [0.9.7] - 2026-09-28 @ 14:52

### Fixed

- Remove the NFS filesystem check so backups also work on Wintermute's local
  backing storage. Keep temporary files in the destination directory.

## [0.9.6] - 2026-09-28 @ 14:46

- Corrected backup target directory.

## [0.9.4] - 2026-09-28 @ 14:43

### Added

- Implement Backup Now with asynchronous bookkeeping, host-local MariaDB dumps
  directly into the NFS backup directory, SHA-256 checksums, status polling, and
  Last Backup updates. Keep temporary files beside final dumps. Add agent dump
  privileges and local service write access; scheduling and retention remain deferred.
- Add the application-specific Backup entity and table for individual attempts,
  with inventory references, timestamps, status, file path, size, SHA-256 checksum,
  and failure details. Enforce consistent completion records independently of schedules.
- Add the application-specific BackupSchedule table and entity, with one policy
  per ModelElement, disabled by default, daily frequency, and validated retention
  choices. UI persistence and backup execution remain pending.

## [0.9.3] - 2026-09-28 @ 13:51

### Added

- Add per-database Enabled checkboxes, fixed Daily frequency, and Retention
  choices of 1 week, 2 weeks, 1 month, or Forever. Add disabled Update and
  Backup Now buttons pending backup implementation; settings are not yet saved.

## [0.9.2] - 2026-09-28 @ 13:00

### Changed

- Remove the horizontal rule beneath the main page title.
- Group database backups into collapsed host sections with user database counts,
  such as `Islands - 1 DB`. Exclude `mysql`, `information_schema`,
  `performance_schema`, and `sys` from backup lists and counts.

## [0.9.0] - 2026-09-28 @ 12:51

### Added

- Add a top-right Backups link that replaces the inventory panel with a database
  table showing Host, Database, and placeholder Last Backup values (`---`).
  The link changes to Inventory to return to the existing homepage.

## [0.8.1] - 2026-09-28 @ 11:52

### Changed

- Group MariaDB database names with user databases first, followed by a horizontal
  rule when present, then system databases on their own lines.

## [0.8.0] - 2026-09-28 @ 11:47

### Added

- Show stored database names as the final Database(s) row in MariaDB details,
  one name per line.

### Removed

- Remove Deployed Components from machine details and Codename from MariaDB
  details in the GUI.

## [0.7.5] - 2026-09-28 @ 11:38

### Changed

- Clicking a machine or its software loads all its software details below the
  expanded machine details, OS first and MariaDB next. Software sections have
  collapsible headings and start collapsed.

### Removed

- Remove the Edit button and hostname editing controls from machine details.

## [0.7.4] - 2026-09-28 @ 11:28

### Added

- Add a collapsible Machine heading to the left details panel; clicking a machine
  expands its details. Clicking nested software shows Software System details
  below the machine in the same panel.

## [0.7.3] - 2026-09-28 @ 11:16

### Removed

- Remove the Machine dropdown; select machines by clicking their graph nodes.

## [0.7.2] - 2026-09-28 @ 10:52

### Changed

- Shorten MariaDB graph labels to the release number (for example, `MariaDB
  11.8.6`), retaining the complete version in the database.

## [0.7.1] - 2026-09-28 @ 10:48

### Fixed

- Explicitly disable TLS for agent provisioning and inventory connections over
  local MariaDB Unix sockets, fixing certificate verification failures during
  installation and remote discovery. After updating the checkout, rerun
  `sudo scripts/install.sh` to resume the interrupted installation.

## [0.7.0] - 2026-09-28 @ 10:45

### Added

- Display MariaDB below the OS inside each machine, using the same rounded
  software box style regardless of discovery order.

- Collect MariaDB server version, data directory, and database names through
  the local/SSH agent path. Store software releases, DataManager deployments,
  and linked Schema records, reusing identities on repeated scans.

- Prepare database inventory storage with ModelElement.name, Package, Schema,
  DataManager, and the CWM DataManagerDataPackage association. Keep inherited
  fields on their parents and preserve both many-valued association ends.

- Provision MariaDB `cmdbagent@localhost` with Unix-socket authentication and
  `SHOW DATABASES` access. SSHDb checks existing agents and provisions remote
  accounts through root SSH when needed; install/upgrade handles the local account.
- Keep repeatable database-account SQL in `schema/cmdbagent.sql`.

### Installation

Use uninstall/install for this release's fresh schema; no record migration is
provided. Installation also provisions the local database agent. Refresh provisions remote MariaDB
agents where root SSH and local MariaDB administrative access are available.
Refresh populates MariaDB software and database inventory. Backup jobs remain future work.

## [0.6.3] - 2026-09-28 @ 10:09

### Changed

- Use `cmdbagent` for managed-host inventory, retaining local `cmdb` as the
  service/key owner. Install and upgrade provision the local agent and sudo rule.

### Added

- One-time remote cleanup script to delete legacy `cmdb` accounts and homes,
  skipping the local server and reporting per-host failures.

### Upgrade instructions

Run these commands in order from the development checkout:

```sh
sudo scripts/upgrade.sh
sudo /opt/prod/cmdb/.venv/bin/python -B scripts/cleanup-remote-cmdb.py
```

Upgrade provisions the local `cmdbagent` account and switches inventory access
to that identity. The scanner provisions remote `cmdbagent` accounts as needed.

The one-time cleanup reads discovered hosts from the database, connects as root
using the existing CMDB SSH key, and removes each legacy remote `cmdb` account
and its home directory. Remote root must authorize that key. The local machine
is skipped, preserving its `cmdb` service account, SSH key, and home.

Review the per-host results. Failed removals produce a nonzero exit status;
resolve those failures and rerun the cleanup as needed. Already-removed
accounts are skipped safely.

## [0.6.1] - 2026-09-28 @ 09:43

### Added

- Show deployed software as rounded rectangles inside machine nodes, with
  labels such as `Debian (trixie) 13.6` from SoftwareSystem and its codename tag.

### Changed

- Hide Site in the machine details display.

- Set SoftwareSystem supplier to `Debian` for host releases with `ID=debian`.

## [0.6.0] - 2026-09-28 @ 09:30

### Added

- Store Linux release ID and full Debian version on SoftwareSystem, with the
  release codename in CWM TaggedValue attached through ModelElement.

- Collect OS release information alongside hostnames and MAC addresses through
  the shared local/SSH path, updating the existing OS deployment at `/`.

### Fixed

- Execute SSH-interface commands directly for local targets and skip local SSH
  provisioning. Share hostname and interface MAC collection across local and
  remote machines, populating the CMDB host's MAC when Nmap omits it.

## [0.5.3] - 2026-09-28 @ 09:03

### Changed

- Move MachineScanner to `cmdb/activity`, keeping its lifecycle managed by the server.

### Added

- SSH follow-up after scanning: test port 22 and `cmdb` login, provision the remote
  account and public key through root when needed, retest, and store its hostname.
  New host keys are recorded in the persistent local known-hosts file.
- Optional remote `user` for SSH commands, including direct root login using the
  existing local `cmdb` key without local sudo.
- SSH interface for remote commands as `cmdb`, with a persistent local Ed25519
  key generated during installation and retained across uninstall/install.
- `DLabel.py` maps model attribute names to readable GUI labels in machine details.

### Fixed

- Enforce agreement between `DeployedComponent.machine` and inherited
  `ModelElement.namespace` with a composite foreign key; document the invariant
  in Schema Notes.

## [0.5.2] - 2026-09-28 @ 08:12

### Fixed

- Match table names to CWM class names exactly and replace the extra deployed
  software system layer with SoftwareSystem ownership of Component.
- Store ownership on ModelElement and Namespace, with shared parent/child IDs,
  rather than copying inherited fields onto software deployment classes.
- Update backend queries and fresh-schema tests for the corrected model.

## [0.5.0] - 2026-09-28 @ 07:33

### Added

- OS scanning with SoftwareSystem, Component, and DeployedSoftwareSystem entities
  and tables, linked to each machine through its root DeployedComponent.
- Separate OS scan timeout and reporting documentation. Inconclusive OS results
  preserve stored classifications; failed OS scans retain machine discovery.

### Changed

- Use fresh-install schemas without record migrations during initial development.
- Represent `Machine.deployedComponent` as a collection of deployment IDs.
- Clarify that storage needs determine the CWM subset and that inherited
  attributes stay on their owning parent classes.
- Document CWM 1.1 SoftwareDeployment as the core model reference, with scope
  limited to the classes, attributes, and relationships the application needs,
  and require one-to-one mapping to Python entities and the database schema.
- Installer completion message now reports `CMDB server listening on port: 14444`.

## [0.4.2] - 2026-09-28 @ 07:07

### Changed

- Install a passwordless sudoers rule granting `cmdb` unrestricted arguments to
  root Nmap scans; the interface now uses sudo and the service permits privilege
  elevation. Uninstall removes the rule while retaining credentials and accounts.

## [0.4.0] - 2026-09-28 @ 07:00

### Added

- `scripts/uninstall.sh` removes the installed service, application, and database,
  retaining credentials and accounts for reinstallation.

## [0.3.14] - 2026-09-28 @ 06:49

### Added

- Optional Machine `macAddress`, populated from Nmap when available, persisted
  across scans, and displayed in machine details; includes existing-table migration.
- Standalone ProviderConnection entity with a required `dataProvider` owner reference.
- DataProvider entity inheriting from DataManager, with a `resourceConnection`
  list supporting zero or more ProviderConnection objects.
- DataManager entity inheriting `pathname` and `machine` from DeployedComponent.

- DeployedComponent entity with required `pathname` and `machine` attributes,
  and a `deployedComponents` table linking multiple components to stable `machines.id` values.
- Auto-increment machine IDs, including migration of existing machine records.

## [0.3.13] - 2026-09-27 @ 21:52

### Changed

- Display named machines as uniform 160 × 80 rounded rectangles; unnamed machines remain circles.

## [0.3.11] - 2026-09-27 @ 21:40

### Changed

- Sort the machine dropdown by unqualified hostname, followed by unnamed machines
  in numeric IP order; re-sort after hostname edits.

## [0.3.10] - 2026-09-27 @ 21:38

### Changed

- Replaced the machine count and selection hint with the left-aligned machine dropdown.

- Moved Edit, Save, and Cancel into the details panel, left-aligned below the table.

## [0.3.9] - 2026-09-27 @ 21:34

### Changed

- Display machine timestamps and Last refresh in browser-local time using
  `YYYY-MM-DD HH:MM:SS`, preserving stored precision.
- Moved selected-machine details to a key/value table left of the graph, stacking
  above the graph on narrow screens.

## [0.3.8] - 2026-09-27 @ 21:27

### Changed

- Show machines without hostnames as grey nodes, including a lighter grey when selected.

### Removed

- Automatic hostname discovery: disabled Nmap DNS resolution and removed reverse
  lookups. Scans preserve hostnames, which are maintained through manual editing.

## [0.3.7] - 2026-09-27 @ 21:22

### Changed

- Refresh now signals the scanner worker, waits for scan completion, and reloads
  the inventory. Concurrent refreshes share the active scan; failures are shown in the UI.

## [0.3.6] - 2026-09-27 @ 21:12

### Added

- Edit, Save, and Cancel controls for the selected machine's hostname, with
  database persistence and immediate graph/detail updates. Scans retain existing hostnames.

### Changed

- Reduced machine labels to 16px and darkened unselected nodes, using the previous
  green for selected nodes.

## [0.3.5] - 2026-09-27 @ 20:59

### Changed

- Use 18px machine labels showing the capitalized, unqualified hostname when
  available, otherwise the IP address.

## [0.3.4] - 2026-09-27 @ 20:57

### Changed

- Styled machine nodes dark green with bold white 24px labels.

## [0.3.3] - 2026-09-27 @ 20:54

### Changed

- Changed the machine graph to a circle layout, including when the panel resizes.

- Resolve missing scan hostnames through reverse DNS, retaining records when lookup fails.
- Place hostname and IP labels inside larger machine bubbles.

## [0.3.2] - 2026-09-27 @ 20:48

### Fixed

- Limited the generated-site vendor ignore rule to the repository root so the
  bundled Cytoscape.js library and license can be included in deployments.

## [0.3.1] - 2026-09-27 @ 20:39

### Changed

- Moved Last refresh to the bottom-right corner, opposite the Refresh button.

### Added

- Bottom-left Refresh button to reload the machine graph and page timestamp.

## [0.3.0] - 2026-09-27 @ 20:34

### Changed

- Removed the database readiness and documentation links from the landing page.
- Boxed the landing-page title and horizontal rule, and replaced the running
  message with the page refresh time in `MMM DD - HH:MM:SS` format (server local time).

### Added

- Full-height machine panel using locally bundled Cytoscape.js, a database-backed
  machine endpoint, and clickable nodes showing stored machine details.
- Periodic machine discovery with a configurable scan interval, database upserts,
  and `createdOn` / `updatedOn` timestamps, including existing-table upgrades.
- External `schema/cmdb-schema-v1.sql` applied during installation and upgrades to
  create the `machines` table with the Machine entity's attributes.
- Machine entity with `ipAddress`, `hostName`, `site`, and `deployedComponent` attributes.
- Nmap interface using python-nmap for network scans, with configurable targets,
  ports, scan arguments, and timeout.

## [0.2.0] - 2026-09-27 @ 19:20

## [0.1.0] - 2026-09-27 @ 19:11

### Summary

Establish CMDB's documentation and release foundation using the MyCount project
conventions and shared Minimal Mistakes theme.

### Added

- CMDB server on port 14444 with a landing page, health and MariaDB readiness endpoints.
- MyCount-style account and database provisioning, private credentials, virtual environment, systemd service, and repeatable upgrade scripts.
- Server installation documentation and HTTP/database contract tests.
- Project mission, development guidance, contributor instructions, and release documentation.
- A maintainer-run feature → dev → main release script, version file, and changelog.
- Ignore rules for generated site files.

### Changed

- Build and publish through GitHub Pages, with source checks before release.
- Use the dark Minimal Mistakes theme with an author sidebar and shared page defaults.
- Correct homepage links for the references moved into `pages/`.
- Add AutoFS front matter and correct the Port Numbers title key.
