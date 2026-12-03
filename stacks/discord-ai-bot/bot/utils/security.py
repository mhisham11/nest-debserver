import asyncio
import ipaddress
import socket
from urllib.parse import urlparse


class SSRFError(ValueError):
    """Raised when a URL points to a disallowed scheme or private IP range."""


def is_ip_allowed(ip_str: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return False

    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    ):
        return False
    return True


async def validate_url_safe(url: str) -> str:
    """
    Ensures a URL uses http/https and all resolved DNS A/AAAA records are
    globally routable public IPs (blocking RFC1918, loopback, link-local, metadata).
    """
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise SSRFError(f"Disallowed URL scheme: {parsed.scheme}")

    hostname = parsed.hostname
    if not hostname:
        raise SSRFError("URL is missing a hostname")

    if hostname.lower() in ("localhost", "searxng"):
        raise SSRFError(f"Disallowed internal hostname: {hostname}")

    loop = asyncio.get_running_loop()
    try:
        addr_info = await loop.getaddrinfo(hostname, parsed.port or (443 if parsed.scheme == "https" else 80))
    except socket.gaierror as exc:
        raise SSRFError(f"DNS resolution failed for {hostname}: {exc}") from exc

    if not addr_info:
        raise SSRFError(f"No IP addresses resolved for {hostname}")

    for family, _, _, _, sockaddr in addr_info:
        ip_str = sockaddr[0]
        if not is_ip_allowed(ip_str):
            raise SSRFError(f"Blocked non-public IP address {ip_str} for host {hostname}")

    return url
