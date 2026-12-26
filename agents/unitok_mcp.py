"""Local MCP transport, single folder, publish/status only. Never accepts arbitrary URLs."""

import mimetypes
import os
import re
import stat
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from mcp.server.fastmcp import FastMCP

ORIGIN = os.environ["UNITOK_URL"].rstrip("/")
u = urlsplit(ORIGIN)
if (
    u.scheme != "https"
    or not u.hostname
    or u.username
    or u.password
    or u.path
    or u.query
    or u.fragment
):
    raise SystemExit("Set UNITOK_URL to the HTTPS origin, without a path")
KEY = os.environ["UNITOK_API_KEY"]
if not re.fullmatch(r"ut_[A-Za-z0-9_-]{48}", KEY):
    raise SystemExit("Invalid UNITOK_API_KEY")
MEDIA = Path(os.environ["UNITOK_UPLOAD_DIR"]).expanduser().resolve(strict=True)
if not MEDIA.is_dir() or MEDIA == Path.home() or MEDIA.parent == MEDIA:
    raise SystemExit("Pick a dedicated media folder")
mcp = FastMCP(
    "Unitok",
    instructions="Only submit files explicitly selected by the user. Confirm caption and filename first.",
)


def call(method, route, **kwargs):
    try:
        with httpx.Client(timeout=330, follow_redirects=False, trust_env=False) as client:
            response = client.request(
                method,
                ORIGIN + "/api/v1/posts" + route,
                headers={"Authorization": "Bearer " + KEY},
                **kwargs,
            )
        if response.status_code not in (200, 201):
            return {"error": "Unitok rejected the request", "status_code": response.status_code}
        obj = response.json()
        return {k: obj.get(k) for k in ("id", "status", "url")}
    except (httpx.HTTPError, ValueError):
        return {"error": "Network or response error. Check your profile before retrying."}


@mcp.tool()
def upload_short(filename: str, caption: str = "") -> dict:
    """Submit one confirmed media file from the configured folder to the account's moderation queue.
    Supply a bare file name, not a local path. Max 80 MiB, 120 seconds, caption up to 400 characters."""
    if (
        len(caption) > 400
        or not filename
        or len(filename) > 220
        or re.search(r"[/\\:\x00-\x1f]", filename)
    ):
        return {"error": "Use one file name and a caption up to 400 characters"}
    path = MEDIA / filename
    try:
        if (
            path.suffix.lower()
            not in {
                ".mp4",
                ".webm",
                ".mov",
                ".jpg",
                ".jpeg",
                ".png",
                ".heic",
                ".heif",
                ".avif",
                ".webp",
            }
            or path.is_symlink()
            or path.resolve(strict=True).parent != MEDIA
        ):
            return {"error": "Use a regular image or video file directly inside the upload folder"}
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            return {"error": "Not a regular file"}
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(path, flags), "rb") as f:
            current = os.fstat(f.fileno())
            if (info.st_ino, info.st_dev) != (
                current.st_ino,
                current.st_dev,
            ) or not 1 <= current.st_size <= 80 * 1024**2:
                return {"error": "File changed or is too large"}
            return call(
                "POST",
                "",
                files={
                    "file": (
                        filename,
                        f,
                        mimetypes.guess_type(filename)[0] or "application/octet-stream",
                    )
                },
                data={"caption": caption},
            )
    except (OSError, ValueError):
        return {"error": "File not found or inaccessible"}


@mcp.tool()
def upload_status(post_id: int) -> dict:
    """Check moderation of a post previously submitted through this account's API keys."""
    if post_id < 1:
        return {"error": "Invalid post ID"}
    return call("GET", "/" + str(post_id))


if __name__ == "__main__":
    mcp.run(transport="stdio")
