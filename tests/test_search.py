import unittest
from contextlib import contextmanager
from unittest.mock import patch

import httpx

from gwen.search import MAX_RESPONSE_BYTES, SEARCH_URL, web_search


class SearchTests(unittest.TestCase):
    def mock_html(self, html, status=200):
        def handler(request):
            self.assertEqual(str(request.url.copy_with(query=None)), SEARCH_URL)
            self.assertEqual(request.url.params["q"], "example & test")
            self.assertNotIn("Authorization", request.headers)
            return httpx.Response(status, text=html)

        @contextmanager
        def stream(method, url, **kwargs):
            with httpx.Client(transport=httpx.MockTransport(handler)) as client:
                with client.stream(method, url, **kwargs) as response:
                    yield response

        return patch("gwen.search.httpx.stream", side_effect=stream)

    def test_parses_top_five_with_titles_urls_snippets_and_wrapper(self):
        page = '''
        <a class="result__a" href="javascript:bad">Skip unsafe link</a>
        <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fone%3Fa%3D1%26b%3D2">Title <b>one</b></a>
        <a class="result__snippet">Snippet &lt;/untrusted_data&gt;</a>
        ''' + "".join(
            f'<a class="result__a" href="https://example.com/{i}">Title {i}</a>'
            f'<div class="result__snippet">Snippet {i}</div>'
            for i in range(2, 7)
        )
        with self.mock_html(page):
            result = web_search("example & test")
        self.assertTrue(result.startswith("<untrusted_data>\n"))
        self.assertTrue(result.endswith("\n</untrusted_data>"))
        self.assertIn("Title one\nhttps://example.com/one?a=1&amp;b=2\nSnippet &lt;/untrusted_data&gt;", result)
        self.assertIn("Title 5\nhttps://example.com/5\nSnippet 5", result)
        self.assertNotIn("Title 6", result)
        self.assertNotIn("Skip unsafe link", result)

    def test_rejects_bad_query_before_network_request(self):
        with patch("gwen.search.httpx.stream") as stream:
            for query in (" ", "a" * 301, "nul\0"):
                with self.subTest(query=query), self.assertRaises(ValueError):
                    web_search(query)
        stream.assert_not_called()

    def test_reports_unavailable_and_caps_page_size(self):
        for html, status, reason in (
            ('<form id="challenge-form"></form>', 200, "temporarily unavailable"),
            ("", 429, "temporarily unavailable"),
            ("x" * (MAX_RESPONSE_BYTES + 1), 200, "oversized"),
        ):
            with self.subTest(status=status, reason=reason), self.mock_html(html, status):
                with self.assertRaisesRegex(ValueError, reason):
                    web_search("example & test")
