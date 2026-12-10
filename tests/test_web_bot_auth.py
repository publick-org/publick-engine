"""Signed requests (pipeline/web_bot_auth.py), without the network."""

import base64
import json
import re

import pytest
import requests
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization

from pipeline import http, web_bot_auth
from pipeline.web_bot_auth import Signer

# RFC 8037's example key, whose RFC 7638 thumbprint is given in the RFC.
RFC8037_D = "nWGxne_9WmC6hEr0kuwsxERJxWl7MmkZcDusAxyuf2A"
RFC8037_THUMBPRINT = "kPrK_qmxVWaYVA9wwBF6Iuo3vVzz7TxHCTwXBygrS4k"


def rfc_key():
    raw = base64.urlsafe_b64decode(RFC8037_D + "==")
    return Ed25519PrivateKey.from_private_bytes(raw)


def test_the_key_id_is_the_jwk_thumbprint():
    assert Signer(rfc_key()).keyid == RFC8037_THUMBPRINT


def test_a_request_is_signed_over_its_authority_and_the_agent():
    s = Signer(rfc_key(), "https://publick.org/")
    h = s.headers("https://www.Example.gov:443/meetings?x=1", now=1_765_000_000)
    assert h["Signature-Agent"] == '"https://publick.org"'
    params = h["Signature-Input"].removeprefix("sig1=")
    assert params.startswith('("@authority" "signature-agent");created=1765000000;expires=1765000060;')
    assert f'keyid="{RFC8037_THUMBPRINT}"' in params and 'tag="web-bot-auth"' in params and 'alg="ed25519"' in params
    signature = base64.b64decode(re.fullmatch(r"sig1=:(.+):", h["Signature"])[1])
    base = f'"@authority": www.example.gov\n"signature-agent": "https://publick.org"\n"@signature-params": {params}'
    s.key.public_key().verify(signature, base.encode())  # raises if it doesn't match


def test_authority_keeps_a_port_that_isnt_the_default():
    assert web_bot_auth.authority("https://a.example.org:8443/x") == "a.example.org:8443"
    assert web_bot_auth.authority("http://a.example.org:80/x") == "a.example.org"


def test_the_directory_lists_the_public_key_and_is_signed():
    s = Signer(rfc_key())
    body, headers = s.directory(days=7, now=1_765_000_000)
    assert json.loads(body) == {"keys": [s.jwk]}
    assert headers["Content-Type"] == web_bot_auth.DIRECTORY_TYPE
    params = headers["Signature-Input"].removeprefix("sig1=")
    assert 'tag="http-message-signatures-directory"' in params and "expires=1765604800" in params
    signature = base64.b64decode(re.fullmatch(r"sig1=:(.+):", headers["Signature"])[1])
    s.key.public_key().verify(signature, f'"@authority";req: publick.org\n"@signature-params": {params}'.encode())


def test_no_key_no_signing(monkeypatch):
    monkeypatch.delenv(web_bot_auth.SIGNING_KEY_ENV, raising=False)
    monkeypatch.setattr(web_bot_auth, "_SIGNER", [])
    assert web_bot_auth.signer() is None
    assert type(http.PoliteClient("test").session) is requests.Session


def test_with_a_key_every_request_and_redirect_hop_is_signed(monkeypatch):
    pem = rfc_key().private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                  serialization.NoEncryption()).decode()
    monkeypatch.setenv(web_bot_auth.SIGNING_KEY_ENV, pem)
    monkeypatch.setattr(web_bot_auth, "_SIGNER", [])
    session = http.PoliteClient("test").session
    sent = []
    monkeypatch.setattr(requests.Session, "send", lambda self, request, **kw: sent.append(request))
    session.send(requests.Request("GET", "https://a.example.org/x").prepare())
    session.send(requests.Request("GET", "https://b.example.org/y").prepare())
    assert [r.headers["Signature-Agent"] for r in sent] == ['"https://publick.org"'] * 2
    assert sent[0].headers["Signature"] != sent[1].headers["Signature"]


def test_a_key_that_isnt_ed25519_is_refused():
    from cryptography.hazmat.primitives.asymmetric import ec
    pem = ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    with pytest.raises(ValueError):
        web_bot_auth.load_key(pem)
