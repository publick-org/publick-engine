"""Signed requests (Web Bot Auth): every request the engine's client sends carries an HTTP Message Signature
(RFC 9421) that names Publick's key directory, so a site's CDN can tell Publick's reader from anything claiming its
user agent.

Signing is on only where SIGNING_KEY_ENV holds an Ed25519 private key (PEM); without one, requests are sent as
before. Each request, and each hop of a redirect, gets three headers:

- Signature-Agent: the origin whose key directory has the public key, as a quoted string (AGENT_ENV, else AGENT).
- Signature-Input: `sig1=("@authority" "signature-agent");created=…;expires=…;keyid="…";alg="ed25519";
  nonce="…";tag="web-bot-auth"`. keyid is the key's JWK thumbprint (RFC 7638); a signature is good for EXPIRES
  seconds.
- Signature: `sig1=:…:`, the Ed25519 signature of the RFC 9421 signature base of those components.

The key directory is served at DIRECTORY_PATH on the agent's origin. `python -m pipeline.web_bot_auth directory`
prints its body (a JWK set of the public key) and the headers a response of it carries, signed with the same key
and tagged `http-message-signatures-directory`.

Usage:
    python -m pipeline.web_bot_auth keygen               # a new private key, PEM, on stdout
    python -m pipeline.web_bot_auth directory [--days N]  # the directory's body and signed headers
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import secrets
import sys
import time
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

SIGNING_KEY_ENV = "PUBLICK_SIGNING_KEY"
AGENT_ENV = "PUBLICK_SIGNATURE_AGENT"
AGENT = "https://publick.org"
DIRECTORY_PATH = "/.well-known/http-message-signatures-directory"
DIRECTORY_TYPE = "application/http-message-signatures-directory+json"
# How long a request's signature is good for, in seconds.
EXPIRES = 60
LABEL = "sig1"


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def public_jwk(key: Ed25519PrivateKey) -> dict:
    raw = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return {"kty": "OKP", "crv": "Ed25519", "x": b64url(raw)}


def thumbprint(jwk: dict) -> str:
    """The JWK's RFC 7638 thumbprint: SHA-256 of its required members, sorted, without whitespace."""
    required = {k: jwk[k] for k in ("crv", "kty", "x")}
    return b64url(hashlib.sha256(json.dumps(required, separators=(",", ":"), sort_keys=True).encode()).digest())


def authority(url: str) -> str:
    """The @authority component: the host, lower case, with its port unless it's the scheme's default."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    default = {"http": 80, "https": 443}.get(parts.scheme)
    return f"{host}:{parts.port}" if parts.port and parts.port != default else host


def params(keyid: str, created: int, expires: int, nonce: str, tag: str, components: str) -> str:
    return (f'({components});created={created};expires={expires};keyid="{keyid}";alg="ed25519";'
            f'nonce="{nonce}";tag="{tag}"')


class Signer:
    def __init__(self, key: Ed25519PrivateKey, agent: str = AGENT):
        self.key = key
        self.agent = agent.rstrip("/")
        self.jwk = public_jwk(key)
        self.keyid = thumbprint(self.jwk)

    def headers(self, url: str, now: float | None = None) -> dict[str, str]:
        """The three headers that sign a request to `url`."""
        created = int(now if now is not None else time.time())
        agent = f'"{self.agent}"'
        signature_params = params(self.keyid, created, created + EXPIRES, b64url(secrets.token_bytes(32)),
                                  "web-bot-auth", '"@authority" "signature-agent"')
        base = (f'"@authority": {authority(url)}\n"signature-agent": {agent}\n'
                f'"@signature-params": {signature_params}')
        signature = base64.b64encode(self.key.sign(base.encode())).decode()
        return {"Signature-Agent": agent, "Signature-Input": f"{LABEL}={signature_params}",
                "Signature": f"{LABEL}=:{signature}:"}

    def directory(self, days: int = 1, now: float | None = None) -> tuple[str, dict[str, str]]:
        """The key directory's body, and the headers its response carries: the response's signature over the
        request's @authority, tagged http-message-signatures-directory, good for `days`."""
        created = int(now if now is not None else time.time())
        body = json.dumps({"keys": [self.jwk]}, separators=(",", ":"))
        signature_params = params(self.keyid, created, created + days * 86400, b64url(secrets.token_bytes(32)),
                                  "http-message-signatures-directory", '"@authority";req')
        base = f'"@authority";req: {authority(self.agent)}\n"@signature-params": {signature_params}'
        signature = base64.b64encode(self.key.sign(base.encode())).decode()
        return body, {"Content-Type": DIRECTORY_TYPE, "Signature-Input": f"{LABEL}={signature_params}",
                      "Signature": f"{LABEL}=:{signature}:"}


def load_key(pem: str) -> Ed25519PrivateKey:
    key = serialization.load_pem_private_key(pem.encode(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError(f"{SIGNING_KEY_ENV} isn't an Ed25519 private key")
    return key


_SIGNER: list = []


def signer() -> Signer | None:
    """The process's signer, made once from the environment; None when no key is set."""
    if not _SIGNER:
        pem = os.environ.get(SIGNING_KEY_ENV, "").strip()
        _SIGNER.append(Signer(load_key(pem), os.environ.get(AGENT_ENV) or AGENT) if pem else None)
    return _SIGNER[0]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("keygen", help="print a new Ed25519 private key (PEM)")
    d = sub.add_parser("directory", help=f"print the key directory's body and headers, from {SIGNING_KEY_ENV}")
    d.add_argument("--days", type=int, default=1, help="how long the directory's signature is good for")
    args = parser.parse_args(argv)
    if args.command == "keygen":
        sys.stdout.write(Ed25519PrivateKey.generate().private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode())
        return 0
    s = signer()
    if s is None:
        print(f"Set {SIGNING_KEY_ENV} to the private key.", file=sys.stderr)
        return 1
    body, headers = s.directory(args.days)
    print(json.dumps({"path": DIRECTORY_PATH, "headers": headers, "body": json.loads(body)}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
