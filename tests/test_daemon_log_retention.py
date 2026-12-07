from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest

from utils.daemon_runner import BoundedStderrLog, STDERR_FILE_BYTES, STDERR_MAX_BYTES


RUNNER = Path(__file__).resolve().parents[1] / "utils" / "daemon_runner.py"


class DaemonLogRetentionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "launchd.stderr.log"

    def open_log(self, **kwargs):
        log = BoundedStderrLog(self.path, max_bytes=500, file_bytes=50, **kwargs)
        self.addCleanup(log.close)
        return log

    def history(self):
        archives = sorted(self.path.parent.glob(self.path.name + ".*"),
                          key=lambda p: int(p.suffix[1:]), reverse=True)
        return b"".join(p.read_bytes() for p in archives + [self.path])

    def test_production_limit_includes_active_file(self):
        self.assertEqual(STDERR_MAX_BYTES, 500_000_000)
        self.assertEqual(STDERR_FILE_BYTES * 10, STDERR_MAX_BYTES)

    def test_migrates_gigabyte_equivalent_legacy_file_keeping_newest_tail(self):
        original = bytes(range(256)) * 5
        self.path.write_bytes(original)
        other = self.path.with_name("launchd.stdout.log")
        other.write_bytes(b"unrelated")
        log = self.open_log()
        self.assertEqual(self.history(), original[-500:])
        self.assertEqual(other.read_bytes(), b"unrelated")
        log.write(b"new errors")
        self.assertLessEqual(len(self.history()), 500)
        self.assertTrue((original + b"new errors").endswith(self.history()))

    def test_every_write_caps_total_and_preserves_order_including_large_records(self):
        log = self.open_log()
        all_data = b""
        for chunk in [b"start\n", "错误\n".encode() * 200, b"end\n"]:
            all_data += chunk
            log.write(chunk)
            retained = self.history()
            self.assertLessEqual(len(retained), 500)
            self.assertTrue(all_data.endswith(retained))
            self.assertTrue(retained.endswith(chunk[-min(len(chunk), 50):]))

    def test_restart_preserves_history_and_continues_rotation(self):
        original = b"0123456789" * 49
        first = self.open_log()
        first.write(original)
        first.close()
        log = self.open_log()
        self.assertEqual(self.history(), original)
        log.write(b"x" * 40)
        self.assertLessEqual(len(self.history()), 500)
        self.assertTrue((original + b"x" * 40).endswith(self.history()))

    def test_normalizes_old_archives_and_does_not_touch_other_logs(self):
        self.path.with_name(self.path.name + ".20").write_bytes(b"old" * 100)
        self.path.with_name(self.path.name + ".1").write_bytes(b"recent" * 80)
        self.path.write_bytes(b"current" * 20)
        expected = (b"old" * 100 + b"recent" * 80 + b"current" * 20)[-500:]
        self.open_log()
        self.assertEqual(self.history(), expected)
        self.assertFalse(self.path.with_name(self.path.name + ".20").exists())

    def test_single_file_budget(self):
        log = BoundedStderrLog(self.path, max_bytes=50, file_bytes=50)
        self.addCleanup(log.close)
        log.write(b"a" * 50 + b"latest")
        self.assertEqual(self.history(), b"latest")

    def test_runner_captures_native_and_subprocess_stderr_and_preserves_exit(self):
        code = ("import os, subprocess, sys; os.write(2, b'native error\\n'); "
                "subprocess.run([sys.executable, '-c', "
                "\"import os; os.write(2, b'child error\\\\n')\"]); "
                "print('normal output'); sys.exit(7)")
        result = subprocess.run([sys.executable, str(RUNNER), str(self.path),
                                 sys.executable, "-c", code], capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 7)
        self.assertEqual(result.stdout, b"normal output\n")
        self.assertEqual(self.path.read_bytes(), b"native error\nchild error\n")

    def test_runner_forwards_termination_and_keeps_final_error(self):
        code = ("import os, signal, time, sys\n"
                "def stop(signum, frame):\n"
                "    os.write(2, b'stopped\\n')\n"
                "    sys.exit(0)\n"
                "signal.signal(signal.SIGTERM, stop)\n"
                "os.write(2, b'ready\\n')\n"
                "time.sleep(60)\n")
        process = subprocess.Popen([sys.executable, str(RUNNER), str(self.path),
                                    sys.executable, "-c", code],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            until = time.monotonic() + 5
            while not self.path.exists() or b"ready" not in self.path.read_bytes():
                if time.monotonic() >= until:
                    self.fail("runner did not start")
                time.sleep(0.02)
            process.send_signal(signal.SIGTERM)
            self.assertEqual(process.wait(timeout=5), 0)
            self.assertEqual(self.path.read_bytes(), b"ready\nstopped\n")
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()


if __name__ == "__main__":
    unittest.main()
