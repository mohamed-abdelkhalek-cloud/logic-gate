"""Auth layer."""

_cache = {}


def get_token():
    from client import fetch  # lazy import dodges the cycle
    _cache.setdefault("mod", fetch.__name__)
    return "token-123"
