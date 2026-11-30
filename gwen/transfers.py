import re
from contextvars import ContextVar
from pathlib import PurePosixPath
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from .workspace import MAX_TRANSFER_BYTES, read_workspace, save_workspace, workspace_parts

DISCORD_UPLOAD_BYTES = 8 * 1024 * 1024
DISCORD_CDN_HOSTS = {"cdn.discordapp.com", "media.discordapp.net"}
discord_upload = ContextVar("discord_upload", default=None)


def sanitize_filename(filename):
    basename = filename.replace("\\", "/").rsplit("/", 1)[-1]
    basename = re.sub(r"[^A-Za-z0-9._ -]", "_", basename).strip("._ -")
    if not basename:
        return "attachment"
    return basename[:100].rstrip(" .") or "attachment"


def save_attachment(filename, data):
    name = sanitize_filename(filename)
    for candidate in (name, f"{uuid4().hex[:12]}-{name}"):
        try:
            save_workspace(candidate, data, folder=("inbox",))
            return candidate
        except FileExistsError:
            continue
    raise ValueError("Could not find an unused attachment filename.")


async def download_attachment(attachment, client):
    if type(attachment.size) is not int or not 0 <= attachment.size <= MAX_TRANSFER_BYTES:
        raise ValueError("Attachment exceeds the 10 MiB limit.")
    try:
        url = urlsplit(attachment.url)
        if (
            url.scheme != "https" or url.hostname not in DISCORD_CDN_HOSTS
            or url.username is not None or url.port not in (None, 443)
            or not url.path.startswith("/attachments/")
        ):
            raise ValueError
    except ValueError:
        raise ValueError("Attachment did not come from Discord’s file service.") from None

    data = bytearray()
    try:
        async with client.stream("GET", attachment.url, follow_redirects=False) as response:
            response.raise_for_status()
            async for chunk in response.aiter_bytes(chunk_size=65536):
                if len(data) + len(chunk) > MAX_TRANSFER_BYTES:
                    raise ValueError("Attachment exceeds the 10 MiB limit.")
                data.extend(chunk)
    except httpx.HTTPError:
        raise ValueError("Discord attachment could not be downloaded.") from None
    if len(data) != attachment.size:
        raise ValueError("Discord attachment size did not match.")
    return data


def prepare_upload(filename):
    workspace_parts(filename)
    if discord_upload.get() is None:
        raise ValueError("Request this transfer in the owner’s Discord DM.")
    return {"filename": filename}, ""


def send_file_to_phone_chat(filename):
    upload = discord_upload.get()
    if upload is None:
        raise ValueError("Request this transfer in the owner’s Discord DM.")
    data = read_workspace(filename, limit=DISCORD_UPLOAD_BYTES)
    upload(PurePosixPath(filename).name, data)
    return f"Uploaded {len(data)} bytes to the owner’s Discord DM."
