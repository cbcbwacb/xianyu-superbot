import unittest
from unittest.mock import AsyncMock, patch

from XianyuAutoAsync import XianyuLive


class AutoDeliveryCriticalPathTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_item_detail_does_not_launch_browser_during_delivery(self):
        live = XianyuLive.__new__(XianyuLive)
        live.cookie_id = "seller-1"
        live.user_id = 1
        live.myid = "seller-1"
        live.order_status_handler = None
        live.fetch_item_detail_from_api = AsyncMock(return_value="should-not-be-used")
        live.fetch_order_detail_info = AsyncMock(return_value={})

        rule = {
            "id": 9,
            "keyword": "网易云",
            "card_id": 3,
            "delivery_count": 1,
            "card_name": "文本卡",
            "card_type": "text",
            "text_content": "测试交付内容",
            "card_description": "",
            "card_delay_seconds": 0,
            "is_multi_spec": False,
            "spec_name": "",
            "spec_value": "",
            "spec_name_2": "",
            "spec_value_2": "",
        }

        with patch("db_manager.db_manager.get_item_info", return_value={
            "item_title": "网易云会员",
            "item_detail": "",
        }), patch("db_manager.db_manager.get_item_multi_spec_status", return_value=False), patch(
            "db_manager.db_manager.get_delivery_rules_by_keyword", return_value=[rule]
        ), patch("db_manager.db_manager.get_cookie_by_id", return_value={"id": "seller-1"}), patch(
            "db_manager.db_manager.get_order_by_id", return_value={"order_id": "order-1"}
        ):
            result = await live._auto_delivery(
                "item-1",
                order_id="order-1",
                send_user_id="buyer-1",
                include_meta=True,
            )

        self.assertTrue(result["success"])
        self.assertEqual(result["content"], "测试交付内容")
        live.fetch_item_detail_from_api.assert_not_awaited()

    async def test_parsed_spec_never_falls_back_to_plain_rule(self):
        live = XianyuLive.__new__(XianyuLive)
        live.cookie_id = "seller-1"
        live.user_id = 1
        live.myid = "seller-1"
        live.order_status_handler = None
        live.fetch_order_detail_info = AsyncMock(return_value={
            "spec_name": "份数",
            "spec_value": "随机3-7天黑胶会员",
        })

        with patch("db_manager.db_manager.get_item_info", return_value={
            "item_title": "网易云会员",
            "item_detail": "",
            "is_multi_spec": True,
        }), patch(
            "db_manager.db_manager.get_item_multi_spec_status", return_value=True
        ), patch(
            "db_manager.db_manager.get_delivery_rules_by_keyword_and_spec", return_value=[]
        ) as exact_match, patch(
            "db_manager.db_manager.get_delivery_rules_by_keyword"
        ) as plain_match:
            result = await live._auto_delivery(
                "item-1",
                order_id="order-1",
                send_user_id="buyer-1",
                include_meta=True,
            )

        self.assertFalse(result["success"])
        self.assertEqual(result["match_mode"], "blocked_no_exact_spec_rule")
        self.assertIn("已阻断普通规则兜底", result["error"])
        exact_match.assert_called_once()
        plain_match.assert_not_called()

    async def test_multiple_exact_spec_rules_are_blocked(self):
        live = XianyuLive.__new__(XianyuLive)
        live.cookie_id = "seller-1"
        live.user_id = 1
        live.myid = "seller-1"
        live.order_status_handler = None
        live.fetch_order_detail_info = AsyncMock(return_value={
            "spec_name": "份数",
            "spec_value": "随机3-7天黑胶会员",
        })
        duplicate_rules = [
            {"id": 1, "spec_name": "份数", "spec_value": "随机3-7天黑胶会员"},
            {"id": 2, "spec_name": "份数", "spec_value": "随机3-7天黑胶会员"},
        ]

        with patch("db_manager.db_manager.get_item_info", return_value={
            "item_title": "网易云会员",
            "item_detail": "",
            "is_multi_spec": True,
        }), patch(
            "db_manager.db_manager.get_item_multi_spec_status", return_value=True
        ), patch(
            "db_manager.db_manager.get_delivery_rules_by_keyword_and_spec",
            return_value=duplicate_rules,
        ):
            result = await live._auto_delivery(
                "item-1",
                order_id="order-1",
                send_user_id="buyer-1",
                include_meta=True,
            )

        self.assertFalse(result["success"])
        self.assertEqual(result["match_mode"], "blocked_multiple_exact_spec_rules")
        self.assertIn("精确匹配到2条规则", result["error"])


if __name__ == "__main__":
    unittest.main()
