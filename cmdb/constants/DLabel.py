"""GUI labels for model attributes and machine deployment environments."""

from typing import Final


class DLabel:
    ENVIRONMENTS: Final[dict[str, str]] = {
        "unclassified": "Unclassified",
        "dev": "Development",
        "qa": "Quality Assurance",
        "prod": "Production",
    }

    ATTRIBUTES: Final[dict[str, str]] = {
        "type": "Type",
        "subtype": "Subtype",
        "supplier": "Supplier",
        "version": "Version",
        "codename": "Codename",
        "databases": "Database(s)",
        "ipAddress": "IP Address",
        "macAddress": "MAC Address",
        "hostName": "Host Name",
        "createdOn": "Created On",
        "updatedOn": "Updated On",
    }
