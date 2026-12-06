"""Read-only Caddy discovery through the existing host command interface."""

import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import Mock

from cmdb.activity.sources.CaddySource import CaddySource
from cmdb.constants.DCMDB import DCMDB


class CaddySourceTests(TestCase):
    def setUp(self):
        self.stop_requested = Event()
        self.source = CaddySource(self.stop_requested)
        self.source._ssh = Mock()

    def output(self, stdout):
        self.source._ssh.run.return_value = subprocess.CompletedProcess(['ssh'], 0, stdout, '')

    def test_release_and_binary_path_are_collected_with_bounded_host_command(self):
        for release in ('v2.10.2 h1:checksum', '2.10.2', 'v2.11.0-beta.1+custom h1:checksum'):
            with self.subTest(release=release):
                self.output('/usr/local/bin/caddy\n' + release + '\n')
                self.assertEqual(self.source.collect('192.0.2.7'), {
                    'version': release.split()[0].removeprefix('v'), 'pathname': '/usr/local/bin/caddy'})
                args, kwargs = self.source._ssh.run.call_args
                self.assertEqual(args[0], '192.0.2.7')
                self.assertEqual(kwargs, {'timeout': DCMDB.SSH_COMMAND_TIMEOUT_SECONDS,
                                          'connect_timeout': DCMDB.SSH_CONNECT_TIMEOUT_SECONDS})

    def test_installed_executable_is_detected_without_a_service_or_open_listener(self):
        with TemporaryDirectory(prefix='cmdb caddy ') as directory:
            binary = Path(directory) / 'caddy'
            binary.write_text('#!/bin/sh\n[ "$#" -eq 1 ] && [ "$1" = version ] || exit 1\n'
                              'printf \'%s\\n\' \'v2.10.2 h1:checksum\'\n')
            binary.chmod(0o755)
            def run(address, command, **options):
                return subprocess.run(['/bin/sh', '-c', command], check=True, capture_output=True,
                                      text=True, timeout=options['timeout'], env={**os.environ, 'PATH': directory})
            self.source._ssh.run.side_effect = run
            self.assertEqual(self.source.collect('192.0.2.7'), {
                'version': '2.10.2', 'pathname': str(binary)})

    def test_missing_incomplete_or_invalid_observations_are_not_recorded(self):
        for stdout in ('', '/usr/bin/caddy\n', '/usr/bin/caddy\n\n',
                       '/usr/bin/caddy\nunknown\n', '/usr/bin/caddy\n(devel)\n',
                       'caddy\nv2.10.2\n', '/usr/bin/caddy\nv2.10.2\nextra\n',
                       '/usr/bin/ca\0ddy\nv2.10.2\n', '/usr/bin/caddy\nv' + '1' * 256 + '.2.3\n'):
            with self.subTest(stdout=stdout):
                self.output(stdout)
                self.assertIsNone(self.source.collect('192.0.2.7'))

    def test_absent_binary_access_failure_and_timeout_leave_no_observation(self):
        for error in (subprocess.CalledProcessError(127, ['caddy']),
                      subprocess.TimeoutExpired('ssh', 30), PermissionError('denied')):
            with self.subTest(error=error):
                self.source._ssh.run.side_effect = error
                self.assertIsNone(self.source.collect('192.0.2.7'))

    def test_systemd_unit_and_dropins_are_collected_without_reading_contents(self):
        self.source._ssh.run.side_effect = [
            subprocess.CompletedProcess([], 0, '/usr/bin/caddy\nv2.10.2\n', ''),
            subprocess.CompletedProcess([], 0,
                'DropInPaths=/etc/systemd/system/caddy.service.d/override.conf\n'
                'FragmentPath=/usr/lib/systemd/system/caddy.service\n', '')]
        self.assertEqual(self.source.collect('192.0.2.7')['systemd_paths'], (
            '/usr/lib/systemd/system/caddy.service', '/etc/systemd/system/caddy.service.d/override.conf'))
        self.assertIn('systemctl show', self.source._ssh.run.call_args.args[1])

    def test_systemd_failure_or_invalid_paths_preserve_the_binary_observation(self):
        for result in (subprocess.TimeoutExpired('systemctl', 30),
                       subprocess.CompletedProcess([], 0, 'FragmentPath=\nDropInPaths=\n', ''),
                       subprocess.CompletedProcess([], 0, 'FragmentPath=relative\n', ''),
                       subprocess.CompletedProcess([], 0, 'FragmentPath=/../etc/caddy.service\n', '')):
            self.source._ssh.run.side_effect = [
                subprocess.CompletedProcess([], 0, '/usr/bin/caddy\nv2.10.2\n', ''), result]
            self.assertEqual(self.source.collect('192.0.2.7'), {'version': '2.10.2', 'pathname': '/usr/bin/caddy'})

    def test_cancellation_before_or_during_collection_discards_observation(self):
        self.stop_requested.set()
        self.assertIsNone(self.source.collect('192.0.2.7'))
        self.source._ssh.run.assert_not_called()
        self.stop_requested.clear()
        def run(*args, **kwargs):
            self.stop_requested.set()
            return subprocess.CompletedProcess(['ssh'], 0, '/usr/bin/caddy\nv2.10.2\n', '')
        self.source._ssh.run.side_effect = run
        self.assertIsNone(self.source.collect('192.0.2.7'))
