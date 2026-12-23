"""Server-to-server check: only smartloans_backend, which shares WORKER_KEY with this service, may call."""
import hmac

from fastapi import Header, HTTPException

from config import settings


def authorized(x_worker_key: str = Header(default="")) -> None:
    if not settings.WORKER_KEY:
        raise HTTPException(503, "not configured")
    if not hmac.compare_digest(x_worker_key.encode(), settings.WORKER_KEY.encode()):
        raise HTTPException(401, "unauthorized")
