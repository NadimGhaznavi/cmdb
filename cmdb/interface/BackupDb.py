"""Backup inventory lookup and attempt persistence."""

from cmdb.interface.DbMgr import DbMgr


class BackupDb:
    def __init__(self, db: DbMgr) -> None:
        self._db = db

    def databases(self, identity: int | None = None) -> list[dict]:
        return self._db.query(
            "SELECT s.id AS modelElement, 'database' AS kind, me.name AS databaseName, m.hostName, m.ipAddress, "
            "m.macAddress, m.site, env.value AS environment, dc.pathname AS sourcePathname, "
            "cm.name AS componentName, ss.subtype AS softwareName, ss.version AS softwareVersion, "
            "m.id AS machine, bs.id AS scheduleId, COALESCE(bs.enabled, 0) AS enabled, "
            "COALESCE(bs.expression, '0 12 * * *') AS expression, COALESCE(bs.retention, '1-week') AS retention, "
            "(SELECT MAX(b.completedOn) FROM Backup b WHERE b.modelElement=s.id "
            "AND b.status='succeeded') AS lastBackup, "
            "(SELECT b.id FROM Backup b WHERE b.modelElement=s.id ORDER BY b.id DESC LIMIT 1) AS latestBackup "
            "FROM `Catalog` s JOIN ModelElement me ON me.id=s.id "
            "JOIN DataManager dm ON dm.id=me.namespace JOIN DeployedComponent dc ON dc.id=dm.id "
            "JOIN DataManagerDataPackage dp ON dp.dataManager=dm.id AND dp.dataPackage=s.id "
            "JOIN Machine m ON m.id=dc.machine JOIN Component c ON c.id=dc.component "
            "JOIN ModelElement cm ON cm.id=c.id JOIN SoftwareSystem ss ON ss.id=cm.namespace "
            "LEFT JOIN TaggedValue env ON env.modelElement=m.id AND env.tag='DeploymentEnvironment' "
            "LEFT JOIN BackupSchedule bs ON bs.modelElement=s.id "
            "WHERE ss.type='DBMS' AND ss.subtype='MariaDB' "
            "AND LOWER(me.name) NOT IN ('mysql', 'information_schema', 'performance_schema', 'sys') "
            + ("AND s.id=%s " if identity is not None else "")
            + "ORDER BY m.id, me.name", (identity,) if identity is not None else ())

    def hosts(self) -> list[dict]:
        return self._db.query(
            "SELECT DISTINCT m.id AS machine, m.hostName, m.ipAddress FROM DataManager dm "
            "JOIN DeployedComponent dc ON dc.id=dm.id JOIN Machine m ON m.id=dc.machine "
            "JOIN Component c ON c.id=dc.component JOIN ModelElement me ON me.id=c.id "
            "JOIN SoftwareSystem ss ON ss.id=me.namespace WHERE ss.type='DBMS' AND ss.subtype='MariaDB'")

    def components(self, identity: int | None = None) -> list[dict]:
        """Filesystem backup deployments, excluding install roots, clients and listeners."""
        return self._db.query(
            "SELECT dc.id AS modelElement, 'directory' AS kind, ce.name AS componentName, "
            "ae.name AS applicationName, ss.id AS application, dc.pathname, dc.pathname AS sourcePathname, "
            "paths.value AS sourcePaths, ss.type AS softwareType, ss.subtype AS softwareSubtype, "
            "m.macAddress, m.site, env.value AS environment, "
            "ae.name AS softwareName, ss.version AS softwareVersion, m.id AS machine, "
            "m.hostName, m.ipAddress, bs.id AS scheduleId, COALESCE(bs.enabled, 0) AS enabled, "
            "COALESCE(bs.expression, '0 12 * * *') AS expression, "
            "COALESCE(bs.retention, '1-week') AS retention, "
            "(SELECT MAX(b.completedOn) FROM Backup b WHERE b.modelElement=dc.id "
            "AND b.status='succeeded') AS lastBackup, "
            "(SELECT b.id FROM Backup b WHERE b.modelElement=dc.id ORDER BY b.id DESC LIMIT 1) AS latestBackup "
            "FROM DeployedComponent dc JOIN Component c ON c.id=dc.component "
            "JOIN ModelElement ce ON ce.id=c.id JOIN SoftwareSystem ss ON ss.id=ce.namespace "
            "JOIN ModelElement ae ON ae.id=ss.id JOIN Machine m ON m.id=dc.machine "
            "LEFT JOIN TaggedValue env ON env.modelElement=m.id AND env.tag='DeploymentEnvironment' "
            "LEFT JOIN BackupSchedule bs ON bs.modelElement=dc.id "
            "LEFT JOIN TaggedValue paths ON paths.modelElement=dc.id AND paths.tag='CMDB_BACKUP_PATHS' "
            "WHERE ce.name IS NOT NULL AND NOT EXISTS (SELECT 1 FROM DataManager dm WHERE dm.id=dc.id) "
            "AND NOT EXISTS (SELECT 1 FROM DeployedComponentsUsage u "
            "WHERE u.usedComponents=dc.id AND ce.name='Network listeners') "
            + ("AND dc.id=%s " if identity is not None else "")
            + "ORDER BY m.id, ae.name, ce.name, dc.pathname", (identity,) if identity is not None else ())

    def applications(self, database_rows: list[dict]) -> list[dict]:
        rows = [row for row in self.components() if not self._is_caddy(row)]
        databases = {row['modelElement']: row for row in database_rows}
        for link in self._db.query(
            "SELECT DISTINCT ae.name AS applicationName, ss.id AS application, "
            "dc.machine, ca.id AS modelElement FROM DataProvider p "
            "JOIN DeployedComponentsUsage u ON u.usedComponents=p.id "
            "JOIN DeployedComponent dc ON dc.id=u.usingComponents "
            "JOIN ModelElement ce ON ce.id=dc.component JOIN SoftwareSystem ss ON ss.id=ce.namespace "
            "JOIN ModelElement ae ON ae.id=ss.id "
            "JOIN DataManagerDataPackage dp ON dp.dataManager=p.id JOIN Catalog ca ON ca.id=dp.dataPackage "
            "ORDER BY dc.machine, ae.name, ca.id"):
            database = databases.get(link['modelElement'])
            if database is not None and database['machine'] == link['machine']:
                rows.append(dict(database, **link, kind='database'))
        return rows

    @staticmethod
    def _is_caddy(row: dict) -> bool:
        return row['softwareType'] == 'Web Server' and row['softwareSubtype'] == 'Caddy'

    def caddy(self) -> list[dict]:
        return [row for row in self.components() if self._is_caddy(row)]

    def target(self, identity: int) -> dict | None:
        for lookup in (self.databases, self.components):
            rows = lookup(identity)
            if rows:
                return rows[0]
        return None

    def get(self, identity: int) -> dict | None:
        rows = self._db.query('SELECT * FROM Backup WHERE id=%s', (identity,))
        return rows[0] if rows else None

    def files(self) -> list[dict]:
        """Successful database dumps and directory archives, newest first."""
        return self._db.query(
            "SELECT b.id, b.completedOn AS backupTime, "
            "TIMESTAMPDIFF(SECOND, b.startedOn, b.completedOn) AS elapsedSeconds, "
            "CASE WHEN b.kind='database' THEN b.databaseName ELSE b.componentName END AS databaseName, "
            "b.hostName, b.ipAddress, b.pathname, b.sizeBytes FROM Backup b WHERE b.status='succeeded' "
            "ORDER BY b.completedOn DESC, b.id DESC")

    def start(self, target: int, started) -> int:
        """Lock the source and capture an attempt inside the caller's transaction."""
        self._db.query(
            'SELECT m.id FROM ModelElement target '
            'JOIN DeployedComponent dc ON dc.id=target.id OR dc.id=target.namespace '
            'JOIN Machine m ON m.id=dc.machine WHERE target.id=%s FOR UPDATE', (target,))
        item = self.target(target)
        if item is None:
            raise LookupError('Backup target not found.')
        columns = ('modelElement', 'kind', 'hostName', 'ipAddress', 'macAddress', 'environment', 'site',
                   'databaseName', 'applicationName', 'componentName', 'sourcePathname', 'sourcePaths',
                   'softwareName', 'softwareVersion')
        return self._db.insert(
            'INSERT INTO Backup (' + ', '.join(columns) + ', startedOn) VALUES ('
            + ', '.join(['%s'] * (len(columns) + 1)) + ')',
            tuple(item.get(column) for column in columns) + (started,))

    def is_running(self, target: int) -> bool:
        return bool(self._db.query("SELECT id FROM Backup WHERE modelElement=%s AND status='running' LIMIT 1", (target,)))

    def remove_database(self, target: int) -> None:
        self._db.execute('DELETE FROM DataManagerDataPackage WHERE dataPackage=%s', (target,))

    def delete(self, identity: int) -> None:
        self._db.execute("DELETE FROM Backup WHERE id=%s AND status='succeeded'", (identity,))

    def finish(self, identity: int, completed, *, result: dict | None = None, error: str | None = None) -> None:
        if result is not None:
            self._db.execute("UPDATE Backup SET status='succeeded', completedOn=%s, pathname=%s, "
                             "sizeBytes=%s, checksum=%s WHERE id=%s AND status='running'",
                             (completed, result['pathname'], result['sizeBytes'], result['checksum'], identity))
        else:
            self._db.execute("UPDATE Backup SET status='failed', completedOn=%s, error=%s "
                             "WHERE id=%s AND status='running'", (completed, error, identity))
