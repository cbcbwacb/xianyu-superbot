import unittest
from unittest.mock import AsyncMock, patch

from XianyuAutoAsync import XianyuLive


class DeliveryFinalizationTests(unittest.IsolatedAsyncioTestCase):
    def make_live(self):
        live = XianyuLive.__new__(XianyuLive)
        live.confirmed_orders = {}
        live.order_confirm_cooldown = 60
        live.is_auto_confirm_enabled = lambda: True
        live.auto_confirm = AsyncMock(return_value={"success": False, "error": "temporary"})
        live._is_non_retryable_platform_confirm_error = lambda error, result=None: False
        return live

    async def test_text_delivery_count_is_idempotent_during_confirm_retry(self):
        live = self.make_live()
        meta = {
            "success": True,
            "rule_id": 8,
            "card_id": 3,
            "card_type": "text",
            "data_card_pending_consume": False,
        }

        with patch("db_manager.db_manager.increment_delivery_times") as increment:
            first = await live._finalize_delivery_after_send(meta, "order-1", "item-1")
            second = await live._finalize_delivery_after_send(meta, "order-1", "item-1")

        self.assertFalse(first["success"])
        self.assertFalse(second["success"])
        self.assertTrue(meta["delivery_count_committed"])
        increment.assert_called_once_with(8)


if __name__ == "__main__":
    unittest.main()
