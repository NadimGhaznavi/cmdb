"""Read installed application metadata without executing its constants."""

import ast
from ipaddress import IPv4Address
from pathlib import PurePosixPath
import re
import shlex
import subprocess

from cmdb.constants.DCMDB import DCMDB
from cmdb.entity.SoftwareSystem import SoftwareSystem
from cmdb.entity.TaggedValue import TaggedValue
from cmdb.interface.SSH import SSH


def application_assignments(source: str) -> dict:
    """Parse module and class assignments once without executing application code."""
    try:
        module = ast.parse(source)
    except (SyntaxError, ValueError):
        return {}
    statements = list(module.body)
    assignments = {}
    for statement in statements:
        if isinstance(statement, ast.ClassDef):
            statements.extend(statement.body)
        if isinstance(statement, ast.Assign):
            targets, value = statement.targets, statement.value
        elif isinstance(statement, ast.AnnAssign):
            targets, value = [statement.target], statement.value
        else:
            continue
        for target in targets:
            if isinstance(target, ast.Name):
                assignments.setdefault(target.id, []).append(value)
    return assignments


def application_metadata(assignments: dict) -> SoftwareSystem | None:
    """Read optional CMDB fields and a required literal VERSION."""
    fields = {}
    names = {'VERSION': 'version', 'CMDB_TYPE': 'type', 'CMDB_SUBTYPE': 'subtype',
             'CMDB_SUPPLIER': 'supplier', 'CMDB_CODENAME': 'codename'}
    for name, field in names.items():
        for value in assignments.get(name, ()):
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                literal = value.value.strip()
                if literal and len(literal) <= 255 and not any(
                        ord(character) < 32 or ord(character) == 127 for character in literal):
                    fields.setdefault(field, literal)
    if 'version' not in fields:
        return None
    codename = fields.pop('codename', None)
    system = SoftwareSystem(**fields)
    if codename is not None:
        system.taggedValue.append(TaggedValue(tag='VERSION_CODENAME', value=codename))
    return system


def application_pairs(assignments: dict, field: str, limit: int) -> tuple[tuple[str, str], ...]:
    """Read validated literal name/value pairs without executing code."""
    components = []
    for value in assignments.get(field, ()):
        try:
            declarations = ast.literal_eval(value)
        except (ValueError, TypeError, SyntaxError, RecursionError):
            continue
        if not isinstance(declarations, (tuple, list)):
            continue
        for entry in declarations:
            if not isinstance(entry, (tuple, list)) or len(entry) != 2:
                continue
            if not all(isinstance(item, str) and item.strip() and not any(
                    ord(character) < 32 or ord(character) == 127 for character in item) for item in entry):
                continue
            name, path = (item.strip() for item in entry)
            if len(name) > 255 or len(path) > limit:
                continue
            component = (name, path)
            if component not in components:
                components.append(component)
    return tuple(components)


def application_components(assignments: dict) -> tuple[tuple[str, str], ...]:
    """Read filesystem components whose paths stay beneath the application root."""
    return tuple(dict.fromkeys((name, str(PurePosixPath(path)))
                 for name, path in application_pairs(assignments, 'CMDB_COMPONENTS', 4096)
                 if '..' not in PurePosixPath(path).parts and str(PurePosixPath(path)) != '.'))


def application_databases(assignments: dict) -> tuple[tuple[str, str], ...]:
    """Read application labels and exact MariaDB catalog names."""
    return application_pairs(assignments, 'CMDB_DATABASES', 64)


def application_network(assignments: dict) -> tuple[tuple[str, str, int], ...] | None:
    """Read a complete literal listener declaration; None means unknown or invalid."""
    for value in assignments.get('CMDB_NETWORK', ()):
        try:
            declarations = ast.literal_eval(value)
        except (ValueError, TypeError, SyntaxError, RecursionError):
            return None
        if not isinstance(declarations, (tuple, list)):
            return None
        listeners = []
        uses = set()
        for entry in declarations:
            if not isinstance(entry, (tuple, list)) or len(entry) != 3:
                return None
            use, interface, port = entry
            if (not isinstance(use, str) or not use.strip() or len(use.strip()) > 242
                    or any(ord(character) < 32 or ord(character) == 127 for character in use)
                    or not isinstance(interface, str) or type(port) is not int or not 1 <= port <= 65535):
                return None
            try:
                IPv4Address(interface)
            except ValueError:
                return None
            use = use.strip()
            if use in uses:
                return None
            uses.add(use)
            listeners.append((use, interface, port))
        return tuple(listeners)
    return None


class ApplicationSource:
    def __init__(self) -> None:
        self._ssh = SSH()

    def collect(self, address: str, name: str) -> tuple[
            str, str | None, SoftwareSystem | None, tuple[tuple[str, str], ...],
            tuple[tuple[str, str], ...], tuple[tuple[str, str, int], ...] | None]:
        """Return outcome, path, metadata, components, databases and listener defaults."""
        if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', name) is None:
            return 'unsupported name', None, None, (), (), None
        pathname = str(PurePosixPath(DCMDB.BASE_INSTALL_DIR) / name.lower())
        constants = str(PurePosixPath(pathname) / name.lower() / 'constants' / ('D' + name + '.py'))
        # A failed file test alone cannot distinguish absence from denied access.
        # Confirm absence by listing the parent, including dangling symlink entries.
        base = shlex.quote(DCMDB.BASE_INSTALL_DIR)
        command = (
            f'if [ -d {shlex.quote(pathname)} ]; then '
            f'  if [ -f {shlex.quote(constants)} ]; then cat -- {shlex.quote(constants)}; fi; '
            f'else '
            f'  [ -d {base} ] && [ -x {base} ] || exit 1; '
            f'  entry=$(find -H {base} -maxdepth 1 -mindepth 1 -name {name.lower()} -print) || exit 1; '
            '  if [ -z "$entry" ]; then echo CMDB_INSTALL_ABSENT >&2; fi; '
            'fi')
        try:
            result = self._ssh.run(address, command, timeout=DCMDB.SSH_COMMAND_TIMEOUT_SECONDS,
                                   connect_timeout=DCMDB.SSH_CONNECT_TIMEOUT_SECONDS)
        except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
            return 'read failed', pathname, None, (), (), None
        if not result.stdout and result.stderr == 'CMDB_INSTALL_ABSENT\n':
            return 'absent', pathname, None, (), (), None
        assignments = application_assignments(result.stdout)
        system = application_metadata(assignments)
        components = application_components(assignments) if system is not None else ()
        databases = application_databases(assignments) if system is not None else ()
        network = application_network(assignments) if system is not None else None
        return ('observed' if system is not None else 'not detected'), pathname, system, components, databases, network
