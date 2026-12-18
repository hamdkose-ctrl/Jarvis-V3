"""Shared resolution of public HTTPS destinations before connecting."""

import ipaddress
import socket


def resolve_public_address(host: str, *, family: int = socket.AF_INET) -> str:
    """Resolve once, reject any unsuitable answer, return the first checked IP."""
    try:
        addresses = tuple(dict.fromkeys(
            ipaddress.ip_address(row[4][0]) for row in socket.getaddrinfo(
                host, 443, family, socket.SOCK_STREAM, socket.IPPROTO_TCP)))
        if not addresses or any(
                not address.is_global or address.is_multicast or address.is_reserved
                or address.is_unspecified
                or (family == socket.AF_INET and address.version != 4)
                or (address.version == 6 and (
                    address.ipv4_mapped is not None or address.sixtofour is not None
                    or address.teredo is not None or address.is_site_local
                    or address.scope_id is not None))
                for address in addresses):
            raise ValueError("non-public destination")
        return str(addresses[0])
    except (OSError, ValueError):
        raise OSError("public destination unavailable") from None
