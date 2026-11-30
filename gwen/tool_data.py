from html import escape
from urllib.parse import urlsplit


def untrusted_data(text: str) -> str:
    # Escape delimiters in the payload so user-controlled text cannot end the wrapper.
    return f"<untrusted_data>\n{escape(text, quote=False)}\n</untrusted_data>"


def web_url(url: str) -> str:
    if (
        not isinstance(url, str) or not url or len(url) > 2048
        or "\\" in url or any(c.isspace() or not c.isprintable() for c in url)
    ):
        raise ValueError("Provide a valid HTTP or HTTPS URL.")
    try:
        parsed = urlsplit(url)
        port = parsed.port
        if (
            parsed.scheme in {"http", "https"} and parsed.hostname
            and parsed.username is None and (port is None or port > 0)
        ):
            return url
    except ValueError:
        pass
    raise ValueError("Provide a valid HTTP or HTTPS URL.")
