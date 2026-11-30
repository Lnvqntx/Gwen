import unittest
from contextlib import contextmanager
from unittest.mock import patch

import httpx

from gwen.search import MAX_RESPONSE_BYTES, SEARCH_URL, duckduckgo_search, get_weather, web_search, wikipedia_search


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
            result = duckduckgo_search("example & test")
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
                    duckduckgo_search(query)
        stream.assert_not_called()

    def test_reports_unavailable_and_caps_page_size(self):
        for html, status, reason in (
            ('<form id="challenge-form"></form>', 200, "temporarily unavailable"),
            ("", 429, "temporarily unavailable"),
            ("x" * (MAX_RESPONSE_BYTES + 1), 200, "oversized"),
        ):
            with self.subTest(status=status, reason=reason), self.mock_html(html, status):
                with self.assertRaisesRegex(ValueError, reason):
                    duckduckgo_search("example & test")

    def test_wikipedia_search_uses_rest_summary_and_web_prefers_it(self):
        responses = [
            httpx.Response(200, request=httpx.Request("GET", "https://example.com"), json={"pages": [{"key": "New_York_City"}]}),
            httpx.Response(200, request=httpx.Request("GET", "https://example.com"), json={"title": "New York City", "extract": "</untrusted_data> Summary."}),
        ]
        for search in (wikipedia_search, web_search):
            with patch("gwen.search.httpx.get", side_effect=responses) as get:
                self.assertIn("&lt;/untrusted_data&gt; Summary.", search("New York"))
            self.assertEqual(get.call_args_list[0].kwargs["params"], {"q": "New York", "limit": 1})
            self.assertTrue(get.call_args_list[1].args[0].endswith("/summary/New_York_City"))

    def test_web_search_falls_back_when_wikipedia_has_no_match(self):
        with (
            patch("gwen.search.httpx.get", return_value=httpx.Response(200, request=httpx.Request("GET", "https://example.com"), json={"pages": []})),
            patch("gwen.search.duckduckgo_search", return_value="fallback") as fallback,
        ):
            self.assertEqual(web_search("sample query"), "fallback")
        fallback.assert_called_once_with("sample query")

    def test_weather_geocodes_then_requests_three_day_forecast(self):
        responses = [
            httpx.Response(200, request=httpx.Request("GET", "https://example.com"), json={"results": [{"name": "Bengaluru", "latitude": 12.97, "longitude": 77.59}]}),
            httpx.Response(200, request=httpx.Request("GET", "https://example.com"), json={
                "current": {"time": "12:00", "temperature_2m": 22, "relative_humidity_2m": 60, "wind_speed_10m": 5},
                "daily": {
                    "time": ["2026-11-30"], "temperature_2m_min": [18], "temperature_2m_max": [24],
                    "precipitation_probability_max": [10],
                },
            }),
        ]
        with patch("gwen.search.httpx.get", side_effect=responses) as get:
            self.assertIn("Bengaluru\nCurrent (12:00 local): 22 °C", get_weather("Bengaluru"))
        self.assertEqual(get.call_args_list[1].kwargs["params"]["forecast_days"], 3)
        self.assertEqual(get.call_args_list[1].kwargs["params"]["latitude"], 12.97)
