# Finds the address of the visitor who sent a request (spec 14a, R5 to R7).
#
# Without a proxy it is the address of the connection. Behind a proxy (nginx in the Docker
# app) every connection comes from the proxy, and the visitor's address is in the header
# X-Forwarded-For. Anyone can write that header, so two rules keep a visitor from faking it:
#   1. it is read only when the connection comes from a trusted proxy (TRUSTED_PROXIES);
#   2. it is read from the end. Each proxy adds the address it really saw at the end, so
#      what the visitor wrote stays further to the front and is never reached.

import ipaddress
import logging
import socket
import time

from rate_limits.settings import read_trusted_proxies

logger = logging.getLogger("rate_limits")

# A request with no address at all, for example over a Unix socket.
UNKNOWN = "unknown"
# One IPv6 user usually has a whole /64 network, so that network counts as one visitor.
IPV6_VISITOR_PREFIX = 64
# How long a looked-up host name is used before it is looked up again. A restarted
# container can get a new address.
LOOKUP_SECONDS = 10
# A name that was not found is tried again sooner: nginx starts after the API, and until
# it is found all its visitors count as one.
FAILED_LOOKUP_SECONDS = 1

# The addresses of each proxy name, and when each name was last looked up.
known_addresses: dict[str, set] = {}
looked_up_at: dict[str, float] = {}


# The address as an object, or None when the text is not an address.
# "::ffff:1.2.3.4" is the IPv4 address 1.2.3.4 written as IPv6.
def parse_address(text: str):
    try:
        address = ipaddress.ip_address(text.strip())
    except ValueError:
        return None
    if address.version == 6 and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


# Asks the name service for the addresses of a host name. None are found: an empty set.
def look_up(name: str) -> set:
    found = set()
    try:
        answers = socket.getaddrinfo(name, None, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        return found
    for answer in answers:
        # The last part of an answer starts with the address.
        address = parse_address(answer[4][0])
        if address is not None:
            found.add(address)
    return found


def addresses_of(name: str) -> set:
    now = time.monotonic()
    last = looked_up_at.get(name)
    known = known_addresses.get(name, set())
    wait = LOOKUP_SECONDS
    if len(known) == 0:
        wait = FAILED_LOOKUP_SECONDS
    if last is not None and now - last < wait:
        return known
    # Noted before the lookup, so requests that arrive meanwhile do not look it up too.
    looked_up_at[name] = now
    found = look_up(name)
    # One line when a name stops being found, not one for every try.
    if len(found) == 0 and (last is None or len(known) > 0):
        logger.warning("rate limit: trusted proxy %s not found", name)
    known_addresses[name] = found
    return found


def is_trusted_proxy(address, proxies) -> bool:
    for network in proxies.networks:
        if address in network:
            return True
    for name in proxies.names:
        if address in addresses_of(name):
            return True
    return False


# How a visitor is written in the counter's key.
def visitor_name(address) -> str:
    if address.version == 6:
        # int() leaves out a zone such as "%eth0".
        network = ipaddress.ip_network((int(address), IPV6_VISITOR_PREFIX), strict=False)
        return str(network)
    return str(address)


# The visitor of a request.
#   peer             the address of the connection, or None
#   forwarded_lines  every X-Forwarded-For line of the request, in order
def find_visitor(peer: str | None, forwarded_lines: list[str]) -> str:
    if peer is None:
        return UNKNOWN
    peer_address = parse_address(peer)
    if peer_address is None:
        return UNKNOWN
    # Without the header there is nothing to read, so no proxy name is looked up. The
    # container's own health check has no header and runs before nginx exists: a slow name
    # service must not make it fail.
    if len(forwarded_lines) == 0:
        return visitor_name(peer_address)
    proxies = read_trusted_proxies()
    if not is_trusted_proxy(peer_address, proxies):
        return visitor_name(peer_address)
    entries = ",".join(forwarded_lines).split(",")
    for entry in reversed(entries):
        address = parse_address(entry)
        if address is None:
            # No header, or something a proxy would not write: do not guess.
            return visitor_name(peer_address)
        if not is_trusted_proxy(address, proxies):
            return visitor_name(address)
    # Only proxies in the list: the request started at one of them.
    return visitor_name(peer_address)
