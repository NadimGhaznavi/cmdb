"""Discover responding hosts without DNS lookups."""

from ipaddress import ip_address, ip_network
from time import monotonic

import nmap

from cmdb.constants.DCMDB import DCMDB
from cmdb.entity.Machine import Machine
from cmdb.interface.Nmap import Nmap


class NetworkSource:
    def collect(self, target: str, *, known_addresses: tuple[str, ...] = ()) -> list[Machine]:
        """Keep ARP responders and IP-probe known hosts missed by discovery."""
        scope = ip_network(target, strict=False)
        candidates = {address for address in known_addresses if ip_address(address) in scope}
        if scope.num_addresses == 1:
            candidates.add(str(scope.network_address))
        deadline = monotonic() + DCMDB.SCAN_TIMEOUT_SECONDS
        scanner = Nmap()
        machines = {}
        for arguments in ('-sn -n', '-sn -n --send-ip'):
            timeout = int(deadline - monotonic())
            if timeout <= 0:
                raise nmap.PortScannerTimeout('Host discovery timed out.')
            result = scanner.scan(target, arguments=arguments, timeout=timeout)
            if result['nmap']['scaninfo'].get('error'):
                raise nmap.PortScannerError('Nmap reported a scan error.')
            for address, host in result['scan'].items():
                if host['status']['state'] == 'up':
                    machines.setdefault(address, Machine(
                        ipAddress=address, macAddress=host.get('addresses', {}).get('mac') or None))
            candidates.difference_update(machines)
            if not candidates:
                break
            target = ' '.join(sorted(candidates))
        return list(machines.values())
