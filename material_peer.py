"""Encrypted material objects on a fixed, private same-region Render peer.
No external fallback, no proxies or redirects. Ciphertext IDs never identify jobs.
"""
import base64
import hashlib
import http.client
import ipaddress
import json
import os
import re
import socket
import time

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

import material_identity

HOST = "zukai-studio"
PORT = 16483
RECOVERY = ("MIIBojANBgkqhkiG9w0BAQEFAAOCAY8AMIIBigKCAYEAyN1dG0V1tXiRgPlDu2WTG/QQgMqxr344CR/C9ctc/dt+ZQBwK4v2nwF3g1lnUiYC3YzPNaMG1Z3gOYKmqXrP0UcvxQH+5dd1d2bzuDI8rDaGzh6k1jgEqbke/Z9Nh7Pe4DQZqwhkpPugRG3nu1aJHFG88R3d6QqqExszn8jiWP+gdtSJYVYqncrw9bYLY9e6yICpvrlI7RxdD1Duys8ZS9VJqW+e0IMSV6z/wRF7ibZAChnfb4/oKzk1AawXQy00J6s+7rmrSMbZDb4fEV2Cm1kVMJhZCFodoa65CJ3JMVX+jLuOTY0ShcyFQFoflW5tUWEl4sPtvUffVcrQRxwgSXRDe71yPGSyMN+8UpvNWuNMOheTRGyn5p3a1b/kMcmW39m5QLc2B6X+GO6Sz/es+8hUBxKQdF5un7nsugGYYevqnTwno7vXQSudkniDobKjq5yAc60SyFnLPGtwASLgM68T0OSzwWFY/R6KsOzKfdIWNggwp1BjvVN+qLCaEQMVAgMBAAE=")
CHUNK = 8 * 1024 * 1024
HEX = re.compile(r"[0-9a-f]{64}")


class Hold(Exception):
    """No local changes on quota, transfer failure or invalid backup."""


def require(value, reason="mismatch"):
    if not value:
        raise Hold(reason)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def private_ip():
    # Do not follow a DNS change outside of Render's private address space.
    addrs = {row[4][0] for row in socket.getaddrinfo(HOST, PORT, socket.AF_INET, socket.SOCK_STREAM)}
    networks = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]
    require(addrs and all(any(ipaddress.ip_address(a) in net for net in networks) for a in addrs), "network")
    return sorted(addrs)[0]


class Client:
    def __init__(self, root):
        self.signer, self.key = material_identity.load(root)
        self.box = AESGCM(self.key)
        self.host = private_ip()

    def request(self, method, name, data=b""):
        require(name == "space" or HEX.fullmatch(name))
        stamp = str(int(time.time()))
        signature = self.signer.sign(f"v1 {method} {name} {stamp} {len(data)}".encode())
        headers = {"X-Proof": base64.b64encode(signature).decode(), "X-Time": stamp}
        conn = http.client.HTTPConnection(self.host, PORT, timeout=14)
        try:
            conn.request(method, "/sealed/v1/" + name, body=data, headers=headers)
            res = conn.getresponse()
            require(res.status in (200, 201), "capacity" if res.status == 507 else "peer_" + str(res.status))
            limit = 1024 if name == "space" else CHUNK + 64
            raw = res.read(limit + 1)
            require(len(raw) <= limit, "length")
            return raw
        finally:
            conn.close()

    def space(self):
        data = json.loads(self.request("GET", "space"))
        require(all(type(data[k]) is int and data[k] >= 0 for k in ("used", "free", "available", "reserve")))
        require(data["reserve"] >= 2_500_000_000 and data["available"] <= max(0, data["free"]-data["reserve"]))
        return data

    def get(self, oid):
        require(HEX.fullmatch(oid))
        data = self.request("GET", oid)
        require(digest(data) == oid and data.startswith(b"SMV1"))
        return self.box.decrypt(data[4:16], data[16:], b"SMV1")

    def put(self, raw):
        require(0 < len(raw) <= CHUNK, "length")
        nonce = os.urandom(12)
        obj = b"SMV1" + nonce + self.box.encrypt(nonce, raw, b"SMV1")
        oid = digest(obj)
        self.request("PUT", oid, obj)
        return oid

    def escrow(self):
        # One sealed copy of the data key. Only the owner's PC can recover it.
        pub = serialization.load_der_public_key(base64.b64decode(RECOVERY))
        cipher = pub.encrypt(self.key, padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),
                                                   algorithm=hashes.SHA256(), label=b"studio-v1"))
        payload = b"SMV1KEY1" + cipher
        oid = digest(payload)
        self.request("PUT", oid, payload)
        require(self.request("GET", oid) == payload, "recovery")
        return oid
