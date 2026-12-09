import sys
from inspect import getmodule, stack
from logging import (
    DEBUG,
    ERROR,
    FileHandler,
    Filter,
    Formatter,
    Handler,
    Logger,
    LogRecord,
    StreamHandler,
    getLogger,
)
from logging.handlers import QueueHandler, QueueListener
from multiprocessing import Queue
from multiprocessing.util import register_after_fork
from pathlib import Path
from typing import Literal
from warnings import filterwarnings

from rich.console import Console, Group
from rich.file_proxy import FileProxy
from rich.live import Live
from rich.panel import Panel
from rich.progress import (
    BarColumn,
    MofNCompleteColumn,
    Progress,
    ProgressColumn,
    SpinnerColumn,
    Task,
    TaskID,
    TextColumn,
    TimeElapsedColumn,
)
from rich.text import Text

# Potential ACTION_SPINNER values: clock, dots, earth, growVertical, squareCorners, weather.
ACTION_SPINNER = "earth"
"""Rich spinner used for running actions."""


def make_logger(feature: str, offset: int = 1) -> Logger:
    """Create a hierarchical logger.

    The name of the logger is based on the module name of the caller
    and the calling function, but with the addition of the feature
    name at the second level of the hierarchy.

    If the logger is created in a module, no function name is
    appended.  If the logger is created from the __init__ method of a
    class, the name of the class is used in place of a function.

    :param feature: the name of the logging feature.  Typically
        either "build" or "system".
    :param offset: the number of interpreter stack frames to skip when
        finding the caller name.  Defaults to 1.
    :return: an appropriately named logger.
    """

    # Get information about the caller using the inspect module
    finfo = stack()[offset]
    frame = finfo.frame
    code = frame.f_code
    module = getmodule(frame)
    if module is not None:
        parts = module.__name__.split(".")
    else:
        parts = ["root"]

    if (
        finfo.function == "__init__"
        and len(code.co_varnames)
        and code.co_varnames[0] == "self"
    ):
        # Use the class name
        parts.append(frame.f_locals["self"].__class__.__name__)
    elif finfo.function != "<module>":
        # Use the function name if not called directly in a module
        parts.append(finfo.function)

    # Clean up the name and insert the feature name
    parts = [i.replace("__", "") for i in parts]
    parts.insert(1, feature)

    # Finally assemble the logger
    return getLogger(".".join(parts))


def make_loggers() -> tuple[Logger, Logger]:
    """Create a set of named loggers.
    A simple convenience function that creates a pair of named loggers
    with build and system at the second level of the logging
    hierarchy.  This function is ignored when inspecting the calling
    tree to determine the name to use.

    :return: tuple containing two logger instances, the first
        associated with the build hierarchy and the second with the system
        hierarchy.
    """

    return make_logger("user", 2), make_logger("system", 2)


class EventLogFilter(Filter):
    """Filter log events by name and priority level.

    When provided with a set of logging levels for the various
    different categories, filter out events which fall below the
    specified levels.  If a particular logging level is left
    unspecified, it defaults to ERROR.

    :param user_level: ignore user messages below this level.
    :param system_level: ignore system messags below this level.
    :param other_level: ignore all other types of message below this
        level.

    """

    def __init__(
        self,
        user_level: int | None = None,
        system_level: int | None = None,
        other_level: int | None = None,
    ):
        self._user_level = user_level or ERROR
        self._system_level = system_level or ERROR
        self._other_level = other_level or ERROR

    def filter(self, record: LogRecord) -> bool:
        """Whether record should be logged.

        Apply the different logging levels against the target record
        based on whether its name includes user or system or neither.

        :param record: a LogRecord instance.
        :return: True if record should be logged and False if it
            should be discarded.
        """
        if ".user." in record.name or record.name.endswith(".user"):
            return record.levelno >= self._user_level
        if ".system." in record.name or record.name.endswith(".system"):
            return record.levelno >= self._system_level
        return record.levelno >= self._other_level


class LoggingServer:
    """Logging server process.

    Use a queue to manage log messages from multiple parallel
    processes to ensure they are written out sequentially.  Provide
    the ability to write all messages to a logfile and the abilty to
    select which messages get written to the console output.

    :param logfile: path to the log file.  If specified, the log will
        include all messages passed to the logging framework.
    :param user_level: do not send user messages below this level to
        the console.
    :param system_level: do not send user messages below this level to
        the console.
    """

    def __init__(
        self,
        logfile: Path | None = None,
        user_level: int | None = None,
        system_level: int | None = None,
    ):
        self._logfile = logfile
        self._user_level = user_level
        self._system_level = system_level

        # Logging infrastructure
        self._messages: Queue = Queue()
        self._handler = QueueHandler(self._messages)
        self._listener = None
        self._handlers: list[Handler] = []
        root = getLogger()
        root.addHandler(self._handler)
        root.setLevel(DEBUG)

    def _make_console_handler(self) -> Handler:
        """Create the handler that writes filtered messages to the console.

        :return: a stream handler filtered by the user and system levels.
        """

        formatter = Formatter(
            "%(asctime)s %(levelname)-8s %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
        )
        sh = StreamHandler()
        sh.setFormatter(formatter)
        sh.addFilter(EventLogFilter(self._user_level, self._system_level))
        return sh

    def __enter__(self):
        """Start the logging server."""

        # It should be safe ignore process/threading warnings about
        # potential deadlocks because the build system only uses
        # processes and not threads
        filterwarnings(
            "ignore",
            message=".*may lead to deadlocks in the child.*",
            category=DeprecationWarning,
        )

        handlers = []

        if self._logfile is not None:
            formatter = Formatter(
                "%(asctime)s:%(levelname)s:%(processName)s:%(name)s:%(message)s",
                datefmt="%Y-%m-%d %H:%M:%S",
            )
            fh = FileHandler(filename=self._logfile)
            fh.setFormatter(formatter)
            handlers.append(fh)

        handlers.append(self._make_console_handler())

        self._handlers = handlers
        self._listener = QueueListener(self._messages, *handlers)
        self._listener.start()
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        """Shut down the logging server.

        Ensure that exceptions are logged while the framework is still
        running and re-raise them to expose them to the caller.
        Always log a message before stopping the server.
        """

        system = make_logger("system")
        if exc_type is not None:
            system.exception("An exception has occurred")
        system.info("Stopping logging server")
        self._listener.stop()
        for handler in self._handlers:
            handler.close()

        if exc_type is not None:
            raise


ProgressEvent = Literal["queue", "start", "finish", "complete"]

_PROGRESS_VERBS = {
    "queue": "Queued",
    "start": "Performing",
    "finish": "Finished",
    "complete": "Done",
}


def log_progress_event(
    logger: Logger,
    event: ProgressEvent,
    task_id: str,
    label: str,
    kind: str = "",
) -> None:
    """Report a change in the state of a task.

    The record carries a plain text message and extra attributes that a
    progress-aware handler uses to maintain a live display.

    :param logger: logger used to send the record.
    :param event: "queue" when a task is added to the work queue,
        "start" and "finish" around its execution, and "complete"
        when it has finished and will not be run again.
    :param task_id: identifier unique among concurrently active tasks.
    :param label: human-readable description of the task.
    :param kind: the type of task, used to group progress bars.
    """

    logger.debug(
        "%s: %s",
        _PROGRESS_VERBS[event],
        label,
        extra={
            "fab_progress_event": event,
            "fab_progress_task_id": task_id,
            "fab_progress_label": label,
            "fab_progress_kind": kind,
        },
    )


class _BarTitleColumn(ProgressColumn):
    """Color each title using the corresponding progress bar's fill style."""

    def __init__(self, bar: BarColumn):
        """Share the bar's working and finished styles."""

        super().__init__()
        self._bar = bar

    def render(self, task: Task) -> Text:
        """Render a literal action-type title in the bar's current color."""

        style = self._bar.finished_style if task.finished else self._bar.complete_style
        return Text(task.description, style=style)


class RichProgressHandler(Handler):
    """Display progress bars and active tasks, printing other records above.

    One bar per kind of task shows how many have completed out of the
    number queued so far, with a spinner row for each running task
    beneath the bars inside a panel.  Progress records are shown regardless
    of their level.  All other records are filtered like the plain console
    output and printed through the same console so the live display is
    not disrupted.

    :param user_level: do not show user messages below this level.
    :param system_level: do not show system messages below this level.
    :param console: console used for both progress and log output.
    """

    def __init__(
        self,
        user_level: int | None,
        system_level: int | None,
        console: Console,
    ):
        super().__init__()
        self._console = console
        self._event_filter = EventLogFilter(user_level, system_level)
        self._formatter = Formatter(
            "%(asctime)s %(levelname)-8s %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
        )
        bar = BarColumn()
        self._bars = Progress(
            _BarTitleColumn(bar),
            bar,
            MofNCompleteColumn(),
            console=console,
        )
        self._spinners = Progress(
            SpinnerColumn(spinner_name=ACTION_SPINNER),
            TextColumn("{task.description}"),
            TimeElapsedColumn(),
            console=console,
        )
        self._rows: dict[str, TaskID] = {}
        self._kinds: dict[str, TaskID] = {}
        self._totals: dict[str, int] = {}
        self._started = False
        self._finalizing = False
        self._live = Live(
            console=console,
            get_renderable=self._render_progress,
        )
        register_after_fork(self, RichProgressHandler._after_fork)

    def _after_fork(self) -> None:
        """Remove inherited live stream proxies from worker processes."""

        if isinstance(sys.stdout, FileProxy):
            sys.stdout = sys.stdout.rich_proxied_file
        if isinstance(sys.stderr, FileProxy):
            sys.stderr = sys.stderr.rich_proxied_file
        self._started = False

    def _render_progress(self) -> Panel:
        """Fit current work in the viewport, retaining all bars at shutdown."""

        if self._finalizing:
            return Panel(self._bars, title="[bold]Build progress[/bold]")

        height = max(1, self._console.height - 3)
        spinners = self._spinners.tasks
        spinner_count = min(len(spinners), max(1, height // 3))
        bars = sorted(self._bars.tasks, key=lambda task: (task.finished, -task.id))[
            : max(1, height - spinner_count)
        ]
        return Panel(
            Group(
                self._bars.make_tasks_table(bars),
                self._spinners.make_tasks_table(spinners[:spinner_count]),
            ),
            title="[bold]Build progress[/bold]",
        )

    def _bar(self, kind: str) -> TaskID:
        """Get the bar for a kind of task, creating it if needed."""

        if kind not in self._kinds:
            self._kinds[kind] = self._bars.add_task(kind, total=0)
        return self._kinds[kind]

    def emit(self, record: LogRecord) -> None:
        """Update the display for a record.

        :param record: the record to display.
        """

        fields = record.__dict__
        event = fields.get("fab_progress_event")
        try:
            if event is None:
                if self._event_filter.filter(record):
                    self._console.print(
                        self._formatter.format(record),
                        markup=False,
                        highlight=False,
                        soft_wrap=True,
                    )
                return

            task_id = fields["fab_progress_task_id"]
            if event == "queue":
                kind = fields["fab_progress_kind"]
                self._totals[kind] = self._totals.get(kind, 0) + 1
                self._bars.update(self._bar(kind), total=self._totals[kind])
            elif event == "complete":
                self._bars.advance(self._bar(fields["fab_progress_kind"]))
            elif event == "start":
                self._rows[task_id] = self._spinners.add_task(
                    fields["fab_progress_label"]
                )
            elif event == "finish":
                row = self._rows.pop(task_id, None)
                if row is not None:
                    self._spinners.remove_task(row)
            if not self._started:
                self._live.start(refresh=True)
                self._started = True
        except Exception:  # noqa: BLE001
            self.handleError(record)

    def close(self) -> None:
        """Stop the live display."""

        if self._started:
            self._finalizing = True
            self._live.stop()
            self._started = False
        super().close()


class RichLoggingServer(LoggingServer):
    """Logging server that shows active tasks with Rich spinners.

    Falls back to plain console output when stderr is not an
    interactive terminal.
    """

    def _make_console_handler(self) -> Handler:
        """Create a Rich handler, or the plain one without a terminal.

        :return: handler for console output.
        """

        console = Console(stderr=True)
        if not console.is_terminal:
            return super()._make_console_handler()
        return RichProgressHandler(self._user_level, self._system_level, console)
