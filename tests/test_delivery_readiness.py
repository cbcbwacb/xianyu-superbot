import unittest

from utils.delivery_readiness import evaluate_delivery_auth_ready, evaluate_delivery_configuration


class DeliveryReadinessTests(unittest.TestCase):
    def test_delivery_auth_requires_h5_signing_pair_capability(self):
        common = {
            "ws_ready": True,
            "session_ready": True,
            "token_ready": True,
            "message_stream_ready": True,
        }
        self.assertFalse(evaluate_delivery_auth_ready(
            **common,
            capabilities={"identity_cookie_ready": True, "session_cookie_evidence": True},
        ))
        self.assertTrue(evaluate_delivery_auth_ready(
            **common,
            capabilities={"delivery_http_cookie_ready": True},
        ))

    def test_ready_rule_requires_enabled_card_content_and_matching_item(self):
        result = evaluate_delivery_configuration(
            [{"id": 1, "keyword": "网易云", "card_id": 3, "enabled": True}],
            [{"id": 3, "type": "text", "enabled": True, "text_content": "交付内容"}],
            [{"item_title": "自动发货 网易云会员", "item_detail": ""}],
        )
        self.assertTrue(result["ready"])
        self.assertEqual(result["matched_rule_count"], 1)

    def test_empty_card_is_not_ready(self):
        result = evaluate_delivery_configuration(
            [{"id": 1, "keyword": "网易云", "card_id": 3, "enabled": True}],
            [{"id": 3, "type": "text", "enabled": True, "text_content": "  "}],
            [{"item_title": "网易云会员"}],
        )
        self.assertFalse(result["ready"])
        self.assertIn("启用的规则没有可用卡券内容", result["reasons"])

    def test_secret_card_content_is_never_returned(self):
        secret = "CARD-SECRET-123"
        result = evaluate_delivery_configuration(
            [{"id": 1, "keyword": "商品", "card_id": 3, "enabled": True}],
            [{"id": 3, "type": "data", "enabled": True, "data_content": secret}],
            [{"item_title": "商品"}],
        )
        self.assertNotIn(secret, repr(result))

    def test_bidirectional_keyword_match_and_multi_spec_warning(self):
        result = evaluate_delivery_configuration(
            [{"id": 1, "keyword": "网易云会员月卡", "card_id": 3, "enabled": True, "is_multi_spec": False}],
            [{"id": 3, "type": "text", "enabled": True, "text_content": "交付内容"}],
            [{"item_title": "网易云", "is_multi_spec": True}],
        )
        self.assertFalse(result["ready"])
        self.assertTrue(result["warnings"])
        self.assertEqual(result["uncovered_multi_spec_item_count"], 1)
        self.assertIn("多规格商品尚未同步规格清单，无法确认发货覆盖", result["reasons"])

    def test_multi_spec_rule_without_catalog_is_not_reported_ready(self):
        result = evaluate_delivery_configuration(
            [{"id": 1, "keyword": "网易云", "card_id": 3, "enabled": True, "is_multi_spec": True}],
            [{"id": 3, "type": "text", "enabled": True, "text_content": "交付内容"}],
            [{"item_title": "网易云会员", "is_multi_spec": True}],
        )
        self.assertFalse(result["ready"])
        self.assertEqual(result["catalog_missing_item_count"], 1)

    def test_every_active_variant_requires_an_exact_rule(self):
        catalog = {
            "variants": [
                {"quantity": 17, "specifications": [{"name": "份数", "value": "随机3-7天黑胶会员"}]},
                {"quantity": 1, "specifications": [{"name": "份数", "value": "随机3-7天黑胶会员1"}]},
                {"quantity": 0, "specifications": [{"name": "份数", "value": "已售罄"}]},
            ]
        }
        items = [{
            "item_id": "1082453442989",
            "item_title": "网易云会员",
            "is_multi_spec": True,
            "spec_catalog_parsed": catalog,
        }]
        cards = [
            {"id": 3, "type": "text", "enabled": True, "text_content": "A",
             "is_multi_spec": True, "spec_name": "份数", "spec_value": "随机3-7天黑胶会员"},
            {"id": 4, "type": "text", "enabled": True, "text_content": "B",
             "is_multi_spec": True, "spec_name": "份数", "spec_value": "随机3-7天黑胶会员1"},
        ]
        one_rule = [{"id": 1, "keyword": "网易云", "card_id": 3, "enabled": True}]
        incomplete = evaluate_delivery_configuration(one_rule, cards, items)
        self.assertFalse(incomplete["ready"])
        self.assertEqual(incomplete["missing_spec_variant_count"], 1)
        self.assertEqual(
            incomplete["missing_spec_variants"][0]["specifications"][0]["value"],
            "随机3-7天黑胶会员1",
        )

        complete = evaluate_delivery_configuration(
            one_rule + [{"id": 2, "keyword": "网易云", "card_id": 4, "enabled": True}],
            cards,
            items,
        )
        self.assertTrue(complete["ready"])
        self.assertEqual(complete["missing_spec_variant_count"], 0)

    def test_duplicate_exact_rules_make_variant_ambiguous(self):
        item = {
            "item_id": "item-1",
            "item_title": "网易云会员",
            "is_multi_spec": True,
            "spec_catalog_parsed": {
                "variants": [{
                    "quantity": 1,
                    "specifications": [{"name": "份数", "value": "随机3-7天黑胶会员"}],
                }],
            },
        }
        card = {
            "id": 3,
            "type": "text",
            "enabled": True,
            "text_content": "A",
            "is_multi_spec": True,
            "spec_name": "份数",
            "spec_value": "随机3-7天黑胶会员",
        }
        rules = [
            {"id": 1, "keyword": "网易云", "card_id": 3, "enabled": True},
            {"id": 2, "keyword": "网易云会员", "card_id": 3, "enabled": True},
        ]

        result = evaluate_delivery_configuration(rules, [card], [item])

        self.assertFalse(result["ready"])
        self.assertEqual(result["ambiguous_spec_variant_count"], 1)
        self.assertEqual(result["ambiguous_spec_variants"][0]["rule_count"], 2)
        self.assertIn("匹配到多条精确规则", result["reasons"][0])


if __name__ == "__main__":
    unittest.main()
