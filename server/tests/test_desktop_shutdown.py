"""Graceful desktop shutdown contract tests; these run without the GPU."""

import io
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from server.desktop_shutdown import watch_shutdown_pipe
from server.jobs import JobQueue


class DesktopShutdownTests(unittest.TestCase):
    def test_shutdown_command_sets_the_server_exit_event(self):
        requested = threading.Event()
        reader = watch_shutdown_pipe(io.StringIO("shutdown\n"), requested)
        reader.join(1)
        self.assertFalse(reader.is_alive())
        self.assertTrue(requested.is_set())

    def test_programs_started_while_waiting_do_not_share_the_pipe(self):
        script = (
            "import subprocess, sys, threading\n"
            "from server.desktop_shutdown import take_stdin, watch_shutdown_pipe\n"
            "requested = threading.Event()\n"
            "watch_shutdown_pipe(take_stdin(), requested)\n"
            "child = subprocess.run([sys.executable, '-c', 'import sys; print(len(sys.stdin.read()))'],\n"
            "                       stdout=subprocess.PIPE, timeout=30)\n"
            "print('child', child.stdout.decode().strip(), flush=True)\n"
            "print('asked', requested.wait(30), flush=True)\n"
        )
        server = subprocess.Popen([sys.executable, "-B", "-c", script], cwd=Path(__file__).resolve().parents[2],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(server.stdout.readline().strip(), "child 0")
            server.stdin.write("shutdown\n")
            server.stdin.flush()
            self.assertEqual(server.stdout.readline().strip(), "asked True")
            self.assertEqual(server.wait(30), 0)
        finally:
            server.kill()
            server.stdin.close()
            server.stdout.close()

    def test_closed_parent_pipe_requests_server_exit(self):
        requested = threading.Event()
        reader = watch_shutdown_pipe(io.StringIO(""), requested)
        reader.join(1)
        self.assertFalse(reader.is_alive())
        self.assertTrue(requested.is_set())

    def test_queue_close_cancels_active_job_and_waits_without_timeout(self):
        job = SimpleNamespace(state="running", finishing=False, cancelled=False,
                              shutting_down=False, pausing=True)
        queue = object.__new__(JobQueue)
        queue.lock = threading.Condition()
        queue.jobs = {"active": job}
        queue.engine = SimpleNamespace(cancel=Mock())
        queue.thread = Mock()

        queue.close()

        self.assertTrue(queue.closing)
        self.assertTrue(job.cancelled)
        self.assertTrue(job.shutting_down)
        self.assertFalse(job.pausing)
        queue.engine.cancel.assert_called_once_with()
        queue.thread.join.assert_called_once_with(75)


if __name__ == "__main__":
    unittest.main()
