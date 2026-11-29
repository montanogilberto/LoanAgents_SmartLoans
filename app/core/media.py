"""Images and other captures sent to the agents: base64 or a (public-read) URL."""
import base64

import httpx


def _decode_image(image_base64: str) -> bytes:
    data = image_base64.split(",", 1)[1] if image_base64.startswith("data:") else image_base64
    return base64.b64decode(data)


async def _fetch_image_bytes(url: str) -> bytes:
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        return resp.content


async def _resolve_image(url: str | None, image_base64: str | None) -> bytes | None:
    if url:
        return await _fetch_image_bytes(url)
    if image_base64:
        return _decode_image(image_base64)
    return None


def _sniff_image_mime(data: bytes) -> str:
    if data.startswith(b"\x89PNG"):
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return "image/jpeg"
