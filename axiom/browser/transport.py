"""HTTP transport that opens a connection only to a checked numeric address."""

from contextlib import contextmanager
from time import monotonic

import httpx

from axiom.browser.security import resolve_fetch_target


def new_fetch_client() -> httpx.Client:
    # An IP address may host several TLS origins. Do not reuse a connection
    # keyed by IP for a request with a different hostname/SNI.
    return httpx.Client(trust_env=False, limits=httpx.Limits(max_keepalive_connections=0))


@contextmanager
def stream_checked(client, method, raw_url, *, deadline, timeout_seconds, allow_loopback,
                   headers=None, form=None, skip_dns=False):
    request_deadline = min(deadline, monotonic() + timeout_seconds)
    url, address = resolve_fetch_target(raw_url, allow_loopback=allow_loopback, skip_dns=skip_dns,
                                        deadline=request_deadline)
    remaining = request_deadline - monotonic()
    if remaining <= 0:
        raise TimeoutError("Fetch deadline exceeded.")
    original = httpx.URL(url)
    request_headers = dict(headers or {})
    request_headers["Host"] = httpx.Request("GET", original).headers["Host"]
    request_headers["Accept-Encoding"] = "identity"
    wire_url = original.copy_with(host=address) if address else original
    timeout = httpx.Timeout(min(timeout_seconds, remaining)).as_dict()
    # Construct the request directly. Client cookie jars and default auth
    # settings must never silently supply credentials to a new destination.
    request = httpx.Request(method, wire_url, headers=request_headers, data=form,
                            extensions={"sni_hostname": original.raw_host.decode("ascii"),
                                        "timeout": timeout})
    response = client.send(request, stream=True, follow_redirects=False, auth=None)
    try:
        yield response
    finally:
        response.close()
