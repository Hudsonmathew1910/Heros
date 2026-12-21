"""
backend/mcp_client.py
---------------------
Talks to MCP servers (Model Context Protocol) over Streamable HTTP, the transport every hosted server offers.

The address can come from a user, so requests are limited: https only, public addresses only (checked on
the open connection, before anything is sent), no redirects, no proxies, and a cap on time and size.
"""

import ipaddress
import json
import logging
import re
import time

import requests
from django.conf import settings
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool
from urllib3.exceptions import NewConnectionError

logger = logging.getLogger(__name__)

PROTOCOL = "2025-06-18"
_MAX_BYTES = 2 * 1024 * 1024
_CONNECT_SECONDS = 6
_CALL_SECONDS = 25


class McpError(Exception):
    """The message is safe to show to the user."""


class McpAuthError(McpError):
    """The server wants a token, or refused the one it got."""


def is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%")[0])
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return ip.is_global and not ip.is_multicast


class _PublicOnly:
    def _new_conn(self):
        sock = super()._new_conn()
        # Looking at the real connection, not at a DNS answer, cannot be fooled by a name that changes its address
        if not is_public(sock.getpeername()[0]):
            sock.close()
            raise NewConnectionError(self, "not a public address")
        return sock


class _PublicConnection(_PublicOnly, HTTPSConnection):
    pass


class _PublicHttpConnection(_PublicOnly, HTTPConnection):
    pass


class _PublicPool(HTTPSConnectionPool):
    ConnectionCls = _PublicConnection


class _PublicHttpPool(HTTPConnectionPool):
    ConnectionCls = _PublicHttpConnection


class PublicAdapter(HTTPAdapter):
    """Only connects to public addresses, also after a redirect. Use it with trust_env = False."""

    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = {"https": _PublicPool, "http": _PublicHttpPool}


# Sites where people find MCP projects. Their pages are not servers: a POST there fails with 404 or 422.
_PROJECT_SITES = re.compile(r"^https?://(?:www\.)?(?:github\.com|gitlab\.com|bitbucket\.org|npmjs\.com|pypi\.org|"
                            r"hub\.docker\.com|huggingface\.co)(?:/|$)", re.IGNORECASE)


def project_page(url: str) -> str:
    """A message when the address is a project's page (GitHub, npm …) instead of a running server, else ''."""
    if not _PROJECT_SITES.match(url.strip()):
        return ""
    return ("This is the project's page, not the address of a server. Heros needs the address of a running MCP "
            "server (Streamable HTTP), often ending in /mcp; the project's page says whether it has one. Many MCP "
            "servers, such as Playwright, only run on your own computer and have no address on the internet.")


class McpClient:
    """One conversation with a server. Use as a context manager."""

    def __init__(self, url: str, token: str = "", headers: dict | None = None):
        self.url = url
        self._id = 0
        self._http = requests.Session()
        self._http.trust_env = False
        if not getattr(settings, "MCP_ALLOW_LOCAL", False):
            if not url.lower().startswith("https://"):
                raise McpError("The address must start with https://")
            self._http.mount("https://", PublicAdapter())
        self._http.headers.update({
            "User-Agent": "HerosAI/1.0", "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream", **(headers or {})})
        if token:
            self._http.headers["Authorization"] = f"Bearer {token}"

    def __enter__(self):
        try:
            self.info = self._request("initialize", {
                "protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": {"name": "Heros", "version": "1.0"}})
            self._http.headers["MCP-Protocol-Version"] = str(self.info.get("protocolVersion") or PROTOCOL)
            self._post({"jsonrpc": "2.0", "method": "notifications/initialized"}).close()
        except BaseException:
            self._http.close()
            raise
        return self

    def __exit__(self, *exc):
        if self._http.headers.get("Mcp-Session-Id"):
            try:        # polite, and optional for servers
                self._http.delete(self.url, timeout=3, allow_redirects=False).close()
            except requests.RequestException:
                pass
        self._http.close()

    def list_tools(self) -> list[dict]:
        tools, cursor = [], None
        for _ in range(5):
            page = self._request("tools/list", {"cursor": cursor} if cursor else {})
            tools += [t for t in page.get("tools") or [] if isinstance(t, dict) and isinstance(t.get("name"), str)]
            cursor = page.get("nextCursor")
            if not cursor:
                break
        return tools

    def call_tool(self, name: str, arguments: dict) -> tuple[str, bool]:
        """(the text of the result, whether the tool worked)"""
        result = self._request("tools/call", {"name": name, "arguments": arguments})
        texts = []
        for part in result.get("content") or []:
            if part.get("type") == "text":
                texts.append(str(part.get("text", "")))
            elif part.get("type") == "resource" and (part.get("resource") or {}).get("text"):
                texts.append(str(part["resource"]["text"]))
            elif part.get("type") == "resource_link":
                texts.append(f"{part.get('name', '')}: {part.get('uri', '')}")
        if not texts and result.get("structuredContent"):
            texts.append(json.dumps(result["structuredContent"], ensure_ascii=False))
        return "\n\n".join(texts).strip(), not result.get("isError")

    # ── JSON-RPC over HTTP ───────────────────────────────────────────────────

    def _post(self, message):
        try:
            response = self._http.post(
                self.url, data=json.dumps(message), stream=True, allow_redirects=False,
                timeout=(_CONNECT_SECONDS, _CALL_SECONDS))
        except requests.RequestException as e:
            logger.info("MCP server not reached: %s", type(e).__name__)
            raise McpError("The server could not be reached. Check the address.") from e
        code = response.status_code
        if code in (401, 403):
            response.close()
            raise McpAuthError("The server asks for a token, or refused the one you gave.")
        if code == 429:
            response.close()
            raise McpError("It has reached its limit of requests. Please try again in a few minutes.")
        if not 200 <= code < 300:
            response.close()
            hint = "It moved to another address." if 300 <= code < 400 else (
                "Check that this is the address of an MCP server (Streamable HTTP)." if 400 <= code < 500 else "")
            raise McpError(f"The server answered with error {code}. {hint}".strip())
        if response.headers.get("Mcp-Session-Id"):
            self._http.headers["Mcp-Session-Id"] = response.headers["Mcp-Session-Id"]
        return response

    def _request(self, method, params) -> dict:
        self._id += 1
        with self._post({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params}) as response:
            try:
                for message in self._messages(response):
                    if isinstance(message, dict) and message.get("id") == self._id and "method" not in message:
                        if message.get("error"):
                            text = str((message["error"] or {}).get("message", "unknown problem"))[:300]
                            raise McpError(f"The server reported: {text}")
                        if isinstance(message.get("result"), dict):
                            return message["result"]
            except (requests.RequestException, ValueError) as e:
                raise McpError("The server sent an answer Heros cannot read.") from e
        raise McpError("The server did not answer like an MCP server.")

    def _messages(self, response):
        """The JSON messages in a reply, which is plain JSON or an event stream."""
        is_stream = "text/event-stream" in response.headers.get("Content-Type", "")
        deadline, size, pending = time.monotonic() + _CALL_SECONDS, 0, b""
        for chunk in response.iter_content(None if is_stream else 65536):
            size += len(chunk)
            if size > _MAX_BYTES:
                raise McpError("The server's answer is too big.")
            if time.monotonic() > deadline:
                raise McpError("The server took too long to answer.")
            pending += chunk
            if is_stream:
                *events, pending = pending.replace(b"\r\n", b"\n").split(b"\n\n")
                for event in events:
                    yield from self._event(event)
        if is_stream:
            yield from self._event(pending)
        elif pending.strip():
            data = json.loads(pending)
            yield from data if isinstance(data, list) else [data]

    @staticmethod
    def _event(event: bytes):
        data = b"\n".join(line[5:].strip() for line in event.split(b"\n") if line.startswith(b"data:"))
        if data:
            yield json.loads(data)
