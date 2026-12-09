import os
import sys
from io import StringIO
from logging import CRITICAL, DEBUG, INFO, WARNING, Handler, Logger, disable, getLogger
from logging.handlers import QueueHandler, QueueListener
from multiprocessing import get_context
from signal import SIGABRT, SIGINT, SIGTERM, getsignal
from threading import Event
from unittest.mock import MagicMock

from fabengine.logserver import RichProgressHandler, log_progress_event
from fabengine.processes import SignalHandler, _perform_action_with_progress
from pytest import mark, raises
from rich.console import Console


class TestSignalHandler:
    """Test signal handler class."""

    def test_core(self):
        """Check core features."""
        signaller = SignalHandler()

        assert signaller.stopping is False
        for sig in (SIGABRT, SIGINT, SIGTERM):
            assert getsignal(sig) == signaller._stop_process

    def test_handler(self):
        """Check signal sets _stopping to true."""
        signaller = SignalHandler()

        assert signaller.stopping is False
        os.kill(os.getpid(), SIGTERM)
        assert signaller.stopping is True

    def test_restore(self):
        """Check default signal handlers can be restored."""
        signaller = SignalHandler()
        signaller.restore_signals()

        for sig in (SIGABRT, SIGINT, SIGTERM):
            assert getsignal(sig) != signaller._stop_process


class TestPerformActionWithProgress:
    """Test action lifecycle reporting."""

    @mark.parametrize("fails", (False, True))
    def test_action_disabling_logging_does_not_suppress_later_progress(
        self, caplog, fails
    ):
        """An action's global logging changes must not silence other action types."""

        class DisablingAction:
            """Simulate a third-party action globally disabling logging."""

            def perform(self):
                """Change the logging gate, optionally raising afterward."""
                disable(CRITICAL)
                print("diagnostic after disable")
                if fails:
                    raise RuntimeError("action failed")
                return []

        logger = getLogger("disable.user")
        logger.setLevel(DEBUG)
        previous = logger.manager.disable
        try:
            if fails:
                with raises(RuntimeError, match="action failed"):
                    _perform_action_with_progress(DisablingAction(), logger, True)
            else:
                _perform_action_with_progress(DisablingAction(), logger, True)
            log_progress_event(logger, "queue", "later", "later", "LaterAction")
            events = [
                (record.fab_progress_event, record.fab_progress_kind)
                for record in caplog.records
                if hasattr(record, "fab_progress_event")
            ]
            assert ("finish", "DisablingAction") in events
            assert ("queue", "LaterAction") in events
            assert (("complete", "DisablingAction") in events) is not fails
            assert logger.manager.disable == previous
            assert any(
                record.getMessage() == "diagnostic after disable"
                for record in caplog.records
            )
        finally:
            disable(previous)

    def test_forked_slow_action_does_not_block_other_progress(self):
        """Another worker's completion and diagnostics reach the live renderer."""

        context = get_context("fork")
        running = context.Event()
        release = context.Event()
        completed = Event()
        records = []

        class SlowAction:
            """Wait for the parent to release this action."""

            def perform(self):
                """Keep one worker busy while the other finishes."""
                running.set()
                if not release.wait(10):
                    raise RuntimeError("slow action was not released")
                return []

        class LaterAction:
            """Complete in a different worker."""

            def perform(self):
                """Print a diagnostic before completion."""
                print("later worker diagnostic")
                return []

        class CompletionHandler(Handler):
            """Signal when the listener consumes the later completion."""

            def emit(self, record):
                """Collect real records from the worker logging queue."""
                records.append(record)
                if (
                    getattr(record, "fab_progress_event", None) == "complete"
                    and record.fab_progress_kind == "LaterAction"
                ):
                    completed.set()

        buffer = StringIO()
        handler = RichProgressHandler(
            INFO, INFO, Console(file=buffer, force_terminal=True, width=80, height=8)
        )
        messages = context.Queue()
        queue_handler = QueueHandler(messages)
        logger = getLogger("forked.user")
        logger.setLevel(DEBUG)
        logger.propagate = False
        logger.addHandler(queue_handler)
        listener = QueueListener(messages, handler, CompletionHandler())
        listener.start()
        workers = [
            context.Process(
                target=_perform_action_with_progress, args=(action, logger, True)
            )
            for action in (SlowAction(), LaterAction())
        ]
        try:
            log_progress_event(logger, "queue", "slow", "slow", "SlowAction")
            log_progress_event(logger, "queue", "later", "later", "LaterAction")
            workers[0].start()
            assert running.wait(5), "slow worker did not start"
            workers[1].start()
            assert completed.wait(5), "later worker's completion was not rendered"
            counts = {
                task.description: (task.completed, task.total)
                for task in handler._bars.tasks
            }
            assert counts == {"SlowAction": (0, 1), "LaterAction": (1, 1)}
            assert any(
                record.getMessage() == "later worker diagnostic" for record in records
            )
        finally:
            release.set()
            for worker in workers:
                if worker.pid is not None:
                    worker.join(5)
                    if worker.is_alive():
                        worker.terminate()
                        worker.join()
            listener.stop()
            handler.close()
            logger.removeHandler(queue_handler)
            messages.close()
            messages.join_thread()
        assert all(worker.exitcode == 0 for worker in workers)

    @mark.parametrize("fails", (False, True))
    def test_action_output_is_logged_without_redrawing_inherited_display(
        self, caplog, capsys, fails
    ):
        """Action prints use the queue logger, including partial lines on error."""

        class PrintingAction:
            """Stand in for an action that prints third-party diagnostics."""

            def perform(self):
                """Write complete and partial lines to both streams."""
                print("action stdout")
                print("action stderr", file=sys.stderr)
                print("partial stdout", end="")
                print("partial stderr", end="", file=sys.stderr)
                if fails:
                    raise RuntimeError("action failed")
                return []

        buffer = StringIO()
        handler = RichProgressHandler(
            INFO, INFO, Console(file=buffer, force_terminal=True)
        )
        display_logger = getLogger("display.user")
        display_logger.setLevel(DEBUG)
        display_logger.propagate = False
        display_logger.addHandler(handler)
        log_progress_event(display_logger, "queue", "old", "old", "OldSnapshot")
        before = buffer.tell()
        action_logger = getLogger("action.user")
        action_logger.setLevel(DEBUG)
        action_logger.propagate = False
        action_logger.addHandler(caplog.handler)
        try:
            if fails:
                with raises(RuntimeError, match="action failed"):
                    _perform_action_with_progress(PrintingAction(), action_logger, True)
            else:
                assert (
                    _perform_action_with_progress(PrintingAction(), action_logger, True)
                    == []
                )
            messages = [
                (record.levelno, record.getMessage())
                for record in caplog.records
                if not hasattr(record, "fab_progress_event")
            ]
            assert (INFO, "action stdout") in messages
            assert (WARNING, "action stderr") in messages
            assert (INFO, "partial stdout") in messages
            assert (WARNING, "partial stderr") in messages
            assert "OldSnapshot" not in buffer.getvalue()[before:]
            assert capsys.readouterr() == ("", "")
        finally:
            display_logger.removeHandler(handler)
            action_logger.removeHandler(caplog.handler)
            handler.close()

    @staticmethod
    def _events(logger: MagicMock) -> list[tuple[str, str, str]]:
        """Extract (event, task id, label) from logged records."""
        return [
            (
                call.kwargs["extra"]["fab_progress_event"],
                call.kwargs["extra"]["fab_progress_task_id"],
                call.kwargs["extra"]["fab_progress_label"],
            )
            for call in logger.debug.call_args_list
        ]

    def test_emits_lifecycle_events(self):
        """Start and finish events surround perform."""
        action = MagicMock()
        action.__str__.return_value = "my action"
        action.perform.return_value = ["next"]
        logger = MagicMock(spec=Logger)

        result = _perform_action_with_progress(action, logger, True)

        task_id = str(hash(action))
        assert result == ["next"]
        assert self._events(logger) == [
            ("start", task_id, "my action"),
            ("complete", task_id, "my action"),
            ("finish", task_id, "my action"),
        ]

    def test_no_complete_when_action_requeues_itself(self):
        """An action returning itself is not complete."""
        action = MagicMock()
        action.perform.return_value = [action]
        logger = MagicMock(spec=Logger)

        _perform_action_with_progress(action, logger, True)

        assert [event for event, _, _ in self._events(logger)] == ["start", "finish"]

    def test_emits_finish_on_error(self):
        """The finish event is sent and the error propagates."""
        action = MagicMock()
        action.perform.side_effect = RuntimeError("boom")
        logger = MagicMock(spec=Logger)

        with raises(RuntimeError, match="boom"):
            _perform_action_with_progress(action, logger, True)

        assert [event for event, _, _ in self._events(logger)] == ["start", "finish"]

    def test_disabled_emits_no_events(self):
        """No records are sent when progress is disabled."""
        action = MagicMock()
        action.perform.return_value = []
        logger = MagicMock(spec=Logger)

        assert _perform_action_with_progress(action, logger, False) == []
        logger.debug.assert_not_called()
