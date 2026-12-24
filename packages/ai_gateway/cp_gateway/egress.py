"""Outbound network boundary.

Every outbound HTTP request made by the platform (model providers, job feeds, mail APIs, identity
providers, the document converter) goes through a :class:`GuardedTransport`. It enforces two rules
*before* a socket is opened:

* SSRF protection — destinations that resolve to loopback, private, link-local, multicast or
  cloud-metadata addresses are refused unless the caller declared the destination as local
  (for example an Ollama endpoint) or the host is on the operator's allow-list.
* local-only mode — when enabled, only local destinations are reachable; any public destination is
  refused, whatever the caller asked for.

Redirects are followed by httpx one hop at a time through the same transport, so every hop is checked.

The address that was validated is the address that is dialled: the request is re-targeted at that IP
while the ``Host`` header, TLS server name and certificate check keep the original hostname. A name
that answers differently a moment later (DNS rebinding) therefore cannot move the connection.
"""

from __future__ import annotations

import ipaddress
import socket
import threading
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

METADATA_HOSTS = {"169.254.169.254", "metadata.google.internal", "100.100.100.200", "fd00:ec2::254"}
_events: deque[dict[str, Any]] = deque(maxlen=500)
_lock = threading.Lock()


class EgressBlocked(Exception):
    def __init__(self, reason: str, host: str, purpose: str = ""):
        super().__init__(f"outbound request to '{host}' refused: {reason}")
        self.reason = reason
        self.host = host
        self.purpose = purpose


@dataclass
class EgressPolicy:
    local_only: bool = False
    allow_private: bool = False  # caller declares the destination as a local/private service
    allow_hosts: set[str] = field(default_factory=set)  # operator allow-list (SSRF exemptions)
    local_hosts: set[str] = field(default_factory=set)  # extra hosts that count as local
    require_local: bool = False  # the destination was declared local: a public address is refused
    # when set, the only "host:port" origins this client may contact. A model provider's client is bound
    # to the origins of its configured endpoint, so nothing in its settings (a path, a mapping, a
    # redirect) can steer a request to another service.
    only_origins: set[str] | None = None
    purpose: str = ""
    resolver: Callable[[str], list[str]] | None = None  # injectable for tests


def _resolve(host: str) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return []
    return sorted({i[4][0] for i in infos})


def _is_private_ip(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip.split("%")[0])
    except ValueError:
        return True  # unparseable: treat as unsafe
    return (a.is_private or a.is_loopback or a.is_link_local or a.is_multicast or a.is_reserved or a.is_unspecified
            or (a.version == 6 and a.ipv4_mapped is not None and _is_private_ip(str(a.ipv4_mapped))))


def classify(host: str, policy: EgressPolicy) -> tuple[str, list[str]]:
    """Return ("local" | "public" | "unresolvable", addresses)."""
    h = host.lower().strip("[]")
    if h in policy.local_hosts:
        return "local", []
    try:
        ipaddress.ip_address(h)
        addrs = [h]
    except ValueError:
        if h == "localhost" or h.endswith(".localhost"):
            return "local", ["127.0.0.1"]
        addrs = (policy.resolver or _resolve)(h)
    if not addrs:
        return "unresolvable", []
    private = [_is_private_ip(a) for a in addrs]
    if all(private):
        return "local", addrs
    if any(private):
        # mixed answers are a classic DNS-rebinding shape: treat the name as unsafe for both classes
        return "mixed", addrs
    return "public", addrs


def check_url(url: str | httpx.URL, policy: EgressPolicy) -> str:
    """Validate a destination. Returns its class ("local" or "public") or raises :class:`EgressBlocked`."""
    return check_destination(url, policy)[0]


def _dial_address(addrs: list[str]) -> str | None:
    """The one validated address to connect to (IPv4 first: it is what local model servers bind)."""
    v4 = [a for a in addrs if ":" not in a]
    return (v4 or addrs or [None])[0]


def check_destination(url: str | httpx.URL, policy: EgressPolicy) -> tuple[str, str | None]:
    """Validate a destination and return ``(class, address to dial)``.

    The address is ``None`` only for hosts the operator listed as local by name."""
    u = httpx.URL(str(url))
    host = (u.host or "").lower()
    if u.scheme not in ("http", "https"):
        _record(host, policy, "scheme_not_allowed")
        raise EgressBlocked("only http and https are allowed", host, policy.purpose)
    if not host:
        raise EgressBlocked("missing host", host, policy.purpose)
    if u.userinfo:
        _record(host, policy, "credentials_in_url")
        raise EgressBlocked("credentials in URLs are not allowed", host, policy.purpose)
    if policy.only_origins is not None:
        origin = f"{host}:{u.port or (443 if u.scheme == 'https' else 80)}"
        if origin not in policy.only_origins:
            _record(host, policy, "outside_configured_origin")
            raise EgressBlocked("this client may only reach its configured endpoint", host, policy.purpose)
    kind, addrs = classify(host, policy)
    exempt = host in policy.allow_hosts
    if host in METADATA_HOSTS or any(a in METADATA_HOSTS for a in addrs):
        _record(host, policy, "metadata_endpoint")
        raise EgressBlocked("cloud metadata endpoints are never reachable", host, policy.purpose)
    if kind == "unresolvable":
        _record(host, policy, "unresolvable")
        raise EgressBlocked("host could not be resolved", host, policy.purpose)
    if kind == "mixed" and not exempt:
        _record(host, policy, "mixed_resolution")
        raise EgressBlocked("host resolves to both public and private addresses", host, policy.purpose)
    if kind == "local":
        if not (policy.allow_private or exempt):
            _record(host, policy, "private_destination")
            raise EgressBlocked("private or loopback destinations are not allowed here", host, policy.purpose)
        return "local", _dial_address(addrs)
    if policy.local_only:
        _record(host, policy, "local_only")
        raise EgressBlocked("local-only mode is on: public destinations are blocked", host, policy.purpose)
    if policy.require_local:
        _record(host, policy, "declared_local_is_public")
        raise EgressBlocked("this destination is declared local but resolves to a public address", host, policy.purpose)
    return "public", _dial_address(addrs)


def _record(host: str, policy: EgressPolicy, reason: str) -> None:
    with _lock:
        _events.append({"host": host, "reason": reason, "purpose": policy.purpose, "local_only": policy.local_only})


def blocked_events(clear: bool = False) -> list[dict[str, Any]]:
    with _lock:
        out = list(_events)
        if clear:
            _events.clear()
    return out


def pin_request(request: Any, address: str | None) -> Any:
    """Re-target a request (httpx or httpx2) at the validated address.

    The ``Host`` header was set from the original URL and is kept; the TLS server name (SNI and the
    name the certificate is checked against) is pinned to the original hostname through the
    ``sni_hostname`` extension. Nothing changes when the URL already names that address."""
    host = request.url.host
    if not address or host == address:
        return request
    if "host" not in {k.lower() for k in request.headers}:
        port = request.url.port
        request.headers["Host"] = host if port is None else f"{host}:{port}"
    request.url = request.url.copy_with(host=address)
    request.extensions = {**request.extensions, "sni_hostname": host}
    return request


class GuardedTransport(httpx.AsyncBaseTransport):
    """``pin`` defaults to on for the real network transport and off for an injected one (test
    doubles route by hostname and never open a socket)."""

    def __init__(self, policy: EgressPolicy, inner: httpx.AsyncBaseTransport | None = None, *, pin: bool | None = None):
        self.policy = policy
        self.pin = (inner is None) if pin is None else pin
        self.inner = inner or httpx.AsyncHTTPTransport(retries=0)
        self.requests_sent = 0

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        _, address = check_destination(request.url, self.policy)  # raises before any connection is attempted
        if self.pin:
            request = pin_request(request, address)
        self.requests_sent += 1
        return await self.inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self.inner.aclose()


def guarded_client(policy: EgressPolicy, *, timeout: float = 30.0, inner: httpx.AsyncBaseTransport | None = None,
                   headers: dict[str, str] | None = None, follow_redirects: bool = False) -> httpx.AsyncClient:
    """httpx client whose every request (including each redirect hop) passes the egress policy.

    ``trust_env=False`` keeps proxy environment variables from re-routing requests around the guard."""
    return httpx.AsyncClient(transport=GuardedTransport(policy, inner), timeout=httpx.Timeout(timeout, connect=10.0),
                             headers=headers, follow_redirects=follow_redirects, max_redirects=3, trust_env=False)
