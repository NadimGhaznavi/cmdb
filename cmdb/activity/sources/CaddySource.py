"""Collect installed Caddy and its systemd source paths, even when the server is stopped."""

import re
import shlex
import subprocess
from pathlib import PurePosixPath
from threading import Event

from cmdb.constants.DCMDB import DCMDB
from cmdb.interface.SSH import SSH


class CaddySource:
    def __init__(self, stop_requested: Event) -> None:
        self._stop_requested = stop_requested
        self._ssh = SSH()

    def collect(self, address: str) -> dict | None:
        if self._stop_requested.is_set():
            return None
        try:
            result = self._ssh.run(
                address, 'set -eu; binary=$(command -v caddy); '
                'printf \'%s\\n\' "$binary"; "$binary" version',
                timeout=DCMDB.SSH_COMMAND_TIMEOUT_SECONDS,
                connect_timeout=DCMDB.SSH_CONNECT_TIMEOUT_SECONDS)
        except (OSError, subprocess.SubprocessError):
            return None
        if self._stop_requested.is_set():
            return None
        lines = result.stdout.splitlines()
        if len(lines) != 2:
            return None
        pathname, release = lines
        if (not pathname.startswith('/')
                or any(ord(character) < 32 or ord(character) == 127 for character in pathname)):
            return None
        fields = release.split()
        if not fields:
            return None
        version = fields[0].removeprefix('v')
        if len(version) > 255 or re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.-]+)*', version) is None:
            return None
        observation = {'version': version, 'pathname': pathname}
        paths = self._systemd_paths(address)
        if self._stop_requested.is_set():
            return None
        if paths:
            observation['systemd_paths'] = paths
        return observation

    def _systemd_paths(self, address: str) -> tuple[str, ...] | None:
        """Read the unit's source paths without requiring a running Caddy service."""
        try:
            result = self._ssh.run(
                address, 'systemctl show --property=FragmentPath --property=DropInPaths -- caddy.service',
                timeout=DCMDB.SSH_COMMAND_TIMEOUT_SECONDS,
                connect_timeout=DCMDB.SSH_CONNECT_TIMEOUT_SECONDS)
        except (OSError, subprocess.SubprocessError):
            return None
        properties = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
        fragment = properties.get('FragmentPath', '')
        if not fragment:
            return None
        try:
            paths = tuple(dict.fromkeys((fragment, *shlex.split(properties.get('DropInPaths', '')))))
        except ValueError:
            return None
        if any(not path.startswith('/') or path == '/' or '..' in PurePosixPath(path).parts
               or len(path) > 4096 or any(ord(c) < 32 or ord(c) == 127 for c in path) for path in paths):
            return None
        return paths
