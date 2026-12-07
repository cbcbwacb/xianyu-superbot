import unittest
from unittest.mock import AsyncMock, patch

from XianyuAutoAsync import XianyuLive
from utils.item_specs import normalize_sku_selector_payload


class ItemSpecNormalizationTests(unittest.TestCase):
    def test_normalizes_dimensions_variants_and_ignores_raw_identity(self):
        payload = {
            "ret": ["SUCCESS::调用成功"],
            "data": {
                "sellerId": "must-not-be-stored",
                "components": [{
                    "render": "specificationInfo",
                    "data": [{
                        "specificationName": "份数",
                        "specificationList": [
                            {"id": "-2:-1", "value": "随机3-7天黑胶会员"},
                            {"id": "-2:-3", "value": "随机3-7天黑胶会员1"},
                        ],
                    }],
                }],
                "skuInfo": {
                    "-2:-1": {"quantity": 17, "skuPrice": "0.18", "secret": "drop"},
                    "-2:-3": {"quantity": 0, "skuPrice": "0.18"},
                },
            },
        }

        catalog = normalize_sku_selector_payload(payload)

        self.assertEqual(catalog["dimensions"][0]["name"], "份数")
        self.assertEqual(catalog["variants"][0]["specifications"][0]["value"], "随机3-7天黑胶会员")
        self.assertEqual(catalog["active_variant_count"], 1)
        self.assertNotIn("must-not-be-stored", repr(catalog))
        self.assertNotIn("drop", repr(catalog))


class MtopCookieScopingTests(unittest.IsolatedAsyncioTestCase):
    class Response:
        status = 200
        url = "https://h5api.m.goofish.com/h5/test.api/1.0/"

        def __init__(self, payload, headers=None):
            self.payload = payload
            self.headers = headers or {}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        async def json(self, **_):
            return self.payload

        async def text(self):
            return ""

    class Session:
        def __init__(self, responses):
            self.responses = list(responses)
            self.calls = []

        def post(self, url, **kwargs):
            self.calls.append((url, kwargs))
            return self.responses.pop(0)

    def make_live(self, responses):
        live = XianyuLive.__new__(XianyuLive)
        live.cookie_id = "account"
        live.cookies_str = "unb=123; cookie2=session"
        live.session = self.Session(responses)
        live._http_proxy_url = None
        live._auth_snapshot_version = 5
        live._apply_response_cookie_updates = AsyncMock(return_value=True)
        return live

    async def test_mtop_uses_url_scoped_signing_cookie_not_im_header(self):
        live = self.make_live([self.Response({"ret": ["SUCCESS::调用成功"], "data": {}})])
        scoped_cookie = "unb=123; cookie2=session; _m_h5_tk=scoped_999; _m_h5_tk_enc=pair"

        with patch("utils.auth_business.request_cookie_context", return_value=(scoped_cookie, 5)):
            result = await live._post_mtop_api("test.api", "1.0", {"itemId": "1"})

        self.assertEqual(result["ret"], ["SUCCESS::调用成功"])
        self.assertEqual(live.session.calls[0][1]["headers"]["cookie"], scoped_cookie)
        self.assertNotEqual(live.session.calls[0][1]["params"]["sign"], "")

    async def test_token_empty_commits_rotation_and_retries_once(self):
        live = self.make_live([
            self.Response({"ret": ["FAIL_SYS_TOKEN_EMPTY::令牌为空"]}, {"Set-Cookie": "_m_h5_tk=new_999"}),
            self.Response({"ret": ["SUCCESS::调用成功"], "data": {"ok": True}}),
        ])
        cookies = [
            ("unb=123; cookie2=session", 5),
            ("unb=123; cookie2=session; _m_h5_tk=new_999; _m_h5_tk_enc=pair", 6),
        ]

        with patch("utils.auth_business.request_cookie_context", side_effect=cookies):
            result = await live._post_mtop_api("test.api", "1.0", {"itemId": "1"})

        self.assertTrue(result["data"]["ok"])
        self.assertEqual(len(live.session.calls), 2)
        self.assertEqual(live._apply_response_cookie_updates.await_count, 2)
        self.assertNotEqual(
            live.session.calls[0][1]["params"]["sign"],
            live.session.calls[1][1]["params"]["sign"],
        )


if __name__ == "__main__":
    unittest.main()

