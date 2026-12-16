"""Fetch scans from the imaging server."""
from client.auth import get_token


class HTTPError(Exception):
    def __init__(self, status):
        super().__init__(f"HTTP {status}")
        self.status = status


def fetch_scan(scan_id, transport):
    return transport(scan_id, get_token())
