"""Service process policy. Never accept an override from a browser request."""
import os


def local_only():
    # A typo in an enabled deployment flag must not open outbound calls.
    return os.getenv("MARKUSH_LOCAL_ONLY", "").strip().lower() not in {"", "0", "off", "no", "false"}


def deepseek_key():
    return "" if local_only() else os.getenv("DEEPSEEK_API_KEY", "").strip()
