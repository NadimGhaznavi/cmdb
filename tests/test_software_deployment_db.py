"""Fresh-schema integration checks against an explicitly supplied test MariaDB socket."""

import os
import hashlib
import json
import shlex
import subprocess
from tempfile import TemporaryDirectory
from datetime import datetime
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

import pymysql

from cmdb.entity.Machine import Machine
from cmdb.interface.BackupDb import BackupDb
from cmdb.interface.BackupScheduleDb import BackupScheduleDb
from cmdb.activity.Scheduler import Scheduler
from cmdb.activity.InventoryCoordinator import InventoryCoordinator
from crontab import CronTab
from cmdb.entity.SoftwareSystem import SoftwareSystem
from cmdb.interface.DbMgr import DbMgr
from cmdb.interface.DataManagerDb import DataManagerDb
from cmdb.interface.MachineDb import MachineDb
from cmdb.interface.NamespaceDb import NamespaceDb
from cmdb.interface.NetworkDb import NetworkDb
from cmdb.interface.SoftwareDeploymentDb import SoftwareDeploymentDb
from cmdb.interface.SoftwareSystemDb import SoftwareSystemDb
from cmdb.interface.HostOperatingSystem import operating_system
from cmdb.interface.SSH import SSHHostKeyError


@unittest.skipUnless(os.environ.get("CMDB_TEST_DB_SOCKET"), "Set CMDB_TEST_DB_SOCKET for database checks")
class SoftwareDeploymentDbTests(unittest.TestCase):
    def setUp(self):
        self.db = DbMgr(host='localhost', port=3306, user='root', password='', database=None,
                        unix_socket=os.environ['CMDB_TEST_DB_SOCKET'])
        self.addCleanup(self.db.close)
        self.database = "cmdb_test_" + uuid4().hex
        self.db.execute(f"CREATE DATABASE `{self.database}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
        self.addCleanup(self.db.execute, f"DROP DATABASE `{self.database}`")
        self.db.execute(f"USE `{self.database}`")
        schema = Path(__file__).resolve().parents[1] / "schema/cmdb-schema-v1.sql"
        for statement in schema.read_text().split(';'):
            if statement.strip():
                self.db.execute(statement)
        self.machines = MachineDb(self.db)
        self.software = SoftwareDeploymentDb(self.db)

    def test_gateway_inventory_failure_rolls_back_machine_and_environment(self):
        worker = InventoryCoordinator()
        worker._network.collect = Mock(return_value=[Machine('192.0.2.7')])
        with patch('cmdb.activity.InventoryCoordinator.connect_database', return_value=self.db), \
                patch.object(self.db, 'close'), \
                patch('cmdb.activity.InventoryCoordinator.Network.default_gateway', return_value='192.0.2.7'), \
                patch.object(MachineDb, 'list_machines', side_effect=RuntimeError('projection failed')):
            with self.assertRaisesRegex(RuntimeError, 'projection failed'):
                worker.scan_inventory()
        for table in ('Machine', 'TaggedValue', 'Namespace', 'ModelElement'):
            self.assertEqual(self.db.query(f'SELECT COUNT(*) AS n FROM {table}'), [{'n': 0}])

    def test_unicode_identifiers_join_across_application_databases(self):
        peer = self.database + '_peer'
        self.db.execute(f'CREATE DATABASE `{peer}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci')
        self.addCleanup(self.db.execute, f'DROP DATABASE `{peer}`')
        self.db.execute(f'CREATE TABLE `{peer}`.LookupKey (name VARCHAR(255) NOT NULL PRIMARY KEY) '
                        'DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci')
        name = 'Résumé 東京 🚀'
        identity = NamespaceDb(self.db).create(name=name)
        self.db.execute(f'INSERT INTO `{peer}`.LookupKey (name) VALUES (%s)', (name,))
        self.assertEqual(self.db.query(
            f'SELECT me.id, me.name FROM ModelElement me JOIN `{peer}`.LookupKey p ON me.name=p.name'),
            [{'id': identity, 'name': name}])

    def test_application_backup_targets_include_only_declarations_and_share_database_policy(self):
        machine = self.machines.upsert(Machine('192.0.2.7', hostName='wintermute'))
        other = self.machines.upsert(Machine('192.0.2.8'))
        DataManagerDb(self.db).record_mariadb(machine, '11.8', '/data/', ['mycount', 'unrelated', 'mysql'])
        DataManagerDb(self.db).record_mariadb(other, '11.8', '/data/', ['mycount'])
        app = SoftwareSystemDb(self.db).create_application('MyCount')
        plain = SoftwareSystemDb(self.db).create_application('Plain')
        self.software.record_application(machine, plain, '/opt/prod/plain', '1.0')
        self.software.record_application(machine, app, '/opt/prod/mycount', '1.0',
                                         components=(('Marketing', 'pages/marketing'),),
                                         databases=(('MyCount', 'mycount'),))
        inventory = BackupDb(self.db)
        rows = inventory.applications(inventory.databases())
        self.assertEqual({row['kind'] for row in rows}, {'directory', 'database'})
        self.assertEqual({row['applicationName'] for row in rows}, {'MyCount'})
        self.assertEqual({row['machine'] for row in rows}, {machine})
        component = next(row for row in rows if row['kind'] == 'directory')
        catalog = next(row for row in rows if row['kind'] == 'database')
        self.assertEqual(component['pathname'], '/opt/prod/mycount/pages/marketing')
        self.assertEqual(catalog['databaseName'], 'mycount')
        self.assertEqual(inventory.target(component['modelElement'])['kind'], 'directory')
        self.assertEqual(inventory.target(catalog['modelElement'])['databaseName'], 'mycount')
        self.assertIsNone(inventory.target(plain))
        started = datetime(2026, 10, 7, 15, 53, 1)
        relative = 'wintermute/files/wintermute-mycount-marketing-2026-10-07_15:53:01.tgz'
        identity = inventory.start(component['modelElement'], started)
        inventory.finish(identity, started, result=dict(pathname=relative, sizeBytes=123, checksum='a' * 64))
        policy = BackupScheduleDb(self.db).save(component['modelElement'], True, '0 12 * * *', '1-week')
        BackupScheduleDb(self.db).save(catalog['modelElement'], True, '5 12 * * *', '2-weeks')
        rows = inventory.applications(inventory.databases())
        self.assertEqual(next(row for row in rows if row['kind'] == 'directory')['lastBackup'], started)
        declared_db = next(row for row in rows if row['kind'] == 'database')
        standalone_db = next(row for row in inventory.databases() if row['modelElement'] == catalog['modelElement'])
        self.assertEqual(declared_db['scheduleId'], standalone_db['scheduleId'])
        self.assertEqual(declared_db['retention'], '2-weeks')
        self.assertEqual(inventory.files()[0]['pathname'], relative)
        self.software.record_application(machine, app, '/opt/prod/mycount', '2.0',
                                         components=(('Marketing', 'pages/marketing'),),
                                         databases=(('MyCount', 'mycount'),))
        rows = inventory.applications(inventory.databases())
        self.assertEqual(next(row for row in rows if row['kind'] == 'directory')['modelElement'], component['modelElement'])
        release = next(row for row in rows if row['kind'] == 'directory')['application']
        with self.db.transaction():
            disabled = SoftwareSystemDb(self.db).delete_application(release)
        self.assertIn(policy['id'], disabled)
        self.assertFalse(BackupScheduleDb(self.db).get(policy['id'])['enabled'])
        self.assertEqual(inventory.applications(inventory.databases()), [])
        self.assertEqual(inventory.files()[0]['pathname'], relative)
        self.assertIsNotNone(inventory.get(identity))

    def test_scheduled_directory_backup_dispatches_and_persists_archive(self):
        machine = self.machines.upsert(Machine('192.0.2.7', hostName='wintermute'))
        app = SoftwareSystemDb(self.db).create_application('MyCount')
        self.software.record_application(machine, app, '/opt/prod/mycount', '1.0',
                                         components=(('Marketing', 'pages/marketing'),))
        target = BackupDb(self.db).components()[0]['modelElement']
        def connection():
            return DbMgr(host='localhost', port=3306, user='root', password='', database=self.database,
                         unix_socket=os.environ['CMDB_TEST_DB_SOCKET'])
        tab = CronTab(tab='')
        with patch('cmdb.activity.Scheduler.connect_database', side_effect=connection), \
                patch('cmdb.activity.BackupManager.connect_database', side_effect=connection), \
                patch('cmdb.interface.Cron.CronTab', return_value=tab), \
                patch('cmdb.activity.BackupManager.SSHFiles') as remote:
            remote.return_value.backup_directory.return_value = dict(
                pathname='wintermute/files/files-wintermute-mycount-marketing-2026-10-07_15:53:01.tgz',
                sizeBytes=42, checksum='a' * 64)
            scheduler = Scheduler()
            policy = scheduler.update(target, True, '15 3 * * 0', '2-weeks')
            self.assertEqual(len(tab), 1)
            self.assertTrue(scheduler.run(policy['id']))
            remote.return_value.backup_directory.assert_called_once()
            self.assertTrue(remote.return_value.backup_directory.call_args.args[2].startswith(
                'wintermute/files/files-wintermute-mycount-marketing-'))
            archive = BackupDb(self.db).files()[0]
            self.assertEqual(archive['sizeBytes'], 42)
            self.assertTrue(archive['pathname'].startswith('wintermute/files/'))
            self.assertIsNotNone(BackupDb(self.db).components()[0]['lastBackup'])
            scheduler.update(target, False, '15 3 * * 0', '2-weeks')
            self.assertEqual(len(tab), 0)
            remote.reset_mock()
            self.assertTrue(scheduler.run(policy['id']))
            remote.assert_not_called()

    def test_application_database_clients_match_same_machine_and_survive_upgrade(self):
        with self.db.transaction():
            machine = self.machines.upsert(Machine('192.0.2.7'))
            other = self.machines.upsert(Machine('192.0.2.8'))
            app = SoftwareSystemDb(self.db).create_application('MyCount')
            remote = DataManagerDb(self.db).record_mariadb(other, '11.8', '/data/', ['mycount'])
            self.software.record_application(machine, app, '/opt/prod/mycount', '1.0',
                                             databases=(('MyCount', 'mycount'),))
            self.assertEqual(self.db.query('SELECT id FROM DataProvider'), [])
            server = DataManagerDb(self.db).record_mariadb(machine, '11.8', '/data/', ['mycount'])
            self.software.record_application(machine, app, '/opt/prod/mycount', '1.0',
                                             databases=(('MyCount', 'MyCount'), ('Missing', 'absent')))
            self.assertEqual(self.db.query('SELECT id FROM DataProvider'), [])
            self.software.record_application(machine, app, '/opt/prod/mycount', '1.0',
                                             databases=(('MyCount', 'mycount'),))
        provider = self.db.query('SELECT id FROM DataProvider')[0]['id']
        connection = self.db.query('SELECT * FROM ProviderConnection')[0]
        self.assertEqual((connection['dataProvider'], connection['dataManager']), (provider, server))
        self.assertEqual(self.db.query('SELECT namespace, name FROM ModelElement WHERE id=%s',
                                      (connection['id'],)), [{'namespace': provider, 'name': 'MyCount'}])
        catalog = self.db.query('SELECT dp.dataPackage FROM DataManagerDataPackage dp WHERE dp.dataManager=%s',
                               (server,))[0]['dataPackage']
        self.assertEqual(self.db.query('SELECT dataPackage FROM DataManagerDataPackage WHERE dataManager=%s',
                                      (provider,)), [{'dataPackage': catalog}])
        backup = BackupDb(self.db).start(catalog, datetime(2026, 10, 10))
        with self.db.transaction():
            self.software.record_application(machine, app, '/opt/prod/mycount', '1.0', databases=(('MyCount', 'mycount'),))
            self.software.record_application(machine, app, '/opt/prod/mycount', '2.0', databases=(('MyCount', 'mycount'),))
            SoftwareSystemDb(self.db).prune_unused(set())
        self.assertEqual(self.db.query('SELECT id FROM DataProvider'), [{'id': provider}])
        self.assertEqual(self.db.query('SELECT * FROM ProviderConnection'), [connection])
        self.assertEqual(self.db.query('SELECT COUNT(*) AS n FROM DeployedComponentsUsage'), [{'n': 1}])
        self.assertEqual(self.db.query('SELECT ss.version FROM DeployedComponent dc '
                                      'JOIN ModelElement me ON me.id=dc.component '
                                      'JOIN SoftwareSystem ss ON ss.id=me.namespace WHERE dc.id=%s',
                                      (provider,)), [{'version': '2.0'}])
        release = self.db.query('SELECT me.namespace FROM ModelElement me JOIN DeployedComponent dc '
                                'ON dc.component=me.id WHERE dc.id=%s', (provider,))[0]['namespace']
        with self.db.transaction():
            SoftwareSystemDb(self.db).delete_application(release)
        self.assertEqual(self.db.query('SELECT id FROM DataProvider'), [])
        self.assertEqual(self.db.query('SELECT id FROM ProviderConnection'), [])
        self.assertEqual(self.db.query('SELECT * FROM DeployedComponentsUsage'), [])
        self.assertEqual({row['id'] for row in self.db.query('SELECT id FROM DataManager')}, {server, remote})
        self.assertEqual(self.db.query('SELECT id FROM Backup'), [{'id': backup}])
        self.assertEqual(len(BackupDb(self.db).databases()), 2)

    def test_application_database_projection_uses_its_provider_and_deduplicates_names(self):
        with self.db.transaction():
            first = self.machines.upsert(Machine('192.0.2.7'))
            second = self.machines.upsert(Machine('192.0.2.8'))
            app = SoftwareSystemDb(self.db).create_application('MyCount')
            DataManagerDb(self.db).record_mariadb(first, '11.8', '/data/', ['mycount', 'audit', 'unrelated'])
            DataManagerDb(self.db).record_mariadb(second, '11.8', '/data/', ['other'])
            self.software.record_application(first, app, '/opt/prod/mycount', '1.0',
                                             components=(('Screenshots', 'pages/marketing'),),
                                             databases=(('MyCount', 'mycount'), ('Audit', 'audit'),
                                                        ('Duplicate label', 'mycount')))
            self.software.record_application(second, app, '/opt/prod/mycount', '1.0')
        deployments = self.software.list_deployments()
        self.assertEqual([row['componentName'] for row in deployments if row['componentName']], ['Screenshots'])
        self.assertEqual(len(self.db.query('SELECT id FROM DataProvider')), 1)
        apps = {row['machine']: row for row in deployments if row['name'] == 'MyCount' and not row['componentName']}
        self.assertEqual(apps[first]['databases'], ['audit', 'mycount'])
        self.assertEqual(apps[second]['databases'], [])
        servers = {row['machine']: row for row in deployments if row['subtype'] == 'MariaDB'}
        self.assertEqual(servers[first]['databases'], ['audit', 'mycount', 'unrelated'])
        self.assertEqual(servers[second]['databases'], ['other'])

    def test_rescan_retires_only_the_missing_host_installation_and_preserves_backups(self):
        definitions = SoftwareSystemDb(self.db)
        app = definitions.create_application('DevLog')
        path = '/opt/prod/devlog'
        first = self.machines.upsert(Machine('192.0.2.7', hostName='neuromancer'))
        second = self.machines.upsert(Machine('192.0.2.8', hostName='sally'))
        for machine in (first, second):
            DataManagerDb(self.db).record_mariadb(machine, '11.8', '/data/', ['devlog'])
            self.software.record_application(machine, app, path, '1.0.0',
                                             components=(('Configuration', 'conf'),),
                                             databases=(('DevLog', 'devlog'),),
                                             network=(('http', '0.0.0.0', 19700),))
        backups = BackupDb(self.db)
        policies = BackupScheduleDb(self.db)
        targets = {row['machine']: row['modelElement'] for row in backups.components()}
        schedules = {host: policies.save(target, True, '0 12 * * *', '1-week')['id']
                     for host, target in targets.items()}
        catalog = backups.databases()[0]['modelElement']
        policies.save(catalog, True, '0 13 * * *', 'forever')
        databases = backups.databases()
        completed = datetime(2026, 10, 2)
        backup = backups.start(targets[first], completed)
        backups.finish(backup, completed, result=dict(pathname='host/files/conf.tgz', sizeBytes=1, checksum='a' * 64))
        files = backups.files()
        before = self.software.list_deployments()
        worker = InventoryCoordinator()
        worker._network.collect = Mock(return_value=[Machine('192.0.2.7')])
        worker._application.collect = Mock(side_effect=lambda address, name: (
            ('absent', path, None, (), (), None) if address == '192.0.2.7'
            else ('observed', path, SoftwareSystem(version='1.0.0'), (), (), None)))
        with patch('cmdb.activity.InventoryCoordinator.connect_database', return_value=self.db), \
                patch.object(self.db, 'close'), patch('cmdb.activity.InventoryCoordinator.Cron.delete') as delete:
            delete.side_effect = RuntimeError('cron unavailable')
            with self.assertRaisesRegex(RuntimeError, 'cron unavailable'):
                worker.scan_applications()
            self.assertEqual(self.software.list_deployments(), before)
            self.assertTrue(policies.get(schedules[first])['enabled'])
            delete.reset_mock()
            delete.side_effect = None
            for _ in range(2):
                worker.scan_applications()
                worker.prune()
            delete.assert_called_once_with(schedules[first])

        self.assertEqual(self.software.list_deployments(),
                         [row for row in before if row['machine'] != first or row['name'] != 'DevLog'])
        self.assertEqual([row['hostName'] for row in NetworkDb(self.db).ports()], ['sally'])
        self.assertEqual([row['machine'] for row in backups.components()], [second])
        self.assertEqual({row['machine'] for row in backups.applications(databases)}, {second})
        self.assertEqual(backups.databases(), databases)
        self.assertEqual(backups.files(), files)
        self.assertFalse(policies.get(schedules[first])['enabled'])
        self.assertTrue(policies.get(schedules[second])['enabled'])
        self.assertEqual(definitions.list_applications(), [{'id': app, 'name': 'DevLog'}])

    def test_missing_installation_removes_retained_declarations_from_older_releases(self):
        definitions = SoftwareSystemDb(self.db)
        app = definitions.create_application('DevLog')
        path = '/opt/prod/devlog'
        machine = self.machines.upsert(Machine('192.0.2.7'))
        self.software.record_application(machine, app, path, '1.0', components=(('Data', '/srv/data'),))
        self.software.record_application(machine, app, path, '2.0')
        other = definitions.create_application('Other')
        self.software.record_application(machine, other, '/opt/prod/other', '1.0')
        with self.db.transaction():
            self.assertIsNone(definitions.remove_missing_application(machine, 'DevLog', '/wrong'))
            self.assertEqual(definitions.remove_missing_application(machine, 'DevLog', path), [])
            self.assertEqual(len(definitions.prune_unused(set())), 2)
        self.assertEqual([row['name'] for row in self.software.list_deployments()], ['Other'])

    def test_pruning_old_application_release_preserves_shared_active_release(self):
        definitions = SoftwareSystemDb(self.db)
        with self.db.transaction():
            first = self.machines.upsert(Machine('192.0.2.7'))
            second = self.machines.upsert(Machine('192.0.2.8'))
            application = definitions.create_application('MyCount')
            self.software.record_application(first, application, '/opt/prod/mycount', '0.4.1')
            self.software.record_application(second, application, '/opt/prod/mycount', '0.4.1')
            self.software.record_application(first, application, '/opt/prod/mycount', '1.0.0')
            self.assertEqual(definitions.prune_unused(set()), [])
        previous = self.db.query('SELECT c.id FROM Component c JOIN ModelElement me ON me.id=c.id '
                                 'WHERE me.namespace=%s', (application,))[0]['id']
        with self.db.transaction():
            self.software.record_application(second, application, '/opt/prod/mycount', '1.0.0')
            removed = definitions.prune_unused(set())
        self.assertEqual([(row['name'], row['version']) for row in removed], [('MyCount', '0.4.1')])
        self.assertEqual(len(self.inventory()), 2)
        self.assertEqual({row['version'] for row in self.inventory()}, {'1.0.0'})
        self.assertEqual(len(definitions.list_applications()), 1)
        for identity in (application, previous):
            self.assertEqual(self.db.query('SELECT id FROM ModelElement WHERE id=%s', (identity,)), [])

    def test_pruning_protects_pending_additions_and_removes_unused_hierarchy_and_tags(self):
        definitions = SoftwareSystemDb(self.db)
        with self.db.transaction():
            identity = definitions.create_application('NotInstalled')
            self.db.execute('INSERT INTO TaggedValue (tag, value, modelElement) VALUES (%s,%s,%s)',
                            ('test', 'unused', identity))
            self.assertEqual(definitions.prune_unused({identity}), [])
            self.assertEqual(len(definitions.prune_unused(set())), 1)
            self.assertEqual(definitions.prune_unused(set()), [])
        for table in ('SoftwareSystem', 'Package', 'Namespace', 'ModelElement'):
            self.assertEqual(self.db.query(f'SELECT id FROM {table} WHERE id=%s', (identity,)), [])
        self.assertEqual(self.db.query('SELECT id FROM TaggedValue WHERE modelElement=%s', (identity,)), [])

    def test_pruning_os_and_mariadb_releases_preserves_managers_schemas_and_backups(self):
        definitions = SoftwareSystemDb(self.db)
        with self.db.transaction():
            machine = self.machines.upsert(Machine('192.0.2.7'))
            self.software.record_operating_system(machine, SoftwareSystem(type='linux', subtype='debian', version='13.0'))
            self.software.record_operating_system(machine, SoftwareSystem(type='linux', subtype='debian', version='13.1'))
            manager = DataManagerDb(self.db).record_mariadb(machine, '11.8.1-MariaDB', '/var/lib/mysql/', ['app'])
            schema = self.db.query('SELECT id FROM `Catalog`')[0]['id']
            backup = BackupDb(self.db).start(schema, datetime(2026, 10, 4))
            DataManagerDb(self.db).record_mariadb(machine, '11.8.2-MariaDB', '/var/lib/mysql/', ['app'])
            removed = definitions.prune_unused(set())
        self.assertEqual({row['version'] for row in removed}, {'13.0', '11.8.1-MariaDB'})
        self.assertEqual(self.db.query('SELECT id FROM DataManager'), [{'id': manager}])
        self.assertEqual(self.db.query('SELECT id FROM `Catalog`'), [{'id': schema}])
        self.assertEqual(self.db.query('SELECT id FROM Backup'), [{'id': backup}])

    def test_machine_environment_tag_create_update_delete_and_discovery_preservation(self):
        first = self.machines.upsert(Machine('192.0.2.7'))
        second = self.machines.upsert(Machine('192.0.2.8'))
        self.db.execute('INSERT INTO TaggedValue (modelElement, tag, value) VALUES (%s, %s, %s)',
                        (first, 'OtherTag', 'keep'))
        self.assertTrue(self.machines.update_environment(first, 'dev'))
        tag = self.db.query("SELECT * FROM TaggedValue WHERE tag = 'DeploymentEnvironment'")[0]
        self.assertEqual((tag['modelElement'], tag['value']), (first, 'dev'))
        for value in ('qa', 'prod', 'prod'):
            self.assertTrue(self.machines.update_environment(first, value))
            stored = self.db.query("SELECT * FROM TaggedValue WHERE tag = 'DeploymentEnvironment'")
            self.assertEqual(len(stored), 1)
            self.assertEqual((stored[0]['id'], stored[0]['value']), (tag['id'], value))
        self.assertTrue(self.machines.update_environment(second, 'qa'))
        self.machines.upsert(Machine('192.0.2.7', macAddress='00:11:22:33:44:55'))
        machines = {machine.id: machine for machine in self.machines.list_machines()}
        self.assertEqual({tag.tag: tag.value for tag in machines[first].taggedValue},
                         {'OtherTag': 'keep', 'DeploymentEnvironment': 'prod'})
        for _ in range(2):
            self.assertTrue(self.machines.update_environment(first, 'unclassified'))
        machines = {machine.id: machine for machine in self.machines.list_machines()}
        self.assertEqual({tag.tag: tag.value for tag in machines[first].taggedValue}, {'OtherTag': 'keep'})
        self.assertEqual({tag.tag: tag.value for tag in machines[second].taggedValue},
                         {'DeploymentEnvironment': 'qa'})
        self.assertFalse(self.machines.update_environment(999999, 'dev'))

    def test_online_observations_update_one_tag_and_timestamp_atomically(self):
        with self.db.transaction():
            machine = self.machines.upsert(Machine('192.0.2.7'))
            other = self.machines.upsert(Machine('192.0.2.8'))
            self.machines.update_environment(machine, 'prod')
            self.db.execute("UPDATE Machine SET updatedOn='2000-01-01' WHERE id=%s", (machine,))
        created = self.db.query('SELECT createdOn FROM Machine WHERE id=%s', (machine,))[0]['createdOn']
        for online in (True, False, False):
            with self.db.transaction():
                self.assertTrue(self.machines.update_discovered_online(machine, online))
            records = {record.id: record for record in self.machines.list_machines()}
            self.assertEqual({tag.tag: tag.value for tag in records[machine].taggedValue},
                             {'DeploymentEnvironment': 'prod', 'IsOnline': 'true' if online else 'false'})
            self.assertEqual(records[machine].createdOn, created)
            self.assertGreater(records[machine].updatedOn, datetime(2000, 1, 1))
            self.assertEqual(records[other].taggedValue, [])
        before = self.db.query('SELECT updatedOn FROM Machine WHERE id=%s', (machine,))
        with self.assertRaisesRegex(RuntimeError, 'rollback'):
            with self.db.transaction():
                self.machines.update_discovered_online(machine, True)
                raise RuntimeError('rollback')
        self.assertEqual(self.db.query('SELECT updatedOn FROM Machine WHERE id=%s', (machine,)), before)
        self.assertEqual(self.db.query("SELECT value FROM TaggedValue WHERE modelElement=%s AND tag='IsOnline'",
                                      (machine,)), [{'value': 'false'}])
        with self.db.transaction():
            self.assertFalse(self.machines.update_discovered_online(999999, True))

    def test_host_key_warning_survives_failures_then_fedora_replaces_shared_debian(self):
        with self.db.transaction():
            machine = self.machines.upsert(Machine('192.0.2.7', hostName='old.example.org'))
            other = self.machines.upsert(Machine('192.0.2.8'))
            self.machines.update_environment(machine, 'qa')
            self.machines.update_discovered_online(machine, True)
            for identity in (machine, other):
                self.software.record_operating_system(identity, operating_system(
                    'ID=debian\nVERSION_ID=13\nVERSION_CODENAME=trixie\n'))
        before = self.software.list_deployments()
        worker = InventoryCoordinator()
        worker._host = Mock()
        worker._mariadb.collect = Mock(return_value=None)
        worker._caddy.collect = Mock(return_value=None)
        target = Machine('192.0.2.7', id=machine)
        def tags():
            record = next(row for row in self.machines.list_machines() if row.id == machine)
            return {tag.tag: tag.value for tag in record.taggedValue}
        with patch('cmdb.activity.InventoryCoordinator.connect_database', return_value=self.db), \
                patch.object(self.db, 'close'):
            worker._host.ensure_access.side_effect = SSHHostKeyError(255, ['ssh'])
            for _ in range(2):
                worker._collect_host(target)
                self.assertEqual(tags(), {'DeploymentEnvironment': 'qa', 'IsOnline': 'true',
                                          'SSHHostKeyChanged': 'true'})
                self.assertEqual(self.software.list_deployments(), before)
            worker._host.ensure_access.side_effect = subprocess.TimeoutExpired('ssh', 30)
            worker._collect_host(target)
            self.assertEqual(tags()['SSHHostKeyChanged'], 'true')
            worker._host.ensure_access.side_effect = None
            worker._host.ensure_access.return_value = True
            worker._host.collect.return_value = {
                'hostname': 'reported.example.org', 'mac_address': None,
                'system': operating_system('ID=fedora\nVERSION_ID=45\nVERSION_CODENAME=""\n')}
            worker._collect_host(target)
        self.assertEqual(tags(), {'DeploymentEnvironment': 'qa', 'IsOnline': 'true'})
        after = self.software.list_deployments()
        self.assertEqual(after[0]['id'], before[0]['id'])
        self.assertEqual((after[0]['subtype'], after[0]['version'], after[0]['supplier'], after[0]['codename']),
                         ('fedora', '45', None, None))
        self.assertEqual(after[1], before[1])

    def test_host_key_warning_updates_roll_back_and_do_not_recreate_deleted_machine(self):
        machine = self.machines.upsert(Machine('192.0.2.7'))
        with self.db.transaction():
            self.machines.update_ssh_host_key_warning(machine, True)
        with self.assertRaisesRegex(RuntimeError, 'rollback'):
            with self.db.transaction():
                self.machines.update_ssh_host_key_warning(machine, False)
                raise RuntimeError('rollback')
        self.assertEqual([tag.tag for tag in self.machines.list_machines()[0].taggedValue],
                         ['SSHHostKeyChanged'])
        with self.db.transaction():
            self.machines.delete_machine(machine)
            self.assertFalse(self.machines.update_ssh_host_key_warning(machine, True))
        self.assertEqual(self.db.query('SELECT id FROM TaggedValue'), [])

    def test_raw_scan_storage_large_output_retention_and_classification_cleanup(self):
        first = self.machines.upsert(Machine('192.0.2.7'))
        second = self.machines.upsert(Machine('192.0.2.8'))
        output = '443/tcp open https 東京\n' * 5000
        self.assertGreater(len(output.encode()), 65535)
        with self.db.transaction():
            self.assertTrue(self.machines.record_raw_scan(first, output))
            self.assertTrue(self.machines.record_raw_scan(second, 'other host'))
        self.assertEqual(self.machines.raw_scan(first), output)
        with self.db.transaction():
            self.machines.record_raw_scan(first, 'incomplete', overwrite=False)
            self.machines.update_discovered_online(first, False)
        self.assertEqual(self.machines.raw_scan(first), output)
        with self.db.transaction():
            self.machines.record_raw_scan(first, 'new capture')
        self.assertEqual(self.machines.raw_scan(first), 'new capture')
        for environment in ('dev', 'qa', 'prod'):
            with self.db.transaction():
                self.machines.update_environment(first, environment)
                self.assertFalse(self.machines.record_raw_scan(first, 'late result'))
            self.assertIsNone(self.machines.raw_scan(first))
            self.assertEqual(self.machines.raw_scan(second), 'other host')
            with self.db.transaction():
                self.machines.update_environment(first, 'unclassified')
                self.machines.record_raw_scan(first, 'capture again')
        with self.assertRaisesRegex(RuntimeError, 'rollback'):
            with self.db.transaction():
                self.machines.update_environment(first, 'prod')
                raise RuntimeError('rollback')
        self.assertEqual(self.machines.raw_scan(first), 'capture again')
        with self.db.transaction():
            self.assertFalse(self.machines.record_raw_scan(999999, 'removed host'))
        self.assertIsNone(self.machines.raw_scan(999999))

    def test_first_incomplete_raw_scan_is_saved_but_does_not_replace_evidence(self):
        identity = self.machines.upsert(Machine('192.0.2.7'))
        with self.db.transaction():
            self.machines.record_raw_scan(identity, 'partial output', overwrite=False)
            self.machines.record_raw_scan(identity, 'later failure', overwrite=False)
        self.assertEqual(self.machines.raw_scan(identity), 'partial output')

    def test_scan_observations_persist_for_existing_offline_and_new_online_machines(self):
        with self.db.transaction():
            offline = self.machines.upsert(Machine('192.0.2.7'))
            outside = self.machines.upsert(Machine('192.0.3.7'))
        worker = InventoryCoordinator()
        worker._network.collect = Mock(return_value=[Machine('192.0.2.8')])
        worker._nmap_os.collect = Mock(return_value=[])
        worker._raw_scan.collect = Mock(return_value='raw scan output')
        worker._host.ensure_access = Mock(return_value=False)
        with patch('cmdb.activity.InventoryCoordinator.connect_database', return_value=self.db), \
                patch.object(self.db, 'close'), \
                patch('cmdb.activity.InventoryCoordinator.DCMDB.SCAN_TARGET', '192.0.2.0/24'), \
                patch('cmdb.activity.InventoryCoordinator.Network.default_gateway', return_value=None):
            worker.scan_inventory()
        records = {record.ipAddress: record for record in self.machines.list_machines()}
        self.assertEqual({tag.tag: tag.value for tag in records['192.0.2.7'].taggedValue}, {'IsOnline': 'false'})
        self.assertEqual({tag.tag: tag.value for tag in records['192.0.2.8'].taggedValue},
                         {'IsOnline': 'true', 'RawScanData': 'raw scan output'})
        self.assertEqual(records['192.0.2.7'].id, offline)
        self.assertEqual(records['192.0.3.7'].id, outside)
        self.assertEqual(records['192.0.3.7'].taggedValue, [])

    def test_delete_machine_without_deployments_and_missing_machine(self):
        machine = self.machines.upsert(Machine('192.0.2.7'))
        self.machines.update_environment(machine, 'dev')
        with self.db.transaction():
            self.assertEqual(self.machines.delete_machine(machine), ([], []))
        for table in ('Machine', 'Namespace', 'ModelElement', 'TaggedValue'):
            self.assertEqual(self.db.query(f'SELECT * FROM `{table}`'), [])
        with self.db.transaction():
            self.assertIsNone(self.machines.delete_machine(machine))

    def test_delete_machine_removes_owned_inventory_and_preserves_other_host_and_backups(self):
        first = self.machines.upsert(Machine('192.0.2.7', hostName='removed'))
        second = self.machines.upsert(Machine('192.0.2.8', hostName='retained'))
        self.machines.update_environment(first, 'dev')
        self.machines.update_environment(second, 'qa')
        app = SoftwareSystemDb(self.db).create_application('MyCount')
        for machine in (first, second):
            self.record(machine)
            DataManagerDb(self.db).record_mariadb(machine, '11.8', '/var/lib/mysql', ['mycount', 'mysql'])
            self.software.record_application(machine, app, '/opt/prod/mycount', '1.0',
                                             components=(('Content', 'content'),),
                                             databases=(('Database', 'mycount'),),
                                             network=(('Web', 'HTTP', 14444),))
            self.db.execute("INSERT INTO Patch (machine, address, patchType) VALUES (%s, %s, 'kernel')", (machine, '192.0.2.7'))
            self.db.execute("INSERT INTO PatchSchedule (machine, patchType) VALUES (%s, 'kernel')", (machine,))
        targets = [row for row in BackupDb(self.db).applications(BackupDb(self.db).databases()) if row['machine'] == first]
        self.assertEqual({row['kind'] for row in targets}, {'directory', 'database'})
        policies, attempts = [], []
        for target in targets:
            identity = target['modelElement']
            policies.append(BackupScheduleDb(self.db).save(identity, True, '0 12 * * *', '1-week')['id'])
            backup = BackupDb(self.db).start(identity, datetime(2026, 10, 24, 12))
            BackupDb(self.db).finish(backup, datetime(2026, 10, 24, 12, 1),
                                    result=dict(pathname=f'removed/{backup}.dump', sizeBytes=123, checksum='a' * 64))
            attempts.append(BackupDb(self.db).get(backup))
        patch_policy = self.db.query('SELECT id FROM PatchSchedule WHERE machine=%s', (first,))[0]['id']
        surviving_inventory = [row for row in self.software.list_deployments() if row['machine'] == second]
        definitions = self.db.query('SELECT * FROM SoftwareSystem')
        components = self.db.query('SELECT * FROM Component')
        owned = [first]
        for identity in owned:
            owned.extend(row['id'] for row in self.db.query('SELECT id FROM ModelElement WHERE namespace=%s', (identity,)))
        with self.db.transaction():
            removed_backups, removed_patches = self.machines.delete_machine(first)
        self.assertEqual(set(removed_backups), set(policies))
        self.assertEqual(removed_patches, [patch_policy])
        self.assertEqual(self.software.list_deployments(), surviving_inventory)
        self.assertEqual(self.db.query('SELECT * FROM SoftwareSystem'), definitions)
        self.assertEqual(self.db.query('SELECT * FROM Component'), components)
        for identity in owned:
            self.assertEqual(self.db.query('SELECT id FROM ModelElement WHERE id=%s', (identity,)), [])
        self.assertEqual({row['machine'] for row in self.db.query('SELECT machine FROM DeployedComponent')}, {second})
        self.assertEqual({row['machine'] for row in self.db.query('SELECT machine FROM Patch')}, {second})
        self.assertEqual({row['machine'] for row in self.db.query('SELECT machine FROM PatchSchedule')}, {second})
        self.assertEqual(self.db.query('SELECT id FROM BackupSchedule'), [])
        self.assertEqual(len(self.db.query('SELECT id FROM ProviderConnection')), 1)
        self.assertEqual(len(self.db.query('SELECT id FROM Catalog')), 2)
        for attempt in attempts:
            self.assertEqual(BackupDb(self.db).get(attempt['id']), dict(attempt, modelElement=None))

    def test_delete_machine_rolls_back_related_inventory_on_failure(self):
        machine = self.machines.upsert(Machine('192.0.2.7'))
        self.record(machine)
        self.machines.update_environment(machine, 'dev')
        deployment = self.db.query('SELECT id FROM DeployedComponent')[0]['id']
        policy = BackupScheduleDb(self.db).save(deployment, True, '0 12 * * *', '1-week')
        before = self.machines.list_machines()
        execute = self.db.execute

        def fail(sql, params=()):
            if sql == 'DELETE FROM `Machine` WHERE id = %s':
                raise pymysql.OperationalError('Injected failure')
            return execute(sql, params)

        with self.assertRaises(pymysql.OperationalError), patch.object(self.db, 'execute', side_effect=fail):
            with self.db.transaction():
                self.machines.delete_machine(machine)
        self.assertEqual(self.machines.list_machines(), before)
        self.assertEqual(BackupScheduleDb(self.db).get(policy['id']), policy)

    def test_delete_machine_cleans_incoming_database_connections(self):
        first = self.machines.upsert(Machine('192.0.2.7'))
        second = self.machines.upsert(Machine('192.0.2.8'))
        manager = DataManagerDb(self.db).record_mariadb(first, '11.8', '/data', ['app'])
        DataManagerDb(self.db).record_mariadb(second, '11.8', '/data', ['app'])
        app = SoftwareSystemDb(self.db).create_application('MyCount')
        self.software.record_application(second, app, '/opt/prod/mycount', '1.0', databases=(('DB', 'app'),))
        connection = self.db.query('SELECT id, dataProvider FROM ProviderConnection')[0]
        self.db.execute('UPDATE ProviderConnection SET dataManager=%s WHERE id=%s', (manager, connection['id']))
        catalog = self.db.query('SELECT id FROM ModelElement WHERE namespace=%s', (manager,))[0]['id']
        self.db.execute('INSERT INTO DataManagerDataPackage (dataManager, dataPackage) VALUES (%s,%s)',
                        (connection['dataProvider'], catalog))
        with self.db.transaction():
            self.machines.delete_machine(first)
        self.assertEqual(self.db.query('SELECT id FROM ProviderConnection'), [])
        self.assertEqual(self.db.query('SELECT id FROM ModelElement WHERE id=%s', (connection['id'],)), [])
        self.assertEqual(self.db.query('SELECT id FROM DataProvider'), [{'id': connection['dataProvider']}])
        self.assertEqual(len(self.db.query('SELECT * FROM DataManagerDataPackage')), 2)

    def record(self, machine, version="6.X"):
        with self.db.transaction():
            self.software.record_operating_system(machine, SoftwareSystem(
                type="OS", subtype="Linux", supplier="Linux", version=version))

    def inventory(self):
        return self.db.query(
            "SELECT dc.id, dc.machine, dc.pathname, dc.component, "
            "ss.id AS softwareSystem, ss.type, ss.subtype, ss.supplier, ss.version "
            "FROM DeployedComponent dc "
            "JOIN Component c ON c.id = dc.component "
            "JOIN ModelElement me ON me.id = c.id "
            "JOIN SoftwareSystem ss ON ss.id = me.namespace ORDER BY dc.machine")

    def test_registered_software_systems_include_undeployed_and_distinct_instances(self):
        definitions = SoftwareSystemDb(self.db)
        with self.db.transaction():
            first = definitions.create_application('MyCount')
            second = definitions.create_application('MyCount')
            machine = self.machines.upsert(Machine('192.0.2.7'))
            self.software.record_operating_system(machine, SoftwareSystem(
                type='OS', subtype='Linux', supplier='Linux', version='6.X'))
        records = definitions.list_software_systems()
        self.assertEqual(len(records), 3)
        self.assertEqual({row['id'] for row in records if row['name'] == 'MyCount'}, {first, second})
        operating_system = next(row for row in records if row['type'] == 'OS')
        self.assertEqual(operating_system['subtype'], 'Linux')
        self.assertEqual(operating_system['supplier'], 'Linux')
        self.assertEqual(operating_system['version'], '6.X')

    def test_named_application_discovery_reuses_deployment_and_keeps_host_versions_distinct(self):
        definitions = SoftwareSystemDb(self.db)
        with self.db.transaction():
            application = definitions.create_application('MyCount')
            first = self.machines.upsert(Machine('192.0.2.7'))
            second = self.machines.upsert(Machine('192.0.2.8'))
            self.software.record_application(first, application, '/opt/prod/mycount', '1.0')
            self.software.record_application(first, application, '/opt/prod/mycount', '1.0')
            self.software.record_application(second, application, '/opt/prod/mycount', '2.0')
        deployments = self.software.list_deployments()
        self.assertEqual(len(deployments), 2)
        self.assertEqual([row['version'] for row in deployments], ['1.0', '2.0'])
        self.assertEqual([row['name'] for row in deployments], ['MyCount', 'MyCount'])
        self.assertEqual(definitions.list_applications(), [{'id': application, 'name': 'MyCount'}])
        self.assertEqual(deployments[0]['softwareSystem'], application)
        self.assertEqual(len(self.machines.list_machines()[0].deployedComponent), 1)

    def test_filesystem_components_share_definitions_and_preserve_host_identity(self):
        definitions = SoftwareSystemDb(self.db)
        components = (("Marketing Screenshots", "pages/marketing"), ("Uploads", "/srv/uploads"))
        with self.db.transaction():
            application = definitions.create_application('MyCount')
            first = self.machines.upsert(Machine('192.0.2.7'))
            second = self.machines.upsert(Machine('192.0.2.8'))
            for machine in (first, first, second):
                self.software.record_application(machine, application, '/opt/prod/mycount', '1.0',
                                                 components=components)
        rows = self.db.query(
            'SELECT dc.id, dc.machine, dc.pathname, dc.component, ce.namespace, ce.name, '
            'de.namespace AS deploymentNamespace FROM DeployedComponent dc '
            'JOIN ModelElement ce ON ce.id=dc.component JOIN ModelElement de ON de.id=dc.id '
            'WHERE ce.name IS NOT NULL ORDER BY dc.machine, ce.name')
        self.assertEqual(len(rows), 4)
        for row in rows:
            self.assertEqual(row['namespace'], application)
            self.assertEqual(row['deploymentNamespace'], row['machine'])
            self.assertEqual(row['pathname'], '/opt/prod/mycount/pages/marketing'
                             if row['name'] == 'Marketing Screenshots' else '/srv/uploads')
        self.assertEqual(rows[0]['component'], rows[2]['component'])
        self.assertEqual(rows[1]['component'], rows[3]['component'])
        with self.db.transaction():
            self.software.record_application(first, application, '/opt/prod/mycount', '2.0', components=components)
            self.software.record_application(first, application, '/opt/prod/mycount', '2.0')
        refreshed = {row['id']: row for row in self.software.list_deployments()}
        for row in rows:
            self.assertEqual(refreshed[row['id']]['version'], '2.0' if row['machine'] == first else '1.0')
            self.assertEqual(refreshed[row['id']]['componentName'], row['name'])
            self.assertEqual(refreshed[row['id']]['pathname'], row['pathname'])
        self.assertEqual(sum(row['componentName'] is None for row in refreshed.values()), 2)
        self.assertEqual(len(refreshed), 6)
        self.assertEqual(self.db.query('SELECT COUNT(*) AS count FROM Component')[0]['count'], 6)
        with self.db.transaction():
            definitions.delete_application(application)
        self.assertEqual(len(self.software.list_deployments()), 3)

    def test_filesystem_components_and_application_writes_roll_back_together(self):
        definitions = SoftwareSystemDb(self.db)
        with self.db.transaction():
            application = definitions.create_application('MyCount')
            machine = self.machines.upsert(Machine('192.0.2.7'))
        with self.assertRaises(RuntimeError):
            with self.db.transaction():
                self.software.record_application(machine, application, '/opt/prod/mycount', '1.0',
                                                 components=(("Screenshots", "pages/marketing"),))
                raise RuntimeError('abort observation')
        self.assertEqual(self.software.list_deployments(), [])
        self.assertEqual(self.db.query('SELECT * FROM Component'), [])
        self.assertIsNone(definitions.list_software_systems()[0]['version'])

    def test_network_listeners_belong_to_deployments_and_survive_upgrade_and_deletion(self):
        definitions = SoftwareSystemDb(self.db)
        with self.db.transaction():
            application = definitions.create_application('MyCount')
            first = self.machines.upsert(Machine('192.0.2.7'))
            second = self.machines.upsert(Machine('192.0.2.8'))
            for machine, port in ((first, 18080), (first, 18080), (second, 28080)):
                self.software.record_application(machine, application, '/opt/prod/mycount', '1.0',
                                                 network=(('http', '0.0.0.0', port),),
                                                 components=(('Uploads', 'data'),))
        rows = self.db.query(
            'SELECT dc.id, dc.machine, dc.component, dc.pathname, ce.namespace AS softwareSystem, '
            'de.name, de.namespace, u.usingComponents AS application, tv.id AS tagId, tv.tag, tv.value '
            'FROM DeployedComponentsUsage u JOIN DeployedComponent dc ON dc.id=u.usedComponents '
            'JOIN ModelElement ce ON ce.id=dc.component JOIN ModelElement de ON de.id=dc.id '
            'JOIN TaggedValue tv ON tv.modelElement=dc.id ORDER BY dc.machine')
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]['component'], rows[1]['component'])
        for row, machine, port in zip(rows, (first, second), (18080, 28080)):
            self.assertEqual(row['machine'], machine)
            self.assertEqual(row['namespace'], machine)
            self.assertEqual(row['name'], 'Network listeners')
            self.assertEqual(row['softwareSystem'], application)
            self.assertEqual(row['pathname'], '/opt/prod/mycount')
            self.assertEqual(row['tag'], 'CMDB_NETWORK.http')
            self.assertEqual(json.loads(row['value']), ['http', '0.0.0.0', port])
        self.assertEqual(self.db.query('SELECT * FROM DataManager'), [])
        self.assertEqual(self.db.query('SELECT * FROM ProviderConnection'), [])
        listener_ids = {row['id'] for row in rows}
        self.assertTrue(listener_ids.isdisjoint(row['id'] for row in self.software.list_deployments()))
        self.assertEqual(len(self.software.list_deployments()), 4)
        self.assertEqual({row['componentName'] for row in BackupDb(self.db).applications(BackupDb(self.db).databases())}, {'Uploads'})
        for identity in listener_ids:
            self.assertIsNone(BackupDb(self.db).target(identity))

        with self.db.transaction():
            self.software.record_application(first, application, '/opt/prod/mycount', '2.0',
                                             network=(('http', '127.0.0.1', 19080),),
                                             components=(('Uploads', 'data'),))
        refreshed = self.db.query(
            'SELECT dc.id, ce.namespace AS softwareSystem, ss.version, tv.id AS tagId, tv.value '
            'FROM DeployedComponent dc JOIN ModelElement ce ON ce.id=dc.component '
            'JOIN SoftwareSystem ss ON ss.id=ce.namespace JOIN TaggedValue tv ON tv.modelElement=dc.id '
            "WHERE tv.tag='CMDB_NETWORK.http' ORDER BY dc.machine")
        self.assertEqual([row['id'] for row in refreshed], [row['id'] for row in rows])
        self.assertEqual([row['tagId'] for row in refreshed], [row['tagId'] for row in rows])
        self.assertEqual([row['version'] for row in refreshed], ['2.0', '1.0'])
        self.assertEqual(json.loads(refreshed[0]['value']), ['http', '127.0.0.1', 19080])
        self.assertEqual(refreshed[1]['value'], rows[1]['value'])

        with self.db.transaction():
            self.software.record_application(second, application, '/opt/prod/mycount', '2.0',
                                             components=(('Uploads', 'data'),))
            removed = definitions.prune_unused(set())
        self.assertEqual([row['id'] for row in removed], [application])
        self.assertEqual(self.db.query('SELECT COUNT(*) AS n FROM DeployedComponentsUsage'), [{'n': 2}])
        self.assertEqual(self.db.query('SELECT COUNT(*) AS n FROM TaggedValue'), [{'n': 2}])
        with self.db.transaction():
            definitions.delete_application(refreshed[0]['softwareSystem'])
        for table in ('DeployedComponent', 'DeployedComponentsUsage', 'Component', 'TaggedValue',
                      'SoftwareSystem', 'Package'):
            self.assertEqual(self.db.query('SELECT * FROM ' + table), [])
        self.assertEqual({row['id'] for row in self.db.query('SELECT id FROM Namespace')}, {first, second})
        self.assertEqual(len(self.db.query('SELECT id FROM ModelElement')), 2)

    def test_network_snapshot_refresh_preserves_unknown_and_unrelated_metadata(self):
        application = SoftwareSystemDb(self.db).create_application('MyCount')
        machine = self.machines.upsert(Machine('192.0.2.7'))
        self.software.record_application(machine, application, '/opt/prod/mycount', '1.0',
                                         network=(('http', '0.0.0.0', 18080), ('backend', '127.0.0.1', 18081)))
        identity = self.db.query('SELECT usedComponents FROM DeployedComponentsUsage')[0]['usedComponents']
        self.db.execute('INSERT INTO TaggedValue (modelElement, tag, value) VALUES (%s,%s,%s)',
                         (identity, 'Owner', 'Operations'))
        before = self.db.query('SELECT * FROM TaggedValue ORDER BY id')
        self.software.record_application(machine, application, '/opt/prod/mycount', '2.0')
        self.assertEqual(self.db.query('SELECT * FROM TaggedValue ORDER BY id'), before)
        self.assertEqual(self.db.query('SELECT COUNT(*) AS n FROM DeployedComponentsUsage'), [{'n': 1}])
        self.software.record_application(machine, application, '/opt/prod/mycount', '2.0',
                                         network=(('http', '127.0.0.1', 19080),))
        tags = self.db.query('SELECT * FROM TaggedValue WHERE modelElement=%s ORDER BY id', (identity,))
        self.assertEqual([row['tag'] for row in tags], ['CMDB_NETWORK.http', 'Owner'])
        self.assertEqual(tags[0]['id'], before[0]['id'])
        self.assertEqual(json.loads(tags[0]['value']), ['http', '127.0.0.1', 19080])
        self.software.record_application(machine, application, '/opt/prod/mycount', '2.0', network=())
        self.assertEqual(self.db.query('SELECT * FROM TaggedValue WHERE modelElement=%s', (identity,)), [before[2]])
        self.assertEqual(self.db.query('SELECT usedComponents FROM DeployedComponentsUsage'),
                         [{'usedComponents': identity}])
        self.assertEqual(BackupDb(self.db).applications(BackupDb(self.db).databases()), [])
        self.assertEqual(len(self.software.list_deployments()), 1)
        self.software.record_application(machine, application, '/opt/prod/mycount', '2.0', network=())
        self.assertEqual(self.db.query('SELECT usedComponents FROM DeployedComponentsUsage'),
                         [{'usedComponents': identity}])

    def test_network_and_database_clients_coexist_and_delete_without_removing_server(self):
        definitions = SoftwareSystemDb(self.db)
        application = definitions.create_application('MyCount')
        machine = self.machines.upsert(Machine('192.0.2.7'))
        manager = DataManagerDb(self.db).record_mariadb(machine, '11.8', '/data/', ['mycount'])
        for _ in range(2):
            self.software.record_application(machine, application, '/opt/prod/mycount', '1.0',
                                             databases=(('MyCount', 'mycount'),),
                                             network=(('http', '0.0.0.0', 18080),))
        self.assertEqual(self.db.query('SELECT COUNT(*) AS n FROM DeployedComponentsUsage'), [{'n': 2}])
        self.assertEqual(self.db.query('SELECT COUNT(*) AS n FROM DataProvider'), [{'n': 1}])
        self.assertEqual(self.db.query('SELECT COUNT(*) AS n FROM ProviderConnection'), [{'n': 1}])
        self.assertEqual({row['kind'] for row in BackupDb(self.db).applications(BackupDb(self.db).databases())}, {'database'})
        with self.db.transaction():
            definitions.delete_application(application)
        self.assertEqual(self.db.query('SELECT id FROM DataManager'), [{'id': manager}])
        for table in ('DataProvider', 'ProviderConnection', 'DeployedComponentsUsage', 'TaggedValue'):
            self.assertEqual(self.db.query('SELECT * FROM ' + table), [])
        self.assertEqual(len(self.db.query('SELECT * FROM Catalog')), 1)

    def test_network_and_application_observations_roll_back_together(self):
        application = SoftwareSystemDb(self.db).create_application('MyCount')
        machine = self.machines.upsert(Machine('192.0.2.7'))
        with self.assertRaises(RuntimeError):
            with self.db.transaction():
                self.software.record_application(machine, application, '/opt/prod/mycount', '1.0',
                                                 network=(('http', '0.0.0.0', 18080),))
                raise RuntimeError('abort observation')
        for table in ('DeployedComponent', 'Component', 'DeployedComponentsUsage', 'TaggedValue'):
            self.assertEqual(self.db.query('SELECT * FROM ' + table), [])
        self.assertEqual(self.db.query('SELECT version FROM SoftwareSystem'), [{'version': None}])
        self.software.record_application(machine, application, '/opt/prod/mycount', '1.0',
                                         network=(('http', '0.0.0.0', 18080),))
        before = self.db.query('SELECT * FROM TaggedValue')
        with self.assertRaises(RuntimeError):
            with self.db.transaction():
                self.software.record_application(machine, application, '/opt/prod/mycount', '2.0', network=())
                raise RuntimeError('abort refresh')
        self.assertEqual(self.db.query('SELECT * FROM TaggedValue'), before)
        self.assertEqual(self.db.query('SELECT version FROM SoftwareSystem'), [{'version': '1.0'}])

    def test_network_report_follows_deployment_links_and_refreshes_without_deduplicating_ports(self):
        definitions = SoftwareSystemDb(self.db)
        with self.db.transaction():
            first = self.machines.upsert(Machine('192.0.2.7', hostName='wintermute.example'))
            second = self.machines.upsert(Machine('192.0.2.8'))
            mycount = definitions.create_application('MyCount')
            cmdb = definitions.create_application('CMDB')
            self.software.record_application(first, mycount, '/opt/prod/mycount', '1.0',
                                             network=(('http', '0.0.0.0', 80), ('backend', '127.0.0.1', 9)))
            self.software.record_application(second, mycount, '/opt/prod/mycount', '1.0',
                                             network=(('http', '0.0.0.0', 443),))
            self.software.record_application(first, cmdb, '/opt/prod/cmdb', '1.0',
                                             network=(('http', '0.0.0.0', 80),))
            # Only listener tags reached through deployment usage belong in the report.
            self.db.execute('INSERT INTO TaggedValue (modelElement, tag, value) VALUES (%s,%s,%s)',
                             (mycount, 'CMDB_NETWORK.unrelated', 'not a listener tuple'))
            listener = self.db.query('SELECT usedComponents FROM DeployedComponentsUsage ORDER BY usedComponents')[0]
            self.db.execute('INSERT INTO TaggedValue (modelElement, tag, value) VALUES (%s,%s,%s)',
                             (listener['usedComponents'], 'Owner', 'Operations'))
        report = NetworkDb(self.db)
        self.assertEqual(report.ports(), [
            {'hostName': 'wintermute.example', 'ipAddress': '192.0.2.7', 'application': 'CMDB',
             'serviceName': 'http', 'portNumber': 80},
            {'hostName': 'wintermute.example', 'ipAddress': '192.0.2.7', 'application': 'MyCount',
             'serviceName': 'backend', 'portNumber': 9},
            {'hostName': 'wintermute.example', 'ipAddress': '192.0.2.7', 'application': 'MyCount',
             'serviceName': 'http', 'portNumber': 80},
            {'hostName': None, 'ipAddress': '192.0.2.8', 'application': 'MyCount',
             'serviceName': 'http', 'portNumber': 443}])
        with self.db.transaction():
            self.software.record_application(first, mycount, '/opt/prod/mycount', '2.0',
                                             network=(('http', '127.0.0.1', 8080),))
            self.software.record_application(first, cmdb, '/opt/prod/cmdb', '1.0', network=())
        ports = report.ports()
        self.assertEqual([row['portNumber'] for row in ports], [8080, 443])
        self.assertTrue(all(row['application'] == 'MyCount' for row in ports))
        with self.db.transaction():
            definitions.delete_application(mycount)
        self.assertEqual([row['portNumber'] for row in report.ports()], [8080])

    def test_application_deleted_during_discovery_is_skipped(self):
        definitions = SoftwareSystemDb(self.db)
        with self.db.transaction():
            application = definitions.create_application('MyCount')
            machine = self.machines.upsert(Machine('192.0.2.7'))
        with self.db.transaction():
            definitions.delete_application(application)
        with self.db.transaction():
            self.assertFalse(self.software.record_application(
                machine, application, '/opt/prod/mycount', '1.0'))
        self.assertEqual(definitions.list_software_systems(), [])
        self.assertEqual(self.software.list_deployments(), [])

    def test_application_metadata_enrichment_preserves_shared_release_and_discovery(self):
        definitions = SoftwareSystemDb(self.db)
        with self.db.transaction():
            application = definitions.create_application('MyCount')
            first = self.machines.upsert(Machine('192.0.2.10'))
            second = self.machines.upsert(Machine('192.0.2.11'))
            self.software.record_application(first, application, '/opt/prod/mycount', '1.0')
            self.software.record_application(second, application, '/opt/prod/mycount', '1.0',
                                             type='application', subtype='inventory',
                                             supplier='Example Supplier', codename='Orion')
            self.software.record_application(first, application, '/opt/prod/mycount', '1.0')
        deployments = self.software.list_deployments()
        self.assertEqual(len(deployments), 2)
        for row in deployments:
            self.assertEqual(row['softwareSystem'], application)
            self.assertEqual((row['type'], row['subtype'], row['supplier'], row['codename']),
                             ('application', 'inventory', 'Example Supplier', 'Orion'))
        self.assertEqual(definitions.list_applications(), [{'id': application, 'name': 'MyCount'}])
        with self.db.transaction():
            self.software.record_application(first, application, '/opt/prod/mycount', '2.0',
                                             type='application', subtype='inventory',
                                             supplier='Example Supplier', codename='Nova')
        deployments = self.software.list_deployments()
        self.assertEqual(len(deployments), 2)
        self.assertEqual([row['version'] for row in deployments], ['2.0', '1.0'])
        self.assertEqual([row['codename'] for row in deployments], ['Nova', 'Orion'])
        self.assertEqual(len(definitions.list_applications()), 1)

    def test_conflicting_application_metadata_keeps_other_hosts_definition(self):
        definitions = SoftwareSystemDb(self.db)
        with self.db.transaction():
            application = definitions.create_application('MyCount')
            first = self.machines.upsert(Machine('192.0.2.10'))
            second = self.machines.upsert(Machine('192.0.2.11'))
            self.software.record_application(first, application, '/opt/prod/mycount', '1.0',
                                             type='application', supplier='Supplier A', codename='Orion')
            self.software.record_application(second, application, '/opt/prod/mycount', '1.0',
                                             type='service', supplier='Supplier B', codename='Nova')
            self.software.record_application(second, application, '/opt/prod/mycount', '1.0')
        deployments = self.software.list_deployments()
        self.assertEqual(len(deployments), 2)
        self.assertNotEqual(deployments[0]['softwareSystem'], deployments[1]['softwareSystem'])
        self.assertEqual([(row['type'], row['supplier'], row['codename']) for row in deployments],
                         [('application', 'Supplier A', 'Orion'), ('service', 'Supplier B', 'Nova')])

    def test_delete_application_removes_only_selected_release_and_its_deployments(self):
        definitions = SoftwareSystemDb(self.db)
        with self.db.transaction():
            first = definitions.create_application('MyCount')
            second = definitions.create_application('MyCount')
            machines = [self.machines.upsert(Machine(address)) for address in ('192.0.2.7', '192.0.2.8')]
            for machine in machines:
                self.software.record_application(machine, first, '/opt/prod/mycount', '1.0')
            self.db.execute('INSERT INTO TaggedValue (modelElement, tag, value) VALUES (%s, %s, %s)',
                            (first, 'test', 'value'))
        deployments = self.software.list_deployments()
        deleted_ids = {first} | {row['component'] for row in deployments} | {row['id'] for row in deployments}
        with self.db.transaction():
            self.assertEqual(definitions.delete_application(first), [])
        self.assertEqual(definitions.list_software_systems()[0]['id'], second)
        self.assertEqual(self.software.list_deployments(), [])
        self.assertEqual({machine.id for machine in self.machines.list_machines()}, set(machines))
        self.assertFalse(deleted_ids & {row['id'] for row in self.db.query('SELECT id FROM ModelElement')})
        with self.db.transaction():
            self.assertIsNone(definitions.delete_application(first))
            self.software.record_application(machines[0], second, '/opt/prod/mycount', '1.0')
        self.assertEqual(len(self.software.list_deployments()), 1)

    def test_delete_database_software_preserves_backup_history_and_rediscovery_identity(self):
        definitions = SoftwareSystemDb(self.db)
        machine = self.machines.upsert(Machine('192.0.2.7'))
        managers = DataManagerDb(self.db)
        with self.db.transaction():
            manager = managers.record_mariadb(machine, '11.8.3', '/data/', ['example'])
        application = self.software.list_deployments()[0]['softwareSystem']
        backups = BackupDb(self.db)
        target = backups.databases()[0]['modelElement']
        completed = datetime(2026, 10, 2)
        backup = backups.start(target, completed)
        backups.finish(backup, completed, result=dict(pathname='host/db/example.dump', sizeBytes=1, checksum='a' * 64))
        schedule = self.db.insert('INSERT INTO BackupSchedule (modelElement, enabled) VALUES (%s, 1)', (target,))
        files = backups.files()
        with self.db.transaction():
            self.assertEqual(definitions.delete_application(application), [schedule])
        self.assertEqual(definitions.list_software_systems(), [])
        self.assertEqual(self.software.list_deployments(), [])
        self.assertEqual(backups.databases(), [])
        self.assertEqual(backups.files(), files)
        self.assertEqual(self.db.query('SELECT enabled FROM BackupSchedule')[0]['enabled'], 0)
        with self.db.transaction():
            self.assertEqual(managers.record_mariadb(machine, '11.8.3', '/data/', ['example']), manager)
        self.assertEqual(backups.files(), files)
        self.assertEqual(backups.databases()[0]['modelElement'], target)
        self.assertEqual(len(self.db.query('SELECT id FROM Component')), 1)

    def test_delete_application_dependency_failure_rolls_back(self):
        definitions = SoftwareSystemDb(self.db)
        application = definitions.create_application('MyCount')
        NamespaceDb(self.db).create(namespace=application, name='dependent inventory')
        with self.assertRaises(pymysql.IntegrityError), self.db.transaction():
            definitions.delete_application(application)
        self.assertEqual(definitions.list_software_systems()[0]['id'], application)

    def test_patch_schedule_saves_cron_policy_and_dispatches_queue(self):
        from cmdb.activity.PatchScheduler import PatchScheduler
        from cmdb.interface.PatchDb import PatchDb
        machine = self.machines.upsert(Machine('192.0.2.90', hostName='scheduled.example'))
        self.software.record_operating_system(machine, operating_system('ID=debian\nVERSION_ID=13'))
        tab = CronTab(tab='0 12 * * * /backup # cmdb-backup-schedule-1\n')
        with patch('cmdb.activity.PatchScheduler.connect_database', return_value=self.db), \
                patch.object(self.db, 'close'), patch('cmdb.interface.Cron.CronTab', return_value=tab):
            schedule = PatchScheduler().update(machine, 'kernel', True, '15 2 * * 0')
            other = PatchScheduler().update(machine, 'other', True, '0 12 * * *')
            self.assertNotEqual(schedule['id'], other['id'])
            policies = PatchDb(self.db).hosts()[0]['patches']
            self.assertEqual(policies['kernel']['schedule']['expression'], '15 2 * * 0')
            self.assertEqual(policies['other']['schedule']['expression'], '0 12 * * *')
            PatchScheduler().run(schedule['id'])
            self.assertEqual(PatchDb(self.db).next()['machine'], machine)
            with patch.object(tab, 'write', side_effect=OSError('denied')):
                with self.assertRaises(OSError):
                    PatchScheduler().update(machine, 'kernel', True, '0 1 * * *')
            self.assertEqual(PatchDb(self.db).hosts()[0]['patches']['kernel']['schedule']['expression'], '15 2 * * 0')
            saved = PatchScheduler().update(machine, 'kernel', False, '15 2 * * 0')
            self.assertEqual(saved['id'], schedule['id'])
            self.assertEqual(len(list(tab.find_comment('cmdb-patch-schedule-' + str(schedule['id'])))), 0)
            self.assertEqual(len(list(tab.find_comment('cmdb-patch-schedule-' + str(other['id'])))), 1)
            PatchScheduler().run(other['id'])
            self.assertEqual([job['patchType'] for job in self.db.query('SELECT patchType FROM Patch ORDER BY id')],
                             ['kernel', 'other'])
            self.assertEqual(len(list(tab.find_comment('cmdb-backup-schedule-1'))), 1)

    def test_debian_and_fedora_patch_queue_and_reboot_records(self):
        from cmdb.interface.PatchDb import PatchDb
        debian = self.machines.upsert(Machine('192.0.2.80', hostName='debian.example'))
        fedora = self.machines.upsert(Machine('192.0.2.82', hostName='fedora.example'))
        other = self.machines.upsert(Machine('192.0.2.81', hostName='ubuntu.example'))
        self.software.record_operating_system(debian, operating_system('ID=debian\nVERSION_ID=13'))
        self.software.record_operating_system(fedora, operating_system('ID=fedora\nVERSION_ID=45'))
        self.software.record_operating_system(other, operating_system('ID=ubuntu\nVERSION_ID=24'))
        records = PatchDb(self.db)
        self.assertEqual([host['id'] for host in records.hosts()], [debian, fedora])
        with self.assertRaises(LookupError):
            records.request(other, 'kernel')
        identity = records.request(debian, 'kernel')
        self.assertEqual(records.request(debian, 'kernel'), identity)
        other_id = records.request(debian, 'other')
        self.assertNotEqual(other_id, identity)
        self.assertEqual(records.request(debian, 'kernel'), identity)
        self.assertEqual(records.request(debian, 'other'), other_id)
        records.start(identity, '11111111-1111-1111-1111-111111111111')
        records.rebooting(identity)
        self.assertEqual(records.next()['status'], 'rebooting')
        records.finish(identity)
        records.start(other_id, '11111111-1111-1111-1111-111111111111')
        with self.assertRaises(pymysql.OperationalError) as rejected:
            records.rebooting(other_id)
        self.assertEqual(rejected.exception.args[0], 4025)
        records.finish(other_id)
        self.assertIsNone(records.next())
        self.assertEqual(records.hosts()[0]['patches']['kernel']['job']['status'], 'succeeded')
        self.assertEqual(records.hosts()[0]['patches']['other']['job']['status'], 'succeeded')
        next_id = records.request(fedora, 'kernel')
        self.assertNotEqual(next_id, identity)
        report = records.report()
        self.assertEqual([row['id'] for row in report], [next_id, other_id, identity])
        self.assertEqual([row['patchType'] for row in report], ['kernel', 'other', 'kernel'])
        self.assertEqual(report[0]['status'], 'queued')
        self.assertIsNone(report[0]['elapsedSeconds'])
        self.assertEqual(report[1]['status'], 'succeeded')
        self.assertGreaterEqual(report[1]['elapsedSeconds'], 0)
        self.assertNotIn('output', report[1])
        self.assertNotIn('output', {row['Field'] for row in self.db.query('SHOW COLUMNS FROM Patch')})

    def test_discovery_populates_relationships_and_repeat_scans_reuse_records(self):
        machine = self.machines.upsert(Machine("192.168.0.7", hostName="worker"))
        self.record(machine)
        first = self.inventory()
        self.record(machine)
        self.assertEqual(self.inventory(), first)
        self.assertEqual(first[0]["pathname"], "/")
        self.assertEqual(first[0]["type"], "OS")
        self.assertEqual(first[0]["version"], "6.X")
        self.assertEqual(self.machines.list_machines()[0].deployedComponent, [first[0]["id"]])
        for table in ("SoftwareSystem", "Component", "DeployedComponent"):
            self.assertEqual(self.db.query(f"SELECT COUNT(*) AS n FROM {table}")[0]["n"], 1)

    def test_shared_definition_has_separate_deployments_and_updates_only_one_machine(self):
        a = self.machines.upsert(Machine("192.168.0.7"))
        b = self.machines.upsert(Machine("192.168.0.8"))
        self.record(a)
        self.record(b)
        old = self.inventory()
        self.assertEqual(old[0]["softwareSystem"], old[1]["softwareSystem"])
        self.assertEqual(old[0]["component"], old[1]["component"])
        self.assertNotEqual(old[0]["id"], old[1]["id"])
        self.record(a, version="7.X")
        new = self.inventory()
        self.assertEqual(new[0]["version"], "7.X")
        self.assertEqual(new[0]["id"], old[0]["id"])
        self.assertEqual(new[1], old[1])

    def test_machine_id_and_manual_values_survive_scans_and_ip_changes(self):
        machine = self.machines.upsert(Machine("192.168.0.7", macAddress="00:11:22:33:44:55"))
        self.machines.update_hostname("192.168.0.7", "edited")
        self.record(machine)
        self.assertEqual(self.machines.upsert(Machine("192.168.0.7")), machine)
        self.db.execute("UPDATE Machine SET ipAddress = %s WHERE id = %s", ("192.168.0.8", machine))
        self.assertEqual(self.machines.upsert(Machine("192.168.0.8")), machine)
        stored = self.machines.list_machines()[0]
        self.assertEqual(stored.hostName, "edited")
        self.assertEqual(stored.macAddress, "00:11:22:33:44:55")
        self.assertEqual(self.inventory()[0]["machine"], machine)

    def test_host_release_replaces_fingerprint_and_reuses_deployment(self):
        machine = self.machines.upsert(Machine("192.168.0.7"))
        self.record(machine)
        deployment = self.inventory()[0]["id"]
        for _ in range(2):
            with self.db.transaction():
                self.software.record_operating_system(machine, operating_system(
                    'ID=debian\nVERSION_ID=13\n'))
            rows = self.inventory()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["id"], deployment)
            self.assertEqual(rows[0]["subtype"], "debian")
            self.assertEqual(rows[0]["version"], "13")
            self.assertEqual(rows[0]["supplier"], "Debian")
        self.assertEqual(self.db.query("SELECT COUNT(*) AS n FROM SoftwareSystem")[0]["n"], 2)

    def test_ssh_hostname_updates_only_the_identified_machine(self):
        first = self.machines.upsert(Machine("192.168.0.7", hostName="old"))
        second = self.machines.upsert(Machine("192.168.0.8", hostName="other"))
        original = self.machines.list_machines()[0]
        with self.db.transaction():
            self.machines.update_discovered_hostname(first, "reported.example.lan")
            self.machines.update_discovered_mac(first, "AA:BB:CC:DD:EE:FF")
        stored = {machine.id: machine for machine in self.machines.list_machines()}
        self.assertEqual(stored[first].hostName, "reported.example.lan")
        self.assertEqual(stored[first].createdOn, original.createdOn)
        self.assertEqual(stored[second].hostName, "other")
        self.assertEqual(stored[first].macAddress, "AA:BB:CC:DD:EE:FF")
        self.assertIsNone(stored[second].macAddress)

    def test_codename_belongs_to_shared_system_and_conflicts_do_not_mutate_it(self):
        first = self.machines.upsert(Machine("192.168.0.7"))
        second = self.machines.upsert(Machine("192.168.0.8"))
        release = 'ID=debian\nDEBIAN_VERSION_FULL=13.6\nVERSION_CODENAME=trixie\n'
        for machine in (first, second, first):
            with self.db.transaction():
                self.software.record_operating_system(machine, operating_system(release))
        old = self.inventory()
        self.assertEqual(old[0]["softwareSystem"], old[1]["softwareSystem"])
        tags = self.db.query("SELECT tag, value, modelElement FROM TaggedValue")
        self.assertEqual(tags, [{"tag": "VERSION_CODENAME", "value": "trixie",
                                 "modelElement": old[0]["softwareSystem"]}])
        projected = self.software.list_deployments()
        self.assertEqual([row["machine"] for row in projected], [first, second])
        self.assertTrue(all(row["codename"] == "trixie" and row["subtype"] == "debian"
                            and row["version"] == "13.6" for row in projected))
        with self.assertRaises(pymysql.IntegrityError):
            self.db.execute("INSERT INTO TaggedValue (tag, value, modelElement) VALUES (%s, %s, %s)",
                            ("VERSION_CODENAME", "duplicate", old[0]["softwareSystem"]))
        with self.assertRaises(pymysql.IntegrityError):
            self.db.execute("INSERT INTO TaggedValue (tag, value, modelElement) VALUES (%s, %s, %s)",
                            ("VERSION_CODENAME", "trixie", 999999))
        with self.db.transaction():
            self.software.record_operating_system(first, operating_system(release.replace('trixie', 'other')))
        new = self.inventory()
        self.assertEqual(new[0]["id"], old[0]["id"])
        self.assertNotEqual(new[0]["softwareSystem"], old[0]["softwareSystem"])
        self.assertEqual(new[1], old[1])

    def test_foreign_keys_and_rollback_prevent_partial_os_records(self):
        with self.assertRaises(pymysql.IntegrityError):
            self.record(999999)
        for table in ("ModelElement", "Namespace", "SoftwareSystem", "Component", "DeployedComponent"):
            self.assertEqual(self.db.query(f"SELECT COUNT(*) AS n FROM {table}")[0]["n"], 0)
        machine = self.machines.upsert(Machine("192.168.0.7"))
        with self.assertRaises(pymysql.IntegrityError):
            with self.db.transaction():
                identity = NamespaceDb(self.db).create_package(namespace=machine)
                self.db.execute("INSERT INTO DeployedComponent (id, pathname, machine, component) VALUES (%s, %s, %s, %s)",
                                (identity, "/", machine, 999999))

    def test_ownership_is_on_parent_and_supports_multiple_components(self):
        machine = self.machines.upsert(Machine("192.168.0.7"))
        self.record(machine)
        first = self.inventory()[0]
        namespaces = NamespaceDb(self.db)
        with self.db.transaction():
            component = namespaces.create(namespace=first["softwareSystem"])
            self.db.execute("INSERT INTO Component (id) VALUES (%s)", (component,))
            deployment = namespaces.create_package(namespace=machine)
            self.db.execute(
                "INSERT INTO DeployedComponent (id, pathname, machine, component) VALUES (%s, %s, %s, %s)",
                (deployment, "/boot", machine, component))
        self.assertEqual(len(self.inventory()), 2)
        stored = self.machines.list_machines()[0]
        self.assertEqual(stored.ownedElement, stored.deployedComponent)
        self.assertEqual(len(stored.deployedComponent), 2)
        with self.db.transaction():
            standalone = namespaces.create()
            self.db.execute("INSERT INTO Component (id) VALUES (%s)", (standalone,))
        self.assertIsNone(self.db.query("SELECT namespace FROM ModelElement WHERE id=%s", (standalone,))[0]["namespace"])
        with self.assertRaises(pymysql.IntegrityError):
            self.db.execute("UPDATE ModelElement SET namespace=%s WHERE id=%s", (999999, standalone))

    def test_deployment_owner_must_match_on_insert_and_updates_to_either_table(self):
        machine = self.machines.upsert(Machine("192.168.0.7"))
        other_machine = self.machines.upsert(Machine("192.168.0.8"))
        self.record(machine)
        deployment = self.inventory()[0]
        for owner in (None, other_machine):
            with self.subTest(owner=owner), self.assertRaises(pymysql.IntegrityError):
                with self.db.transaction():
                    identity = NamespaceDb(self.db).create_package(namespace=owner)
                    self.db.execute(
                        "INSERT INTO DeployedComponent (id, pathname, machine, component) VALUES (%s, %s, %s, %s)",
                        (identity, "/invalid", machine, deployment["component"]),
                    )
        with self.assertRaises(pymysql.IntegrityError):
            self.db.execute("UPDATE DeployedComponent SET machine=%s WHERE id=%s",
                            (other_machine, deployment["id"]))
        for owner in (None, other_machine):
            with self.subTest(owner=owner), self.assertRaises(pymysql.IntegrityError):
                self.db.execute("UPDATE ModelElement SET namespace=%s WHERE id=%s",
                                (owner, deployment["id"]))
        self.assertEqual(self.inventory(), [deployment])
        self.assertEqual(self.db.query("SELECT namespace FROM ModelElement WHERE id=%s",
                                       (deployment["id"],))[0]["namespace"], machine)

    def test_matching_owner_must_still_be_a_machine(self):
        machine = self.machines.upsert(Machine("192.168.0.7"))
        self.record(machine)
        deployment = self.inventory()[0]
        with self.assertRaises(pymysql.IntegrityError):
            with self.db.transaction():
                identity = NamespaceDb(self.db).create_package(namespace=deployment["softwareSystem"])
                self.db.execute(
                    "INSERT INTO DeployedComponent (id, pathname, machine, component) VALUES (%s, %s, %s, %s)",
                    (identity, "/invalid", deployment["softwareSystem"], deployment["component"]),
                )

    def test_schema_uses_exact_class_names_and_keeps_inherited_fields_on_parents(self):
        tables = {next(iter(row.values())) for row in self.db.query("SHOW TABLES")}
        self.assertEqual(tables, {"DataProvider", "ProviderConnection", "DeployedComponentsUsage", "Schema", "DiscoverySchedule", "PatchSchedule", "Patch", "Backup", "BackupSchedule", "Package", "Catalog", "DataManager", "DataManagerDataPackage", "TaggedValue", "ModelElement", "Namespace", "Machine", "SoftwareSystem", "Component", "DeployedComponent"})
        self.assertIn('name', {row['Field'] for row in self.db.query('SHOW COLUMNS FROM ModelElement')})
        for table in ("Package", "Catalog", "DataManager", "Component", "SoftwareSystem", "Machine", "DeployedComponent"):
            columns = {row["Field"] for row in self.db.query(f"SHOW COLUMNS FROM `{table}`")}
            self.assertNotIn("namespace", columns)
            self.assertNotIn("ownedElement", columns)
            self.assertNotIn("name", columns)

    def test_backup_schedule_references_databases_and_deployments_with_independent_identity(self):
        machine = self.machines.upsert(Machine('192.168.0.7'))
        manager = DataManagerDb(self.db).record_mariadb(machine, '11.8.3', '/data/', ['cmdb'])
        schema = self.db.query('SELECT id FROM `Catalog`')[0]['id']
        for target in (schema, manager):
            self.db.execute('INSERT INTO BackupSchedule (modelElement) VALUES (%s)', (target,))
        rows = self.db.query('SELECT * FROM BackupSchedule ORDER BY id')
        self.assertEqual([row['modelElement'] for row in rows], [schema, manager])
        for row in rows:
            self.assertEqual((row['enabled'], row['retention']), (0, '1-week'))
        for retention in ('1-week', '2-weeks', '1-month', 'forever'):
            self.db.execute('UPDATE BackupSchedule SET enabled=1, retention=%s WHERE modelElement=%s',
                            (retention, schema))
            stored = self.db.query('SELECT enabled, retention FROM BackupSchedule WHERE modelElement=%s', (schema,))[0]
            self.assertEqual(stored, {'enabled': 1, 'retention': retention})
        for target in (schema, 999999):
            with self.assertRaises(pymysql.IntegrityError):
                self.db.execute('INSERT INTO BackupSchedule (modelElement) VALUES (%s)', (target,))
        target = NamespaceDb(self.db).create(name='backup target')
        self.db.execute('INSERT INTO BackupSchedule (modelElement) VALUES (%s)', (target,))
        with self.assertRaises(pymysql.IntegrityError):
            self.db.execute('DELETE FROM ModelElement WHERE id=%s', (target,))

    def test_backup_attempts_preserve_history_independently_of_schedule(self):
        target = NamespaceDb(self.db).create(name='cmdb')
        started = datetime(2026, 9, 28, 13, 29)
        completed = datetime(2026, 9, 28, 13, 30)
        identity = self.db.insert(
            'INSERT INTO Backup (modelElement, startedOn, kind, ipAddress, sourcePathname, databaseName) '
            "VALUES (%s, %s, 'database', '192.0.2.7', '/data/', 'cmdb')", (target, started))
        running = self.db.query('SELECT * FROM Backup WHERE id=%s', (identity,))[0]
        self.assertEqual((running['modelElement'], running['startedOn'], running['kind'],
                          running['ipAddress'], running['sourcePathname'], running['databaseName'],
                          running['status'], running['id']),
                         (target, started, 'database', '192.0.2.7', '/data/', 'cmdb', 'running', identity))
        self.db.execute('UPDATE Backup SET status=%s, completedOn=%s, pathname=%s, sizeBytes=%s, '
                        'checksum=%s WHERE id=%s',
                        ('succeeded', completed, 'sally/cmdb/example.dump', 123, 'a' * 64, identity))
        success = self.db.query('SELECT * FROM Backup WHERE id=%s', (identity,))[0]
        self.assertEqual((success['status'], success['sizeBytes'], success['checksum']), ('succeeded', 123, 'a' * 64))
        self.db.execute(
            'INSERT INTO Backup (modelElement, startedOn, completedOn, status, error, '
            'kind, ipAddress, sourcePathname, databaseName) '
            "VALUES (%s, %s, %s, 'failed', 'Dump failed', 'database', '192.0.2.7', '/data/', 'cmdb')",
            (target, completed, completed))
        self.db.execute('INSERT INTO BackupSchedule (modelElement) VALUES (%s)', (target,))
        self.db.execute('DELETE FROM BackupSchedule WHERE modelElement=%s', (target,))
        self.assertEqual(self.db.query('SELECT COUNT(*) AS n FROM Backup')[0]['n'], 2)
        self.db.execute('DELETE FROM Namespace WHERE id=%s', (target,))
        self.db.execute('DELETE FROM ModelElement WHERE id=%s', (target,))
        self.assertEqual(self.db.query('SELECT modelElement FROM Backup'), [{'modelElement': None}] * 2)
        self.assertEqual(self.db.query('SELECT databaseName FROM Backup'), [{'databaseName': 'cmdb'}] * 2)
        with self.assertRaises(pymysql.IntegrityError):
            self.db.execute(
                'INSERT INTO Backup (modelElement, startedOn, kind, ipAddress, sourcePathname, databaseName) '
                "VALUES (%s, %s, 'database', '192.0.2.7', '/data/', 'cmdb')", (999999, started))

    def test_backup_rejects_inconsistent_results_and_invalid_checksums(self):
        target = NamespaceDb(self.db).create(name='cmdb')
        started = datetime(2026, 9, 28, 13, 29)
        valid = dict(modelElement=target, startedOn=started, completedOn=started,
                     status='succeeded', pathname='sally/cmdb/example.dump', sizeBytes=123,
                     checksum='0123456789abcdef' * 4, error=None, kind='database',
                     ipAddress='192.0.2.7', sourcePathname='/data/', databaseName='cmdb')
        for field, value in (('status', 'unknown'), ('status', 'running'), ('completedOn', None),
                             ('completedOn', datetime(2026, 9, 27)), ('pathname', None),
                             ('pathname', ''), ('sizeBytes', None), ('sizeBytes', -1),
                             ('checksum', None), ('checksum', 'a' * 63), ('checksum', 'g' * 64),
                             ('checksum', 'A' * 64), ('status', 'SUCCEEDED'), ('kind', 'DATABASE'),
                             ('checksum', 'a' * 63 + '\n'), ('error', 'Unexpected error'),
                             ('kind', 'unknown'), ('kind', None), ('kind', 'directory'),
                             ('ipAddress', None), ('ipAddress', ''), ('sourcePathname', None),
                             ('sourcePathname', ''), ('databaseName', None), ('databaseName', '')):
            values = valid | {field: value}
            with self.subTest(field=field, value=value), self.assertRaises(pymysql.MySQLError):
                self.db.execute('INSERT INTO Backup (' + ', '.join(values) + ') VALUES ('
                                + ', '.join(['%s'] * len(values)) + ')',
                                tuple(values.values()))

    def test_host_dump_restores_real_mariadb_data_and_checksum(self):
        self.db.execute('CREATE TABLE backup_payload (id INT PRIMARY KEY, value TEXT)')
        self.db.execute('INSERT INTO backup_payload VALUES (%s, %s)', (1, 'A quoted \' value'))
        with TemporaryDirectory() as directory:
            root = Path(directory)
            binaries = root / 'bin'
            binaries.mkdir()
            # Only socket routing is a fixture; dump and restore are real.
            fixtures = {
                'mariadb-dump': '#!/bin/sh\nshift\nexec /usr/bin/mariadb-dump --no-defaults --socket='
                    + shlex.quote(os.environ['CMDB_TEST_DB_SOCKET']) + ' "$@"\n',
            }
            for name, contents in fixtures.items():
                path = binaries / name
                path.write_text(contents)
                path.chmod(0o755)
            script = Path(__file__).resolve().parents[1] / 'cmdb/interface/scripts/backup-db.sh'
            result = subprocess.run(['sh', str(script), directory, f'host/db/{self.database}/real.dump', self.database, 'root'],
                                    env=dict(os.environ, PATH=str(binaries) + ':' + os.environ['PATH']),
                                    text=True, capture_output=True, check=True)
            dump = (root / f'host/db/{self.database}/real.dump').read_bytes()
            self.assertEqual(result.stdout.split(), [str(len(dump)), hashlib.sha256(dump).hexdigest()])
            self.db.execute('DELETE FROM backup_payload')
            subprocess.run(['/usr/bin/mariadb', '--no-defaults', '--socket=' + os.environ['CMDB_TEST_DB_SOCKET'],
                            '--user=root'], input=dump, capture_output=True, check=True)
            self.assertEqual(self.db.query('SELECT * FROM backup_payload'), [{'id': 1, 'value': 'A quoted \' value'}])

    def test_backup_inventory_and_last_success_survive_later_failure(self):
        machine = self.machines.upsert(Machine('192.0.2.7', hostName='host'))
        DataManagerDb(self.db).record_mariadb(machine, '11.8.3', '/data/', ['cmdb', 'mysql', 'sys'])
        backups = BackupDb(self.db)
        items = backups.databases()
        self.assertEqual([row['databaseName'] for row in items], ['cmdb'])
        target = items[0]['modelElement']
        started = datetime(2026, 9, 28, 12)
        identity = backups.start(target, started)
        backups.finish(identity, started, result=dict(pathname='host/db/test.dump', sizeBytes=1, checksum='a' * 64))
        failed = backups.start(target, started)
        backups.finish(failed, started, error='Dump failed')
        row = backups.databases()[0]
        self.assertEqual(row['lastBackup'], started)
        self.assertEqual(row['latestBackup'], failed)
        running = backups.start(target, started)
        self.assertEqual(backups.get(running)['status'], 'running')
        self.assertEqual(backups.get(identity)['status'], 'succeeded')
        backups.remove_database(target)
        self.assertEqual(backups.databases(), [])
        self.assertEqual(len(backups.files()), 1)
        DataManagerDb(self.db).record_mariadb(machine, '11.8.3', '/data/', ['mysql'])
        self.assertEqual(backups.databases(), [])
        DataManagerDb(self.db).record_mariadb(machine, '11.8.3', '/data/', ['cmdb'])
        self.assertEqual(backups.databases()[0]['modelElement'], target)
        backups.delete(identity)
        self.assertIsNone(backups.get(identity))
        self.assertEqual(backups.files(), [])
        self.assertIsNone(backups.databases()[0]['lastBackup'])
        backups.delete(running)
        self.assertEqual(backups.get(running)['status'], 'running')

    def test_cron_policy_and_independent_runner_persist_outcomes_without_web_service(self):
        machine = self.machines.upsert(Machine('192.0.2.7', hostName='sally.example'))
        DataManagerDb(self.db).record_mariadb(machine, '11.8.3', '/data/', ['cmdb'])
        target = BackupDb(self.db).databases()[0]['modelElement']
        def connection():
            return DbMgr(host='localhost', port=3306, user='root', password='', database=self.database,
                         unix_socket=os.environ['CMDB_TEST_DB_SOCKET'])
        tab = CronTab(tab='15 4 * * * /bin/true # unrelated\n')
        with patch('cmdb.activity.Scheduler.connect_database', side_effect=connection), \
                patch('cmdb.activity.BackupManager.connect_database', side_effect=connection), \
                patch('cmdb.interface.Cron.CronTab', return_value=tab), \
                patch('cmdb.activity.BackupManager.SSHDb') as remote:
            scheduler = Scheduler()
            schedule = scheduler.update(target, True, '15 3 * * 0', '2-weeks')
            self.assertEqual(BackupDb(self.db).databases()[0]['retention'], '2-weeks')
            same = scheduler.update(target, True, '15 3 * * 0', 'forever')
            self.assertEqual(schedule['id'], same['id'])
            self.assertEqual(BackupDb(self.db).databases()[0]['expression'], '15 3 * * 0')
            self.assertEqual(str(list(tab.find_comment('cmdb-backup-schedule-' + str(schedule['id'])))[0].slices), '15 3 * * 0')
            self.assertEqual(len(list(tab.find_comment('cmdb-backup-schedule-' + str(schedule['id'])))), 1)
            existing = BackupDb(self.db).start(target, datetime(2026, 9, 28))
            remote.return_value.backup_db.return_value = dict(pathname='sally/db/test.dump', sizeBytes=42, checksum='a' * 64)
            self.assertTrue(scheduler.run(schedule['id']))
            self.assertEqual(BackupDb(self.db).get(existing)['status'], 'running')
            stored = self.db.query("SELECT * FROM Backup WHERE status='succeeded'")[0]
            self.assertEqual((stored['modelElement'], stored['sizeBytes']), (target, 42))
            remote.return_value.backup_db.side_effect = subprocess.CalledProcessError(1, 'dump', stderr='Permission denied')
            self.assertFalse(scheduler.run(schedule['id']))
            self.assertEqual(self.db.query("SELECT error FROM Backup WHERE status='failed'")[0]['error'], 'Permission denied')
            scheduler.update(target, False, '15 3 * * 0', 'forever')
            self.assertEqual(len(tab), 1)
            remote.reset_mock()
            self.assertTrue(scheduler.run(schedule['id']))
            remote.assert_not_called()
            scheduler.delete(schedule['id'])
            self.assertTrue(scheduler.run(schedule['id']))
            self.assertEqual(self.db.query('SELECT COUNT(*) AS n FROM Backup')[0]['n'], 3)

    def test_backup_files_include_only_successes_in_completion_order(self):
        machine = self.machines.upsert(Machine('192.0.2.7', hostName='sally.example'))
        DataManagerDb(self.db).record_mariadb(machine, '11.8.3', '/data/', ['cmdb'])
        backups = BackupDb(self.db)
        target = backups.databases()[0]['modelElement']
        self.assertEqual(backups.files(), [])
        earlier, later = datetime(2026, 9, 28, 12), datetime(2026, 9, 28, 13)
        identities = []
        for completed in (later, earlier, later):
            identity = backups.start(target, earlier)
            backups.finish(identity, completed, result=dict(pathname=f'host/db/{identity}.dump',
                                                            sizeBytes=1, checksum='a' * 64))
            identities.append(identity)
        failed = backups.start(target, later)
        backups.finish(failed, later, error='Dump failed')
        backups.start(target, later)
        files = backups.files()
        self.assertEqual([row['id'] for row in files], [identities[2], identities[0], identities[1]])
        self.assertEqual(files[0], dict(id=identities[2], backupTime=later, elapsedSeconds=3600, databaseName='cmdb',
                                       hostName='sally.example', ipAddress='192.0.2.7',
                                       pathname=f'host/db/{identities[2]}.dump', sizeBytes=1))
        self.assertEqual(files[-1]['elapsedSeconds'], 0)

    def test_database_backup_captures_source_and_later_attempts_use_current_inventory(self):
        machine = self.machines.upsert(Machine('192.0.2.7', hostName='original.example',
                                              macAddress='02:00:00:00:00:07', site='Original site'))
        self.machines.update_environment(machine, 'prod')
        managers = DataManagerDb(self.db)
        managers.record_mariadb(machine, '11.8.3', '/data/', ['MixedCase'])
        backups = BackupDb(self.db)
        target = backups.databases()[0]['modelElement']
        started = datetime(2026, 10, 21, 12)
        with self.db.transaction():
            identity = backups.start(target, started)
        original = backups.get(identity)
        expected = dict(kind='database', hostName='original.example', ipAddress='192.0.2.7',
                        macAddress='02:00:00:00:00:07', site='Original site', environment='prod',
                        databaseName='MixedCase', sourcePathname='/data/', softwareName='MariaDB',
                        softwareVersion='11.8.3', applicationName=None, componentName=None)
        self.assertEqual({field: original[field] for field in expected}, expected)
        self.db.execute('UPDATE Machine SET hostName=%s, ipAddress=%s, macAddress=%s, site=%s WHERE id=%s',
                        ('renamed.example', '192.0.2.8', '02:00:00:00:00:08', 'New site', machine))
        self.machines.update_environment(machine, 'qa')
        managers.record_mariadb(machine, '11.9', '/data/', ['MixedCase'])
        self.db.execute('UPDATE ModelElement SET name=%s WHERE id=%s', ('NewName', target))
        with self.db.transaction():
            newer = backups.start(target, started)
        current = backups.get(newer)
        self.assertEqual({field: current[field] for field in expected}, expected | dict(
            hostName='renamed.example', ipAddress='192.0.2.8', macAddress='02:00:00:00:00:08',
            site='New site', environment='qa', softwareVersion='11.9', databaseName='NewName'))
        backups.finish(identity, started, error='Dump failed')
        failed = backups.get(identity)
        self.assertEqual({field: failed[field] for field in expected}, expected)
        self.assertEqual((failed['status'], failed['error']), ('failed', 'Dump failed'))

    def test_directory_backup_captures_names_version_and_source_path_separately_from_artifact(self):
        machine = self.machines.upsert(Machine('192.0.2.7'))
        app = SoftwareSystemDb(self.db).create_application('MyCount')
        self.software.record_application(machine, app, '/opt/prod/mycount', '1.0',
                                         components=(('Marketing', 'pages/marketing'),))
        backups = BackupDb(self.db)
        item = backups.components()[0]
        started = datetime(2026, 10, 21, 12)
        with self.db.transaction():
            identity = backups.start(item['modelElement'], started)
        original = backups.get(identity)
        expected = dict(kind='directory', hostName=None, ipAddress='192.0.2.7', macAddress=None,
                        site=None, environment=None, databaseName=None, applicationName='MyCount',
                        componentName='Marketing', sourcePathname='/opt/prod/mycount/pages/marketing',
                        softwareName='MyCount', softwareVersion='1.0')
        self.assertEqual({field: original[field] for field in expected}, expected)
        self.assertIsNone(original['pathname'])
        self.db.execute('UPDATE SoftwareSystem SET version=%s WHERE id=%s', ('2.0', item['application']))
        self.db.execute('UPDATE ModelElement SET name=%s WHERE id=%s', ('New application', item['application']))
        self.db.execute('UPDATE ModelElement me JOIN DeployedComponent dc ON dc.component=me.id '
                        'SET me.name=%s WHERE dc.id=%s', ('New component', item['modelElement']))
        self.db.execute('UPDATE DeployedComponent SET pathname=%s WHERE id=%s',
                        ('/srv/new-source', item['modelElement']))
        with self.db.transaction():
            newer = backups.start(item['modelElement'], started)
        current = backups.get(newer)
        self.assertEqual({field: current[field] for field in expected}, expected | dict(
            applicationName='New application', componentName='New component', softwareName='New application',
            softwareVersion='2.0', sourcePathname='/srv/new-source'))
        backups.finish(identity, started, result=dict(pathname='host/files/original.tgz',
                                                     sizeBytes=42, checksum='a' * 64))
        saved = backups.get(identity)
        self.assertEqual({field: saved[field] for field in expected}, expected)
        self.assertEqual(saved['pathname'], 'host/files/original.tgz')
        self.assertEqual(backups.files()[0]['databaseName'], 'Marketing')

    def test_backup_vault_survives_complete_inventory_removal(self):
        machine = self.machines.upsert(Machine('192.0.2.7', hostName='original.example'))
        DataManagerDb(self.db).record_mariadb(machine, '11.8.3', '/data/', ['cmdb'])
        app = SoftwareSystemDb(self.db).create_application('MyCount')
        self.software.record_application(machine, app, '/opt/prod/mycount', '1.0',
                                         components=(('Marketing', 'pages/marketing'),))
        backups = BackupDb(self.db)
        started = datetime(2026, 10, 21, 12)
        identities = []
        for item in backups.databases() + backups.components():
            with self.db.transaction():
                identity = backups.start(item['modelElement'], started)
            backups.finish(identity, started, result=dict(pathname=f'host/{identity}.backup',
                                                         sizeBytes=42, checksum='a' * 64))
            BackupScheduleDb(self.db).save(item['modelElement'], False, '0 12 * * *', 'forever')
            identities.append(identity)
        records = [backups.get(identity) for identity in identities]
        files = backups.files()
        # Simulate removal in FK order without introducing a machine-delete feature.
        with self.db.transaction():
            for table in ('BackupSchedule', 'TaggedValue', 'DataManagerDataPackage', 'Catalog',
                          'DataManager', 'DeployedComponent', 'Component', 'SoftwareSystem', 'Machine', 'Package'):
                self.db.execute(f'DELETE FROM `{table}`')
            self.db.execute('UPDATE ModelElement SET namespace=NULL')
            self.db.execute('DELETE FROM Namespace')
            self.db.execute('DELETE FROM ModelElement')
        self.assertEqual(backups.files(), files)
        self.assertEqual([backups.get(identity) for identity in identities],
                         [record | {'modelElement': None} for record in records])
        self.assertEqual(self.db.query('SELECT id FROM ModelElement'), [])
        self.assertEqual(backups.databases(), [])
        self.assertEqual(backups.components(), [])
        self.assertEqual(self.db.query('SELECT id FROM BackupSchedule'), [])
        # Reusing the address must not reconnect historical backups to new inventory.
        replacement = self.machines.upsert(Machine('192.0.2.7', hostName='replacement.example'))
        DataManagerDb(self.db).record_mariadb(replacement, '12.0', '/data/', ['cmdb'])
        self.assertEqual(backups.files(), files)
        self.assertIsNone(backups.databases()[0]['lastBackup'])
        backups.delete(identities[0])
        self.assertIsNone(backups.get(identities[0]))
        self.assertEqual(len(backups.files()), 1)

    def test_backup_snapshot_and_attempt_roll_back_together_and_missing_targets_leave_no_attempt(self):
        machine = self.machines.upsert(Machine('192.0.2.7'))
        DataManagerDb(self.db).record_mariadb(machine, '11.8.3', '/data/', ['cmdb'])
        backups = BackupDb(self.db)
        target = backups.databases()[0]['modelElement']
        started = datetime(2026, 10, 21, 12)
        with self.assertRaisesRegex(RuntimeError, 'Abort preparation'):
            with self.db.transaction():
                backups.start(target, started)
                raise RuntimeError('Abort preparation')
        for missing in (999999, machine):
            with self.subTest(target=missing), self.assertRaises(LookupError):
                with self.db.transaction():
                    backups.start(missing, started)
        self.assertEqual(self.db.query('SELECT id FROM Backup'), [])

    def test_backup_schedule_rejects_invalid_policy_values(self):
        target = NamespaceDb(self.db).create(name='backup target')
        self.db.execute('INSERT INTO BackupSchedule (modelElement) VALUES (%s)', (target,))
        for column, value in (('enabled', 2), ('enabled', None), ('retention', '3-weeks'),
                              ('retention', 'FOREVER'), ('retention', None)):
            with self.subTest(column=column, value=value), self.assertRaises(pymysql.MySQLError):
                self.db.execute(f'UPDATE BackupSchedule SET {column}=%s WHERE modelElement=%s', (value, target))

    def test_mariadb_inventory_reuses_instances_and_keeps_schema_names_scoped(self):
        first = self.machines.upsert(Machine('192.168.0.7'))
        second = self.machines.upsert(Machine('192.168.0.8'))
        self.record(first)
        inventory = DataManagerDb(self.db)
        def record(machine, version='11.8.3-MariaDB', names=None):
            with self.db.transaction():
                return inventory.record_mariadb(machine, version, '/var/lib/mysql/',
                                                names if names is not None else ['cmdb', 'mysql', 'Mixed', 'mixed'])
        a = record(first)
        b = record(second)
        self.assertEqual(record(first), a)
        self.assertNotEqual(a, b)
        schemas = self.db.query('SELECT s.id, me.name, me.namespace FROM `Catalog` s '
                                'JOIN ModelElement me ON me.id=s.id ORDER BY s.id')
        self.assertEqual(len(schemas), 8)
        self.assertEqual({row['namespace'] for row in schemas}, {a, b})
        self.assertEqual(self.db.query('SELECT COUNT(*) AS n FROM DataManagerDataPackage')[0]['n'], 8)
        self.assertEqual(record(first, '11.8.4-MariaDB', ['newdb']), a)
        self.assertEqual(len(self.db.query('SELECT id FROM `Catalog`')), 9)
        versions = self.db.query('SELECT dc.id, ss.version FROM DataManager dm '
            'JOIN DeployedComponent dc ON dc.id=dm.id JOIN Component c ON c.id=dc.component '
            'JOIN ModelElement me ON me.id=c.id JOIN SoftwareSystem ss ON ss.id=me.namespace ORDER BY dc.id')
        self.assertEqual(versions, [{'id': a, 'version': '11.8.4-MariaDB'}, {'id': b, 'version': '11.8.3-MariaDB'}])
        self.assertEqual(len(self.inventory()), 3)  # OS plus two MariaDB deployments.
        deployments = {row['id']: row for row in self.software.list_deployments()}
        self.assertEqual(deployments[a]['databases'], ['Mixed', 'cmdb', 'mixed', 'mysql', 'newdb'])
        self.assertEqual(deployments[b]['databases'], ['Mixed', 'cmdb', 'mixed', 'mysql'])
        os_deployment = next(row for row in deployments.values() if row['type'] == 'OS')
        self.assertEqual(os_deployment['databases'], [])

    def test_caddy_reuses_deployments_and_shares_only_matching_releases(self):
        first = self.machines.upsert(Machine('192.0.2.7'))
        second = self.machines.upsert(Machine('192.0.2.8'))
        with self.db.transaction():
            a = self.software.record_caddy(first, '2.10.2', '/usr/bin/caddy')
            b = self.software.record_caddy(second, '2.10.2', '/usr/bin/caddy')
            self.assertEqual(self.software.record_caddy(first, '2.10.2', '/usr/bin/caddy'), a)
        before = {row['id']: row for row in self.software.list_deployments()}
        self.assertEqual(len(before), 4)  # Executable and conf on each host.
        self.assertEqual(before[a]['name'], 'Caddy')
        self.assertEqual(SoftwareSystemDb(self.db).list_applications(), [])
        self.assertEqual(before[a]['component'], before[b]['component'])
        self.assertEqual(before[a]['softwareSystem'], before[b]['softwareSystem'])
        self.assertEqual(before[a]['pathname'], '/usr/bin/caddy')
        self.assertEqual(before[a]['type'], 'Web Server')
        self.assertEqual(before[a]['subtype'], 'Caddy')
        self.assertEqual(before[a]['supplier'], 'Caddy')
        self.assertEqual(before[a]['databases'], [])
        with self.db.transaction():
            self.assertEqual(self.software.record_caddy(first, '2.10.3', '/usr/bin/caddy'), a)
        after = {row['id']: row for row in self.software.list_deployments()}
        self.assertEqual(after[a]['version'], '2.10.3')
        self.assertEqual(after[b]['version'], '2.10.2')
        self.assertEqual(after[b]['softwareSystem'], before[b]['softwareSystem'])
        self.assertNotEqual(after[a]['softwareSystem'], after[b]['softwareSystem'])
        self.assertEqual(self.db.query('SELECT id FROM DataManager'), [])
        self.assertEqual(self.db.query('SELECT id FROM Catalog'), [])
        with self.db.transaction():
            self.software.record_caddy(second, '2.10.3', '/usr/bin/caddy')
            removed = SoftwareSystemDb(self.db).prune_unused(set())
        self.assertEqual([row['version'] for row in removed], ['2.10.2'])
        self.assertEqual({row['id'] for row in self.software.list_deployments()}, set(before))

    def test_caddy_paths_identify_installations_without_replacing_other_software(self):
        machine = self.machines.upsert(Machine('192.0.2.7'))
        with self.db.transaction():
            self.record(machine)
            manager = DataManagerDb(self.db).record_mariadb(machine, '11.8', '/data/', ['app'])
            first = self.software.record_caddy(machine, '2.10.2', '/usr/bin/caddy')
            second = self.software.record_caddy(machine, '2.10.2', '/opt/caddy/caddy')
            third = self.software.record_caddy(machine, '2.10.2', '/opt/Caddy/caddy')
        self.assertEqual(len({first, second, third}), 3)
        self.assertEqual(len(self.software.list_deployments()), 6)
        self.assertIn(manager, {row['id'] for row in self.software.list_deployments()})
        software = self.db.query("SELECT ss.id FROM SoftwareSystem ss WHERE ss.subtype='Caddy'")[0]['id']
        with self.db.transaction():
            SoftwareSystemDb(self.db).delete_application(software)
        self.assertEqual(len(self.software.list_deployments()), 2)
        with self.db.transaction():
            self.software.record_caddy(machine, '2.10.2', '/usr/bin/caddy')
        self.assertEqual(len(self.software.list_deployments()), 4)

    def test_caddy_backup_components_keep_policies_and_snapshots_across_upgrades(self):
        machine = self.machines.upsert(Machine('192.0.2.7', hostName='wintermute'))
        paths = ('/usr/lib/systemd/system/caddy.service', '/etc/systemd/system/caddy.service.d/custom.conf')
        with self.db.transaction():
            executable = self.software.record_caddy(machine, '2.10.2', '/usr/bin/caddy', paths)
        backups = BackupDb(self.db)
        original = {row['componentName']: row for row in backups.caddy()}
        self.assertEqual(set(original), {'conf', 'systemd'})
        self.assertEqual({row['applicationName'] for row in original.values()}, {'Caddy'})
        self.assertEqual(backups.applications(backups.databases()), [])
        self.assertIsNone(backups.target(executable))
        target = original['systemd']['modelElement']
        policy = BackupScheduleDb(self.db).save(target, True, '5 3 * * *', '2-weeks')
        started = datetime(2026, 12, 6, 12)
        with self.db.transaction():
            attempt = backups.start(target, started)
        saved = backups.get(attempt)
        self.assertEqual(json.loads(saved['sourcePaths']), list(paths))
        changed = ('/etc/systemd/system/caddy.service', '/etc/systemd/system/caddy.service.d/new.conf')
        with self.db.transaction():
            self.assertEqual(self.software.record_caddy(machine, '2.10.3', '/usr/bin/caddy', changed), executable)
            SoftwareSystemDb(self.db).prune_unused(set())
        current = {row['componentName']: row for row in backups.caddy()}
        self.assertEqual({name: row['modelElement'] for name, row in original.items()},
                         {name: row['modelElement'] for name, row in current.items()})
        self.assertEqual(current['systemd']['scheduleId'], policy['id'])
        self.assertEqual(json.loads(current['systemd']['sourcePaths']), list(changed))
        self.assertEqual(backups.get(attempt), saved)
        # An unavailable systemd read preserves paths and still relinks the release.
        with self.db.transaction():
            self.software.record_caddy(machine, '2.10.4', '/usr/bin/caddy')
        current = {row['componentName']: row for row in backups.caddy()}
        self.assertEqual(current['systemd']['softwareVersion'], '2.10.4')
        self.assertEqual(json.loads(current['systemd']['sourcePaths']), list(changed))
        backups.finish(attempt, started, result=dict(pathname='wintermute/files/systemd.tgz',
                                                   sizeBytes=42, checksum='a' * 64))
        self.assertEqual(backups.files()[0]['databaseName'], 'systemd')
        with self.db.transaction():
            disabled = SoftwareSystemDb(self.db).delete_application(current['systemd']['application'])
        self.assertIn(policy['id'], disabled)
        self.assertFalse(BackupScheduleDb(self.db).get(policy['id'])['enabled'])
        self.assertEqual(backups.caddy(), [])
        self.assertEqual(len(backups.files()), 1)

    def test_caddy_failure_rolls_back_the_whole_observation(self):
        with self.assertRaises(pymysql.IntegrityError), self.db.transaction():
            self.software.record_caddy(999999, '2.10.2', '/usr/bin/caddy')
        for table in ('ModelElement', 'Namespace', 'Package', 'SoftwareSystem', 'Component', 'DeployedComponent'):
            self.assertEqual(self.db.query(f'SELECT COUNT(*) AS n FROM {table}')[0]['n'], 0)

    def test_mariadb_failure_rolls_back_its_whole_observation(self):
        with self.assertRaises(pymysql.IntegrityError), self.db.transaction():
            DataManagerDb(self.db).record_mariadb(999999, '11.8.3-MariaDB', '/data/', ['cmdb'])
        for table in ('SoftwareSystem', 'Component', 'DeployedComponent', 'DataManager', 'Catalog'):
            self.assertEqual(self.db.query(f'SELECT COUNT(*) AS n FROM `{table}`')[0]['n'], 0)

    def test_data_packages_preserve_many_to_many_and_parent_identity(self):
        managers = []
        for address in ('192.168.0.7', '192.168.0.8'):
            machine = self.machines.upsert(Machine(address))
            self.record(machine)
        for deployment in self.inventory():
            self.db.execute('INSERT INTO DataManager (id) VALUES (%s)', (deployment['id'],))
            managers.append(deployment['id'])
        packages = []
        for name in ('cmdb', 'reporting'):
            identity = NamespaceDb(self.db).create_package(name=name)
            self.db.execute('INSERT INTO `Catalog` (id) VALUES (%s)', (identity,))
            packages.append(identity)
        for manager in managers:
            for package in packages:
                self.db.execute('INSERT INTO DataManagerDataPackage (dataManager, dataPackage) VALUES (%s, %s)',
                                (manager, package))
        self.assertEqual(self.db.query('SELECT COUNT(*) AS n FROM DataManagerDataPackage')[0]['n'], 4)
        names = self.db.query('SELECT me.name FROM `Catalog` s JOIN ModelElement me ON me.id = s.id ORDER BY s.id')
        self.assertEqual([row['name'] for row in names], ['cmdb', 'reporting'])
        for pair in ((managers[0], packages[0]), (packages[0], packages[1]), (managers[0], 999999)):
            with self.assertRaises(pymysql.IntegrityError):
                self.db.execute('INSERT INTO DataManagerDataPackage (dataManager, dataPackage) VALUES (%s, %s)', pair)
        with self.assertRaises(pymysql.IntegrityError):
            self.db.execute('INSERT INTO `Catalog` (id) VALUES (%s)',
                            (NamespaceDb(self.db).create(name='not a package'),))
        with self.assertRaises(pymysql.IntegrityError):
            self.db.execute('INSERT INTO DataManager (id) VALUES (%s)', (packages[0],))
