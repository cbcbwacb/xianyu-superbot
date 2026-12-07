import os
import tempfile
import unittest

from db_manager import DBManager


class CardSpecUniquenessTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db = DBManager(os.path.join(self.temp_dir.name, "cards.db"))

    def tearDown(self):
        if self.db.conn:
            self.db.conn.close()
        self.temp_dir.cleanup()

    def create_spec_card(self, *, second_value):
        return self.db.create_card(
            name="套餐",
            card_type="text",
            text_content="交付内容",
            is_multi_spec=True,
            spec_name="颜色",
            spec_value="红色",
            spec_name_2="尺寸",
            spec_value_2=second_value,
            user_id=1,
        )

    def test_same_first_spec_with_different_second_spec_is_allowed(self):
        first = self.create_spec_card(second_value="M")
        second = self.create_spec_card(second_value="L")

        self.assertNotEqual(first, second)

    def test_complete_duplicate_is_rejected_after_spec_normalization(self):
        self.create_spec_card(second_value="M")

        with self.assertRaisesRegex(ValueError, "完整规格组合已存在"):
            self.db.create_card(
                name="套餐",
                card_type="text",
                text_content="另一份内容",
                is_multi_spec=True,
                spec_name=" 颜 色 ",
                spec_value="红 色",
                spec_name_2="尺寸",
                spec_value_2=" m ",
                user_id=1,
            )

    def test_second_spec_must_be_a_complete_pair(self):
        with self.assertRaisesRegex(ValueError, "规格2名称和规格2值"):
            self.db.create_card(
                name="套餐",
                card_type="text",
                text_content="交付内容",
                is_multi_spec=True,
                spec_name="颜色",
                spec_value="红色",
                spec_name_2="尺寸",
                spec_value_2="",
                user_id=1,
            )

    def test_disabling_spec_mode_clears_stale_spec_fields(self):
        card_id = self.create_spec_card(second_value="M")

        self.assertTrue(self.db.update_card(card_id, is_multi_spec=False, user_id=1))
        card = self.db.get_card_by_id(card_id, user_id=1)

        self.assertFalse(card["is_multi_spec"])
        self.assertEqual(card["spec_name"], "")
        self.assertEqual(card["spec_value"], "")
        self.assertEqual(card["spec_name_2"], "")
        self.assertEqual(card["spec_value_2"], "")


if __name__ == "__main__":
    unittest.main()
