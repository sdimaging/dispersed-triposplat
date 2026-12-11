"""Entry point for the portable Windows TripoSplat launcher."""

import sys
from ipaddress import IPv4Address

import tripo_adapter
from launcher import launch


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--validate-ip":
        try:
            address = IPv4Address(sys.argv[2])
            if not address.is_global or address.is_multicast or address.is_reserved:
                raise ValueError
        except ValueError:
            sys.exit("Use a single public IPv4 address. Private addresses and ranges are unsupported.")
    else:
        launch(tripo_adapter)
