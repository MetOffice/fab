##############################################################################
# (c) Crown copyright Met Office. All rights reserved.
# For further details please refer to the file COPYRIGHT
# which you should have received as part of this distribution
##############################################################################

"""This file contains a base class for shells. This can be used to execute
other scripts.
"""

from __future__ import annotations

import shlex
from pathlib import Path

from fab.tools.category import Category
from fab.tools.tool import Tool


class Shell(Tool):
    """A simple wrapper that runs a shell script. There seems to be no
    consistent way to simply check if a shell is working - not only support
    a version command (e.g. sh and dash don't). Instead, availability
    is tested by running a simple 'echo' command.

    :name: the path to the script to run.
    """

    Category.add("SHELL")

    def __init__(self, name: str):
        super().__init__(
            name=name,
            exec_name=name,
            availability_option=["-c", "echo hello"],
            category=Category.SHELL,
        )

    def exec(
        self,
        command: str | list[Path | str],
        env: dict[str, str] | None = None,
        cwd: Path | str | None = None,
    ) -> str:
        """Executes the specified command.

        :param command: the command and potential parameters to execute. If
            a list is given, its elements are joined (with shell-safe
            quoting) into a single string, since a shell invoked as
            ``sh -c`` only treats the first argument after ``-c`` as the
            script to run: any further list elements would otherwise be
            passed as positional parameters (``$0``, ``$1``, ...) to that
            script rather than as extra words of the command itself.
        :param env: optional environment for the command. By default it
            will use the current session's environment.
        :param cwd: optional working directory for the command. By default
            it will use the current working directory.

        :returns: stdout of the result.
        """
        if isinstance(command, str):
            script = command
        else:
            script = shlex.join(str(part) for part in command)
        params: list[Path | str] = ["-c", script]
        return super().run(
            additional_parameters=params,
            capture_output=True,
            env=env,
            cwd=cwd,
        )

