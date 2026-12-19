---
title: Software Deployment Model
---

[Documentation index]({{ site.baseurl }}{% link index.md %})

## OS inventory

The model uses the needed subset of
[CWM 1.1 SoftwareDeployment, section 5.7](https://www.omg.org/spec/CWM/1.1/PDF/).
Each entity maps to its own table. IDs are database identity keys; references
use those IDs rather than IP addresses.

| Entity and table | Stored attributes and relationships |
| --- | --- |
| ModelElement | Auto-increment `id`; `name`; optional `namespace`; inherited `taggedValue` collection |
| TaggedValue | Technical `id`; `tag`, `value`, optional `modelElement` reference |
| Namespace | Shared `id` referencing ModelElement; `ownedElement` is the inverse of `ModelElement.namespace` |
| Package | Shared Namespace identity; target of `DataManager.dataPackage` |
| SoftwareSystem | Shared Package identity; `type`, `subtype`, `supplier`, `version` |
| Component | Shared Namespace identity; inherited `namespace` identifies its owning SoftwareSystem when present; `deployment` is the inverse of `DeployedComponent.component` |
| DeployedComponent | Shared Package identity; `pathname`, required `machine` and `component` references |
| DataProvider | Shared DataManager identity; client deployment |
| ProviderConnection | Shared ModelElement identity; provider owner and server reference |
| DataManager | Shared DeployedComponent identity; `dataPackage` references through DataManagerDataPackage |
| Catalog | Shared Package identity; database name inherited from ModelElement |
| Machine | Shared Namespace identity; `deployedComponent` is the collection of deployments referencing the machine |

The stored path is `SoftwareSystem → Component → DeployedComponent → Machine`.
A SoftwareSystem owns zero or more Components; a Component has zero or one
owning namespace. A Component has zero or more deployments, each referencing
exactly one Component and exactly one Machine.

Ownership is stored on `ModelElement.namespace`, with a foreign key to
`Namespace.id`. `Namespace.ownedElement` is derived by reading that inverse
relationship. Both fields stay on their owning parent classes. Each adopted
subclass shares its parent's ID through foreign keys. The scanner assigns a
Component's namespace to its SoftwareSystem and a DeployedComponent's namespace
to its Machine.

ModelElement, Namespace, and Package supply the adopted core hierarchy.
Intermediate classes with no currently needed fields, such as Classifier and
Subsystem, remain omitted; entities inherit from their nearest implemented
ancestor. The newly needed `name` attribute stays on ModelElement.
There is no DeployedSoftwareSystem entity or association table in this subset.

MariaDB discovery creates a deployed DataManager linked to relational Catalog
objects through `DataManagerDataPackage`. DataProvider describes
client software, rather than the MariaDB server itself. See
[Schema Notes]({{ site.baseurl }}{% link pages/schema-notes.md %}) for association
multiplicities and naming decisions.

## Discovery mapping

Nmap's structured OS classification supplies:

| SoftwareSystem attribute | Value |
| --- | --- |
| `type` | `OS` |
| `subtype` | Nmap `osfamily` |
| `supplier` | Nmap `vendor`, or null if absent |
| `version` | Nmap `osgen`, or null if absent |

The scanner accepts a classification only when Nmap reports 100% accuracy and
all classifications at that accuracy agree on these fields. Approximate,
conflicting, and missing classifications leave the stored OS unchanged.
This is a fingerprint result, not a verified product release. Generation
strings such as `6.X` are retained as reported; distribution names and exact
versions are not inferred from the freeform fingerprint description.

The scanner represents the OS deployment using `pathname="/"`, our current
modeling convention. Nmap does not inspect the remote filesystem or verify
that path. Identical OS classifications share a SoftwareSystem and Component;
each machine gets its own DeployedComponent.
Repeat scans reuse those records. A changed classification updates that
machine's deployment without changing another machine's software definition.
Unused definitions and their Components are pruned at the end of each workload.

After the Nmap passes, hostname collection also reads the host's Linux
`os-release` file through the SSH interface (directly for the local machine).
The host-reported release replaces the Nmap classification for that machine's
existing `/` deployment when available:

| SoftwareSystem attribute | Host-reported value |
| --- | --- |
| `type` | `linux` |
| `subtype` | `ID` (required), e.g. `debian` |
| `supplier` | `Debian` when `ID=debian`; otherwise `VENDOR_NAME`, or null if absent |
| `version` | For Debian, `DEBIAN_VERSION_FULL`, falling back to `VERSION_ID`; otherwise `VERSION_ID` |

`VERSION_CODENAME` is stored as a TaggedValue on the SoftwareSystem, through
its inherited ModelElement identity: `tag="VERSION_CODENAME"`, `value="trixie"`.
The relationship is declared on ModelElement, not duplicated on SoftwareSystem.
Only the needed TaggedValue attributes are adopted; its unused Stereotype
relationship and attribute-free Element parent remain omitted.

Use `/etc/os-release` when present, otherwise `/usr/lib/os-release`. Do not
infer suppliers for other distributions or substitute a kernel version for
the product release. Hosts without readable, valid release data retain the
current observation, including any classification collected by Nmap in that
scan. Each scan runs Nmap first and host-reported collection afterward.

The API returns `Machine.deployedComponent` as a list of deployed component
IDs. The same response includes a `softwareDeployments` display projection,
joining DeployedComponent through Component's owning ModelElement to SoftwareSystem
and its codename tag. This projection adds no entity or schema attributes.
The graph draws a rounded software rectangle inside its containing machine,
labelled from subtype, optional codename, and version, e.g. `Debian (trixie) 13.6`.

## Reporting

This query follows the stored relationships from a machine to its OS:

```sql
SELECT m.id, m.ipAddress, m.hostName, dc.pathname,
       ss.type, ss.subtype, ss.supplier, ss.version
FROM Machine AS m
JOIN DeployedComponent AS dc ON dc.machine = m.id
JOIN Component AS c ON c.id = dc.component
JOIN ModelElement AS me ON me.id = c.id
JOIN SoftwareSystem AS ss ON ss.id = me.namespace
WHERE ss.type IN ('OS', 'linux');
```

## Application discovery

For the constants-file convention, registration steps, and individual `CMDB_*`
references, see [App discovery settings]({{ site.baseurl }}{% link pages/app-discovery.md %}).
That guide is the starting point for developers updating an app.

The discovered version belongs to SoftwareSystem; its Component is linked to
a DeployedComponent on the host with `pathname="/opt/prod/mycount"`.
Repeated observations reuse the deployment. Definitions and components for
the same application release can be shared across hosts, while hosts with
different versions retain distinct release references. The manually created
unversioned definition is populated on the first successful discovery.
Application names supply labels in Inventory and the Applications table.

Inventory workloads check applications on each responding host after its host
details, MariaDB inventory, and Caddy inventory are collected.
Re-Scan Applications checks all inventoried hosts without running network or OS
discovery. Both use the coordinator’s single worker and FIFO request queue;
workloads run sequentially. Add Application queues discovery for the new definition on all
inventoried hosts.
Status Messages reports each checked host’s short hostname (or IP), application,
and recorded version or scan outcome.

If the scanner successfully lists `/opt/prod` and confirms the registered
application's directory is gone, it reports `installation absent, deployment removed`
for an existing deployment. It removes only that host's installation, directory
targets, listener declarations, and database client links, including declarations
retained from older releases. Other hosts, MariaDB catalogs, database schedules,
backup history, and files are unaffected. CMDB keeps directory targets with backup
history or schedules outside the active application, disables their schedules,
and removes their cron entries.

An existing installation directory with missing or invalid constants, a dangling
symlink, or an inaccessible host or parent directory leaves the deployment intact.
The scanner reports `not detected` or `read failed` and continues to the next
application. The worker can report `Scan complete` even when individual reads fail.

At the end of every workload, undeployed SoftwareSystems and their
unused Components are pruned and each removal is recorded in Status Messages.
Newly added definitions survive earlier workloads until their own queued
discovery attempt ends. An application that has never been deployed is then
pruned if discovery records no deployment.

## Network declarations

The [CMDB_NETWORK app developer guide]({{ site.baseurl }}{% link pages/cmdb-network.md %})
covers the application-side listener standard and discovery validation.
Application discovery creates a `Network listeners` Component within the release
and a plain DeployedComponent on the host, using the application installation
pathname. DeployedComponentsUsage links the application deployment to this
listener deployment. Each tuple becomes a TaggedValue on the listener
deployment's inherited ModelElement identity, named `CMDB_NETWORK.<use>` with
a JSON array string containing `[use, interface, port]`.

These are declared defaults, not verified runtime bindings. Listener deployment
identities survive upgrades, and tags remain separate for each application
deployment even when Components are shared. Valid declarations refresh the tag
set; missing or invalid declarations preserve prior tags. Explicit empty
declarations clear network tags while retaining the deployment. All writes share
the application observation transaction. The existing tables and cleanup paths
support this model; no DataManager or ProviderConnection is created. Network's
Ports report projects these listener tags into rows by host, application,
service name, and port number. The listener deployments remain excluded from
the general software display and directory backup targets.

## MariaDB discovery

After host inventory, SSHDb verifies or provisions agent access and executes
`schema/mariadb-inventory.sql` over the default local MariaDB socket. It collects
`VERSION()`, `@@datadir`, and database names from `information_schema.SCHEMATA`.
The local machine uses the same command path as remote machines.

SoftwareSystem uses `type="DBMS"`, `subtype="MariaDB"`, `supplier="MariaDB"`
(the inventory convention), and the complete server-reported version string.
Its Component is deployed as a DataManager on the discovered Machine. The
DataManager inherits `pathname`, populated with the reported data directory.
Machine ID and that path identify the observed instance across version changes.
Only the default socket instance is queried in this increment.

Each database, including system databases, becomes a Catalog with its exact name
on ModelElement. Its namespace is the DataManager, which keeps identical names
on different instances distinct. DataManagerDataPackage links the manager to
each catalog. Repeated observations reuse identities; new releases share a new
software definition without changing another machine's release. Existing
catalogs absent from a later observation are retained for now.

Commands finish before opening the inventory write connection. A complete
observation is saved in one transaction; failed or invalid reads leave prior
records untouched. The existing software graph also displays the new MariaDB
deployment; database catalogs are stored for reporting.

## Caddy discovery

Normal network and single-machine inventory scans check for Caddy after host
and MariaDB collection. No manual application registration is required.
Through the same SSH interface (directly for the local machine), discovery uses
`command -v caddy` to locate the executable on the inventory agent's `PATH` and
runs that executable's `version` command. An installed release counts as deployed
even when Caddy is stopped; discovery does not require an active service or open
port, read its configuration, or start, stop, reload, or change the server.

SoftwareSystem uses `name="Caddy"`, `type="Web Server"`, `subtype="Caddy"`, `supplier="Caddy"`
(the inventory convention), and the reported release token without its optional
leading `v` or trailing build checksum. Prerelease and build-version suffixes
are retained. Its Component is deployed as a plain DeployedComponent, not a
DataManager, with `pathname` set to the executable's absolute path. No database
catalogs are created. The named definition remains scanner-owned and is excluded
from manual application discovery.

The same release owns named `conf` and `systemd` Components. `conf` is deployed
at `/etc/caddy`. Read-only `systemctl show` collects `FragmentPath` and
`DropInPaths` for `caddy.service`; when available, `systemd` is deployed at the
unit's fragment path. Each host's selected source paths are stored as a JSON
array in its deployment's `CMDB_BACKUP_PATHS` TaggedValue. Both components use
the existing named filesystem-component persistence and
[backup pipeline]({{ site.baseurl }}{% link pages/backups.md %}). They have stable
deployment IDs across upgrades; moving the systemd fragment updates the existing
target rather than losing its policy. Failed systemd reads preserve existing
paths without discarding valid executable/version discovery. Newly discovered
installations without a systemd unit still have their `conf` deployment.

Matching releases share a SoftwareSystem and Component. Machine ID and the
case-sensitive executable path identify an installation across upgrades; updating
one machine does not change another machine's release. Inventory and Applications
display the deployment through the existing software projection.
Commands finish before the write connection opens, and the complete observation
is saved in one transaction. Missing executables, failed reads, and invalid or
unversioned development builds preserve previous records. Discovery currently
checks only the first `caddy` executable on the agent's `PATH`, not containers or
additional installations outside that path. Re-Scan Applications does not run
Caddy discovery; use a normal Inventory re-scan.
