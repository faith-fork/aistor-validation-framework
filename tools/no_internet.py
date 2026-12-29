#!/usr/bin/env python3
"""Run a framework command that can reach only the profile's clusters. Needs root and systemd.

    .venv/bin/python tools/no_internet.py --profile <profile> -- run-all --profile <profile> ...

The kernel drops all other IP traffic of the command and its children, including DNS and this host's own
addresses. The cluster's name must therefore be in /etc/hosts. Nothing starts if a cluster has a public address or if
the block does not work. Other programs on this host are not affected. With --outage-tool it starts
tools/replication_outage.py instead, and with --identity-tool tools/identity_changes.py.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import socket
import sys
from pathlib import Path
from urllib.parse import urlsplit


PRIVATE = [ipaddress.ip_network(network) for network in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "fc00::/7")]


PROGRAMS = {"framework": ["-m", "aistor_validation"], "outage": [str(Path(__file__).resolve().with_name("replication_outage.py"))],
            "identity": [str(Path(__file__).resolve().with_name("identity_changes.py"))]}


class Refused(Exception):
    pass


def cluster_addresses(profile: dict, hosts: str) -> list[str]:
    """Private addresses of every cluster, without asking a DNS server."""
    found = set()
    for cluster in profile["environment"]["clusters"]:
        name = urlsplit(cluster.get("endpoint", "")).hostname
        if not name:
            raise Refused("a cluster in this profile has no endpoint")
        try:
            addresses = {str(ipaddress.ip_address(name))}
        except ValueError:
            lines = [line.split("#")[0].lower().split() for line in hosts.splitlines()]
            addresses = {line[0] for line in lines if name in line[1:]}
        if not addresses:
            raise Refused("a cluster's name is not in /etc/hosts")
        if not all(_private(address) for address in addresses):
            raise Refused("a cluster's address is not a private one")
        found |= addresses
    if not found:
        raise Refused("this profile has no cluster")
    return sorted(found)


def _private(address: str) -> bool:
    """Only the ranges reserved for private networks; anything else might be routed to the internet."""
    ip = ipaddress.ip_address(address)
    return any(ip in network for network in PRIVATE)


def blocked(port: int) -> bool:
    """True only if the kernel refuses a connection to a listener that is known to answer."""
    try:
        socket.create_connection(("127.0.0.1", port), timeout=3).close()
    except (PermissionError, TimeoutError):
        return True
    except OSError:
        return False
    return False


def main() -> int:
    if sys.argv[1:2] == ["--inside"]:
        if not blocked(int(sys.argv[2])):
            print("refused: the network block does not work here; nothing was started", file=sys.stderr)
            return 2
        os.close(int(sys.argv[3]))  # the listener was made outside the block
        print("network block checked: only the cluster can be reached", file=sys.stderr)
        program = PROGRAMS[sys.argv[4]]
        os.execv(sys.executable, [sys.executable, *program, *sys.argv[5:]])
    parser = argparse.ArgumentParser(description="Run a framework command that can reach only the profile's clusters")
    parser.add_argument("--profile", type=Path, required=True)
    other = parser.add_mutually_exclusive_group()
    other.add_argument("--outage-tool", action="store_const", const="outage", dest="program", default="framework",
                       help="start tools/replication_outage.py instead of the framework")
    other.add_argument("--identity-tool", action="store_const", const="identity", dest="program", default="framework",
                       help="start tools/identity_changes.py instead of the framework")
    parser.add_argument("command", nargs="+", help="after --: arguments for aistor_validation")
    args = parser.parse_args()
    try:
        allowed = cluster_addresses(json.loads(args.profile.read_text()), Path("/etc/hosts").read_text())
    except Refused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        print("refused: the profile or /etc/hosts cannot be used", file=sys.stderr)
        return 2
    listener = socket.create_server(("127.0.0.1", 0))
    listener.set_inheritable(True)  # stays open for the check inside the block
    port = listener.getsockname()[1]
    socket.create_connection(("127.0.0.1", port), timeout=3).close()  # it answers without the block
    os.execvp("systemd-run", [
        "systemd-run", "--scope", "--quiet", "--collect", "-p", "IPAddressDeny=any",
        *(f"-pIPAddressAllow={address}" for address in allowed),
        "--", sys.executable, os.path.abspath(__file__), "--inside", str(port), str(listener.fileno()),
        args.program, *args.command,
    ])


if __name__ == "__main__":
    raise SystemExit(main())
