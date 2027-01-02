"""Recast on a phone in the home network."""
import asyncio
import base64
import hashlib
import hmac
import ipaddress
import json
import math
import os
import re
import secrets
import socket
import tempfile
import time
import unicodedata
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import unquote, urlsplit

import cv2
import uvicorn
from fastapi import HTTPException, Request, Response
from pydantic import BaseModel, Field
from starlette.responses import JSONResponse

CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
COOKIE = "__Host-recast"      # the Android app sets the same one
PAIR_BODY = 4096              # bytes of a request to pair, the only body a stranger may send
PHONE_PATHS = (
    ("GET", r"/api/status"), ("GET", r"/api/options"),
    ("GET", r"/api/sources"), ("POST", r"/api/sources"), ("PUT", r"/api/sources/order"),
    ("GET", r"/api/sources/[^/]+/thumb"), ("DELETE", r"/api/sources/[^/]+"),
    ("GET", r"/api/targets"), ("POST", r"/api/targets"), ("POST", r"/api/targets/[^/]+/copy"),
    ("DELETE", r"/api/targets/[^/]+"), ("GET", r"/api/targets/[^/]+/(?:file|times)"),
    ("GET", r"/api/targets/[^/]+/frames/[^/]+"), ("POST", r"/api/targets/[^/]+/faces"),
    ("GET", r"/api/targets/[^/]+/faces/[^/]+/thumb"), ("POST", r"/api/preview"),
    ("GET", r"/api/jobs"), ("POST", r"/api/jobs"), ("POST", r"/api/jobs/batch"),
    ("PUT", r"/api/jobs/order"), ("GET", r"/api/queue"), ("PUT", r"/api/queue"),
    ("POST", r"/api/jobs/[^/]+/(?:retry|full|resume|cancel)"),
    ("DELETE", r"/api/jobs/[^/]+"), ("GET", r"/api/jobs/[^/]+/preview"), ("GET", r"/api/jobs/[^/]+/audit"),
    ("GET", r"/api/jobs/[^/]+"),
    ("GET", r"/api/results"), ("GET", r"/api/results/[^/]+"),
    ("GET", r"/api/results/[^/]+/frames/[^/]+"), ("DELETE", r"/api/results/[^/]+"),
    ("POST", r"/api/results/[^/]+/use"),
    ("POST", r"/api/editor/sounds"), ("GET", r"/api/editor/sounds/[^/]+/file"),
    ("POST", r"/api/edits"), ("GET", r"/api/edits"), ("POST", r"/api/edits/[^/]+/cancel"),
    ("POST", r"/api/editor/frame"),
    ("GET", r"/api/convert/capabilities"), ("POST", r"/api/convert/estimate"),
    ("GET", r"/api/convert/jobs"), ("POST", r"/api/convert/jobs"),
    ("POST", r"/api/convert/jobs/[^/]+/cancel"), ("DELETE", r"/api/convert/jobs/[^/]+"),
    ("GET", r"/api/facesets"), ("POST", r"/api/facesets"), ("POST", r"/api/facesets/import"),
    ("PATCH", r"/api/facesets/[^/]+"), ("DELETE", r"/api/facesets/[^/]+"),
    ("POST", r"/api/facesets/[^/]+/pictures"), ("POST", r"/api/facesets/[^/]+/faces"),
    ("POST", r"/api/facesets/[^/]+/capture-angles"),
    ("GET", r"/api/facesets/[^/]+/capture-angles/[^/]+"),
    ("POST", r"/api/facesets/[^/]+/capture-angles/[^/]+/cancel"),
    ("GET", r"/api/audits"), ("GET", r"/api/audits/[^/]+"), ("GET", r"/api/audits/[^/]+/file"),
    ("GET", r"/api/facesets/[^/]+/pictures/[^/]+"),
    ("DELETE", r"/api/facesets/[^/]+/pictures/[^/]+"), ("GET", r"/api/facesets/[^/]+/file"),
    ("POST", r"/api/facesets/[^/]+/use"), ("GET", r"/api/facesets/[^/]+/check"),
    ("GET", r"/api/presets"), ("GET", r"/api/night"), ("PUT", r"/api/night"),
    ("POST", r"/api/night/cancel"),
    ("POST", r"/api/results/[^/]+/problems"), ("DELETE", r"/api/results/[^/]+/problems"),
    ("POST", r"/api/results/[^/]+/problems/redo"),
    ("GET", r"/api/shared"), ("GET", r"/api/shared/[^/]+/(?:list|thumb|file)"),
    ("POST", r"/api/shared/[^/]+/open"),
    ("GET", r"/api/events"), ("GET", r"/api/about"), ("GET", r"/api/settings"), ("GET", r"/api/models"),
    ("GET", r"/api/phone/me"), ("POST", r"/api/phone/pair"), ("POST", r"/api/phone/unpair"),
)
PAGE_FILES = ("/", "/index.html", "/pair", "/manifest.webmanifest", "/icon.svg", "/icon-192.png", "/icon-512.png",
              "/icon-maskable.png", "/recast.apk")
COMPILED_PHONE_PATHS = tuple((method, re.compile(pattern)) for method, pattern in PHONE_PATHS)
CGNAT = ipaddress.ip_network("100.64.0.0/10")
PRIVATE_NETWORKS = tuple(ipaddress.ip_network(value) for value in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7"))
PAGE_CSP = ("default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; media-src 'self' data: blob:; font-src 'self' data:; "
            "connect-src 'self' {wss}; object-src 'none'; base-uri 'self'; frame-ancestors 'none'")


class Switch(BaseModel):
    on: bool


class PairStart(BaseModel):
    address: str | None = None


class PairRequest(BaseModel):
    code: str = Field(max_length=100)
    name: str = Field(max_length=200)


class Rename(BaseModel):
    name: str = Field(max_length=200)


def phone_route_allowed(method, path):
    return any(wanted == method and pattern.fullmatch(path) for wanted, pattern in COMPILED_PHONE_PATHS)


_SINGLE_HEADERS = frozenset((
    "host", "origin", "authorization", "cookie", "content-length", "transfer-encoding",
    "x-http-method-override", "x-method-override", "x-http-method",
))


def has_duplicate_headers(scope):
    seen = set()
    for raw_key, _ in scope.get("headers", ()):
        key = raw_key.decode("latin-1").lower()
        if key in _SINGLE_HEADERS:
            if key in seen:
                return True
            seen.add(key)
    return False


def _host_allowed(host):
    """Refuses a public web name pointed at this computer (DNS rebinding), not the ways a home network names a PC."""
    if not host or not re.fullmatch(r"(?:[A-Za-z0-9._-]+|\[[0-9A-Fa-f:.]+\])(?::[0-9]{1,5})?", host):
        return False
    try:
        parsed = urlsplit("//" + host)
        parsed.port
        name = (parsed.hostname or "").rstrip(".").lower()
    except ValueError:
        return False
    if not name:
        return False
    try:
        ipaddress.ip_address(name)
        return True     # an address cannot be rebound, and who may connect is checked by the caller's address
    except ValueError:
        pass
    # A name without a dot cannot be registered publicly, and neither can these endings.
    if "." not in name or name.endswith((".local", ".lan", ".home", ".home.arpa", ".internal", ".localdomain", ".ts.net")):
        return True
    try:
        own = socket.gethostname().lower()
    except OSError:
        return False
    return name == own.rstrip(".")


def _headers(scope):
    return {key.decode("latin-1").lower(): value.decode("latin-1") for key, value in scope.get("headers", ())}


def _private_client(scope):
    try:
        address = ipaddress.ip_address(str(scope.get("client", (None,))[0]).split("%", 1)[0])
        if getattr(address, "ipv4_mapped", None):
            address = address.ipv4_mapped
        return (address.is_loopback or address.is_link_local or address in CGNAT or
                any(address.version == network.version and address in network for network in PRIVATE_NETWORKS))
    except (TypeError, ValueError):
        return False


def _safe_path(scope):
    path = scope.get("path", "")
    raw = scope.get("raw_path", b"")
    # These characters can change path segmentation after a proxy/router decodes them.
    if b"\x00" in raw or any(token in raw.lower() for token in (b"%2f", b"%5c", b"%2e", b"%00")):
        return None
    if "\\" in path or "//" in path or (path != "/" and path.endswith("/")):
        return None
    if any(part in (".", "..") for part in path.split("/")):
        return None
    try:
        if raw and unquote(raw.decode("ascii")) != path:
            return None
    except (UnicodeDecodeError, ValueError):
        return None
    return path


def _origin_matches(headers):
    origin = headers.get("origin")
    if origin is None:
        return True
    host = headers.get("host", "")
    try:
        from urllib.parse import urlsplit
        parsed = urlsplit(origin)
        return (parsed.scheme == "https" and parsed.netloc.lower() == host.lower() and
                parsed.path == "" and not parsed.query and not parsed.fragment and not parsed.username)
    except ValueError:
        return False


def _page_csp(host):
    from urllib.parse import urlsplit
    try:
        if not re.fullmatch(r"(?:[A-Za-z0-9.-]+|\[[0-9A-Fa-f:.]+\])(?::[0-9]{1,5})?", host):
            return PAGE_CSP.format(wss="'none'")
        parsed = urlsplit("//" + host)
        port = parsed.port
        if not parsed.hostname or parsed.netloc.lower() != host.lower() or parsed.path or parsed.username or port and port > 65535:
            return PAGE_CSP.format(wss="'none'")
        return PAGE_CSP.format(wss="wss://" + parsed.netloc)
    except ValueError:
        return PAGE_CSP.format(wss="'none'")


class Gate:
    """The LAN listener's only path into the local FastAPI application."""
    def __init__(self, app, owner):
        self.app, self.owner = app, owner
        self.sessions = {}

    def _token(self, headers):
        auth = headers.get("authorization", "")
        if auth.startswith("Bearer "):
            return auth[7:]
        from http.cookies import SimpleCookie
        cookies = SimpleCookie()
        try:
            cookies.load(headers.get("cookie", ""))
            return cookies[COOKIE].value if COOKIE in cookies else None
        except Exception:
            return None

    async def _answer(self, scope, receive, send, status, detail, retry=None):
        response = JSONResponse({"detail": detail}, status_code=status,
                                headers={"Retry-After": str(retry)} if retry else None)
        await response(scope, receive, send)

    def _add_session(self, device_id, task, ws_send=None):
        entry = {"task": task, "send": ws_send}
        self.sessions.setdefault(device_id, set()).add(id(entry))
        if not hasattr(self, "_entries"):
            self._entries = {}
        self._entries[id(entry)] = (device_id, entry)
        return entry

    def _drop_session(self, entry):
        key = id(entry)
        found = getattr(self, "_entries", {}).pop(key, None)
        if found:
            device_id, _ = found
            group = self.sessions.get(device_id)
            if group:
                group.discard(key)
                if not group:
                    self.sessions.pop(device_id, None)

    async def revoke(self, device_id, keep_task=None, code=1008):
        for key in tuple(self.sessions.get(device_id, ())):
            found = getattr(self, "_entries", {}).get(key)
            if not found:
                continue
            _, entry = found
            if entry["send"]:
                try:
                    await entry["send"]({"type": "websocket.close", "code": code})
                except Exception:
                    pass
            task = entry["task"]
            if task is not keep_task and task and not task.done():
                task.cancel()

    async def close_all(self):
        # Recast is stopping or phone access is off: the device is still paired, so close with
        # 1001 ("going away") rather than 1008 (unpaired). The phone page then retries instead of
        # forgetting the connection.
        for device_id in tuple(self.sessions):
            await self.revoke(device_id, code=1001)

    async def __call__(self, original_scope, receive, send):
        kind = original_scope["type"]
        if kind not in ("http", "websocket"):
            await self.app(original_scope, receive, send)
            return
        scope = dict(original_scope)
        scope.pop("recast.device", None)
        for key in tuple(scope):
            if key.startswith("recast."):
                scope.pop(key, None)
        headers = _headers(scope)
        scope["headers"] = [(k, v) for k, v in scope.get("headers", ())
                            if k.lower() not in (b"recast-device", b"x-recast-device", b"x-recast-device-id")]
        if not _private_client(scope):
            if kind == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            else:
                await self._answer(scope, receive, send, 403, "Phone access is only for a private network")
            return
        path = _safe_path(scope)
        if (path is None or has_duplicate_headers(scope) or not _host_allowed(headers.get("host", ""))
                or not _origin_matches(headers) or any(k in headers for k in (
                    "x-http-method-override", "x-method-override", "x-http-method"))):
            if kind == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            else:
                await self._answer(scope, receive, send, 403, "This request is not allowed")
            return
        if not self.owner.on:
            if kind == "websocket":
                await send({"type": "websocket.close", "code": 1001})
            else:
                await self._answer(scope, receive, send, 503, "Phone access is off")
            return
        method = scope.get("method", "GET" if kind == "websocket" else "").upper()
        page_host = headers.get("host", "")
        token = self._token(headers)
        device = self.owner.find_token(token) if token else None
        # A token that is no longer valid counts as none: a phone that was removed can still open the
        # page and pair again. A token has 256 random bits, so there is no need to limit the attempts.
        public_page = kind == "http" and method in ("GET", "HEAD") and (
            path in PAGE_FILES or path.startswith("/assets/"))
        public_api = kind == "http" and ((method == "POST" and path == "/api/phone/pair") or
                                          (not device and method == "GET" and path == "/api/phone/me"))
        if not public_page and not public_api:
            if not device:
                if kind == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                else:
                    await self._answer(scope, receive, send, 401, "Pair this phone first")
                return
            if (kind == "websocket" and not (method == "GET" and path == "/api/events")) or (
                    kind == "http" and not phone_route_allowed(method, path)):
                if kind == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                else:
                    await self._answer(scope, receive, send, 403, "This action is not available to phones")
                return
        if public_api and method == "POST":
            length = headers.get("content-length", "")
            if not length.isascii() or not length.isdigit() or int(length) > PAIR_BODY:
                await self._answer(scope, receive, send, 413, "This request is too large")
                return
        if device:
            scope["recast.device"] = {"id": device["id"], "name": device["name"]}
            self.owner.seen(device)
        scope["recast.phone"] = True
        if not device:
            # LocalOnly still wraps the main app. The gate has already checked the
            # real Host and Origin; use a loopback host for its public phone paths.
            scope["headers"] = [(key, value) for key, value in scope["headers"]
                                if key.lower() not in (b"host", b"origin")] + [(b"host", b"127.0.0.1")]

        entry = None
        task = asyncio.current_task()
        if device:
            entry = self._add_session(device["id"], task, send if kind == "websocket" else None)
            if kind == "websocket":
                self.owner.socket_opened(device["id"])
        async def guarded_send(message):
            if message.get("type") == "http.response.start":
                outgoing = [(k, v) for k, v in message.get("headers", ()) if not k.lower().startswith(b"access-control-")]
                if path.startswith("/api/"):
                    outgoing = [(k, v) for k, v in outgoing if k.lower() != b"x-content-type-options"]
                    outgoing.append((b"x-content-type-options", b"nosniff"))
                if public_page:
                    wanted = {b"content-security-policy", b"x-content-type-options", b"referrer-policy"}
                    outgoing = [(k, v) for k, v in outgoing if k.lower() not in wanted]
                    outgoing.extend(((b"content-security-policy", _page_csp(page_host).encode()),
                                     (b"x-content-type-options", b"nosniff"),
                                     (b"referrer-policy", b"no-referrer")))
                message = {**message, "headers": outgoing}
            await send(message)

        uploading = kind == "http"

        async def timed_receive():
            """Drops an upload that stands still. Once the body is here the wait is for the end of
            the connection, which may take as long as a long video plays."""
            nonlocal uploading
            if not uploading:
                return await receive()
            try:
                message = await asyncio.wait_for(receive(), 120)
            except asyncio.TimeoutError:
                return {"type": "http.disconnect"}
            uploading = message["type"] == "http.request" and message.get("more_body", False)
            return message
        try:
            await self.app(scope, timed_receive, guarded_send)
        finally:
            if entry:
                if kind == "websocket":
                    self.owner.socket_closed(device["id"])
                self._drop_session(entry)


class EmbeddedServer(uvicorn.Server):
    @contextmanager
    def capture_signals(self):
        # The main Uvicorn server owns process signals.
        yield


class PhoneAccess:
    def __init__(self, ctx, bind_host="0.0.0.0", first_port=8601):
        self.ctx, self.bind_host, self.first_port = ctx, bind_host, first_port
        self.path = ctx.data / "phone.json"
        self.cert_path, self.key_path = ctx.data / "phone-cert.pem", ctx.data / "phone-key.pem"
        saved = self._read()
        self.on = bool(saved.get("on", False))
        raw_port = saved.get("port", first_port)
        try:
            port = int(raw_port) if not isinstance(raw_port, bool) and raw_port else first_port
        except (TypeError, ValueError):
            port = first_port
        self.port = port if 1 <= port <= 65535 else first_port
        self.devices = [d for d in saved.get("devices", []) if self._valid_device(d)][:20]
        self.pairing = None
        self.error = None
        self.gate = Gate(ctx.app, self)
        self.server, self.server_task, self.sock = None, None, None
        self._misses = {}       # address -> when it sent a wrong code
        self._online = {}
        self._available = None
        self._lock = asyncio.Lock()

    @staticmethod
    def _valid_device(device):
        def valid_time(value):
            return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
        return (isinstance(device, dict) and isinstance(device.get("id"), str) and
                isinstance(device.get("name"), str) and valid_time(device.get("created")) and
                valid_time(device.get("last_seen")) and
                isinstance(device.get("token_hash"), str) and re.fullmatch(r"[0-9a-f]{64}", device["token_hash"]))

    def _read(self):
        try:
            data = json.loads(self.path.read_text("utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix=f".{self.path.name}.", suffix=".tmp", dir=self.path.parent)
        temp = Path(temp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(json.dumps({"on": self.on, "port": self.port, "devices": self.devices}, indent=1))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp, self.path)
        finally:
            temp.unlink(missing_ok=True)

    def _check_available(self):
        if self._available is not None:
            return self._available
        try:
            from cryptography import x509  # noqa: F401
            from cryptography.hazmat.primitives.asymmetric import ec  # noqa: F401
            if not hasattr(cv2, "QRCodeEncoder"):
                raise RuntimeError("qr")
            self._available = True
        except ImportError:
            self.error = "Phone access needs the cryptography package."
            self._available = False
        except RuntimeError:
            self.error = "Phone access needs OpenCV QR support."
            self._available = False
        return self._available

    def _certificate(self):
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.x509.oid import NameOID
        if self.cert_path.is_file() and self.key_path.is_file():
            cert_bytes = self.cert_path.read_bytes()
            cert = x509.load_pem_x509_certificate(cert_bytes)
            return cert, hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()
        key = ec.generate_private_key(ec.SECP256R1())
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Recast phone access")])
        names = [x509.DNSName("localhost")]
        try:
            hostname = socket.gethostname()
            if hostname and not re.search(r"[^a-zA-Z0-9.-]", hostname):
                names.append(x509.DNSName(hostname))
        except OSError:
            pass
        for address in self.address_ips():
            try:
                names.append(x509.IPAddress(ipaddress.ip_address(address)))
            except ValueError:
                pass
        if "127.0.0.1" not in self.address_ips():
            names.append(x509.IPAddress(ipaddress.ip_address("127.0.0.1")))
        cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
                .serial_number(x509.random_serial_number()).not_valid_before(now)
                .not_valid_after(now + timedelta(days=3650)).add_extension(x509.SubjectAlternativeName(names), False)
                .sign(key, hashes.SHA256()))
        self.key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        self.cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        try:
            os.chmod(self.key_path, 0o600)
        except OSError:
            pass
        return cert, hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()

    def address_ips(self):
        if self.bind_host not in ("0.0.0.0", "::"):
            return [self.bind_host]
        try:
            import psutil
            route_ip = None
            probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                probe.connect(("8.8.8.8", 80))
                route_ip = probe.getsockname()[0]
            except OSError:
                pass
            finally:
                probe.close()
            found = []
            virtual = []
            markers = ("wsl", "hyper-v", "hyperv", "vmware", "virtualbox", "vbox", "vpn", "wireguard", "tap", "tailscale", "zerotier")
            for interface, addresses in psutil.net_if_addrs().items():
                for item in addresses:
                    if item.family != socket.AF_INET:
                        continue
                    try:
                        ip = ipaddress.ip_address(item.address.split("%", 1)[0])
                    except ValueError:
                        continue
                    if ip.is_loopback or not (ip in CGNAT or any(ip.version == network.version and ip in network for network in PRIVATE_NETWORKS)):
                        continue
                    target = virtual if any(mark in interface.lower() for mark in markers) and ip not in CGNAT else found
                    if str(ip) not in target:
                        target.append(str(ip))
            # The address of a VPN comes last, also when all traffic goes through it: a phone cannot reach it.
            return sorted(found, key=lambda ip: ip != route_ip) + sorted(virtual, key=lambda ip: ip != route_ip)
        except Exception:
            return []

    def addresses(self):
        if not self.on or not self.server or not self.server.started:
            return []
        ips = self.address_ips()
        if self.bind_host in ("127.0.0.1", "::1"):
            ips = [self.bind_host]
        result = []
        for ip in ips:
            host = f"[{ip}]" if ":" in ip else ip
            result.append(f"https://{host}:{self.port}")
        return result

    def fingerprint(self):
        if self.cert_path.is_file():
            try:
                _, value = self._certificate()
                return ":".join(value[i:i + 2].upper() for i in range(0, 64, 2))
            except Exception:
                return ""
        return ""

    def info(self):
        if self.pairing and time.time() > self.pairing["expires"]:
            self.pairing = None
            self._event()
        return {"on": bool(self.on and self.server and self.server.started), "available": self._check_available(),
                "error": self.error, "addresses": self.addresses(), "fingerprint": self.fingerprint(),
                "devices": [{"id": d["id"], "name": d["name"], "created": d["created"],
                             "last_seen": d["last_seen"], "online": bool(self._online.get(d["id"]))}
                            for d in self.devices],
                "pairing": ({key: self.pairing[key] for key in ("code", "url", "qr", "expires")}
                            if self.pairing else None)}

    def _event(self):
        self.ctx.publish({"type": "phone"})

    def find_token(self, token):
        if not token or len(token) > 256:
            return None
        digest = hashlib.sha256(token.encode("utf-8", "ignore")).digest()
        for device in self.devices:
            try:
                if hmac.compare_digest(digest, bytes.fromhex(device["token_hash"])):
                    return device
            except ValueError:
                continue
        return None

    def seen(self, device):
        now = time.time()
        if now - device["last_seen"] >= 60:
            device["last_seen"] = now
            try:
                self._save()
            except OSError:         # only the time; a full disk must not lock the phone out
                pass

    def socket_opened(self, device_id):
        was_online = self._online.get(device_id, 0) > 0
        self._online[device_id] = self._online.get(device_id, 0) + 1
        if not was_online:
            self._event()

    def socket_closed(self, device_id):
        count = self._online.get(device_id, 0)
        if count <= 1:
            self._online.pop(device_id, None)
            device = next((d for d in self.devices if d["id"] == device_id), None)
            if device:
                self.seen(device)
            self._event()
        else:
            self._online[device_id] = count - 1

    def _too_many(self, address):
        """Seconds until this address may try another code, None if it may now. A code has 8 of 31 characters and
        lives for 5 minutes, so that these limits leave nobody a chance to guess it. Wrong codes do not end
        the right one: else a stranger in the network could keep the user from pairing."""
        now = time.monotonic()
        self._misses = {one: recent for one, stamps in self._misses.items() if (recent := [stamp for stamp in stamps if now - stamp < 60])}
        mine, everyone = self._misses.get(address, []), [stamp for stamps in self._misses.values() for stamp in stamps]
        if len(mine) >= 10 or len(everyone) >= 300:
            return max(1, int(60 - (now - min(mine or everyone))))
        return None

    @staticmethod
    def _clean_name(name):
        clean = "".join(" " if ch.isspace() else ch for ch in name if ch.isspace() or unicodedata.category(ch)[0] != "C")
        clean = " ".join(clean.split()).strip()[:40]
        return clean or "Phone"

    @staticmethod
    def _code():
        return "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))

    @staticmethod
    def _qr(url):
        encoder = cv2.QRCodeEncoder.create()
        matrix = encoder.encode(url)
        matrix = cv2.copyMakeBorder(matrix, 4, 4, 4, 4, cv2.BORDER_CONSTANT, value=255)
        matrix = cv2.resize(matrix, None, fx=8, fy=8, interpolation=cv2.INTER_NEAREST)
        ok, png = cv2.imencode(".png", matrix)
        if not ok:
            raise RuntimeError("qr")
        return "data:image/png;base64," + base64.b64encode(png).decode("ascii")

    async def _bind(self):
        ports = [self.port] if self.port and self.port != self.first_port else []
        ports.extend(range(self.first_port, self.first_port + 100) if self.first_port else [0])
        for port in dict.fromkeys(ports):
            sock = socket.socket(socket.AF_INET6 if ":" in self.bind_host else socket.AF_INET, socket.SOCK_STREAM)
            if os.name == "nt":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            else:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind((self.bind_host, port))
                sock.listen(128)
                sock.setblocking(False)
                self.port = sock.getsockname()[1]
                self.sock = sock
                return
            except OSError:
                sock.close()
        raise OSError("no free phone port")

    async def start(self):
        async with self._lock:
            if not self.on or (self.server is not None and self.server.started):
                return
            if not self._check_available():
                self.on, self.error = False, self.error or "Phone access is unavailable."
                self._save()
                return
            try:
                self._certificate()
                await self._bind()
                config = uvicorn.Config(self.gate, host=self.bind_host, port=self.port, log_level="critical",
                    access_log=False, proxy_headers=False, lifespan="off", ssl_certfile=str(self.cert_path),
                    ssl_keyfile=str(self.key_path), limit_concurrency=64, timeout_keep_alive=5,
                    timeout_graceful_shutdown=1, h11_max_incomplete_event_size=32768)
                self.server = EmbeddedServer(config)
                self.server_task = asyncio.create_task(self.server.serve(sockets=[self.sock]))
                deadline = time.monotonic() + 5
                while not self.server.started and not self.server_task.done() and time.monotonic() < deadline:
                    await asyncio.sleep(0.01)
                if not self.server.started:
                    if not self.server_task.done():
                        self.server.should_exit = True
                        await asyncio.wait_for(self.server_task, 2)
                    raise OSError("phone server did not start")
                self.error = None
                self._save()
            except Exception:
                self.on = False
                self.error = "Phone access could not start. Check the port and certificate files."
                self._save()
                await self._stop_listener()

    async def _stop_listener(self):
        await self.gate.close_all()
        server, task = self.server, self.server_task
        if server:
            server.should_exit = True
        if task and not task.done():
            try:
                await asyncio.wait_for(task, 3)
            except (asyncio.TimeoutError, Exception):
                if server:
                    server.force_exit = True
                task.cancel()
                try:
                    await task
                except BaseException:
                    pass
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass
        self.server = self.server_task = self.sock = None

    async def stop(self):
        async with self._lock:
            changed = self.on or self.pairing is not None
            self.on = False
            self.pairing = None
            self._save()
            await self._stop_listener()
            if changed:
                self._event()

    async def shutdown(self):
        """Recast closes. Phone access itself stays on for the next start."""
        async with self._lock:
            self.pairing = None
            await self._stop_listener()

    async def set_enabled(self, enabled):
        if not enabled:
            await self.stop()
            return
        async with self._lock:
            if self.on and self.server and self.server.started:
                return
            self.on = True
            self._save()
        await self.start()
        self._event()

    async def start_pairing(self, address):
        if not self.on or not self.server or not self.server.started:
            raise HTTPException(409, "Turn phone access on first")
        available = self.addresses()
        if not available:
            raise HTTPException(503, "No private network address is available")
        base = address or available[0]
        if base not in available:
            raise HTTPException(422, "Choose one of the listed phone addresses")
        code = self._code()
        fp = self.fingerprint().replace(":", "").lower()
        url = f"{base}/pair#code={code}&fp={fp}"
        try:
            qr = self._qr(url)
        except Exception:
            raise HTTPException(503, "Phone access could not make a pairing QR code") from None
        self.pairing = {"code": code, "url": url, "qr": qr, "expires": time.time() + 300}
        self._event()
        return {key: self.pairing[key] for key in ("code", "url", "qr", "expires")}

    def pair(self, code, name, scope):
        # this runs on the event loop and does not wait for anything, so that no code works twice
        raw_address = str((scope.get("client") or ("unknown",))[0]).split("%", 1)[0]
        try:
            parsed_address = ipaddress.ip_address(raw_address)
            if getattr(parsed_address, "ipv4_mapped", None):
                parsed_address = parsed_address.ipv4_mapped
            address = str(parsed_address)
        except ValueError:
            address = raw_address
        limited = self._too_many(address)
        if limited:
            raise HTTPException(429, "Too many pairing attempts. Try again shortly.", headers={"Retry-After": str(limited)})
        paired = scope.get("recast.device")
        existing = next((device for device in self.devices if isinstance(paired, dict) and
                         device["id"] == paired.get("id")), None)
        if not self.on or (len(self.devices) >= 20 and existing is None):
            raise HTTPException(409, "Phone access is off or already has 20 phones")
        pairing = self.pairing
        entered = re.sub(r"[\s-]", "", code).upper()
        is_live = bool(pairing and time.time() <= pairing["expires"])
        if not is_live:
            self._misses.setdefault(address, []).append(time.monotonic())
            raise HTTPException(410, "That pairing code has expired. Make a new code in Settings → Phone.")
        if len(entered) != 8:
            entered = "????????"
        actual = pairing["code"]
        matches = hmac.compare_digest(entered.encode("ascii", "replace"), actual.encode("ascii"))
        if not matches:
            self._misses.setdefault(address, []).append(time.monotonic())
            raise HTTPException(401, "That pairing code is not valid")
        self.pairing = None
        token = secrets.token_urlsafe(32)
        now = time.time()
        if existing is None:
            device = {"id": uuid.uuid4().hex, "name": self._clean_name(name), "created": now,
                      "last_seen": now, "token_hash": hashlib.sha256(token.encode()).hexdigest()}
            self.devices.append(device)
        else:
            existing.update(name=self._clean_name(name), last_seen=now,
                            token_hash=hashlib.sha256(token.encode()).hexdigest())
            device = existing
        self._save()
        self._event()
        return token, {"id": device["id"], "name": device["name"]}

    async def remove(self, device_id, keep_task=None):
        device = next((d for d in self.devices if d["id"] == device_id), None)
        if device:
            self.devices.remove(device)
            self._online.pop(device_id, None)
            self._save()
            await self.gate.revoke(device_id, keep_task)
            self._event()
        return bool(device)


def add_routes(ctx):
    service = PhoneAccess(ctx)
    ctx.app.state.phone_access = service
    ctx.on_start.append(service.start)
    ctx.on_stop.append(service.shutdown)

    @ctx.app.get("/api/phone")
    def phones():
        return service.info()

    @ctx.app.put("/api/phone")
    async def switch(body: Switch):
        await service.set_enabled(body.on)
        return service.info()

    @ctx.app.post("/api/phone/pairing")
    async def create_pairing(body: PairStart):
        return await service.start_pairing(body.address)

    @ctx.app.delete("/api/phone/pairing", status_code=204)
    async def delete_pairing():
        service.pairing = None
        service._event()
        return Response(status_code=204)

    @ctx.app.post("/api/phone/pair")
    async def pair(body: PairRequest, request: Request, response: Response):
        token, device = service.pair(body.code, body.name, request.scope)
        if isinstance(request.scope.get("recast.device"), dict):
            await service.gate.revoke(device["id"], asyncio.current_task())
        response.set_cookie(COOKIE, token, max_age=10 * 365 * 24 * 60 * 60, httponly=True,
                            secure=True, samesite="strict", path="/")
        return {"token": token, "device": device}

    @ctx.app.get("/api/phone/me")
    def me(request: Request):
        device = request.scope.get("recast.device")
        import socket as socket_module
        return {"local": not request.scope.get("recast.phone") and device is None,
                "device": device, "computer": socket_module.gethostname()}

    @ctx.app.post("/api/phone/unpair", status_code=204)
    async def unpair(request: Request):
        device = request.scope.get("recast.device")
        if device:
            await service.remove(device["id"], asyncio.current_task())
        return Response(status_code=204)

    @ctx.app.patch("/api/phone/devices/{device_id}")
    async def rename(device_id: str, body: Rename):
        device = next((d for d in service.devices if d["id"] == device_id), None)
        if not device:
            raise HTTPException(404, "This phone is no longer paired")
        device["name"] = service._clean_name(body.name)
        service._save()
        service._event()
        return service.info()

    @ctx.app.delete("/api/phone/devices/{device_id}")
    async def remove(device_id: str):
        if not await service.remove(device_id):
            raise HTTPException(404, "This phone is no longer paired")
        return service.info()

    # The LAN server receives only a wrapped application, never a second lifespan.
