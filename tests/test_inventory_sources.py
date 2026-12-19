"""Source boundaries: collect observations without database writes or code execution."""

import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

import nmap

from cmdb.activity.sources.ApplicationSource import (
    ApplicationSource, application_databases, application_components, application_metadata,
    application_network, application_assignments,
)
from cmdb.activity.sources.HostSource import HostSource
from cmdb.activity.sources.MariaDBSource import MariaDBSource
from cmdb.activity.sources.NetworkSource import NetworkSource
from cmdb.activity.sources.NmapOSSource import NmapOSSource
from cmdb.constants.DCMDB import DCMDB
from cmdb.interface.SSH import SSHHostKeyError
from cmdb.entity.SoftwareSystem import SoftwareSystem
from cmdb.entity.TaggedValue import TaggedValue


def result(stdout=''):
    return subprocess.CompletedProcess(['ssh'], 0, stdout, '')


def denied():
    return subprocess.CalledProcessError(255, ['ssh'], stderr='Permission denied (publickey).')


class ApplicationSourceTests(TestCase):
    def test_metadata_is_literal_optional_and_never_executed(self):
        source = ('raise RuntimeError("never run")\n'
                  'class App:\n'
                  '    VERSION: Final[str] = "1.2.3"\n'
                  '    CMDB_TYPE = " application "\n'
                  '    CMDB_SUBTYPE = "inventory"\n'
                  '    CMDB_SUPPLIER = "Example Supplier"\n'
                  '    CMDB_CODENAME = "Orion"\n')
        self.assertEqual(application_metadata(application_assignments(source)), SoftwareSystem(
            version='1.2.3', type='application', subtype='inventory', supplier='Example Supplier',
            taggedValue=[TaggedValue(tag='VERSION_CODENAME', value='Orion')]))
        for value in ('get_type()', '3', 'None', '""', '"a\\nb"', repr('x' * 256)):
            with self.subTest(value=value):
                self.assertEqual(application_metadata(application_assignments('VERSION = "1.0"\nCMDB_TYPE = ' + value)),
                                 SoftwareSystem(version='1.0'))
        self.assertIsNone(application_metadata(application_assignments('CMDB_TYPE = "application"')))
        self.assertEqual(application_metadata(application_assignments('VERSION = "1.0"\ndef f():\n    CMDB_TYPE = "ignored"')),
                         SoftwareSystem(version='1.0'))

    def test_components_are_literal_validated_and_deduplicated(self):
        source = ('raise RuntimeError("never run")\nclass App:\n'
                  '    CMDB_COMPONENTS: tuple = ((" Marketing Screenshots ", "pages/marketing"), '
                  '("Uploads", "/srv/uploads"), ("Marketing Screenshots", "pages/marketing"))')
        self.assertEqual(application_components(application_assignments(source)),
                         (("Marketing Screenshots", "pages/marketing"), ("Uploads", "/srv/uploads")))
        for declaration in ('get_components()', '"path"', 'None', '(("name",),)',
                            '((3, "path"),)', '(("", "path"),)', '(("name", "../escape"),)',
                            '(("name", "a/../escape"),)', '(("name", "."),)', '(("name", "./"),)',
                            repr((("x" * 256, "path"),)), repr((("name", "a\nb"),))):
            with self.subTest(declaration=declaration):
                self.assertEqual(application_components(application_assignments('CMDB_COMPONENTS = ' + declaration)), ())
        self.assertEqual(application_components(application_assignments('def f():\n    CMDB_COMPONENTS = (("name", "path"),)')), ())
        self.assertEqual(application_components(application_assignments('broken syntax!')), ())
        self.assertEqual(application_components(application_assignments('CMDB_COMPONENTS = [("good", "path"), ("bad", 3)]')),
                         (("good", "path"),))

    def test_databases_are_literal_validated_and_case_preserving(self):
        source = ('raise RuntimeError("never run")\nclass App:\n'
                  '    CMDB_DATABASES: tuple = (("MyCount", "mycount"), '
                  '("MyCount", "mycount"), ("Other", "MyCount"))')
        self.assertEqual(application_databases(application_assignments(source)), (("MyCount", "mycount"), ("Other", "MyCount")))
        for declaration in ('get_databases()', 'None', '"mycount"', '(("name",),)',
                            '(("", "db"),)', '((3, "db"),)', '(("name", "a\\nb"),)',
                            repr((("name", "x" * 65),))):
            with self.subTest(declaration=declaration):
                self.assertEqual(application_databases(application_assignments('CMDB_DATABASES = ' + declaration)), ())
        self.assertEqual(application_databases(application_assignments('def f():\n    CMDB_DATABASES = (("x", "db"),)')), ())
        source = ApplicationSource()
        source._ssh = Mock()
        source._ssh.run.return_value = result('VERSION = "1.0"\nCMDB_DATABASES = (("MyCount", "mycount"),)')
        self.assertEqual(source.collect('192.0.2.7', 'MyCount')[4], (("MyCount", "mycount"),))

    def test_network_is_literal_and_preserves_bind_addresses_and_integer_ports(self):
        listeners = (("http", "0.0.0.0", 18080), ("backend", "127.0.0.1", 18081))
        for assignment in ('CMDB_NETWORK = ', 'class App:\n    CMDB_NETWORK: tuple = '):
            source = 'raise RuntimeError("never run")\n' + assignment + repr(listeners)
            self.assertEqual(application_network(application_assignments(source)), listeners)
        self.assertEqual(application_network(application_assignments('CMDB_NETWORK = [[" http ", "192.0.2.7", 65535]]')),
                         (("http", "192.0.2.7", 65535),))
        self.assertEqual(application_network(application_assignments('CMDB_NETWORK = (("x", "127.0.0.1", 1),)')),
                         (("x", "127.0.0.1", 1),))
        source = ApplicationSource()
        source._ssh = Mock()
        source._ssh.run.return_value = result('VERSION = "1.0"\nCMDB_NETWORK = ' + repr(listeners))
        self.assertEqual(source.collect('192.0.2.7', 'MyCount')[-1], listeners)
        source._ssh.run.return_value = result('CMDB_NETWORK = ' + repr(listeners))
        self.assertIsNone(source.collect('192.0.2.7', 'MyCount')[-1])

    def test_network_rejects_incomplete_invalid_or_ambiguous_listener_sets(self):
        for entry in (("http", "0.0.0.0"), (3, "0.0.0.0", 80), ("", "0.0.0.0", 80),
                      ("x\ny", "0.0.0.0", 80), ("x" * 243, "0.0.0.0", 80),
                      ("http", "localhost", 80), ("http", "::1", 80), ("http", 0, 80),
                      ("http", "999.0.0.1", 80), ("http", "127.0.0.1 ", 80),
                      ("http", "0.0.0.0", True), ("http", "0.0.0.0", "80"),
                      ("http", "0.0.0.0", 80.0), ("http", "0.0.0.0", 0),
                      ("http", "0.0.0.0", 65536)):
            with self.subTest(entry=entry):
                declaration = (("good", "0.0.0.0", 80), entry)
                self.assertIsNone(application_network(application_assignments('CMDB_NETWORK = ' + repr(declaration))))
        for declaration in ('None', 'get_network()', '"http"',
                            '(("http", "0.0.0.0", PORT),)',
                            '(("http", "0.0.0.0", 80), (" http ", "127.0.0.1", 81))'):
            with self.subTest(declaration=declaration):
                self.assertIsNone(application_network(application_assignments('CMDB_NETWORK = ' + declaration)))

    def test_network_distinguishes_empty_from_missing_or_unreadable_declarations(self):
        for source in ('', 'broken syntax!', 'def f():\n    CMDB_NETWORK = ()'):
            self.assertIsNone(application_network(application_assignments(source)))
        for declaration in ('()', '[]'):
            self.assertEqual(application_network(application_assignments('CMDB_NETWORK = ' + declaration)), ())

    def test_literal_versions_are_parsed_without_execution(self):
        for source in ('VERSION = "1.2.3"', 'class App:\n    VERSION: Final[str] = "1.2.3"',
                       'raise RuntimeError("never run")\nVERSION = "1.2.3"'):
            self.assertEqual(application_metadata(application_assignments(source)).version, '1.2.3')
        for source in ('', 'broken syntax!', 'VERSION = get_version()', 'VERSION = 3',
                       'VERSION = ""', 'VERSION = "a\\nb"', 'def f():\n    VERSION = "1.0"'):
            self.assertIsNone(application_metadata(application_assignments(source)))

    def test_directory_and_prefixed_constants_are_required(self):
        source = ApplicationSource()
        source._ssh = Mock()
        source._ssh.run.side_effect = lambda address, command, **kwargs: subprocess.run(
            ['/bin/sh', '-c', command], capture_output=True, text=True, check=True, timeout=5)
        with TemporaryDirectory() as root, patch.object(DCMDB, 'BASE_INSTALL_DIR', root):
            directory = Path(root) / 'mycount'
            self.assertEqual(source.collect('192.0.2.7', 'MyCount'),
                             ('absent', str(directory), None, (), (), None))
            directory.symlink_to(Path(root) / 'missing')
            self.assertEqual(source.collect('192.0.2.7', 'MyCount')[0], 'not detected')
            directory.unlink()
            constants = Path(root) / 'mycount/mycount/constants/DMyCount.py'
            constants.parent.mkdir(parents=True)
            (constants.parent / 'MyCount.py').write_text('VERSION = "wrong file"')
            self.assertEqual(source.collect('192.0.2.7', 'MyCount')[0], 'not detected')
            constants.write_text('VERSION = get_version()')
            self.assertEqual(source.collect('192.0.2.7', 'MyCount')[0], 'not detected')
            constants.write_bytes(b'\xff')
            self.assertEqual(source.collect('192.0.2.7', 'MyCount')[0], 'read failed')
            constants.write_text('class App:\n    VERSION = "1.2.3"\n    CMDB_COMPONENTS = (("Screenshots", "pages/marketing"),)')
            self.assertEqual(source.collect('192.0.2.7', 'MyCount'),
                             ('observed', str(Path(root) / 'mycount'), SoftwareSystem(version='1.2.3'), (('Screenshots', 'pages/marketing'),), (), None))
        with patch.object(DCMDB, 'BASE_INSTALL_DIR', root):
            self.assertEqual(source.collect('192.0.2.7', 'MyCount')[0], 'read failed')

    def test_cmdb_convention_and_failed_read(self):
        source = ApplicationSource()
        source._ssh = Mock()
        source._ssh.run.return_value = result(Path('cmdb/constants/DCMDB.py').read_text())
        outcome, pathname, system, components, databases, network = source.collect('192.0.2.7', 'CMDB')
        self.assertEqual((outcome, pathname), ('observed', '/opt/prod/cmdb'))
        self.assertEqual(system.version, DCMDB.VERSION)
        self.assertEqual(system.type, DCMDB.CMDB_TYPE)
        self.assertEqual(system.subtype, DCMDB.CMDB_SUBTYPE)
        self.assertEqual(system.supplier, DCMDB.CMDB_SUPPLIER)
        self.assertEqual(system.taggedValue,
                         [TaggedValue(tag='VERSION_CODENAME', value=DCMDB.CMDB_CODENAME)])
        self.assertEqual(network, DCMDB.CMDB_NETWORK)
        self.assertIn('/opt/prod/cmdb/cmdb/constants/DCMDB.py', source._ssh.run.call_args.args[1])
        source._ssh.run.side_effect = subprocess.TimeoutExpired('ssh', 30)
        self.assertEqual(source.collect('192.0.2.7', 'CMDB')[0], 'read failed')

    def test_unsafe_names_run_no_commands(self):
        source = ApplicationSource()
        source._ssh = Mock()
        for name in ('../escape', 'My Count'):
            self.assertEqual(source.collect('192.0.2.7', name), ('unsupported name', None, None, (), (), None))
        source._ssh.run.assert_not_called()


class HostSourceTests(TestCase):
    def setUp(self):
        self.stop = Event()
        self.source = HostSource(self.stop)
        self.source._ssh = Mock()
        self.source._ssh.is_local.return_value = False
        self.remote = self.source._ssh.run
        self.port = patch('cmdb.activity.sources.HostSource.socket.create_connection').start()
        self.addCleanup(patch.stopall)
    def test_existing_agent_access_allows_collection_without_provisioning(self):
        self.remote.side_effect = [result(), result('worker'), result('[]'), result('')]
        self.assertTrue(self.source.ensure_access('192.0.2.7'))
        observation = self.source.collect('192.0.2.7')
        self.assertEqual(observation['hostname'], 'worker')
        calls = self.remote.call_args_list
        self.assertEqual(calls[0].args[1], 'true')
        self.assertTrue(all('user' not in call.kwargs for call in calls))

    def test_denied_login_never_falls_back_to_root(self):
        self.remote.side_effect = denied()
        self.assertFalse(self.source.ensure_access('192.0.2.7'))
        self.remote.assert_called_once()
        self.assertNotIn('user', self.remote.call_args.kwargs)

    def test_local_access_skips_port_and_never_provisions(self):
        self.source._ssh.is_local.return_value = True
        self.remote.side_effect = denied()
        self.assertFalse(self.source.ensure_access('192.0.2.7'))
        self.port.assert_not_called()
        self.remote.assert_called_once()

    def test_changed_key_and_closed_port_do_not_provision(self):
        self.remote.side_effect = SSHHostKeyError(
            255, ['ssh'], stderr='REMOTE HOST IDENTIFICATION HAS CHANGED')
        with self.assertRaises(SSHHostKeyError):
            self.source.ensure_access('192.0.2.7')
        self.remote.assert_called_once()
        self.remote.reset_mock()
        self.port.side_effect = ConnectionRefusedError()
        with self.assertRaises(ConnectionRefusedError):
            self.source.ensure_access('192.0.2.7')
        self.remote.assert_not_called()

    def test_mac_matches_scanned_interface_and_host_os_is_parsed(self):
        interfaces = [{'link_type': 'ether', 'address': 'aa:bb:cc:dd:ee:01',
                       'addr_info': [{'local': '10.0.0.1'}]},
                      {'link_type': 'ether', 'address': 'aa:bb:cc:dd:ee:02',
                       'addr_info': [{'local': '192.0.2.7'}]}]
        self.remote.side_effect = [result('worker'), result(json.dumps(interfaces)),
                                   result('ID=debian\nVERSION_ID=13')]
        observation = self.source.collect('192.0.2.7')
        self.assertEqual(observation['mac_address'], 'AA:BB:CC:DD:EE:02')
        self.assertEqual(observation['system'].version, '13')

    def test_optional_read_failures_preserve_valid_hostname(self):
        self.remote.side_effect = [result('worker'), subprocess.CalledProcessError(127, ['ip']),
                                   subprocess.TimeoutExpired('cat', 30)]
        self.assertEqual(self.source.collect('192.0.2.7'),
                         {'hostname': 'worker', 'mac_address': None, 'system': None})

    def test_fedora_release_is_collected_without_debian_commands(self):
        self.remote.side_effect = [result('worker.example.org'), result('[]'), result(
            'NAME="Fedora Linux"\nVERSION="45 (Server Edition)"\nID=fedora\n'
            'VERSION_ID=45\nVERSION_CODENAME=""\nVARIANT_ID=server\n')]
        observation = self.source.collect('192.0.2.7')
        self.assertEqual(observation['hostname'], 'worker.example.org')
        self.assertEqual(observation['system'], SoftwareSystem(type='linux', subtype='fedora', version='45'))

    def test_invalid_hostname_stops_collection(self):
        for value in ('', 'banner\nhost', 'x' * 256):
            self.remote.reset_mock()
            self.remote.side_effect = [result(value)]
            self.assertIsNone(self.source.collect('192.0.2.7'))
            self.remote.assert_called_once()

    def test_shutdown_stops_commands(self):
        self.stop.set()
        with self.assertRaises(InterruptedError):
            self.source.collect('192.0.2.7')
        self.remote.assert_not_called()


class NmapSourceTests(TestCase):
    @patch('cmdb.activity.sources.NetworkSource.Nmap')
    def test_ip_discovery_finds_host_missed_by_arp(self, scanner):
        scanner.return_value.scan.side_effect = [
            {'nmap': {'scaninfo': {}}, 'scan': {
                '192.0.2.7': {'status': {'state': 'down', 'reason': 'no-response'}}}},
            {'nmap': {'scaninfo': {}}, 'scan': {
                '192.0.2.7': {'status': {'state': 'up', 'reason': 'reset'}}}}]
        machines = NetworkSource().collect('192.0.2.7')
        self.assertEqual([machine.ipAddress for machine in machines], ['192.0.2.7'])
        self.assertEqual([call.kwargs['arguments'] for call in scanner.return_value.scan.call_args_list],
                         ['-sn -n', '-sn -n --send-ip'])

    @patch('cmdb.activity.sources.NetworkSource.Nmap')
    def test_discovery_keeps_arp_only_hosts_and_their_macs(self, scanner):
        scanner.return_value.scan.side_effect = [
            {'nmap': {'scaninfo': {}}, 'scan': {
                '192.0.2.7': {'status': {'state': 'up'}, 'addresses': {'mac': 'AA:BB:CC:DD:EE:FF'}}}},
            {'nmap': {'scaninfo': {}}, 'scan': {
                '192.0.2.8': {'status': {'state': 'up'}},
                '192.0.2.9': {'status': {'state': 'down'}}}}]
        machines = NetworkSource().collect('192.0.2.0/24', known_addresses=(
            '192.0.2.7', '192.0.2.8', '192.0.2.9', '192.0.3.7'))
        self.assertEqual([machine.ipAddress for machine in machines], ['192.0.2.7', '192.0.2.8'])
        self.assertEqual(machines[0].macAddress, 'AA:BB:CC:DD:EE:FF')
        self.assertEqual(scanner.return_value.scan.call_args.args, ('192.0.2.8 192.0.2.9',))
        self.assertEqual(scanner.return_value.scan.call_args.kwargs['arguments'], '-sn -n --send-ip')

    @patch('cmdb.activity.sources.NetworkSource.Nmap')
    def test_subnet_without_missing_known_hosts_never_ip_probes_unused_addresses(self, scanner):
        scanner.return_value.scan.return_value = {'nmap': {'scaninfo': {}}, 'scan': {}}
        self.assertEqual(NetworkSource().collect('192.0.2.0/24', known_addresses=('192.0.3.7',)), [])
        scanner.return_value.scan.assert_called_once()

    @patch('cmdb.activity.sources.NetworkSource.Nmap')
    def test_responding_single_host_does_not_need_fallback(self, scanner):
        scanner.return_value.scan.return_value = {'nmap': {'scaninfo': {}}, 'scan': {
            '192.0.2.7': {'status': {'state': 'up'}}}}
        self.assertEqual(len(NetworkSource().collect('192.0.2.7')), 1)
        scanner.return_value.scan.assert_called_once()

    @patch('cmdb.activity.sources.NetworkSource.monotonic', side_effect=[100, 100, 104])
    @patch('cmdb.activity.sources.NetworkSource.Nmap')
    def test_discovery_passes_share_one_timeout_budget(self, scanner, clock):
        scanner.return_value.scan.return_value = {'nmap': {'scaninfo': {}}, 'scan': {}}
        self.assertEqual(NetworkSource().collect('192.0.2.7'), [])
        self.assertEqual([call.kwargs['timeout'] for call in scanner.return_value.scan.call_args_list],
                         [DCMDB.SCAN_TIMEOUT_SECONDS, DCMDB.SCAN_TIMEOUT_SECONDS - 4])

    @patch('cmdb.activity.sources.NetworkSource.monotonic', side_effect=[100, 100, 131])
    @patch('cmdb.activity.sources.NetworkSource.Nmap')
    def test_exhausted_budget_never_starts_an_unlimited_fallback(self, scanner, clock):
        scanner.return_value.scan.return_value = {'nmap': {'scaninfo': {}}, 'scan': {}}
        with self.assertRaises(nmap.PortScannerTimeout):
            NetworkSource().collect('192.0.2.7')
        scanner.return_value.scan.assert_called_once()

    @patch('cmdb.activity.sources.NetworkSource.Nmap')
    def test_failed_fallback_does_not_return_a_partial_discovery(self, scanner):
        first = {'nmap': {'scaninfo': {}}, 'scan': {'192.0.2.7': {'status': {'state': 'up'}}}}
        for failure in (nmap.PortScannerTimeout('timeout'), OSError('failed'),
                        {'nmap': {'scaninfo': {'error': ['failed']}}, 'scan': {}}):
            with self.subTest(failure=failure):
                scanner.return_value.scan.side_effect = [first, failure]
                with self.assertRaises((nmap.PortScannerError, nmap.PortScannerTimeout, OSError)):
                    NetworkSource().collect('192.0.2.0/24', known_addresses=('192.0.2.8',))

    @patch('cmdb.activity.sources.NetworkSource.Nmap')
    def test_discovery_ignores_dns_and_down_hosts(self, scanner):
        scanner.return_value.scan.return_value = {'nmap': {'scaninfo': {}}, 'scan': {
            '192.0.2.7': {'status': {'state': 'up'}, 'addresses': {'mac': 'AA:BB:CC:DD:EE:FF'},
                          'hostnames': [{'name': 'ignore'}]},
            '192.0.2.8': {'status': {'state': 'down'}}}}
        machines = NetworkSource().collect('192.0.2.0/24')
        self.assertEqual(len(machines), 1)
        self.assertIsNone(machines[0].hostName)
        self.assertEqual(machines[0].macAddress, 'AA:BB:CC:DD:EE:FF')
        self.assertEqual(scanner.return_value.scan.call_args_list[0].kwargs['arguments'], '-sn -n')
        scanner.return_value.scan.return_value['nmap']['scaninfo']['error'] = ['failed']
        with self.assertRaises(nmap.PortScannerError):
            NetworkSource().collect('192.0.2.0/24')

    @patch('cmdb.activity.sources.NmapOSSource.Nmap')
    def test_os_scope_and_exact_classification(self, scanner):
        host = {'status': {'state': 'up'}, 'osmatch': [{'accuracy': '100', 'osclass': [
            {'accuracy': '100', 'osfamily': 'Linux', 'vendor': 'Linux', 'osgen': '6.X'}]}]}
        scanner.return_value.scan.return_value = {'nmap': {'scaninfo': {}}, 'scan': {
            '192.0.2.7': host, '192.0.2.8': host}}
        observations = NmapOSSource().collect(['192.0.2.7'])
        self.assertEqual(len(observations), 1)
        self.assertEqual(observations[0][0], '192.0.2.7')
        self.assertEqual(observations[0][1].version, '6.X')
        self.assertIn('--send-ip', scanner.return_value.scan.call_args.kwargs['arguments'])
        scanner.reset_mock()
        self.assertEqual(NmapOSSource().collect([]), [])
        scanner.assert_not_called()

    @patch('cmdb.activity.sources.MariaDBSource.SSHDb')
    def test_mariadb_returns_complete_observation(self, database):
        observation = {'version': '11.8-MariaDB', 'pathname': '/var/lib/mysql/', 'databases': ['cmdb']}
        database.return_value.inventory.return_value = observation
        self.assertEqual(MariaDBSource(Event()).collect('192.0.2.7'), observation)
        database.return_value.inventory.assert_called_once_with('192.0.2.7')
