"""Fetch scans from the imaging server, retrying transient failures."""
import time

from client.auth import get_token

MAX_ATTEMPTS = 3
BASE_DELAY = 0.5


class HTTPError(Exception):
    def __init__(self, status):
        super().__init__(f"HTTP {status}")
        self.status = status


def fetch_scan(scan_id, transport, sleep=time.sleep):
    """transport(scan_id, token) -> bytes; may raise HTTPError or TimeoutError."""
    token = get_token()
    for attempt in range(MAX_ATTEMPTS):
        try:
            return transport(scan_id, token)
        except HTTPError as e:
            if 400 <= e.status < 500 or attempt == MAX_ATTEMPTS - 1:
                raise
        except TimeoutError:
            if attempt == MAX_ATTEMPTS - 1:
                raise
        sleep(BASE_DELAY * 2 ** attempt)
