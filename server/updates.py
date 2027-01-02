"""GitHub update checks and verified Windows installer downloads."""
from __future__ import annotations

import ctypes
import hashlib
import http.client
import json
import os
import re
import shutil
import struct
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from . import changelog, is_standalone

OWNER = "rishabh4496"
REPOSITORY = "recast"
API_ROOT = f"https://api.github.com/repos/{OWNER}/{REPOSITORY}"
LATEST_RELEASE_URL = f"{API_ROOT}/releases/latest"
RELEASES_URL = f"{API_ROOT}/releases?per_page=30"
API_VERSION = "2022-11-28"
MAX_RELEASE_JSON_BYTES = 2 * 1024 * 1024
MAX_ASSET_BYTES = 2_000_000_000
MAX_UPDATE_BYTES = 16_000_000_000
MAX_DOWNLOAD_ATTEMPTS = 3
SHA256 = re.compile(r"^sha256:([0-9a-f]{64})$")
VERSION = re.compile(r"^(\d+(?:\.\d+){1,3})$", re.ASCII)
ASSET_NAME = re.compile(
    r"^Recast-(Online-Setup|Setup|Patch)-v(\d+(?:\.\d+){1,3})"
    r"(?:-from-v(\d+(?:\.\d+){1,3}))?"
    r"(?:-(\d+))?\.(exe|bin)$",
    re.IGNORECASE | re.ASCII,
)
PORTABLE_ASSET_NAME = re.compile(r"^Recast-Portable-v(\d+(?:\.\d+){1,3})-win64\.7z\.(\d{3})$", re.IGNORECASE | re.ASCII)
REDIRECT_HOSTS = {
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
}


class UpdateError(RuntimeError):
    """A safe, user-displayable updater failure."""


class _SignatureUpdateError(UpdateError):
    """An update rejection that carries the signature result for the UI."""

    def __init__(self, message: str, signature: dict):
        super().__init__(message)
        self.signature = signature


def _signature_result(status="error", *, signed=False, trusted=False, publisher=None,
                      thumbprint=None, message="Authenticode verification failed.") -> dict:
    return {
        "status": status,
        "signed": bool(signed),
        "trusted": bool(trusted),
        "publisher": publisher,
        "thumbprint": thumbprint,
        "message": str(message),
    }


def _normalize_thumbprint(value) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = re.sub(r"[\s:]", "", value).upper()
    if len(normalized) not in (40, 64) or not re.fullmatch(r"[0-9A-F]+", normalized):
        return None
    return normalized


def _pe_has_embedded_signature(path: Path) -> bool | None:
    """Read the PE security directory to distinguish unsigned from malformed files."""
    try:
        size = path.stat().st_size
        with path.open("rb") as source:
            if source.read(2) != b"MZ":
                return None
            source.seek(0x3C)
            raw = source.read(4)
            if len(raw) != 4:
                return None
            pe_offset = struct.unpack("<I", raw)[0]
            if pe_offset > size - 24:
                return None
            source.seek(pe_offset)
            if source.read(4) != b"PE\0\0":
                return None
            source.seek(pe_offset + 20)
            optional_size_raw = source.read(2)
            if len(optional_size_raw) != 2:
                return None
            optional_size = struct.unpack("<H", optional_size_raw)[0]
            optional_offset = pe_offset + 24
            if optional_size < 2 or optional_offset + optional_size > size:
                return None
            source.seek(optional_offset)
            magic_raw = source.read(2)
            if len(magic_raw) != 2:
                return None
            magic = struct.unpack("<H", magic_raw)[0]
            if magic == 0x10B:
                directory_count_offset, directories_offset = 92, 96
            elif magic == 0x20B:
                directory_count_offset, directories_offset = 108, 112
            else:
                return None
            if optional_size < directories_offset + 5 * 8:
                return None
            source.seek(optional_offset + directory_count_offset)
            count_raw = source.read(4)
            if len(count_raw) != 4 or struct.unpack("<I", count_raw)[0] < 5:
                return False
            source.seek(optional_offset + directories_offset + 4 * 8)
            directory = source.read(8)
            if len(directory) != 8:
                return None
            cert_offset, cert_size = struct.unpack("<II", directory)
            if cert_offset == 0 and cert_size == 0:
                return False
            # A partial or out-of-bounds certificate directory is still evidence of
            # a signature attempt; WinVerifyTrust must reject it as malformed.
            if cert_offset == 0 or cert_size == 0 or cert_offset + cert_size > size:
                return True
            return True
    except OSError:
        return None


def _wintrust_status(status: int, last_error: int) -> str:
    value = status & 0xFFFFFFFF
    error = last_error & 0xFFFFFFFF
    if value == 0:
        return "valid"
    if value == 0x800B0100:  # TRUST_E_NOSIGNATURE
        return "unsigned" if error in (0, 0x800B0100) else "invalid"
    if value == 0x800B010C:  # CERT_E_REVOKED
        return "revoked"
    if value in (0x800B010E, 0x80092013):  # CERT_E_REVOCATION_FAILURE, CRYPT_E_REVOCATION_OFFLINE
        return "error"
    if value in (0x800B0109, 0x800B010A, 0x800B0101, 0x800B0114):
        return "untrusted"
    if value in (0x80096010, 0x8009200D):
        return "invalid"
    return "invalid"


def _windows_signer_details(path: Path) -> tuple[dict, dict[str, str]]:
    """Verify a file and return the public signature result plus SHA-1/SHA-256 pins."""
    if os.name != "nt":
        return (_signature_result(message="Authenticode verification is only available on Windows."), {})

    class _Guid(ctypes.Structure):
        _fields_ = [
            ("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16), ("Data3", ctypes.c_uint16),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    class _WinTrustFileInfo(ctypes.Structure):
        _fields_ = [
            ("cbStruct", ctypes.c_uint32), ("pcwszFilePath", ctypes.c_wchar_p),
            ("hFile", ctypes.c_void_p), ("pgKnownSubject", ctypes.POINTER(_Guid)),
        ]

    class _WinTrustData(ctypes.Structure):
        _fields_ = [
            ("cbStruct", ctypes.c_uint32), ("pPolicyCallbackData", ctypes.c_void_p),
            ("pSIPClientData", ctypes.c_void_p), ("dwUIChoice", ctypes.c_uint32),
            ("fdwRevocationChecks", ctypes.c_uint32), ("dwUnionChoice", ctypes.c_uint32),
            ("pFile", ctypes.POINTER(_WinTrustFileInfo)), ("dwStateAction", ctypes.c_uint32),
            ("hWVTStateData", ctypes.c_void_p), ("pwszURLReference", ctypes.c_wchar_p),
            ("dwProvFlags", ctypes.c_uint32), ("dwUIContext", ctypes.c_uint32),
            ("pSignatureSettings", ctypes.c_void_p),
        ]

    class _Blob(ctypes.Structure):
        _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

    class _AlgorithmIdentifier(ctypes.Structure):
        _fields_ = [("pszObjId", ctypes.c_char_p), ("Parameters", _Blob)]

    class _BitBlob(ctypes.Structure):
        _fields_ = [
            ("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
            ("cUnusedBits", ctypes.c_uint32),
        ]

    class _CertInfo(ctypes.Structure):
        _fields_ = [
            ("dwVersion", ctypes.c_uint32), ("SerialNumber", _Blob),
            ("SignatureAlgorithm", _AlgorithmIdentifier), ("Issuer", _Blob),
            ("NotBefore", ctypes.c_ubyte * 8), ("NotAfter", ctypes.c_ubyte * 8),
            ("Subject", _Blob), ("SubjectPublicKeyInfoAlgorithm", _AlgorithmIdentifier),
            ("SubjectPublicKey", _BitBlob), ("IssuerUniqueId", _BitBlob),
            ("SubjectUniqueId", _BitBlob), ("cExtension", ctypes.c_uint32),
            ("rgExtension", ctypes.c_void_p),
        ]

    class _CertContext(ctypes.Structure):
        _fields_ = [
            ("dwCertEncodingType", ctypes.c_uint32),
            ("pbCertEncoded", ctypes.POINTER(ctypes.c_ubyte)),
            ("cbCertEncoded", ctypes.c_uint32), ("pCertInfo", ctypes.POINTER(_CertInfo)),
            ("hCertStore", ctypes.c_void_p),
        ]

    class _CmsgSignerInfo(ctypes.Structure):
        _fields_ = [
            ("dwVersion", ctypes.c_uint32), ("Issuer", _Blob), ("SerialNumber", _Blob),
            ("HashAlgorithm", _AlgorithmIdentifier), ("HashEncryptionAlgorithm", _AlgorithmIdentifier),
            ("EncryptedHash", _Blob), ("AuthAttrsCount", ctypes.c_uint32), ("AuthAttrs", ctypes.c_void_p),
            ("UnauthAttrsCount", ctypes.c_uint32), ("UnauthAttrs", ctypes.c_void_p),
        ]

    def query_signer() -> tuple[str | None, bytes | None, int | None]:
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        crypt32.CryptQueryObject.argtypes = [
            ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32),
            ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p),
        ]
        crypt32.CryptQueryObject.restype = ctypes.c_int
        crypt32.CryptMsgGetParam.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
                                              ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
        crypt32.CryptMsgGetParam.restype = ctypes.c_int
        crypt32.CertFindCertificateInStore.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
            ctypes.POINTER(_CertContext),
        ]
        crypt32.CertFindCertificateInStore.restype = ctypes.POINTER(_CertContext)
        crypt32.CertGetNameStringW.argtypes = [
            ctypes.POINTER(_CertContext), ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
            ctypes.c_wchar_p, ctypes.c_uint32,
        ]
        crypt32.CertGetNameStringW.restype = ctypes.c_uint32
        crypt32.CertFreeCertificateContext.argtypes = [ctypes.POINTER(_CertContext)]
        crypt32.CertFreeCertificateContext.restype = ctypes.c_int
        crypt32.CertCloseStore.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        crypt32.CertCloseStore.restype = ctypes.c_int
        crypt32.CryptMsgClose.argtypes = [ctypes.c_void_p]
        crypt32.CryptMsgClose.restype = ctypes.c_int

        encoding = ctypes.c_uint32()
        content_type = ctypes.c_uint32()
        format_type = ctypes.c_uint32()
        store = ctypes.c_void_p()
        message = ctypes.c_void_p()
        context = ctypes.c_void_p()
        # CERT_QUERY_OBJECT_FILE=1; PKCS7_SIGNED_EMBED=0x400; format flags ALL=0x0E.
        found = crypt32.CryptQueryObject(
            1, str(path), 0x400, 0x0E, 0, ctypes.byref(encoding), ctypes.byref(content_type),
            ctypes.byref(format_type), ctypes.byref(store), ctypes.byref(message), ctypes.byref(context),
        )
        if not found:
            return None, None, ctypes.get_last_error()
        certificate = None
        try:
            signer_size = ctypes.c_uint32()
            if not crypt32.CryptMsgGetParam(message, 6, 0, None, ctypes.byref(signer_size)) or not signer_size.value:
                return None, None, ctypes.get_last_error()
            signer_buffer = ctypes.create_string_buffer(signer_size.value)
            if not crypt32.CryptMsgGetParam(message, 6, 0, signer_buffer, ctypes.byref(signer_size)):
                return None, None, ctypes.get_last_error()
            signer = _CmsgSignerInfo.from_buffer_copy(signer_buffer.raw[:ctypes.sizeof(_CmsgSignerInfo)])
            cert_info = _CertInfo()
            cert_info.dwVersion = 0
            cert_info.SerialNumber = signer.SerialNumber
            cert_info.Issuer = signer.Issuer
            # CERT_FIND_SUBJECT_CERT = CERT_COMPARE_SUBJECT_CERT (11) << 16.
            certificate = crypt32.CertFindCertificateInStore(
                store, encoding.value, 0, 0x000B0000, ctypes.byref(cert_info), None,
            )
            if not certificate:
                return None, None, ctypes.get_last_error()
            cert = certificate.contents
            der = ctypes.string_at(cert.pbCertEncoded, cert.cbCertEncoded)
            name_len = crypt32.CertGetNameStringW(certificate, 4, 0, None, None, 0)
            publisher = None
            if name_len > 1:
                name = ctypes.create_unicode_buffer(name_len)
                if crypt32.CertGetNameStringW(certificate, 4, 0, None, name, name_len):
                    publisher = name.value or None
            return publisher, der, None
        finally:
            if certificate:
                crypt32.CertFreeCertificateContext(certificate)
            if message:
                crypt32.CryptMsgClose(message)
            if store:
                crypt32.CertCloseStore(store, 0)

    try:
        path = Path(path)
        wintrust = ctypes.WinDLL("wintrust", use_last_error=True)
        action = _Guid(0x00AAC56B, 0xCD44, 0x11D0, (ctypes.c_ubyte * 8)(0x8C, 0xC2, 0x00, 0xC0, 0x4F, 0xC2, 0x95, 0xEE))
        file_info = _WinTrustFileInfo(ctypes.sizeof(_WinTrustFileInfo), str(path), None, None)
        trust_data = _WinTrustData(
            ctypes.sizeof(_WinTrustData), None, None, 2, 1, 1, ctypes.pointer(file_info),
            1, None, None, 0, 0, None,
        )
        wintrust.WinVerifyTrust.argtypes = [ctypes.c_void_p, ctypes.POINTER(_Guid), ctypes.POINTER(_WinTrustData)]
        wintrust.WinVerifyTrust.restype = ctypes.c_long
        status = None
        last_error = 0
        try:
            status = int(wintrust.WinVerifyTrust(None, ctypes.byref(action), ctypes.byref(trust_data)))
            last_error = ctypes.get_last_error()
        finally:
            trust_data.dwStateAction = 2  # WTD_STATEACTION_CLOSE, even after a failed verification.
            wintrust.WinVerifyTrust(None, ctypes.byref(action), ctypes.byref(trust_data))

        mapped = _wintrust_status(status, last_error)
        if mapped == "unsigned":
            # A no-signature HRESULT is not enough if the PE contains a malformed
            # certificate table. CryptQueryObject's no-match result is definitive.
            pe_signature = _pe_has_embedded_signature(path)
            publisher, der, query_error = query_signer()
            no_match = der is None and query_error in (0x80092009, 0x80092004, 0x800B0100)
            if pe_signature is False:
                mapped = "unsigned"
            elif pe_signature is True:
                mapped = "invalid"
            elif no_match:
                mapped = "unsigned"
            elif der is not None:
                mapped = "invalid"
            else:
                mapped = "error"
            if mapped == "unsigned":
                return _signature_result("unsigned", message="No embedded Authenticode signature was found."), {}

        if mapped != "valid":
            messages = {
                "invalid": "The installer has an invalid or malformed Authenticode signature.",
                "untrusted": "The installer signer certificate is not trusted or has expired.",
                "revoked": "The installer signer certificate has been revoked.",
                "error": (
                    "Windows could not reach the certificate revocation server. Check your network and try again."
                    if (status & 0xFFFFFFFF) in (0x800B010E, 0x80092013)
                    else "Authenticode verification could not be completed."
                ),
            }
            return _signature_result(mapped, signed=True, message=messages.get(mapped, messages["invalid"])), {}

        publisher, der, query_error = query_signer()
        if der is None:
            return _signature_result("error", signed=True, message="Windows verified the signature but its signer certificate could not be read."), {}
        thumbprints = {
            "sha1": hashlib.sha1(der).hexdigest().upper(),
            "sha256": hashlib.sha256(der).hexdigest().upper(),
        }
        result = _signature_result(
            "valid", signed=True, trusted=True, publisher=publisher,
            thumbprint=thumbprints["sha256"], message=f"Verified signature · {publisher or 'unknown publisher'}",
        )
        return result, thumbprints
    except Exception as exc:
        return _signature_result("error", signed=True, message=f"Authenticode verification failed: {exc}"), {}


def verify_authenticode(path: Path) -> dict:
    """Verify a Windows PE's embedded Authenticode signature with WinVerifyTrust."""
    if os.name != "nt":
        return _signature_result(message="Authenticode verification is only available on Windows.")
    return _windows_signer_details(Path(path))[0]


def parse_version(value: str) -> tuple[int, ...]:
    if not isinstance(value, str) or not VERSION.fullmatch(value):
        raise UpdateError("GitHub returned a release version that is not numeric.")
    parts = [int(part) for part in value.split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def compare_versions(left: str, right: str) -> int:
    a, b = parse_version(left), parse_version(right)
    width = max(len(a), len(b))
    a += (0,) * (width - len(a))
    b += (0,) * (width - len(b))
    return (a > b) - (a < b)


def _checked_asset(raw: dict) -> dict | None:
    if not isinstance(raw, dict):
        raise UpdateError("GitHub returned an invalid release asset entry.")
    name = raw.get("name")
    match = ASSET_NAME.fullmatch(name) if isinstance(name, str) else None
    if not match:
        return None
    asset_id = raw.get("id")
    size = raw.get("size")
    digest = raw.get("digest")
    if isinstance(asset_id, bool) or not isinstance(asset_id, int) or asset_id <= 0:
        raise UpdateError(f"GitHub returned an invalid asset ID for {name}.")
    if isinstance(size, bool) or not isinstance(size, int) or not 0 < size < MAX_ASSET_BYTES:
        raise UpdateError(f"The release asset {name} is missing a valid size or exceeds GitHub's per-file limit.")
    parsed_digest = SHA256.fullmatch(digest) if isinstance(digest, str) else None
    if not parsed_digest:
        raise UpdateError(f"GitHub did not publish a valid SHA-256 digest for {name}.")
    expected_url = f"{API_ROOT}/releases/assets/{asset_id}"
    if raw.get("url") != expected_url:
        raise UpdateError(f"GitHub returned an invalid download URL for {name}.")
    kind, version, base, part, extension = match.groups()
    if kind.lower() == "patch" and not base:
        raise UpdateError(f"The patch asset {name} does not declare its base version.")
    if kind.lower() != "patch" and base:
        raise UpdateError(f"The release asset {name} has an unexpected base version.")
    return {
        "name": name,
        "id": asset_id,
        "size": size,
        "sha256": parsed_digest.group(1),
        "url": expected_url,
        "kind": kind.lower(),
        "version": version,
        "base_version": base,
        "part": int(part) if part else 0,
        "extension": extension.lower(),
    }


def _group_assets(assets: list[dict]) -> list[dict]:
    groups: dict[tuple[str, str, str | None], list[dict]] = {}
    for raw in assets:
        checked = _checked_asset(raw)
        if checked is None:
            continue
        key = (checked["kind"], checked["version"], checked["base_version"])
        groups.setdefault(key, []).append(checked)

    result = []
    for (kind, version, base), items in groups.items():
        executables = [item for item in items if item["extension"] == "exe"]
        parts = sorted((item for item in items if item["extension"] == "bin"), key=lambda item: item["part"])
        if len(executables) != 1:
            continue
        # The online installer is one file that fetches the rest itself. Every
        # other installer comes with its slices, so none means a partial upload.
        if bool(parts) == (kind == "online-setup"):
            continue
        if [item["part"] for item in parts] != list(range(1, len(parts) + 1)):
            continue
        selected = [executables[0], *parts]
        total = sum(item["size"] for item in selected)
        if total <= MAX_UPDATE_BYTES:
            result.append({
                "kind": kind,
                "version": version,
                "base_version": base,
                "assets": selected,
                "size": total,
                "executable": executables[0]["name"],
            })
    return result


def select_update(release: dict, current_version: str, *, allow_patch: bool = True) -> dict | None:
    """Validate release assets and select exact-base patch only when it saves 35%."""
    if release.get("draft") is True or release.get("prerelease") is True:
        raise UpdateError("Only published stable releases can update Recast.")
    tag = release.get("tag_name")
    version = tag[1:] if isinstance(tag, str) and tag.startswith("v") else tag
    parse_version(version)
    if compare_versions(version, current_version) <= 0:
        return None
    raw_assets = release.get("assets")
    if not isinstance(raw_assets, list) or len(raw_assets) > 512:
        raise UpdateError("GitHub returned an invalid release asset list.")
    groups = _group_assets(raw_assets)
    # A release named v1.1 may carry an installer named v1.1.0: compare numbers.
    current = [group for group in groups if compare_versions(group["version"], version) == 0]
    # A complete offline installer wins over the online one when both are there.
    full = next((group for kind in ("setup", "online-setup") for group in current if group["kind"] == kind), None)
    if full is None:
        raise UpdateError(f"The release v{version} does not contain a complete Windows setup installer.")
    patch = next((group for group in current
                  if group["kind"] == "patch"
                  and parse_version(group["base_version"]) == parse_version(current_version)), None)
    chosen = patch if allow_patch and patch and patch["size"] <= int(full["size"] * 0.65) else full
    url = release.get("html_url")
    if not isinstance(url, str) or not url.startswith(f"https://github.com/{OWNER}/{REPOSITORY}/releases/"):
        url = f"https://github.com/{OWNER}/{REPOSITORY}/releases"
    return {
        "available": True,
        "version": version,
        "method": "patch" if chosen is patch else "full",
        "size": chosen["size"],
        "release_url": url,
        "notes": str(release.get("body") or "")[:6000],
        "assets": chosen["assets"],
        "executable": chosen["executable"],
    }


def _portable_size(release: dict, version: str) -> int | None:
    raw_assets = release.get("assets")
    if not isinstance(raw_assets, list):
        return None
    parts = {}
    for raw in raw_assets:
        if not isinstance(raw, dict):
            continue
        name = raw.get("name")
        match = PORTABLE_ASSET_NAME.fullmatch(name) if isinstance(name, str) else None
        if not match or parse_version(match.group(1)) != parse_version(version):
            continue
        part = int(match.group(2))
        size = raw.get("size")
        if part in parts or isinstance(size, bool) or not isinstance(size, int) or not 0 < size < MAX_ASSET_BYTES:
            return None
        parts[part] = size
    if not parts or sorted(parts) != list(range(1, len(parts) + 1)):
        return None
    total = sum(parts.values())
    return total if total <= MAX_UPDATE_BYTES else None


def release_entry(release: dict, current_version: str) -> dict | None:
    """One release newer than this copy, as the version history shows it. None for any other."""
    if not isinstance(release, dict) or release.get("draft") is True or release.get("prerelease") is True:
        return None
    tag = release.get("tag_name")
    version = tag[1:] if isinstance(tag, str) and tag.startswith("v") else tag
    if not isinstance(version, str) or not VERSION.fullmatch(version) or compare_versions(version, current_version) <= 0:
        return None
    published = release.get("published_at")
    return {
        "version": version,
        "date": published[:10] if isinstance(published, str) else None,
        "sections": changelog.parse_sections(str(release.get("body") or "")[:20000]),
    }


def newer_releases(releases: list, current_version: str) -> list[dict]:
    """Every release this copy does not have yet, newest first."""
    found = [entry for release in releases if (entry := release_entry(release, current_version))]
    return sorted(found, key=lambda entry: parse_version(entry["version"]), reverse=True)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class _GitHubAssetRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urlsplit(newurl)
        if (parsed.scheme != "https" or parsed.hostname not in REDIRECT_HOSTS
                or parsed.username or parsed.password or parsed.port not in (None, 443)):
            raise UpdateError("GitHub returned an unsafe installer download address.")
        redirected_headers = {"Accept": "application/octet-stream", "User-Agent": "Recast-Windows-Updater"}
        range_header = req.get_header("Range")
        if range_header:
            redirected_headers["Range"] = range_header
        return urllib.request.Request(newurl, headers=redirected_headers)


class GitHubReleaseClient:
    def _json_opener(self):
        return urllib.request.build_opener(_NoRedirect)

    def latest_release(self) -> dict:
        release = self._read_json(LATEST_RELEASE_URL)
        if not isinstance(release, dict):
            raise UpdateError("GitHub returned invalid release information.")
        return release

    def releases(self) -> list:
        releases = self._read_json(RELEASES_URL)
        if not isinstance(releases, list):
            raise UpdateError("GitHub returned invalid release information.")
        return releases

    def _read_json(self, url: str):
        request = urllib.request.Request(url, headers={
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": API_VERSION,
            "User-Agent": "Recast-Windows-Updater",
        })
        try:
            with self._json_opener().open(request, timeout=25) as response:
                if response.status != 200:
                    raise UpdateError(f"GitHub update check failed (HTTP {response.status}).")
                body = response.read(MAX_RELEASE_JSON_BYTES + 1)
                if len(body) > MAX_RELEASE_JSON_BYTES:
                    raise UpdateError("GitHub's release information was too large to read safely.")
        except urllib.error.HTTPError as exc:
            # GitHub allows a limited number of unsigned requests per hour and network.
            if exc.code in (403, 429):
                raise UpdateError("GitHub is limiting requests from this network. Try again in an hour.") from exc
            raise UpdateError(f"GitHub update check failed (HTTP {exc.code}). Try again later.") from exc
        except (http.client.HTTPException, urllib.error.URLError, TimeoutError, OSError) as exc:
            raise UpdateError("Could not reach GitHub. Check the connection and try again.") from exc
        try:
            return json.loads(body)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise UpdateError("GitHub returned invalid release information.") from exc

    def download_asset(self, asset: dict, destination: Path, progress) -> None:
        opener = urllib.request.build_opener(_GitHubAssetRedirect)
        partial = destination.with_suffix(destination.suffix + ".part")
        last_error = None
        for attempt in range(MAX_DOWNLOAD_ATTEMPTS):
            try:
                offset = partial.stat().st_size
            except FileNotFoundError:
                offset = 0
            if offset >= asset["size"] or offset > MAX_ASSET_BYTES:
                partial.unlink(missing_ok=True)
                offset = 0

            headers = {
                "Accept": "application/octet-stream",
                "X-GitHub-Api-Version": API_VERSION,
                "User-Agent": "Recast-Windows-Updater",
            }
            if offset:
                headers["Range"] = f"bytes={offset}-"
            request = urllib.request.Request(asset["url"], headers=headers)
            try:
                with opener.open(request, timeout=60) as response:
                    status = response.status
                    append = False
                    if offset and status == 206:
                        match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
                        if (not match or int(match.group(1)) != offset
                                or int(match.group(3)) != asset["size"]
                                or not int(match.group(1)) <= int(match.group(2)) < int(match.group(3))):
                            partial.unlink(missing_ok=True)
                            last_error = UpdateError(f"GitHub returned an invalid byte range for {asset['name']}.")
                            continue
                        append = True
                    elif status != 200:
                        raise UpdateError(f"GitHub returned HTTP {status} for {asset['name']}.")

                    if not append:
                        offset = 0
                    digest = hashlib.sha256()
                    if append:
                        with partial.open("rb") as prefix:
                            for chunk in iter(lambda: prefix.read(4 * 1024 * 1024), b""):
                                digest.update(chunk)
                    copied = offset
                    exceeded = False
                    with partial.open("ab" if append else "wb") as output:
                        while True:
                            chunk = response.read(4 * 1024 * 1024)
                            if not chunk:
                                break
                            copied += len(chunk)
                            if copied > asset["size"] or copied > MAX_ASSET_BYTES:
                                exceeded = True
                                break
                            digest.update(chunk)
                            output.write(chunk)
                            progress(copied, asset["size"], asset["name"])
                        if not exceeded:
                            output.flush()
                            os.fsync(output.fileno())
                    if exceeded:
                        partial.unlink(missing_ok=True)
                        raise UpdateError(f"The download for {asset['name']} exceeded GitHub's published size.")
                if copied != asset["size"]:
                    last_error = UpdateError(f"The download for {asset['name']} was incomplete.")
                    if attempt + 1 < MAX_DOWNLOAD_ATTEMPTS:
                        continue
                    partial.unlink(missing_ok=True)
                    raise last_error
                if digest.hexdigest() != asset["sha256"]:
                    partial.unlink(missing_ok=True)
                    last_error = UpdateError(f"The download for {asset['name']} failed its SHA-256 check.")
                    if attempt + 1 < MAX_DOWNLOAD_ATTEMPTS:
                        continue
                    raise last_error
                os.replace(partial, destination)
                return
            except urllib.error.HTTPError as exc:
                if exc.code == 416 and offset:
                    partial.unlink(missing_ok=True)
                    last_error = exc
                    continue
                if exc.code in (408, 429) or exc.code >= 500:
                    last_error = exc
                    if attempt + 1 < MAX_DOWNLOAD_ATTEMPTS:
                        time.sleep(0.25 * (attempt + 1))
                        continue
                raise UpdateError(f"The download for {asset['name']} failed (HTTP {exc.code}).") from exc
            except (http.client.HTTPException, urllib.error.URLError, TimeoutError, OSError) as exc:
                last_error = exc
                if attempt + 1 < MAX_DOWNLOAD_ATTEMPTS:
                    time.sleep(0.25 * (attempt + 1))
                    continue
                raise UpdateError(f"The download for {asset['name']} failed after {MAX_DOWNLOAD_ATTEMPTS} attempts.") from exc
        raise UpdateError(f"The download for {asset['name']} failed after {MAX_DOWNLOAD_ATTEMPTS} attempts.") from last_error


class UpdateManager:
    PINOKIO_MESSAGE = "This copy of Recast runs in Pinokio. Use Pinokio's Update button to update it."
    PORTABLE_MESSAGE = "Portable copies update by downloading the new Portable archive from GitHub Releases."

    def __init__(self, data_dir: Path, current_version: str, client=None, *,
                 allow_patch: bool = True, signature_verifier=None):
        self.data_dir = Path(data_dir)
        self.current_version = current_version
        self.client = client or GitHubReleaseClient()
        self.allow_patch = allow_patch
        self.signature_verifier = signature_verifier if signature_verifier is not None else verify_authenticode
        standalone = is_standalone()
        portable = os.environ.get("RECAST_PORTABLE", "").strip().lower() in {"1", "true", "yes", "on"}
        self.install_mode = "standalone" if standalone and not portable else "portable" if standalone else "pinokio"
        self.can_install_in_app = self.install_mode == "standalone"
        self.lock = threading.RLock()
        self.update = None
        self.state = {"state": "idle", "done": 0, "total": 0, "filename": None,
                      "message": None, "signature": None}
        self.installer_path = None
        self.thread = None
        # Earlier versions saved a GitHub token here. Nothing reads it now, so do not keep it.
        try:
            (self.data_dir / "github-update-token.dpapi").unlink(missing_ok=True)
        except OSError:
            pass

    def status(self) -> dict:
        with self.lock:
            return {
                "current_version": self.current_version,
                "install_mode": self.install_mode,
                "can_install_in_app": self.can_install_in_app,
                "update": self.update,
                "download": dict(self.state),
            }

    def _candidate(self, release: dict) -> dict | None:
        if self.install_mode == "pinokio":
            return None
        if self.install_mode == "portable":
            setup = select_update(release, self.current_version, allow_patch=False)
            if setup is None:
                return None
            archive_size = _portable_size(release, setup["version"])
            return {
                "available": True,
                "version": setup["version"],
                "method": "portable",
                "size": archive_size or setup["size"],
                "portable_size": archive_size,
                "setup_size": setup["size"],
                "release_url": setup["release_url"],
                "notes": setup["notes"],
            }
        return select_update(release, self.current_version, allow_patch=self.allow_patch)

    def _apply_release(self, release: dict) -> dict:
        return self._apply_candidate(self._candidate(release))

    def _apply_candidate(self, candidate: dict | None) -> dict:
        with self.lock:
            # Do not switch the selected release while an asset group is being
            # downloaded. A check from the About page or background poll may run
            # concurrently with that worker.
            if self.state["state"] == "downloading":
                return self.status()
            preserve_ready = (
                self.state["state"] == "ready"
                and self.installer_path is not None
                and self.installer_path.is_file()
                and self.update is not None
                and candidate is not None
                and self.update.get("version") == candidate.get("version")
                and self.update.get("method") == candidate.get("method")
                and self.update.get("assets") == candidate.get("assets")
            )
            self.update = candidate
            if not preserve_ready:
                self.installer_path = None
                self.state = {"state": "idle", "done": 0,
                              "total": candidate["size"] if candidate else 0,
                              "filename": None,
                              "message": None if candidate else "Recast is up to date.",
                              "signature": None}
        return self.status()

    def check(self) -> dict:
        if self.install_mode == "pinokio":
            with self.lock:
                self.update = None
                return self.status()
        release = self.client.latest_release()
        candidate = self._candidate(release)
        if candidate:
            candidate["releases"] = self._newer_than_current(release)
        return self._apply_candidate(candidate)

    def _newer_than_current(self, latest: dict) -> list[dict]:
        """The notes of every release that would be new here. The latest one alone if the list cannot be read."""
        try:
            found = newer_releases(self.client.releases(), self.current_version)
        except (UpdateError, AttributeError):
            found = []
        return found or newer_releases([latest], self.current_version)

    def history(self) -> dict:
        """Every version: those this copy has, from its own changelog, and those waiting on GitHub."""
        with self.lock:
            newer = list((self.update or {}).get("releases") or [])
        versions = [dict(entry, newer=True, installed=False) for entry in newer]
        for entry in changelog.bundled():
            if not VERSION.fullmatch(entry["version"]):
                continue
            ahead = compare_versions(entry["version"], self.current_version)
            if ahead <= 0:
                versions.append(dict(entry, newer=False, installed=ahead == 0))
        return {"current_version": self.current_version, "versions": versions}

    def start_download(self) -> dict:
        if self.install_mode == "pinokio":
            raise UpdateError(self.PINOKIO_MESSAGE)
        if self.install_mode == "portable":
            raise UpdateError(self.PORTABLE_MESSAGE)
        with self.lock:
            if self.state["state"] == "downloading":
                return self.status()
            if (self.state["state"] == "ready" and self.installer_path is not None
                    and self.installer_path.is_file()):
                return self.status()
        if self.update is None:
            self.check()
        with self.lock:
            if self.state["state"] == "downloading":
                return self.status()
            if (self.state["state"] == "ready" and self.installer_path is not None
                    and self.installer_path.is_file()):
                return self.status()
            if self.update is None:
                raise UpdateError("Recast is already up to date.")
            update = self.update
            if self.thread and self.thread.is_alive():
                raise UpdateError("An update download is already running.")
            folder = self.data_dir / "updates"
            try:
                folder.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise UpdateError("Could not prepare the update download folder.") from exc
            self._remove_old_partials(folder)
            try:
                free = shutil.disk_usage(folder).free
            except OSError as exc:
                raise UpdateError("Could not check free space for the update download.") from exc
            if free < update["size"] + 128 * 1024 * 1024:
                raise UpdateError("There is not enough free space for this update and its installer files.")
            self._remove_old_installers(folder)
            self.state = {"state": "downloading", "done": 0, "total": update["size"],
                          "filename": None, "message": None, "signature": None}
            self.installer_path = None
            self.thread = threading.Thread(target=self._download_worker, args=(update,),
                                           name="recast-update-download", daemon=True)
            self.thread.start()
        return self.status()

    @staticmethod
    def _remove_old_partials(folder: Path) -> None:
        """Discard resumable fragments left by a previous failed updater run."""
        try:
            entries = list(folder.iterdir())
        except OSError as exc:
            raise UpdateError("Could not read the update folder. Close Recast and try again.") from exc
        for path in entries:
            if path.is_file() and path.name.endswith(".part") and ASSET_NAME.fullmatch(path.name[:-5]):
                try:
                    path.unlink()
                except OSError as exc:
                    raise UpdateError("Could not clear an incomplete update download. Close Recast and try again.") from exc

    @staticmethod
    def _remove_old_installers(folder: Path) -> None:
        """Bound disk use to one downloaded release while leaving unrelated files alone."""
        try:
            entries = list(folder.iterdir())
        except OSError as exc:
            raise UpdateError("Could not read the update folder. Close Recast and try again.") from exc
        for path in entries:
            if not path.is_file():
                continue
            candidate = path.name[:-5] if path.name.endswith(".part") else path.name
            if ASSET_NAME.fullmatch(candidate):
                try:
                    path.unlink()
                except OSError as exc:
                    raise UpdateError("Could not clear an older installer from the update folder. Close it and try again.") from exc

    def _remove_download_assets(self, update: dict) -> None:
        folder = self.data_dir / "updates"
        try:
            base = folder.resolve()
        except OSError:
            return
        for asset in update.get("assets", []):
            name = asset.get("name")
            if not isinstance(name, str) or not ASSET_NAME.fullmatch(name):
                continue
            for path in (folder / name, folder / f"{name}.part"):
                try:
                    if path.resolve().parent == base:
                        path.unlink(missing_ok=True)
                except OSError:
                    pass

    def _run_signature_verifier(self, path: Path) -> tuple[dict, dict[str, str]]:
        try:
            if self.signature_verifier is verify_authenticode:
                result, thumbprints = _windows_signer_details(Path(path))
            else:
                result = self.signature_verifier(Path(path))
                thumbprints = {}
        except Exception as exc:
            result = _signature_result("error", signed=True,
                                       message=f"Authenticode verification failed: {exc}")
            thumbprints = {}
        if not isinstance(result, dict):
            result = _signature_result("error", signed=True,
                                       message="The Authenticode verifier returned an invalid result.")
            thumbprints = {}
        status = result.get("status")
        if status not in {"valid", "unsigned", "invalid", "untrusted", "revoked", "mismatch", "error"}:
            status = "error"
        thumbprint = _normalize_thumbprint(result.get("thumbprint"))
        if thumbprint:
            thumbprints.setdefault("sha1" if len(thumbprint) == 40 else "sha256", thumbprint)
        signature = _signature_result(
            status,
            signed=result.get("signed", status != "unsigned"),
            trusted=result.get("trusted", status == "valid"),
            publisher=result.get("publisher") if isinstance(result.get("publisher"), str) else None,
            thumbprint=thumbprint,
            message=result.get("message") or "Authenticode verification failed.",
        )
        extra_sha1 = _normalize_thumbprint(result.get("sha1_thumbprint"))
        if extra_sha1 and len(extra_sha1) == 40:
            thumbprints["sha1"] = extra_sha1
        return signature, thumbprints

    def _expected_signer_policy(self) -> set[str] | None:
        configured = os.environ.get("RECAST_UPDATE_SIGNER_THUMBPRINT", "")
        if configured.strip():
            raw_pins = configured.split(",")
            pins = {_normalize_thumbprint(value) for value in raw_pins}
            if None in pins or not pins:
                raise UpdateError("RECAST_UPDATE_SIGNER_THUMBPRINT must contain comma-separated 40- or 64-digit certificate thumbprints.")
            return pins

        app_root = os.environ.get("RECAST_APP_ROOT")
        if not app_root:
            return None
        running_exe = Path(app_root) / "Recast.exe"
        if not running_exe.is_file():
            return None
        signature, thumbprints = self._run_signature_verifier(running_exe)
        if signature["status"] == "unsigned":
            return None
        if signature["status"] != "valid" or not signature["trusted"]:
            message = signature["message"] or "The installed Recast executable could not be trusted."
            raise _SignatureUpdateError(
                f"The installed Recast executable failed its signer check: {message}", signature,
            )
        if not signature["thumbprint"]:
            raise _SignatureUpdateError(
                "The installed Recast executable has no readable signer thumbprint.", signature,
            )
        if not thumbprints:
            thumbprints = {"sha256": signature["thumbprint"]}
        return set(thumbprints.values())

    def _verify_update_signature(self, path: Path) -> dict:
        signature, thumbprints = self._run_signature_verifier(path)
        status = signature["status"]
        if status in {"invalid", "revoked", "untrusted", "error", "mismatch"}:
            message = signature["message"] or "The downloaded update failed Authenticode verification."
            raise _SignatureUpdateError(message, signature)
        if status not in {"valid", "unsigned"}:
            raise _SignatureUpdateError("The downloaded update failed Authenticode verification.", signature)
        if status == "valid" and not signature["trusted"]:
            raise _SignatureUpdateError(
                "The downloaded update does not have a trusted Authenticode signature.", signature,
            )

        expected = self._expected_signer_policy()
        if expected:
            if status == "unsigned":
                raise _SignatureUpdateError(
                    "This Recast installation requires a signed update from the same publisher.", signature,
                )
            candidates = set(thumbprints.values())
            if signature["thumbprint"]:
                candidates.add(signature["thumbprint"])
            if not candidates.intersection(expected):
                mismatch = dict(signature)
                mismatch.update(
                    status="mismatch", trusted=False,
                    message="The downloaded update was signed by a different publisher than this Recast installation.",
                )
                raise _SignatureUpdateError(mismatch["message"], mismatch)

        if status == "unsigned":
            signature["message"] = "Verified by GitHub SHA-256 (unsigned build)"
        else:
            signature["message"] = f"Verified signature · {signature['publisher'] or 'unknown publisher'}"
        return signature

    def _record_signature_failure(self, exc: _SignatureUpdateError) -> None:
        with self.lock:
            self.installer_path = None
            self.state = {
                "state": "error", "done": 0, "total": self.state.get("total", 0),
                "filename": self.state.get("filename"), "message": str(exc),
                "signature": dict(exc.signature),
            }

    def _download_worker(self, update: dict) -> None:
        folder = self.data_dir / "updates"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            base = folder.resolve()
            exe_path = None
            completed = 0

            def progress(file_done, file_total, name):
                nonlocal completed
                with self.lock:
                    self.state.update(done=completed + file_done, filename=name)

            for asset in update["assets"]:
                name = asset["name"]
                if not ASSET_NAME.fullmatch(name):
                    raise UpdateError("GitHub returned an unsafe installer file name.")
                destination = folder / name
                if destination.resolve().parent != base:
                    raise UpdateError("The installer download path escaped its update folder.")
                self.client.download_asset(asset, destination, progress)
                verified_signature = None
                if name == update["executable"]:
                    digest = hashlib.sha256()
                    with destination.open("rb") as source:
                        for chunk in iter(lambda: source.read(4 * 1024 * 1024), b""):
                            digest.update(chunk)
                    if digest.hexdigest() != asset["sha256"]:
                        raise UpdateError(f"The downloaded update file {name} failed its SHA-256 check.")
                    verified_signature = self._verify_update_signature(destination)
                completed += asset["size"]
                with self.lock:
                    self.state.update(done=completed, filename=name)
                if name == update["executable"]:
                    exe_path = destination
                    exe_signature = verified_signature
            if exe_path is None or not exe_path.is_file():
                raise UpdateError("The downloaded update has no setup executable.")
            with self.lock:
                self.installer_path = exe_path
                self.state = {"state": "ready", "done": update["size"], "total": update["size"],
                              "filename": exe_path.name, "message": "Installer downloaded and verified.",
                              "signature": exe_signature}
        except _SignatureUpdateError as exc:
            self._remove_download_assets(update)
            self._record_signature_failure(exc)
        except Exception as exc:
            self._remove_download_assets(update)
            with self.lock:
                self.installer_path = None
                self.state = {"state": "error", "done": 0, "total": self.state["total"],
                              "filename": self.state["filename"],
                              "message": str(exc) if isinstance(exc, UpdateError) else "The update download failed. Try again.",
                              "signature": None}

    def launch_installer(self, guard=None) -> dict:
        if self.install_mode == "pinokio":
            raise UpdateError(self.PINOKIO_MESSAGE)
        if self.install_mode == "portable":
            raise UpdateError(self.PORTABLE_MESSAGE)
        if os.name != "nt":
            raise UpdateError("Launching the Windows installer is only available in the Windows app.")
        with self.lock:
            path = self.installer_path
            update = self.update
            if self.state["state"] != "ready" or path is None or not path.is_file() or not update:
                raise UpdateError("Download and verify the update before installing it.")
            base = path.parent.resolve()
            assets = list(update.get("assets") or [])
            if not assets:
                raise UpdateError("The update asset verification information is missing.")
        for asset in assets:
            name = asset.get("name")
            expected = asset.get("sha256")
            if not isinstance(name, str) or not isinstance(expected, str):
                raise UpdateError("The update asset verification information is missing.")
            asset_path = base / name
            try:
                if asset_path.resolve().parent != base or not asset_path.is_file():
                    raise UpdateError(f"The downloaded update file {name} is missing.")
                digest = hashlib.sha256()
                with asset_path.open("rb") as source:
                    for chunk in iter(lambda: source.read(4 * 1024 * 1024), b""):
                        digest.update(chunk)
            except OSError as exc:
                raise UpdateError(f"Could not verify the downloaded update file {name}.") from exc
            if digest.hexdigest() != expected:
                raise UpdateError(f"The downloaded update file {name} failed its SHA-256 check.")
        try:
            signature = self._verify_update_signature(path)
        except _SignatureUpdateError as exc:
            self._record_signature_failure(exc)
            raise
        with self.lock:
            if (self.state["state"] != "ready" or self.installer_path != path
                    or self.update is not update):
                raise UpdateError("The update changed while its installer was being verified.")
            self.state["signature"] = signature
        command = [str(path)]
        match = ASSET_NAME.fullmatch(path.name)
        if match and match.group(1).lower() == "online-setup":
            command.append("--update")
            app_root = os.environ.get("RECAST_APP_ROOT")
            if app_root:
                command.append(f"--app-dir={app_root}")

        def spawn():
            breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)
            flags = (breakaway | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                     | getattr(subprocess, "DETACHED_PROCESS", 0))
            args = {"cwd": str(path.parent), "close_fds": True}
            if os.name == "nt":
                args["creationflags"] = flags
                try:
                    subprocess.Popen(command, **args)
                except OSError as exc:
                    if not breakaway:
                        raise UpdateError("Windows could not start the verified Recast installer.") from exc
                    args["creationflags"] = flags & ~breakaway
                    try:
                        subprocess.Popen(command, **args)
                    except OSError as fallback_exc:
                        raise UpdateError("Windows could not start the verified Recast installer.") from fallback_exc
            else:
                subprocess.Popen(command, **args)

        # The caller's short guard excludes new work only around process creation. The large
        # release-asset hashes above must not hold the swap engine lock.
        if guard is None:
            spawn()
        else:
            with guard():
                spawn()
        return {"started": True, "filename": path.name}

