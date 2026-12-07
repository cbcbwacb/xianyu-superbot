import asyncio
import json
import sqlite3
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from db_manager import DBManager
from utils.daily_schedule import next_daily_run, schedule_window
import reply_server


class DailyRandomTimeTests(unittest.TestCase):
    def test_wide_window_supports_more_than_59_minutes(self):
        with patch('utils.daily_schedule.random.randint', return_value=1320) as rand:
            self.assertEqual(next_daily_run(8, 840, now=datetime(2026, 10, 22, 7)), '2026-10-22 22:00:00')
        rand.assert_called_once_with(480, 1320)

    def test_late_save_selects_remaining_today_instead_of_randomly_skipping_today(self):
        with patch('utils.daily_schedule.random.randint', side_effect=lambda low, high: low) as rand:
            self.assertEqual(next_daily_run(8, 840, now=datetime(2026, 10, 22, 20, 30, 12)), '2026-10-22 20:31:00')
        rand.assert_called_once_with(1231, 1320)

    def test_after_window_schedules_tomorrow(self):
        with patch('utils.daily_schedule.random.randint', side_effect=lambda low, high: low):
            self.assertEqual(next_daily_run(8, 840, now=datetime(2026, 10, 22, 22, 1)), '2026-10-23 08:00:00')

    def test_new_day_draws_a_new_random_time(self):
        with patch('utils.daily_schedule.random.randint', side_effect=[500, 1300]):
            self.assertEqual(next_daily_run(8, 840, False, now=datetime(2026, 10, 22, 10)), '2026-10-23 08:20:00')
            self.assertEqual(next_daily_run(8, 840, False, now=datetime(2026, 10, 23, 10)), '2026-10-24 21:40:00')

    def test_full_day_and_last_minute_rollover(self):
        with patch('utils.daily_schedule.random.randint', side_effect=lambda low, high: high):
            self.assertEqual(next_daily_run(0, 1439, now=datetime(2026, 10, 22, 23, 59)), '2026-10-23 23:59:00')

    def test_ran_today_never_reschedules_again_today(self):
        with patch('utils.daily_schedule.random.randint', side_effect=lambda low, high: low):
            self.assertEqual(next_daily_run(8, 840, now=datetime(2026, 10, 22, 10), last_run_at='2026-10-22 09:00:00'), '2026-10-23 08:00:00')

    def test_shanghai_timezone_is_independent_of_server_timezone(self):
        with patch('utils.daily_schedule.random.randint', side_effect=lambda low, high: low):
            self.assertEqual(next_daily_run(8, 840, now=datetime(2026, 10, 22, 2, tzinfo=timezone.utc)), '2026-10-22 10:01:00')

    def test_legacy_ten_minute_window_still_works(self):
        with patch('utils.daily_schedule.random.randint', side_effect=lambda low, high: high):
            self.assertEqual(next_daily_run(8, 10, now=datetime(2026, 10, 22, 7)), '2026-10-22 08:10:00')

    def test_rejects_cross_midnight_or_negative_range(self):
        for hour, delay in [(23, 60), (8, -1), (24, 0), (-1, 10)]:
            with self.assertRaises(ValueError):
                schedule_window(hour, delay)


def make_db(path):
    db = DBManager.__new__(DBManager)
    db.conn = sqlite3.connect(path, check_same_thread=False)
    db.lock = threading.RLock()
    db.sql_log_enabled = False
    return db


class ScheduleDBTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = self.temp.name + '/schedule.db'
        self.db = make_db(self.path)
        self.db.conn.execute('''CREATE TABLE scheduled_tasks (
            id INTEGER PRIMARY KEY, name TEXT, task_type TEXT, account_id TEXT,
            enabled INTEGER, interval_hours INTEGER, delay_minutes INTEGER,
            random_delay_max INTEGER, next_run_at TEXT, last_run_at TEXT,
            last_run_result TEXT, user_id INTEGER, created_at TEXT, updated_at TEXT)''')
        self.now = datetime(2026, 10, 22, 12)
        self.clock = patch('utils.daily_schedule.schedule_now', return_value=self.now)
        self.clock.start()
        self.db.create_scheduled_task('每日擦亮-test', 'item_polish', 'test', user_id=1,
            delay_minutes=8, random_delay_max=840, next_run_at='2026-10-22 11:59:00')

    def tearDown(self):
        self.clock.stop()
        self.db.conn.close()
        self.temp.cleanup()

    def test_two_connections_and_restart_only_claim_once(self):
        original = self.db.get_due_tasks()[0]
        other = make_db(self.path)
        try:
            self.assertTrue(self.db.claim_daily_task(original))
            self.assertFalse(other.claim_daily_task(original))
            self.assertEqual(other.get_due_tasks(), [])
            stored = other.get_scheduled_task(original['id'])
            self.assertTrue(stored['next_run_at'].startswith('2026-10-23'))
            self.assertTrue(stored['last_run_at'].startswith('2026-10-22'))
        finally:
            other.conn.close()

    def test_after_window_defers_and_does_not_run_at_night(self):
        with patch('utils.daily_schedule.schedule_now', return_value=datetime(2026, 10, 22, 23)):
            self.assertFalse(self.db.claim_daily_task(self.db.get_due_tasks()[0]))
        task = self.db.get_scheduled_task(1)
        self.assertIsNone(task['last_run_at'])
        self.assertTrue(task['next_run_at'].startswith('2026-10-23'))

    def test_stale_schedule_snapshot_cannot_claim_changed_task(self):
        task = self.db.get_due_tasks()[0]
        self.db.update_scheduled_task(1, next_run_at='2026-10-22 21:00:00')
        self.assertFalse(self.db.claim_daily_task(task))

    def test_already_ran_today_is_not_claimed_again(self):
        self.db.conn.execute("UPDATE scheduled_tasks SET last_run_at='2026-10-22 09:00:00'")
        self.db.conn.commit()
        self.assertFalse(self.db.claim_daily_task(self.db.get_due_tasks()[0]))
        self.assertTrue(self.db.get_scheduled_task(1)['next_run_at'].startswith('2026-10-23'))

    def test_finishing_does_not_overwrite_settings_changed_during_execution(self):
        task = self.db.get_due_tasks()[0]
        self.assertTrue(self.db.claim_daily_task(task))
        self.db.update_scheduled_task(1, enabled=0, next_run_at='2026-10-24 09:00:00')
        self.db.update_task_run_result(1, {'success': True, 'message': '完成'})
        result = self.db.get_scheduled_task(1)
        self.assertEqual(result['next_run_at'], '2026-10-24 09:00:00')
        self.assertFalse(result['enabled'])
        self.assertEqual(json.loads(result['last_run_result'])['message'], '完成')

    def test_result_keeps_claim_date_if_batch_finishes_after_midnight(self):
        self.assertTrue(self.db.claim_daily_task(self.db.get_due_tasks()[0]))
        with patch('utils.daily_schedule.schedule_now', return_value=datetime(2026, 10, 23, 0, 1)):
            self.db.update_task_run_result(1, {'success': True})
        self.assertTrue(self.db.get_scheduled_task(1)['last_run_at'].startswith('2026-10-22'))


class ScheduledPolishFlowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.task = dict(id=1, account_id='test', name='每日擦亮-test', task_type='item_polish')
        self.db = SimpleNamespace(
            get_due_tasks=Mock(return_value=[self.task]),
            claim_daily_task=Mock(return_value=True),
            get_cookie_status=Mock(return_value=True),
            get_cookie_by_id=Mock(return_value={'cookies_str': 'fixture'}),
            update_task_run_result=Mock(return_value=True), add_scheduled_task_log=Mock())
        self.runtime = SimpleNamespace(polish_all_items=AsyncMock(return_value={
            'success': True, 'total': 6, 'polished': 6, 'skipped': 0, 'failed': 0}),
            close_session=AsyncMock())

    async def test_due_task_runs_without_button_click_and_always_closes_session(self):
        with patch.object(reply_server, 'db_manager', self.db), patch('XianyuAutoAsync.XianyuLive', return_value=self.runtime) as create:
            await reply_server.run_due_scheduled_tasks_once()
        create.assert_called_once_with('fixture', 'test', register_instance=False)
        self.runtime.polish_all_items.assert_awaited_once()
        self.runtime.close_session.assert_awaited_once()
        self.assertEqual(self.db.add_scheduled_task_log.call_args.kwargs['status'], 'success')

    async def test_exception_is_recorded_and_session_is_closed(self):
        self.runtime.polish_all_items.side_effect = RuntimeError('网络故障')
        with patch.object(reply_server, 'db_manager', self.db), patch('XianyuAutoAsync.XianyuLive', return_value=self.runtime):
            await reply_server.run_due_scheduled_tasks_once()
        self.runtime.close_session.assert_awaited_once()
        result = self.db.update_task_run_result.call_args.args[1]
        self.assertFalse(result['success'])
        self.assertIn('网络故障', result['message'])

    async def test_unclaimed_task_does_not_send_requests(self):
        self.db.claim_daily_task.return_value = False
        with patch.object(reply_server, 'db_manager', self.db):
            await reply_server.run_due_scheduled_tasks_once()
        self.db.get_cookie_by_id.assert_not_called()

    async def test_disabled_account_is_not_polished(self):
        self.db.get_cookie_status.return_value = False
        with patch.object(reply_server, 'db_manager', self.db), patch('XianyuAutoAsync.XianyuLive') as create:
            await reply_server.run_due_scheduled_tasks_once()
        create.assert_not_called()
        self.assertIn('停用', self.db.update_task_run_result.call_args.args[1]['message'])

    async def test_background_checker_calls_due_processing(self):
        with patch.object(reply_server, 'run_due_scheduled_tasks_once', new=AsyncMock()) as run, patch.object(reply_server.asyncio, 'sleep', new=AsyncMock(side_effect=asyncio.CancelledError)):
            with self.assertRaises(asyncio.CancelledError):
                await reply_server.scheduled_task_checker()
        run.assert_awaited_once()


class ScheduleSettingsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.task = dict(id=3, account_id='test', task_type='item_polish', user_id=1,
            enabled=True, delay_minutes=8, random_delay_max=840,
            next_run_at='2026-10-23 15:35:00', last_run_at='2026-10-22 09:00:00')
        self.db = Mock(spec=DBManager)
        self.db.get_scheduled_task.return_value = self.task.copy()
        self.db.get_scheduled_task_by_account.return_value = self.task.copy()
        self.db.calculate_next_daily_run.side_effect = lambda h, r, include_today=True, last_run_at=None: next_daily_run(
            h, r, include_today, now=datetime(2026, 10, 22, 12), last_run_at=last_run_at)
        self.db.update_scheduled_task.return_value = True

    async def test_saving_identical_settings_keeps_persisted_random_time(self):
        with patch.object(reply_server, 'db_manager', self.db):
            result = await reply_server.update_scheduled_task(3, {'run_hour':8,'random_delay_max':840,'enabled':True}, {'user_id':1})
        self.assertTrue(result['success'])
        self.assertNotIn('next_run_at', self.db.update_scheduled_task.call_args.kwargs)

    async def test_enabling_after_today_run_only_schedules_tomorrow(self):
        self.task['enabled'] = False
        self.db.get_scheduled_task.return_value = self.task.copy()
        with patch.object(reply_server, 'db_manager', self.db):
            result = await reply_server.update_scheduled_task(3, {'enabled':True}, {'user_id':1})
        self.assertTrue(result['success'])
        self.assertTrue(self.db.update_scheduled_task.call_args.kwargs['next_run_at'].startswith('2026-10-23'))

    async def test_post_updates_existing_instead_of_adding_second_daily_task(self):
        with patch.object(reply_server, 'db_manager', self.db), patch.object(reply_server, '_ensure_cookie_access', return_value='test'):
            result = await reply_server.create_scheduled_task({'account_id':'test','run_hour':8,'random_delay_max':840}, {'user_id':1})
        self.assertTrue(result['success'])
        self.db.create_scheduled_task.assert_not_called()
        self.assertEqual(self.db.update_scheduled_task.call_args.kwargs['next_run_at'], '2026-10-23 15:35:00')

    async def test_cross_midnight_settings_are_rejected_without_writing(self):
        with patch.object(reply_server, 'db_manager', self.db):
            result = await reply_server.update_scheduled_task(3, {'run_hour':23,'random_delay_max':840}, {'user_id':1})
        self.assertFalse(result['success'])
        self.db.update_scheduled_task.assert_not_called()

    async def test_new_task_defaults_to_daytime_random_window(self):
        self.db.get_scheduled_task_by_account.return_value = None
        self.db.create_scheduled_task.return_value = 3
        with patch.object(reply_server, 'db_manager', self.db), patch.object(reply_server, '_ensure_cookie_access', return_value='test'):
            result = await reply_server.create_scheduled_task({'account_id':'test'}, {'user_id':1})
        self.assertTrue(result['success'])
        self.assertEqual(self.db.create_scheduled_task.call_args.kwargs['random_delay_max'], 840)
        self.assertEqual(self.db.create_scheduled_task.call_args.kwargs['delay_minutes'], 8)
