from io import StringIO
from logging import DEBUG, ERROR, INFO, Logger, LogRecord, getLogger
from multiprocessing import Process, get_context

from fabengine.logserver import (
    EventLogFilter,
    LoggingServer,
    RichLoggingServer,
    RichProgressHandler,
    log_progress_event,
    make_logger,
    make_loggers,
)
from pytest import MonkeyPatch, mark, raises
from rich.console import Console
from rich.text import Text


class TestMakeLogger:
    """Check creation of loggers works as expected."""

    def test_function_logger(self):
        """Create a single logger in the user hierarchy."""

        logger = make_logger("user")
        assert isinstance(logger, Logger)
        assert ".user." in logger.name
        assert logger.name.endswith(".test_function_logger")

    def test_class_logger(self):
        """Create a logger inside an instance."""

        class MyClass:
            """Example class."""

            def __init__(self):
                self.logger = make_logger("user")

        m = MyClass()
        assert isinstance(m.logger, Logger)
        assert ".user." in m.logger.name
        assert m.logger.name.endswith(".MyClass")

    def test_multiple_loggers(self):
        """Create build and system loggers."""

        loggers = make_loggers()
        assert len(loggers) == 2
        assert all(isinstance(i, Logger) for i in loggers)
        assert ".user." in loggers[0].name
        assert ".system." in loggers[1].name
        assert loggers[0].name.endswith(".test_multiple_loggers")
        assert loggers[1].name.endswith(".test_multiple_loggers")


@mark.parametrize(
    "user, system, other, level, name, result",
    [
        (DEBUG, None, None, DEBUG, "toy.user", True),
        (INFO, None, None, DEBUG, "toy.user", False),
        (DEBUG, None, None, DEBUG, "toy.user.module", True),
        (None, DEBUG, None, DEBUG, "toy.system", True),
        (None, INFO, None, DEBUG, "toy.system", False),
        (None, DEBUG, None, DEBUG, "toy.system.module", True),
        (None, None, DEBUG, DEBUG, "toy", True),
        (None, None, INFO, DEBUG, "toy", False),
        (None, None, INFO, DEBUG, "toy.module", False),
        (DEBUG, None, None, ERROR, "toy.system", True),
    ],
    ids=[
        "user allow",
        "user block",
        "user+module allow",
        "system allow",
        "system block",
        "system+module allow",
        "other allow",
        "other block",
        "other+module allow",
        "user system error allow",
    ],
)
def test_event_filter(user, system, other, level, name, result):

    event = EventLogFilter(user, system, other)
    record = LogRecord(name, level, "test_logserver.py", 1, "test", (), None)

    assert event.filter(record) is result


def worker():
    """Trivial worker function."""
    getLogger("toy.user").info("test from worker")


def _print_from_forked_worker(buffer, connection):
    """Report whether a child print redraws the parent's copied live table."""

    before = buffer.tell()
    print("child diagnostic", flush=True)
    connection.send(buffer.getvalue()[before:])
    connection.close()


def test_server(capsys):
    server = LoggingServer(user_level=INFO)

    with server:
        getLogger("toy.user").info("test from parent")

        wp = Process(target=worker)
        wp.start()
        wp.join()

    _, err = capsys.readouterr()
    assert "test from parent" in err
    assert "test from worker" in err


def test_server_logfile(tmp_path):
    log = tmp_path / "test.log"

    with LoggingServer(user_level=INFO, logfile=log):
        getLogger("toy.user").info("user information")
        getLogger("toy.user").debug("user debug")
        getLogger("toy.system").info("system information")
        getLogger("toy.system").debug("system debug")
        getLogger("toy.other").info("other information")
        getLogger("toy.other").debug("other debug")

    assert log.exists()

    lines = "".join(log.open("rt").readlines())

    assert "INFO:MainProcess:toy.user:user information\n" in lines
    assert "DEBUG:MainProcess:toy.user:user debug\n" in lines
    assert "INFO:MainProcess:toy.system:system information\n" in lines
    assert "DEBUG:MainProcess:toy.system:system debug\n" in lines
    assert "INFO:MainProcess:toy.other:other information\n" in lines
    assert "DEBUG:MainProcess:toy.other:other debug\n" in lines


def test_server_exceptions(capsys, tmp_path):

    log = tmp_path / "test.log"

    with raises(RuntimeError) as exc_info, LoggingServer(user_level=INFO, logfile=log):
        raise RuntimeError("test error logging")

    assert exc_info.type is RuntimeError

    _, err = capsys.readouterr()
    assert "An exception has occurred" in err
    assert "RuntimeError: test error logging" in err

    assert log.exists()

    lines = "".join(log.open("rt").readlines())

    assert (
        "ERROR:MainProcess:fabengine.system.logserver.exit:An exception has occurred\n"
        in lines
    )
    assert "RuntimeError: test error logging" in lines


def _rich_setup(level: int = INFO):
    """Create a handler, its output buffer and an isolated user logger."""

    buffer = StringIO()
    console = Console(file=buffer, force_terminal=True, width=100)
    handler = RichProgressHandler(level, level, console)
    logger = getLogger("toy.user.rich")
    logger.propagate = False
    logger.setLevel(DEBUG)
    logger.handlers = [handler]
    return handler, buffer, logger


class TestRichProgressHandler:
    """Check the Rich progress handler."""

    def test_progress_burst_is_coalesced_until_scheduled_refresh(self):
        """Queue records update counts without forcing one full redraw per record."""

        handler, buffer, logger = _rich_setup()
        handler._live.auto_refresh = False
        try:
            log_progress_event(logger, "queue", "0", "a", "Compile")
            assert "Compile" in buffer.getvalue()
            before = buffer.getvalue()
            for index in range(1, 101):
                log_progress_event(logger, "queue", str(index), "a", "Compile")
            assert handler._bars.tasks[0].total == 101
            assert buffer.getvalue() == before
            handler._live.refresh()
            assert "0/101" in Text.from_ansi(buffer.getvalue()).plain
        finally:
            handler.close()

    @mark.parametrize("finished", (False, True))
    def test_title_matches_filled_bar_color(self, finished):
        """Action titles follow both the working and completed bar colors."""

        handler, _, logger = _rich_setup()
        try:
            log_progress_event(logger, "queue", "1", "a", "Compile")
            log_progress_event(logger, "queue", "2", "b", "Compile")
            log_progress_event(logger, "complete", "1", "a", "Compile")
            if finished:
                log_progress_event(logger, "complete", "2", "b", "Compile")
            segments = list(handler._console.render(handler._live.renderable))
            title = next(segment for segment in segments if "Compile" in segment.text)
            filled = next(segment for segment in segments if "━" in segment.text)
            assert title.style is not None and title.style.color is not None
            assert filled.style is not None
            assert title.style.color == filled.style.color
        finally:
            handler.close()

    @mark.parametrize("label", ("running action", "running action " * 30))
    def test_panel_fits_short_terminal(self, label):
        """The panel includes current bars and a spinner without clipping borders."""

        buffer = StringIO()
        console = Console(file=buffer, force_terminal=True, width=80, height=8)
        handler = RichProgressHandler(INFO, INFO, console)
        logger = getLogger("panel.user")
        logger.setLevel(DEBUG)
        logger.propagate = False
        logger.addHandler(handler)
        try:
            for index in range(12):
                kind = f"Older{index}"
                log_progress_event(logger, "queue", kind, kind, kind)
                log_progress_event(logger, "complete", kind, kind, kind)
            log_progress_event(logger, "queue", "slow", "a", "PSyclone")
            log_progress_event(logger, "start", "slow", label, "PSyclone")
            lines = console.render_lines(handler._live.renderable, pad=False)
            text = "\n".join(
                "".join(segment.text for segment in line) for line in lines
            )
            assert len(lines) <= console.height
            assert "Build progress" in text
            assert "PSyclone" in text and "running action" in text
            assert text.startswith("╭") and text.endswith("╯")
        finally:
            logger.removeHandler(handler)
            handler.close()

    def test_parent_prints_share_console_without_worker_snapshot_redraws(self):
        """Parent prints stay live-aware, but children cannot redraw stale bars."""

        handler, buffer, logger = _rich_setup()
        context = get_context("fork")
        reader, writer = context.Pipe(duplex=False)
        worker = context.Process(
            target=_print_from_forked_worker, args=(buffer, writer)
        )
        try:
            log_progress_event(logger, "queue", "old", "old", "OldSnapshot")
            print("parent diagnostic", flush=True)
            assert "parent diagnostic" in buffer.getvalue()
            worker.start()
            writer.close()
            assert reader.poll(5), "worker did not report its terminal output"
            child_output = reader.recv()
            assert "OldSnapshot" not in child_output
        finally:
            if worker.pid is not None:
                worker.join(5)
                if worker.is_alive():
                    worker.terminate()
                    worker.join()
            reader.close()
            writer.close()
            handler.close()
        assert worker.exitcode == 0

    @mark.parametrize("label", ("long action", "long action " * 30))
    def test_later_bars_update_while_slow_action_runs_in_short_terminal(self, label):
        """Older completed rows must not hide current work below the viewport."""

        buffer = StringIO()
        handler = RichProgressHandler(
            INFO, INFO, Console(file=buffer, force_terminal=True, width=80, height=8)
        )
        logger = getLogger("short.user")
        logger.setLevel(DEBUG)
        logger.propagate = False
        logger.addHandler(handler)
        try:
            for index in range(12):
                kind = f"Older{index}"
                log_progress_event(logger, "queue", kind, kind, kind)
                log_progress_event(logger, "complete", kind, kind, kind)
            log_progress_event(logger, "queue", "slow", "long action", "PSyclone")
            log_progress_event(logger, "start", "slow", label, "PSyclone")
            log_progress_event(logger, "queue", "a", "a", "LaterAnalysis")
            log_progress_event(logger, "queue", "b", "b", "LaterAnalysis")
            before = buffer.tell()
            log_progress_event(logger, "complete", "a", "a", "LaterAnalysis")
            handler._live.refresh()
            frame = Text.from_ansi(buffer.getvalue()[before:]).plain
            assert "PSyclone" in frame
            assert "LaterAnalysis" in frame
            assert "1/2" in frame
            assert "long action" in frame
            assert len(frame.splitlines()) <= 8
        finally:
            logger.removeHandler(handler)
            handler.close()

    @mark.parametrize("terminal", (False, True))
    def test_close_retains_all_bars_beyond_terminal_height(self, terminal):
        """The final table remains in scrollback without unfinished spinners."""

        buffer = StringIO()
        handler = RichProgressHandler(
            INFO,
            INFO,
            Console(file=buffer, force_terminal=terminal, width=80, height=5),
        )
        logger = getLogger("final.user")
        logger.setLevel(DEBUG)
        logger.propagate = False
        logger.addHandler(handler)
        for index in range(12):
            kind = f"Action{index}"
            log_progress_event(logger, "queue", kind, kind, kind)
            if index < 11:
                log_progress_event(logger, "complete", kind, kind, kind)
        log_progress_event(logger, "start", "11", "unfinished action", "Action11")
        before = buffer.tell()
        handler.close()
        logger.removeHandler(handler)
        output = buffer.getvalue()[before:]
        final = Text.from_ansi(output).plain
        for index in range(12):
            assert f"Action{index}" in final
        assert "0/1" in final
        assert "unfinished action" not in final
        if terminal:
            assert output.rfind("\x1b[2K") < output.find("Action0")

    def test_tracks_concurrent_tasks(self):
        """Overlapping tasks get separate rows that are removed on finish."""

        handler, buffer, logger = _rich_setup()
        log_progress_event(logger, "start", "1", "first action")
        log_progress_event(logger, "start", "2", "second action")
        handler._live.refresh()
        assert len(handler._rows) == 2
        assert "first action" in buffer.getvalue()
        assert "second action" in buffer.getvalue()
        log_progress_event(logger, "finish", "1", "first action")
        log_progress_event(logger, "finish", "2", "second action")
        assert handler._rows == {}
        handler.close()

    def test_interleaves_ordinary_logs(self):
        """Warnings and errors print while progress is active."""

        handler, buffer, logger = _rich_setup()
        log_progress_event(logger, "start", "1", "busy action")
        logger.warning("careful")
        logger.error("broken")
        log_progress_event(logger, "finish", "1", "busy action")
        handler.close()
        output = buffer.getvalue()
        assert "careful" in output
        assert "broken" in output
        assert "Performing:" not in output
        assert "Done:" not in output

    def test_bars_track_queued_and_completed_by_kind(self):
        """Each kind has a bar with completed out of queued so far."""

        handler, buffer, logger = _rich_setup()
        log_progress_event(logger, "queue", "1", "a", "Compile")
        log_progress_event(logger, "queue", "2", "b", "Compile")
        log_progress_event(logger, "queue", "3", "c", "Link")
        log_progress_event(logger, "complete", "1", "a", "Compile")
        bars = {
            task.description: (task.completed, task.total)
            for task in handler._bars.tasks
        }
        assert bars == {"Compile": (1, 2), "Link": (0, 1)}
        log_progress_event(logger, "queue", "4", "d", "Compile")
        assert handler._bars.tasks[0].total == 3
        assert "Performing:" not in buffer.getvalue()
        handler.close()

    def test_accepts_debug_progress_at_info(self):
        """Progress records show even though the user level is INFO."""

        handler, buffer, logger = _rich_setup(INFO)
        logger.debug("hidden debug")
        log_progress_event(logger, "start", "1", "debug level action")
        assert "debug level action" in buffer.getvalue()
        assert "hidden debug" not in buffer.getvalue()
        handler.close()


class TestRichLoggingServer:
    """Check Rich logging server selection."""

    def test_falls_back_without_terminal(self, monkeypatch: MonkeyPatch):
        """Use the plain handler when stderr is not a terminal."""

        monkeypatch.delenv("FORCE_COLOR", raising=False)
        monkeypatch.setenv("TERM", "dumb")
        server = RichLoggingServer(user_level=INFO)
        assert not isinstance(server._make_console_handler(), RichProgressHandler)
