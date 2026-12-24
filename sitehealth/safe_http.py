"""SSRF-safe HTTP fetching.

Because users submit arbitrary URLs, every request (and every redirect hop)
is validated: http/https only, ports 80/443 only, no credentials, and every
resolved IP must be globally routable (no loopback / private / link-local).
"""
import ipaddress
import socket
from urllib.parse import urljoin, urlparse

import requests

USER_AGENT = "Mozilla/5.0 (compatible; SiteHealthBot/1.0)"
BOT_TOKEN = "SiteHealthBot"
ALLOWED_PORTS = {None, 80, 443}
MAX_BYTES = 2_000_000
TEXT_TYPES = ("text/", "application/xhtml", "application/xml", "application/json")


class UnsafeURL(ValueError):
    """Raised when a URL is malformed or points to a non-public host."""


def _check_ip(ip_text: str) -> None:
    ip = ipaddress.ip_address(ip_text)
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    if not ip.is_global:
        raise UnsafeURL("This address is not a public website.")


def assert_public_host(host: str) -> None:
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        raise UnsafeURL("Could not resolve that domain name.")
    if not infos:
        raise UnsafeURL("Could not resolve that domain name.")
    for info in infos:
        _check_ip(info[4][0])


def _validate(url: str) -> str:
    p = urlparse(url)
    if p.scheme not in ("http", "https"):
        raise UnsafeURL("Only http and https addresses are supported.")
    if not p.hostname:
        raise UnsafeURL("Enter a valid website address.")
    if p.username or p.password:
        raise UnsafeURL("Addresses with credentials are not allowed.")
    try:
        port = p.port
    except ValueError:
        raise UnsafeURL("Invalid port.")
    if port not in ALLOWED_PORTS:
        raise UnsafeURL("Only standard web ports (80/443) are supported.")
    assert_public_host(p.hostname)
    return p.hostname


def normalize_url(raw: str) -> str:
    """Turn user input into a safe absolute URL or raise UnsafeURL."""
    raw = (raw or "").strip()
    if not raw or len(raw) > 2048:
        raise UnsafeURL("Enter a website address.")
    if "://" not in raw:
        raw = "https://" + raw
    p = urlparse(raw)
    host = (p.hostname or "").lower().rstrip(".")
    if not host or ":" in host or "." not in host:
        raise UnsafeURL("Enter a full domain name, e.g. example.com.")
    _validate(raw)
    try:
        port = p.port
    except ValueError:
        raise UnsafeURL("Invalid port.")
    netloc = host + (f":{port}" if port else "")
    return p._replace(netloc=netloc, path=p.path or "/", fragment="").geturl()


def fetch(url: str, timeout: int = 10, max_redirects: int = 5, max_bytes: int = MAX_BYTES,
          want_body: bool = True) -> dict:
    """GET a URL following redirects manually. Never raises; check result['error']."""
    result = {
        "url": url, "final_url": url, "status": None, "headers": {}, "content_type": "",
        "text": None, "size": 0, "ttfb_ms": None, "redirect_chain": [], "error": None,
    }
    session = requests.Session()
    session.trust_env = False  # ignore proxy env vars
    current = url
    try:
        for _ in range(max_redirects + 1):
            _validate(current)
            resp = session.get(current, headers={"User-Agent": USER_AGENT, "Accept": "*/*"},
                               timeout=timeout, allow_redirects=False, stream=True)
            location = resp.headers.get("Location")
            if resp.status_code in (301, 302, 303, 307, 308) and location:
                result["redirect_chain"].append({"url": current, "status": resp.status_code})
                resp.close()
                current = urljoin(current, location)
                continue
            result["final_url"] = current
            result["status"] = resp.status_code
            result["headers"] = {k.lower(): v for k, v in resp.headers.items()}
            result["content_type"] = result["headers"].get("content-type", "").lower()
            result["ttfb_ms"] = round(resp.elapsed.total_seconds() * 1000)
            if want_body and result["content_type"].startswith(TEXT_TYPES):
                body = b""
                for chunk in resp.iter_content(65536):
                    body += chunk
                    if len(body) > max_bytes:
                        break
                result["size"] = len(body)
                result["text"] = body[:max_bytes].decode(resp.encoding or "utf-8", errors="replace")
            resp.close()
            return result
        result["error"] = "Too many redirects."
    except UnsafeURL as e:
        result["error"] = f"Blocked: {e}"
    except requests.exceptions.Timeout:
        result["error"] = "The request timed out."
    except requests.exceptions.SSLError:
        result["error"] = "SSL certificate error."
    except requests.exceptions.RequestException as e:
        result["error"] = f"Connection failed: {type(e).__name__}"
    return result
