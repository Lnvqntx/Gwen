from html.parser import HTMLParser
from urllib.parse import parse_qs, urljoin, urlsplit

import httpx

from .tool_data import untrusted_data, web_url

SEARCH_URL = "https://html.duckduckgo.com/html/"
MAX_RESPONSE_BYTES = 512 * 1024
MAX_RESULTS = 5


class SearchResults(HTMLParser):
    def __init__(self):
        super().__init__()
        self.results = []
        self.capture = None
        self.depth = 0
        self.text = []
        self.result = None
        self.challenge = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get("id") == "challenge-form":
            self.challenge = True
        if self.capture:
            if tag == self.capture:
                self.depth += 1
            return

        classes = (attrs.get("class") or "").split()
        if tag == "a" and "result__a" in classes:
            self.result = None
            if len(self.results) >= MAX_RESULTS:
                return
            try:
                url = result_url(attrs.get("href", ""))
            except ValueError:
                return
            self.result = {"url": url, "title": "", "snippet": ""}
            self.start_capture(tag, "title")
        elif self.result and "result__snippet" in classes:
            self.start_capture(tag, "snippet")

    def start_capture(self, tag, field):
        self.capture = tag
        self.field = field
        self.depth = 1
        self.text.clear()

    def handle_data(self, data):
        if self.capture:
            self.text.append(data)

    def handle_endtag(self, tag):
        if tag != self.capture:
            return
        self.depth -= 1
        if self.depth:
            return
        value = " ".join("".join(self.text).split())
        self.result[self.field] = value[: (250 if self.field == "title" else 500)]
        if self.field == "title":
            if value:
                self.results.append(self.result)
            else:
                self.result = None
        self.capture = None


def result_url(href):
    if not href:
        raise ValueError("Missing result URL.")
    url = urljoin(SEARCH_URL, href)
    parsed = urlsplit(url)
    if parsed.hostname in {"duckduckgo.com", "www.duckduckgo.com", "html.duckduckgo.com"}:
        if parsed.path.rstrip("/") != "/l":
            raise ValueError("Expected an external search result.")
        url = parse_qs(parsed.query).get("uddg", [""])[0]
    return web_url(url)


def web_search(query):
    if not isinstance(query, str) or not query.strip() or "\0" in query or len(query) > 300:
        raise ValueError("Provide a search query with 1–300 characters.")
    try:
        with httpx.stream(
            "GET", SEARCH_URL, params={"q": query}, timeout=10,
            headers={"User-Agent": "Mozilla/5.0", "Accept": "text/html"},
        ) as response:
            if response.status_code in {202, 403, 429}:
                raise ValueError("DuckDuckGo is temporarily unavailable. Try again later.")
            response.raise_for_status()
            data = bytearray()
            for chunk in response.iter_bytes(chunk_size=8192):
                if len(data) + len(chunk) > MAX_RESPONSE_BYTES:
                    raise ValueError("DuckDuckGo returned an oversized page.")
                data.extend(chunk)
    except httpx.HTTPError:
        raise ValueError("DuckDuckGo search failed. Try again later.") from None

    parser = SearchResults()
    parser.feed(data.decode("utf-8", errors="replace"))
    parser.close()
    if parser.challenge:
        raise ValueError("DuckDuckGo is temporarily unavailable. Try again later.")
    if not parser.results:
        return untrusted_data("No search results found.")
    blocks = [
        f"{result['title']}\n{result['url']}\n{result['snippet']}".rstrip()
        for result in parser.results
    ]
    return untrusted_data("\n\n".join(blocks))
