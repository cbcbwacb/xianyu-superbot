import asyncio
import os
import tempfile
import threading
import unittest

from ai_reply_engine import AIReplyEngine
from chat_event_hub import ChatEventHub
from db_manager import DBManager
from file_log_collector import FileLogCollector
from order_event_hub import OrderEventHub
from reply_server import _tail_log_lines


class TestPerformanceOptimizations(unittest.TestCase):
    def test_db_manager_pragmas_indexes_and_setting_cache(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "perf_test.db")
            db = DBManager(db_path=db_path)
            try:
                self.assertFalse(db.sql_log_enabled)

                cursor = db.conn.cursor()
                cursor.execute("PRAGMA journal_mode")
                self.assertEqual(cursor.fetchone()[0].lower(), "wal")

                cursor.execute("SELECT name FROM sqlite_master WHERE type='index'")
                index_names = {row[0] for row in cursor.fetchall()}
                for expected in (
                    "idx_orders_sid",
                    "idx_orders_cookie_created",
                    "idx_cards_user_id",
                    "idx_cookies_user_id",
                    "idx_ai_conv_chat_cookie_time",
                    "idx_chat_messages_cookie_chat_id",
                    "idx_delivery_rules_user_enabled",
                ):
                    self.assertIn(expected, index_names)

                self.assertTrue(db.set_system_setting("perf_cache_key", "v1"))
                self.assertEqual(db.get_system_setting("perf_cache_key"), "v1")
                self.assertTrue(db.set_system_setting("perf_cache_key", "v2"))
                self.assertEqual(db.get_system_setting("perf_cache_key"), "v2")
            finally:
                db.close()

    def test_ai_reply_engine_http_session_and_bounded_chat_locks(self):
        engine = AIReplyEngine()
        engine._max_chat_locks = 10
        self.assertIsNotNone(engine._http_session)
        for i in range(25):
            engine._get_chat_lock(f"chat_{i}")
        self.assertLessEqual(len(engine._chat_locks), 10)

    def test_async_sse_hubs_cross_thread_publish_and_cap(self):
        async def _verify():
            order_hub = OrderEventHub()
            chat_hub = ChatEventHub()

            order_entry = order_hub.subscribe_async(user_id=7)
            chat_entry = chat_hub.subscribe_async(user_id=7)

            def _publisher():
                order_hub.publish(7, {"type": "order.updated", "id": "o1"})
                chat_hub.publish(7, {"type": "chat.message", "id": "m1"})

            t = threading.Thread(target=_publisher)
            t.start()
            t.join()

            order_ev = await asyncio.wait_for(order_entry[1].get(), timeout=2)
            chat_ev = await asyncio.wait_for(chat_entry[1].get(), timeout=2)
            self.assertEqual(order_ev["id"], "o1")
            self.assertEqual(chat_ev["id"], "m1")

            order_hub.unsubscribe_async(7, order_entry)
            chat_hub.unsubscribe_async(7, chat_entry)

            # Verify subscriber cap per user
            entries = [order_hub.subscribe_async(user_id=9) for _ in range(30)]
            self.assertLessEqual(len(order_hub._async_subscribers[9]), order_hub.MAX_SUBSCRIBERS_PER_USER)
            for e in entries:
                order_hub.unsubscribe_async(9, e)

        asyncio.run(_verify())

    def test_tail_log_lines_reads_end_and_filters_level(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            log_path = os.path.join(tmpdir, "sample.log")
            with open(log_path, "w", encoding="utf-8") as f:
                for i in range(500):
                    lvl = "ERROR" if i % 10 == 0 else "INFO"
                    f.write(f"2026-12-06 00:00:00.000 | {lvl} | mod:fn:1 - msg {i}\n")

            tail_5 = _tail_log_lines(log_path, max_lines=5)
            self.assertEqual(len(tail_5), 5)
            self.assertIn("msg 499", tail_5[-1])

            err_3 = _tail_log_lines(log_path, max_lines=3, level_marker="| ERROR |")
            self.assertEqual(len(err_3), 3)
            self.assertTrue(all("| ERROR |" in line for line in err_3))
            self.assertIn("msg 490", err_3[-1])

    def test_file_log_collector_parse_entry(self):
        collector = FileLogCollector.__new__(FileLogCollector)
        entry = collector._parse_log_line_to_entry(
            "2026-12-06 12:34:56.789 | INFO | app:run:42 - hello"
        )
        self.assertIsNotNone(entry)
        self.assertEqual(entry["level"], "INFO")
        self.assertEqual(entry["line"], 42)
        self.assertEqual(entry["message"], "hello")

    def test_session_store_schema_once_and_read_cache(self):
        from utils.auth_state import CookieSnapshot, SessionStore
        from utils.auth_business import commit_account_response_cookie_context
        from utils.browser_cookie_sync import SyncKeys

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "auth_perf.db")
            db = DBManager(db_path=db_path)
            try:
                store = SessionStore(db)
                self.assertIs(getattr(db, "_auth_schema_conn", None), db.conn)

                # Second instantiation should skip DDL
                store2 = SessionStore(db)
                self.assertIs(getattr(db, "_auth_schema_conn", None), db.conn)

                SyncKeys(db)
                self.assertIs(getattr(db, "_sync_keys_schema_conn", None), db.conn)

                snap = CookieSnapshot.from_header("unb=998877; _m_h5_tk=abc_123")
                v1 = store.commit("acc_perf", 1, snap, "998877", 0)
                self.assertEqual(v1, 1)
                self.assertEqual(store.find_account_id_by_identity("998877"), "acc_perf")

                # Cached read should not invoke _decrypt_secret again
                decrypt_calls = 0
                orig_decrypt = db._decrypt_secret

                def _counting_decrypt(val):
                    nonlocal decrypt_calls
                    decrypt_calls += 1
                    return orig_decrypt(val)

                db._decrypt_secret = _counting_decrypt
                v_read, snap_read, ident, _ = store2.read("acc_perf")
                self.assertEqual(v_read, 1)
                self.assertEqual(ident, "998877")
                self.assertEqual(decrypt_calls, 0)
                # Mutating returned snapshot must not corrupt cache
                snap_read.records.clear()
                _, snap_read_again, _, _ = store2.read("acc_perf")
                self.assertEqual(snap_read_again.values().get("unb"), "998877")

                # Fast early-return when response has no Set-Cookie
                self.assertFalse(
                    commit_account_response_cookie_context(
                        "acc_perf",
                        {"Content-Type": "application/json"},
                        "https://h5api.m.goofish.com/h5/test/1.0/",
                        request_version=1,
                    )
                )
            finally:
                db.close()


if __name__ == "__main__":
    unittest.main()
