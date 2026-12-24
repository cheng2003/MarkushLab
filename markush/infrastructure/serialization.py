"""Stable JSON and byte identities shared by persistence and in-memory projections."""
import hashlib
import json


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def decode(value):
    return json.loads(value) if value is not None else None


def digest(data):
    return hashlib.sha256(data).hexdigest()


def fingerprint(data):
    return digest(data.encode("utf-8"))
