##############################################################################
# (c) Crown copyright Met Office. All rights reserved.
# For further details please refer to the file COPYRIGHT
# which you should have received as part of this distribution
##############################################################################
"""
Tests Shell tools.
"""

from fab.tools.category import Category
from fab.tools.shell import Shell
from pytest_subprocess.fake_process import FakeProcess

from tests.fab.conftest import ExtendedRecorder, call_list, not_found_callback


def test_constructor() -> None:
    """
    Tests construction from an argument list.
    """
    bash = Shell("nish")
    assert bash.category == Category.SHELL
    assert bash.name == "nish"
    assert bash.exec_name == "nish"


def test_check_available(fake_process: FakeProcess) -> None:
    """
    Tests availability functionality.
    """
    fake_process.register(["nish", "-c", "echo hello"])
    fake_process.register(["nish", "-c", "echo hello"], callback=not_found_callback)

    shell = Shell("nish")
    assert shell.check_available()

    # Test behaviour if a runtime error happens:
    assert not shell.check_available()

    assert call_list(fake_process) == [
        ["nish", "-c", "echo hello"],
        ["nish", "-c", "echo hello"],
    ]


def test_exec_single_arg(subproc_record: ExtendedRecorder) -> None:
    """
    Tests shell script without additional parameters.
    """
    ksh = Shell("ksh")
    ksh.exec("echo")
    assert subproc_record.invocations() == [["ksh", "-c", "echo"]]


def test_shell_exec_multiple_args(subproc_record: ExtendedRecorder) -> None:
    """
    Tests shell script with parameters.

    When a shell is invoked as ``sh -c``, only the single argument that
    follows ``-c`` is the script that gets executed; any further words
    passed on the command line become positional parameters (``$0``,
    ``$1``, ...) of that script instead of extra words of the command.
    So a list of parameters must be joined into one string before being
    handed to ``-c``, otherwise everything after the first element is
    silently dropped from the executed command.
    """
    csh = Shell("csh")
    csh.exec(["some", "shell", "function"])
    assert subproc_record.invocations() == [["csh", "-c", "some shell function"]]


def test_shell_exec_multiple_args_with_special_characters(
    subproc_record: ExtendedRecorder,
) -> None:
    """
    Tests that parameters needing shell-quoting survive being joined.

    This reproduces the scenario from the bug report: a command such as
    ``nf-config --fflags`` must still reach the target program as two
    distinct arguments once it is run inside ``sh -c``.
    """
    sh = Shell("sh")
    sh.exec(["nf-config", "--fflags", "a value with spaces"])
    assert subproc_record.invocations() == [
        ["sh", "-c", "nf-config --fflags 'a value with spaces'"]
    ]


def test_shell_exec_passes_cwd_and_env(subproc_record: ExtendedRecorder) -> None:
    """
    Tests that cwd and env are forwarded to the underlying subprocess call.
    """
    sh = Shell("sh")
    sh.exec("echo hello", env={"MY_VAR": "1"}, cwd="/tmp")
    assert subproc_record.invocations() == [["sh", "-c", "echo hello"]]
    extras = subproc_record.extras()
    assert len(extras) == 1
    assert extras[0]["env"] == "{'MY_VAR': '1'}"
    assert extras[0]["cwd"] == "/tmp"
