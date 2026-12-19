"""Sequential workloads, request lifecycle and inventory pruning contracts."""

import subprocess
from threading import Event
from unittest import TestCase
from database_fixtures import database_factory
from unittest.mock import Mock, patch

import nmap
import pymysql

from cmdb.activity.InventoryCoordinator import InventoryCoordinator
from cmdb.entity.Machine import Machine
from cmdb.entity.SoftwareSystem import SoftwareSystem
from cmdb.entity.TaggedValue import TaggedValue
from cmdb.interface.SoftwareDeploymentDb import SoftwareDeploymentDb
from cmdb.interface.SSH import SSHHostKeyError


class InventoryCoordinatorTests(TestCase):
    def setUp(self):
        target = patch('cmdb.activity.InventoryCoordinator.DCMDB.SCAN_TARGET', '192.0.2.0/24')
        target.start()
        self.addCleanup(target.stop)
        gateway = patch('cmdb.activity.InventoryCoordinator.Network.default_gateway', return_value=None)
        self.gateway = gateway.start()
        self.addCleanup(gateway.stop)
        factory = patch('cmdb.activity.InventoryCoordinator.connect_database', new_callable=database_factory)
        self.connect_database = factory.start()
        self.addCleanup(factory.stop)
        for name in ('MachineDb', 'SoftwareDeploymentDb', 'SoftwareSystemDb', 'DataManagerDb'):
            patcher = patch('cmdb.activity.InventoryCoordinator.' + name)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)
        self.SoftwareSystemDb.return_value.list_applications.return_value = [{'id': 17, 'name': 'MyCount'}]
        self.SoftwareSystemDb.return_value.prune_unused.return_value = []
        self.MachineDb.return_value.list_machines.return_value = [Machine('192.0.2.7', id=7)]
        self.MachineDb.return_value.upsert.return_value = 7
        self.worker = InventoryCoordinator()
        for name in ('_network', '_raw_scan', '_nmap_os', '_host', '_mariadb', '_caddy', '_application'):
            setattr(self.worker, name, Mock())
        self.worker._network.collect.return_value = [Machine('192.0.2.7')]
        self.worker._nmap_os.collect.return_value = []
        self.worker._raw_scan.collect.return_value = 'Nmap scan report for 192.0.2.7\n'
        self.worker._host.ensure_access.return_value = True
        self.worker._host.collect.return_value = {
            'hostname': 'SALLY.Example.COM', 'mac_address': None, 'system': None}
        self.worker._mariadb.collect.return_value = None
        self.worker._caddy.collect.return_value = None
        self.worker._application.collect.return_value = ('observed', '/opt/prod/mycount', SoftwareSystem(version='1.2.3'), (), (), None)

    def test_gateway_fallback_and_production_survive_failed_ssh_and_repeat_scans(self):
        self.gateway.return_value = '192.0.2.7'
        self.worker._host.ensure_access.side_effect = subprocess.CalledProcessError(255, ['ssh'])
        for _ in range(2):
            self.worker.scan_inventory()
            self.MachineDb.return_value.update_discovered_hostname.assert_called_with(7, 'GATEWAY')
            self.MachineDb.return_value.update_environment.assert_called_with(7, 'prod')
            self.assertEqual(self.worker._network.collect.return_value[0].hostName, 'GATEWAY')
        self.worker._host.collect.assert_not_called()

    def test_gateway_uses_hostname_when_ssh_succeeds(self):
        self.gateway.return_value = '192.0.2.7'
        self.worker.scan_inventory('192.0.2.7')
        inventory = self.MachineDb.return_value
        self.assertEqual([call.args for call in inventory.update_discovered_hostname.call_args_list],
                         [(7, 'GATEWAY'), (7, 'SALLY.Example.COM')])
        inventory.update_environment.assert_called_once_with(7, 'prod')
        self.assertEqual(self.worker._network.collect.return_value[0].hostName, 'SALLY.Example.COM')

    def test_missing_or_unscanned_gateway_does_not_classify_other_hosts(self):
        for gateway in (None, '192.0.2.1'):
            self.gateway.return_value = gateway
            self.worker.scan_inventory()
        self.MachineDb.return_value.update_environment.assert_not_called()
        self.assertTrue(all(call.args == (7, 'SALLY.Example.COM') for call in
                            self.MachineDb.return_value.update_discovered_hostname.call_args_list))

    def test_inventory_collects_and_saves_in_sequence_without_open_remote_transaction(self):
        order = []
        transaction_open = False
        def begin():
            nonlocal transaction_open
            self.assertFalse(transaction_open)
            transaction_open = True
        def end(*args):
            nonlocal transaction_open
            transaction_open = False
        transaction = self.connect_database.return_value.transaction.return_value
        transaction.__enter__.side_effect = begin
        transaction.__exit__.side_effect = end
        def collect(label, value):
            def read(*args, **kwargs):
                self.assertFalse(transaction_open)
                order.append(label)
                return value
            return read
        system = SoftwareSystem(type='OS', subtype='Linux', version='6.X')
        self.worker._network.collect.side_effect = collect('network', [Machine('192.0.2.7')])
        self.worker._raw_scan.collect.side_effect = collect('raw-scan', 'raw output')
        self.worker._nmap_os.collect.side_effect = collect('nmap-os', [('192.0.2.7', system)])
        self.worker._host.ensure_access.side_effect = collect('access', True)
        self.worker._host.collect.side_effect = collect('host', {
            'hostname': 'sally', 'mac_address': 'AA:BB:CC:DD:EE:FF', 'system': system})
        observation = {'version': '11.8-MariaDB', 'pathname': '/var/lib/mysql/', 'databases': ['cmdb']}
        self.worker._mariadb.collect.side_effect = collect('mariadb', observation)
        caddy = {'version': '2.10.2', 'pathname': '/usr/bin/caddy'}
        self.worker._caddy.collect.side_effect = collect('caddy', caddy)
        self.worker._application.collect.side_effect = collect('application', ('observed', '/opt/prod/mycount', SoftwareSystem(version='1.2.3'), (), (), None))
        self.worker.scan_inventory()
        self.worker._network.collect.assert_called_once_with('192.0.2.0/24', known_addresses=('192.0.2.7',))
        self.assertEqual(order, ['network', 'raw-scan', 'nmap-os', 'access', 'host', 'mariadb', 'caddy', 'application'])
        self.MachineDb.return_value.record_raw_scan.assert_called_once_with(7, 'raw output', overwrite=True)
        self.DataManagerDb.return_value.record_mariadb.assert_called_once_with(7, **observation)
        self.SoftwareDeploymentDb.return_value.record_caddy.assert_called_once_with(7, **caddy)
        self.MachineDb.return_value.update_discovered_mac.assert_called_once_with(7, 'AA:BB:CC:DD:EE:FF')
        self.assertEqual(self.SoftwareDeploymentDb.return_value.record_operating_system.call_count, 2)
        self.SoftwareDeploymentDb.return_value.record_application.assert_called_once_with(
            7, 17, '/opt/prod/mycount', '1.2.3',
            type=None, subtype=None, supplier=None, codename=None, components=(), databases=(), network=None)
        self.assertEqual(self.worker.status_messages.snapshot()[-1]['message'], 'sally: MyCount 1.2.3')

    def test_absent_caddy_preserves_inventory_and_application_only_scans_do_not_probe_it(self):
        self.worker.scan_inventory('192.0.2.7')
        self.worker._caddy.collect.assert_called_once_with('192.0.2.7')
        self.SoftwareDeploymentDb.return_value.record_caddy.assert_not_called()
        self.worker._caddy.collect.reset_mock()
        self.worker.scan_applications()
        self.worker._caddy.collect.assert_not_called()

    def test_stop_after_caddy_read_prevents_persistence(self):
        def collect(address):
            self.worker._stop_requested.set()
            return {'version': '2.10.2', 'pathname': '/usr/bin/caddy'}
        self.worker._caddy.collect.side_effect = collect
        self.worker._collect_host(Machine('192.0.2.7', id=7))
        self.SoftwareDeploymentDb.return_value.record_caddy.assert_not_called()

    def test_raw_scans_include_existing_unclassified_hosts_and_skip_classified_or_absent_hosts(self):
        stored = [Machine(f'192.0.2.{identity}', id=identity, taggedValue=tags)
                  for identity, tags in (
                      (7, []), (8, [TaggedValue(tag='DeploymentEnvironment', value='unexpected')]),
                      (9, [TaggedValue(tag='DeploymentEnvironment', value='dev')]),
                      (10, [TaggedValue(tag='DeploymentEnvironment', value='qa')]),
                      (11, [TaggedValue(tag='DeploymentEnvironment', value='prod')]),
                      (12, []))]
        self.MachineDb.return_value.list_machines.return_value = stored
        self.worker._network.collect.return_value = stored[:-1]
        self.worker.scan_inventory()
        self.assertEqual([call.args for call in self.worker._raw_scan.collect.call_args_list],
                         [('192.0.2.7',), ('192.0.2.8',)])
        self.worker._raw_scan.collect.reset_mock()
        self.worker.scan_applications()
        self.worker._raw_scan.collect.assert_not_called()

    def test_raw_scan_timeout_or_failure_saves_partial_without_replacing_existing_evidence(self):
        for error in (subprocess.TimeoutExpired('nmap', 30, output=b'open port 443'),
                      subprocess.CalledProcessError(1, 'nmap', output=b'open port 443')):
            with self.subTest(error=error):
                self.worker._raw_scan.collect.side_effect = error
                self.MachineDb.return_value.record_raw_scan.reset_mock()
                self.worker.scan_inventory()
                args, kwargs = self.MachineDb.return_value.record_raw_scan.call_args
                self.assertEqual(args[0], 7)
                self.assertIn('open port 443', args[1])
                self.assertIn('incomplete', args[1])
                self.assertEqual(kwargs, {'overwrite': False})
                self.assertTrue(any('raw scan incomplete' in row['message']
                                    for row in self.worker.status_messages.snapshot()))
        self.assertEqual(self.worker._host.collect.call_count, 2)

    def test_raw_scan_launch_failure_preserves_data_and_continues_host_inventory(self):
        self.worker._raw_scan.collect.side_effect = OSError('unavailable')
        self.worker.scan_inventory()
        self.MachineDb.return_value.record_raw_scan.assert_not_called()
        self.worker._host.collect.assert_called_once()

    def test_shutdown_after_raw_scan_preserves_capture_and_skips_followups(self):
        self.worker._raw_scan.collect.side_effect = lambda address: self.worker._stop_requested.set() or 'captured'
        self.worker.scan_inventory()
        self.MachineDb.return_value.record_raw_scan.assert_called_once_with(7, 'captured', overwrite=True)
        self.worker._nmap_os.collect.assert_not_called()

    def test_os_timeout_still_collects_host_database_and_applications(self):
        self.worker._nmap_os.collect.side_effect = nmap.PortScannerTimeout('timeout')
        with self.assertRaises(nmap.PortScannerTimeout):
            self.worker.scan_inventory()
        self.worker._host.collect.assert_called_once()
        self.worker._mariadb.collect.assert_called_once()
        self.worker._application.collect.assert_called_once()

    def test_application_metadata_reaches_persistence(self):
        system = SoftwareSystem(version='1.2.3', type='application', subtype='inventory',
                                supplier='Example Supplier', taggedValue=[
                                    TaggedValue(tag='VERSION_CODENAME', value='Orion')])
        self.worker._application.collect.return_value = ('observed', '/opt/prod/mycount', system, (('Screenshots', 'pages/marketing'),), (), None)
        self.worker.scan_applications()
        self.SoftwareDeploymentDb.return_value.record_application.assert_called_once_with(
            7, 17, '/opt/prod/mycount', '1.2.3', type='application', subtype='inventory',
            supplier='Example Supplier', codename='Orion', components=(('Screenshots', 'pages/marketing'),), databases=(), network=None)
        self.MachineDb.return_value.update_discovered_online.assert_called_once_with(7, True)
        self.worker._network.collect.assert_not_called()

    def test_application_databases_refresh_without_network_and_ignore_missing_catalogs(self):
        self.worker._application.collect.return_value = (
            'observed', '/opt/prod/mycount', SoftwareSystem(version='1.2.3'), (),
            (('MyCount', 'mycount'), ('Missing', 'absent'), ('Wrong case', 'MyCount')), None)
        observation = {'version': '11.8', 'pathname': '/data/', 'databases': ['mycount']}
        self.worker._mariadb.collect.return_value = observation
        self.worker.scan_applications()
        self.worker._network.collect.assert_not_called()
        self.worker._mariadb.collect.assert_called_once_with('192.0.2.7')
        self.DataManagerDb.return_value.record_mariadb.assert_called_once_with(7, **observation)
        self.assertEqual(self.SoftwareDeploymentDb.return_value.record_application.call_args.kwargs['databases'],
                         (('MyCount', 'mycount'),))
        self.worker._mariadb.collect.return_value = None
        self.worker.scan_applications()
        self.assertEqual(self.SoftwareDeploymentDb.return_value.record_application.call_args.kwargs['databases'], ())

    def test_listener_defaults_reach_persistence_in_full_and_application_scans(self):
        network = (('http', '0.0.0.0', 18080), ('backend', '127.0.0.1', 18081))
        self.worker._application.collect.return_value = (
            'observed', '/opt/prod/mycount', SoftwareSystem(version='1.2.3'), (), (), network)
        for scan in (self.worker.scan_inventory, self.worker.scan_applications):
            with self.subTest(scan=scan.__name__):
                self.SoftwareDeploymentDb.return_value.record_application.reset_mock()
                scan()
                self.assertEqual(self.SoftwareDeploymentDb.return_value.record_application.call_args.kwargs['network'],
                                 network)
        self.worker._application.collect.return_value = (
            'observed', '/opt/prod/mycount', SoftwareSystem(version='1.2.3'), (), (), ())
        self.worker.scan_applications()
        self.assertEqual(self.SoftwareDeploymentDb.return_value.record_application.call_args.kwargs['network'], ())

    def test_host_failure_does_not_block_application_or_next_host(self):
        self.worker._network.collect.return_value.append(Machine('192.0.2.8'))
        self.MachineDb.return_value.upsert.side_effect = [7, 8]
        self.worker._host.ensure_access.side_effect = [subprocess.TimeoutExpired('ssh', 30), True]
        self.worker.scan_inventory()
        self.assertEqual(self.worker._application.collect.call_count, 2)
        self.worker._mariadb.collect.assert_called_once_with('192.0.2.8')

    def test_changed_host_key_records_warning_without_overwriting_host_inventory(self):
        self.worker._network.collect.return_value.append(Machine('192.0.2.8'))
        self.MachineDb.return_value.upsert.side_effect = [7, 8]
        self.worker._host.ensure_access.side_effect = [SSHHostKeyError(255, ['ssh']), True]
        self.worker.scan_inventory()
        inventory = self.MachineDb.return_value
        self.assertEqual([call.args for call in inventory.update_ssh_host_key_warning.call_args_list],
                         [(7, True), (8, False)])
        inventory.update_discovered_hostname.assert_called_once_with(8, 'SALLY.Example.COM')
        self.worker._host.collect.assert_called_once_with('192.0.2.8')
        self.worker._mariadb.collect.assert_called_once_with('192.0.2.8')
        self.assertEqual(self.worker._application.collect.call_count, 2)
        self.assertTrue(any('192.0.2.7: SSH host key changed' in row['message']
                            for row in self.worker.status_messages.snapshot()))

    def test_successful_login_clears_warning_even_if_later_hostname_read_fails(self):
        self.worker._host.collect.side_effect = subprocess.TimeoutExpired('ssh', 30)
        self.worker._collect_host(Machine('192.0.2.7', id=7))
        self.MachineDb.return_value.update_ssh_host_key_warning.assert_called_once_with(7, False)
        self.MachineDb.return_value.update_discovered_hostname.assert_not_called()

    def test_offline_or_unavailable_login_preserves_host_key_warning(self):
        for failure in (subprocess.TimeoutExpired('ssh', 30), ConnectionRefusedError()):
            with self.subTest(failure=failure):
                self.worker._host.ensure_access.side_effect = failure
                self.worker._collect_host(Machine('192.0.2.7', id=7))
        self.worker._host.ensure_access.side_effect = None
        self.worker._host.ensure_access.return_value = False
        self.worker._collect_host(Machine('192.0.2.7', id=7))
        self.MachineDb.return_value.update_ssh_host_key_warning.assert_not_called()

    def test_inconclusive_failed_and_deleted_applications_preserve_inventory(self):
        for outcome in ('not detected', 'read failed', 'unsupported name'):
            self.worker._application.collect.return_value = (outcome, None, None, (), (), None)
            self.worker.scan_applications()
            self.assertIn(outcome, self.worker.status_messages.snapshot()[-1]['message'])
        self.SoftwareDeploymentDb.assert_not_called()
        self.SoftwareSystemDb.return_value.remove_missing_application.assert_not_called()
        self.worker._network.collect.reset_mock()
        self.worker._application.collect.return_value = ('observed', '/opt/prod/mycount', SoftwareSystem(version='1.2.3'), (), (), None)
        self.SoftwareDeploymentDb.return_value.record_application.return_value = False
        self.worker.scan_applications()
        self.assertIn('definition removed', self.worker.status_messages.snapshot()[-1]['message'])
        self.worker._network.collect.assert_not_called()

    def test_single_host_inventory_removes_only_confirmed_missing_installation(self):
        self.worker._application.collect.return_value = ('absent', '/opt/prod/mycount', None, (), (), None)
        remove = self.SoftwareSystemDb.return_value.remove_missing_application
        remove.return_value = []
        self.worker.scan_inventory('192.0.2.7')
        remove.assert_called_once_with(7, 'MyCount', '/opt/prod/mycount')
        self.assertIn('deployment removed', self.worker.status_messages.snapshot()[-1]['message'])
        remove.return_value = None
        self.worker.scan_applications()
        self.assertIn('not detected', self.worker.status_messages.snapshot()[-1]['message'])

    def test_stop_after_read_prevents_write(self):
        def read(*args):
            self.worker._stop_requested.set()
            return ('observed', '/opt/prod/mycount', SoftwareSystem(version='1.2.3'), (), (), None)
        self.worker._application.collect.side_effect = read
        self.worker.scan_applications()
        self.SoftwareDeploymentDb.assert_not_called()
        self.MachineDb.return_value.update_discovered_online.assert_not_called()
        self.worker._network.collect.assert_not_called()

    def test_network_scan_updates_online_for_responders_and_offline_for_missing_hosts_in_scope(self):
        self.MachineDb.return_value.list_machines.return_value += [
            Machine('192.0.2.8', id=8), Machine('192.0.3.7', id=9)]
        self.worker.scan_inventory()
        self.assertEqual(self.MachineDb.return_value.update_discovered_online.call_args_list,
                         [((7, True),), ((8, False),)])

    def test_empty_network_and_single_host_scans_update_only_their_scope(self):
        self.MachineDb.return_value.list_machines.return_value += [
            Machine('192.0.2.8', id=8), Machine('192.0.3.7', id=9)]
        self.worker._network.collect.return_value = []
        for target, expected in ((None, [((7, False),), ((8, False),)]),
                                 ('192.0.2.7', [((7, False),)])):
            with self.subTest(target=target):
                self.MachineDb.return_value.update_discovered_online.reset_mock()
                self.worker.scan_inventory(target)
                self.assertEqual(self.MachineDb.return_value.update_discovered_online.call_args_list, expected)
        self.worker._nmap_os.collect.assert_not_called()

    def test_failed_or_cancelled_discovery_does_not_write_online_observations(self):
        for error in (nmap.PortScannerTimeout('timeout'), nmap.PortScannerError('failed'), OSError('failed')):
            self.worker._network.collect.side_effect = error
            with self.assertRaises(type(error)):
                self.worker.scan_inventory()
        self.worker._network.collect.side_effect = lambda target, **kwargs: self.worker._stop_requested.set()
        self.worker.scan_inventory()
        self.MachineDb.return_value.update_discovered_online.assert_not_called()

    def test_later_inventory_failures_preserve_successful_online_observation(self):
        self.worker._nmap_os.collect.side_effect = nmap.PortScannerTimeout('timeout')
        self.worker._host.ensure_access.side_effect = subprocess.CalledProcessError(255, ['ssh'])
        self.worker._application.collect.return_value = ('read failed', None, None, (), (), None)
        with self.assertRaises(nmap.PortScannerTimeout):
            self.worker.scan_inventory('192.0.2.7')
        self.MachineDb.return_value.update_discovered_online.assert_called_once_with(7, True)

    def test_application_scan_checks_nmap_once_per_host_if_no_application_is_detected(self):
        self.SoftwareSystemDb.return_value.list_applications.return_value.append({'id': 18, 'name': 'Other'})
        self.MachineDb.return_value.list_machines.return_value.append(Machine('192.0.2.8', id=8))
        self.worker._application.collect.return_value = ('not detected', None, None, (), (), None)
        self.worker._network.collect.side_effect = [[Machine('192.0.2.7')], []]
        self.worker.scan_applications()
        self.assertEqual(self.worker._application.collect.call_count, 4)
        self.assertEqual(self.worker._network.collect.call_args_list,
                         [(('192.0.2.7',),), (('192.0.2.8',),)])
        self.assertEqual(self.MachineDb.return_value.update_discovered_online.call_args_list,
                         [((7, True),), ((8, False),)])

    def test_application_detection_on_any_check_skips_nmap(self):
        self.SoftwareSystemDb.return_value.list_applications.return_value += [
            {'id': 18, 'name': 'Other'}, {'id': 19, 'name': 'Missing'}]
        self.worker._application.collect.side_effect = [
            ('read failed', None, None, (), (), None),
            ('observed', '/opt/prod/other', SoftwareSystem(version='1.0'), (), (), None),
            ('not detected', None, None, (), (), None)]
        self.worker.scan_applications()
        self.MachineDb.return_value.update_discovered_online.assert_called_once_with(7, True)
        self.worker._network.collect.assert_not_called()

    def test_application_scan_without_definitions_still_collects_online(self):
        self.SoftwareSystemDb.return_value.list_applications.return_value = []
        self.worker._network.collect.return_value = []
        self.worker.scan_applications()
        self.worker._application.collect.assert_not_called()
        self.worker._network.collect.assert_called_once_with('192.0.2.7')
        self.MachineDb.return_value.update_discovered_online.assert_called_once_with(7, False)

    def test_failed_or_cancelled_application_fallback_preserves_online(self):
        self.worker._application.collect.return_value = ('read failed', None, None, (), (), None)
        self.worker._network.collect.side_effect = nmap.PortScannerTimeout('timeout')
        with self.assertRaises(nmap.PortScannerTimeout):
            self.worker.scan_applications()
        def cancelled(target):
            self.worker._stop_requested.set()
            return []
        self.worker._network.collect.side_effect = cancelled
        self.worker.scan_applications()
        self.MachineDb.return_value.update_discovered_online.assert_not_called()

    def test_fifo_requests_each_prune_even_when_collection_fails(self):
        worker = self.worker
        worker.is_alive = Mock(return_value=True)
        ids = [worker.request_scan('192.0.2.7'), worker.request_scan(applications_only=True),
               worker.request_scan('192.0.2.8')]
        self.assertEqual(ids, [1, 2, 3])
        order = []
        def inventory(target):
            order.append(target)
            if target == '192.0.2.7':
                raise OSError('private details')
            worker._stop_requested.set()
        worker.scan_inventory = inventory
        worker.scan_applications = lambda application: order.append('applications')
        worker.run()
        self.assertEqual(order, ['192.0.2.7', 'applications', '192.0.2.8'])
        self.assertEqual(self.SoftwareSystemDb.return_value.prune_unused.call_count, 3)
        self.assertEqual(worker.scan_status()['completedScanId'], 3)
        self.assertEqual(worker.scan_status(1)['error'], 'Scan failed. Try again.')
        self.assertIsNone(worker.scan_status(2)['error'])
        messages = [entry['message'] for entry in worker.status_messages.snapshot()]
        self.assertIn('Inventory (192.0.2.7): Scan failed. Try again.', messages)

    def test_add_during_active_request_survives_pruning_until_own_scan(self):
        worker = self.worker
        entered, release = Event(), Event()
        self.SoftwareSystemDb.return_value.create_application.return_value = 42
        protected = []
        def prune(ids):
            protected.append(set(ids))
            return [] if ids else [{'name': 'NewApp', 'type': None, 'subtype': None, 'version': None}]
        self.SoftwareSystemDb.return_value.prune_unused.side_effect = prune
        def inventory(target):
            entered.set()
            if not release.wait(3):
                raise AssertionError('Timed out waiting for registration')
        worker.scan_inventory = inventory
        worker.scan_applications = Mock(side_effect=lambda identity: worker._stop_requested.set())
        worker.start()
        try:
            worker.request_scan()
            self.assertTrue(entered.wait(3))
            self.assertEqual(worker.add_application('NewApp'), (42, 2))
            release.set()
            worker.join(3)
            self.assertFalse(worker.is_alive())
        finally:
            release.set()
            worker.stop()
        self.assertEqual(protected, [{42}, set()])
        worker.scan_applications.assert_called_once_with(42)
        self.assertIn('NewApp: pruned — no deployed components.',
                      [entry['message'] for entry in worker.status_messages.snapshot()])

    def test_empty_inventory_still_prunes_and_logs_release_name(self):
        worker = self.worker
        worker._network.collect.return_value = []
        self.SoftwareSystemDb.return_value.prune_unused.return_value = [
            {'name': 'BMGeoIP', 'type': None, 'subtype': None, 'version': '0.4.1'}]
        original = worker.scan_inventory
        def scan(target):
            original(target)
            worker._stop_requested.set()
        worker.scan_inventory = scan
        worker.is_alive = Mock(return_value=True)
        worker.request_scan()
        worker.run()
        self.SoftwareSystemDb.return_value.prune_unused.assert_called_once_with(set())
        worker._host.collect.assert_not_called()
        self.assertIn('BMGeoIP 0.4.1: pruned — no deployed components.',
                      [entry['message'] for entry in worker.status_messages.snapshot()])

    def test_worker_waits_without_a_timer_until_explicit_request(self):
        waiting, scanned = Event(), Event()
        original_wait = self.worker._wake.wait
        def wait(*args):
            self.assertEqual(args, ())
            waiting.set()
            return original_wait(*args)
        self.worker._wake.wait = wait
        self.worker.scan_inventory = Mock(side_effect=lambda target: scanned.set())
        self.worker.start()
        try:
            self.assertTrue(waiting.wait(3))
            self.worker.scan_inventory.assert_not_called()
            self.connect_database.assert_not_called()
            self.worker.request_scan()
            self.assertTrue(scanned.wait(3))
        finally:
            self.worker.stop()
        self.worker.scan_inventory.assert_called_once_with(None)

    def test_registration_failure_rolls_back_without_queued_or_protected_work(self):
        self.worker.is_alive = Mock(return_value=True)
        self.SoftwareSystemDb.return_value.create_application.side_effect = pymysql.OperationalError('failed')
        with self.assertRaises(pymysql.OperationalError):
            self.worker.add_application('NewApp')
        self.assertFalse(self.worker._requests)
        self.assertFalse(self.worker._protected_applications)
        self.connect_database.return_value.close.assert_called_once()
        self.assertIs(self.connect_database.return_value.transaction.return_value.__exit__.call_args.args[0],
                      pymysql.OperationalError)

    def test_unavailable_worker_rejects_registration_and_scan_without_writes(self):
        with self.assertRaises(RuntimeError):
            self.worker.request_scan()
        with self.assertRaises(RuntimeError):
            self.worker.add_application('NewApp')
        self.connect_database.assert_not_called()

    def test_pruning_failure_is_reported_and_next_request_runs(self):
        worker = self.worker
        worker.is_alive = Mock(return_value=True)
        worker.request_scan(applications_only=True)
        worker.request_scan(applications_only=True)
        calls = 0
        def scan(identity):
            nonlocal calls
            calls += 1
            if calls == 2:
                worker._stop_requested.set()
        worker.scan_applications = scan
        self.SoftwareSystemDb.return_value.prune_unused.side_effect = [pymysql.OperationalError('failed'), []]
        worker.run()
        self.assertEqual(calls, 2)
        self.assertIn('Applications: Inventory pruning failed. Try again.',
                      [entry['message'] for entry in worker.status_messages.snapshot()])


class ApplicationDeploymentTests(TestCase):
    def test_deleted_definition_is_not_recreated_by_stale_observation(self):
        db = Mock()
        db.query.return_value = []
        self.assertFalse(SoftwareDeploymentDb(db).record_application(7, 17, '/opt/prod/mycount', '1.2.3'))
        db.execute.assert_not_called()
        db.insert.assert_not_called()
