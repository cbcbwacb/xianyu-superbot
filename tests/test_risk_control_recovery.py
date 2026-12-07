import os
import tempfile
import unittest

from db_manager import DBManager


class RiskControlRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db = DBManager(os.path.join(self.temp_dir.name, 'risk-recovery.db'))

    def tearDown(self):
        self.db.conn.close()
        self.temp_dir.cleanup()

    def test_recovery_keeps_failure_and_adds_linked_success_event(self):
        failed_id = self.db.add_risk_control_log(
            cookie_id='account',
            event_type='cookie_refresh',
            session_id='runtime:failed',
            trigger_scene='session_keepalive',
            result_code='session_expired',
            event_description='登录已失效',
            processing_status='failed',
        )

        result = self.db.record_auth_recovery_success(
            'account',
            trigger_scene='browser_cookie_sync',
            recovery_session_id='unified:recovered',
            event_description='登录会话已通过浏览器 Cookie 同步恢复',
            processing_result='Token 验证与消息连接均已恢复',
        )

        self.assertEqual(result['failed_log_id'], failed_id)
        logs = self.db.get_risk_control_logs(cookie_id='account', limit=10)
        failure = next(log for log in logs if log['id'] == failed_id)
        recovery = next(log for log in logs if log['id'] == result['recovery_log_id'])

        self.assertEqual(failure['processing_status'], 'failed')
        self.assertIn(str(recovery['id']), failure['processing_result'])
        self.assertTrue(failure['event_meta']['resolved'])
        self.assertEqual(failure['event_meta']['recovery_log_id'], recovery['id'])
        self.assertEqual(recovery['processing_status'], 'success')
        self.assertEqual(recovery['result_code'], 'auth_session_recovered')
        self.assertEqual(recovery['event_meta']['recovered_log_id'], failed_id)

    def test_repeated_healthy_sync_does_not_resolve_older_history(self):
        older_id = self.db.add_risk_control_log(
            cookie_id='account',
            event_type='cookie_refresh',
            result_code='session_expired',
            processing_status='failed',
        )
        newer_id = self.db.add_risk_control_log(
            cookie_id='account',
            event_type='cookie_refresh',
            result_code='session_expired',
            processing_status='failed',
        )
        first = self.db.record_auth_recovery_success(
            'account',
            trigger_scene='browser_cookie_sync',
            recovery_session_id='unified:first',
        )
        second = self.db.record_auth_recovery_success(
            'account',
            trigger_scene='browser_cookie_sync',
            recovery_session_id='unified:second',
        )

        self.assertEqual(first['failed_log_id'], newer_id)
        self.assertIsNone(second)
        logs = self.db.get_risk_control_logs(cookie_id='account', limit=10)
        older = next(log for log in logs if log['id'] == older_id)
        self.assertFalse(older.get('processing_result'))


if __name__ == '__main__':
    unittest.main()
