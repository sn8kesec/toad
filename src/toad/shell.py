from __future__ import annotations


from contextlib import suppress
import os
import re
import asyncio
import codecs
import fcntl
import platform
import pty
import struct
import termios
from dataclasses import dataclass
from typing import TYPE_CHECKING

from textual import log
from textual.message import Message

from toad.shell_read import shell_read

from toad.widgets.terminal import Terminal

if TYPE_CHECKING:
    from toad.widgets.conversation import Conversation

IS_MACOS = platform.system() == "Darwin"

STARTUP_TIMEOUT_SECONDS = 2.0
"""A shell that does not report its start in this time is used anyway."""

REPORT_COMMAND = r'''printf "\033]2025;%s;NUMBER\033\\" "$(pwd)"'''
"""Reports the end of a command, and the directory. POSIX has no `\\e`."""
STARTED_COMMAND = r'''printf "\033]2025;;0\033\\"'''
"""Reports that the shell has started."""
RE_REPORT = re.compile(r"\x1b\]2025;[^\x1b]*;(\d+)\x1b")


def resize_pty(fd, cols, rows):
    """Resize the pseudo-terminal"""
    # Pack the dimensions into the format expected by TIOCSWINSZ
    try:
        size = struct.pack("HHHH", rows, cols, 0, 0)
        fcntl.ioctl(fd, termios.TIOCSWINSZ, size)
    except OSError:
        # Possibly file descriptor closed
        pass


@dataclass
class CurrentWorkingDirectoryChanged(Message):
    """Current working directory has changed in shell."""

    path: str


@dataclass
class ShellFinished(Message):
    """The shell finished."""


class Shell:
    """Responsible for shell interactions in Conversation."""

    def __init__(
        self,
        conversation: Conversation,
        working_directory: str,
        shell="",
        start="",
        hide_start: bool = True,
    ) -> None:
        self.conversation = conversation
        self.working_directory = working_directory

        self.terminal: Terminal | None = None
        self.new_log: bool = False
        self.shell = shell or os.environ.get("SHELL", "sh")
        self.shell_start = start
        self.hide_start = hide_start
        self.master: int | None = None
        self._task: asyncio.Task | None = None
        self._process: asyncio.subprocess.Process | None = None

        self._finished: bool = False
        self._ready_event: asyncio.Event = asyncio.Event()

        self._hide_echo: set[bytes] = set()
        """A set of byte strings to remove from output."""

        self._hide_output = hide_start
        """Hide all output."""

        self._pid: int | None = None
        """Shell process id"""
        self._sent_count = 0
        """Number of commands sent"""
        self._reported_count = 0
        """Number of the last command that reported its end"""
        self._interrupted = False
        """Was the last command interrupted? It may not report its end."""
        self._idle_group: int | None = None
        """Foreground process group when the shell last reported, if it has"""
        self._report_tail = ""
        """Output that may be the start of a report"""

    @property
    def is_finished(self) -> bool:
        return self._finished

    def _is_busy(self) -> bool:
        """Check if the shell is busy.

        Called from a thread by `is_busy`.

        Returns:
            `True` if a command is running, or `False` if the shell is waiting for input.

        """
        if self._pid is None:
            return False
        import psutil

        try:
            shell_process = psutil.Process(self._pid)
            children = shell_process.children(recursive=True)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            return False
        else:
            return bool(children)

    async def is_busy(self) -> bool:
        """Is there a process running in the shell?

        Returns:
            `True` if a command is running, or `False` if the shell is waiting for input.
        """
        return await asyncio.to_thread(self._is_busy)

    def _get_foreground_group(self) -> int | None:
        if self.master is None:
            return None
        try:
            group = os.tcgetpgrp(self.master)
        except OSError:
            return None
        return group if group > 0 else None

    @property
    def is_command_running(self) -> bool:
        """Is there a command to interrupt? A background job does not count."""
        if self._reported_count == self._sent_count:
            return False
        if not self._interrupted:
            return True
        # It may have ignored the interrupt, or have ended with no report
        group = self._get_foreground_group()
        if group is None or self._idle_group is None:
            return False
        return group != self._idle_group

    def _read_reports(self, text: str) -> None:
        """Follow the reports of the shell.

        Args:
            text: Output of the shell.
        """
        text = self._report_tail + text
        end = 0
        for match in RE_REPORT.finditer(text):
            # The end of one report may start the next
            end = match.end() - 1
            self._reported_count = int(match[1])
            self._idle_group = self._get_foreground_group()
            self._ready_event.set()
        start = text.rfind("\x1b", end)
        self._report_tail = "" if start < 0 else text[start : start + 8192]

    async def wait_for_ready(self) -> None:
        await self._ready_event.wait()

    async def send(self, command: str, width: int, height: int) -> None:
        await self._ready_event.wait()
        if self.master is None:
            print("TTY FD not set")
            return

        if self.terminal is not None:
            self.terminal.finalize()
            self.terminal = None

        try:
            await asyncio.to_thread(resize_pty, self.master, width, max(height, 1))
        except OSError:
            pass

        self._sent_count += 1
        self._interrupted = False
        report_command = REPORT_COMMAND.replace("NUMBER", str(self._sent_count))
        get_pwd_command = f"{command};{report_command}\n"
        await self.write(get_pwd_command, hide_echo=True)

    async def send_input(self, text: str, paste: bool = False) -> None:
        await self._ready_event.wait()
        if self.master is None:
            return
        if paste and self.terminal is not None and self.terminal.state.bracketed_paste:
            text = f"\x1b[200~{text}\x1b[201~"
        await self.write(f"{text}\n", hide_echo=True)

    def _on_task_done(self, task: asyncio.Task[None]) -> None:
        if not task.cancelled():
            if (error := task.exception()) is not None:
                log.error(f"Shell task failed: {error!r}")
        self.master = None
        if not self._finished:
            self._finished = True
            self._ready_event.set()
            self.conversation.post_message(ShellFinished())
        else:
            self._ready_event.set()

    def start(self) -> None:
        assert self._task is None
        self._task = asyncio.create_task(self.run(), name=repr(self))
        self._task.add_done_callback(self._on_task_done)
        log("shell starting")

    async def interrupt(self) -> None:
        """Interrupt the running command."""
        await self.write(b"\x03")

    def update_size(self, width: int, height: int) -> None:
        """Update the size of the shell pty.

        Args:
            width: Desired width.
            height: Desired height.
        """
        if self.master is None:
            return
        with suppress(OSError):
            resize_pty(self.master, width, max(height, 1))

    async def write(
        self, text: str | bytes, hide_echo: bool = False, hide_output: bool = False
    ) -> int:
        if self.master is None:
            return 0
        text_bytes = text.encode("utf-8", "ignore") if isinstance(text, str) else text

        if b"\x03" in text_bytes:
            # An interrupted command may not report its end
            self._interrupted = True
        if hide_echo:
            for line in text_bytes.split(b"\n"):
                if line:
                    self._hide_echo.add(line)
        self._hide_output = hide_output
        try:
            result = await asyncio.to_thread(os.write, self.master, text_bytes)
        except OSError:
            return 0
        return result

    async def run(self) -> None:
        current_directory = self.working_directory
        master: int | None = None
        slave: int | None = None
        master_file = None
        transport: asyncio.ReadTransport | None = None
        _process: asyncio.subprocess.Process | None = None
        startup_timer: asyncio.TimerHandle | None = None
        ready = False
        aborted = False

        try:
            try:
                master, slave = pty.openpty()
                self.master = master

                flags = fcntl.fcntl(master, fcntl.F_GETFL)
                fcntl.fcntl(master, fcntl.F_SETFL, flags | os.O_NONBLOCK)

                env = os.environ.copy()
                env["FORCE_COLOR"] = "1"
                env["TTY_COMPATIBLE"] = "1"
                env["TERM"] = "xterm-256color"
                env["COLORTERM"] = "truecolor"
                env["TOAD"] = "1"
                env["CLICOLOR"] = "1"

                shell = self.shell

                def setup_pty():
                    os.setsid()
                    fcntl.ioctl(slave, termios.TIOCSCTTY, 0)

                _process = await asyncio.create_subprocess_shell(
                    shell,
                    stdin=slave,
                    stdout=slave,
                    stderr=slave,
                    env=env,
                    cwd=current_directory,
                    preexec_fn=setup_pty,
                )
                self._process = _process
                self._pid = _process.pid

                os.close(slave)
                slave = None

                BUFFER_SIZE = 64 * 1024
                reader = asyncio.StreamReader(BUFFER_SIZE)
                protocol = asyncio.StreamReaderProtocol(reader)

                loop = asyncio.get_event_loop()
                master_file = os.fdopen(master, "rb", 0)
                transport, _ = await loop.connect_read_pipe(
                    lambda: protocol, master_file
                )
            except Exception as error:
                self.conversation.notify(
                    f"Unable to start shell: {error}\n\nCheck your settings.",
                    title="Shell",
                    severity="error",
                )
                return

            ready = True
            # A command waits for the report, so that it can not be read first
            startup_timer = loop.call_later(
                STARTUP_TIMEOUT_SECONDS, self._ready_event.set
            )
            shell_start = self.shell_start.strip()
            self._hide_echo.add(STARTED_COMMAND.encode("utf-8"))
            await self.write(
                f"{shell_start}\n{STARTED_COMMAND}\n".lstrip("\n"),
                hide_output=self.hide_start,
            )

            unicode_decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")

            while True:
                data = await shell_read(reader, BUFFER_SIZE)

                for string_bytes in list(self._hide_echo):
                    remove_bytes = string_bytes
                    if remove_bytes in data:
                        remove_start = data.index(remove_bytes)
                        try:
                            next_line = data.index(
                                b"\n", remove_start + len(remove_bytes)
                            )
                        except ValueError:
                            data = data.replace(remove_bytes, b"\x1b[2K")
                        else:
                            data = (
                                data[:remove_start] + b"\x1b[2K" + data[next_line + 1 :]
                            )

                        self._hide_echo.discard(string_bytes)

                if line := unicode_decoder.decode(data, final=not data):
                    self._read_reports(line)
                    if self.terminal is None or self.terminal.is_finalized:
                        previous_state = (
                            None if self.terminal is None else self.terminal.state
                        )
                        self.terminal = await self.conversation.new_terminal()
                        # if previous_state is not None:
                        #     self.terminal.set_state(previous_state)
                        self.terminal.set_write_to_stdin(self.write)

                    terminal_updated = await self.terminal.write(
                        line, hide_output=self._hide_output
                    )
                    if terminal_updated and not self.terminal.display:
                        if (
                            self.terminal.alternate_screen
                            or not self.terminal.state.scrollback_buffer.is_blank
                        ):
                            self.terminal.display = True
                    new_directory = self.terminal.current_directory
                    if new_directory and new_directory != current_directory:
                        current_directory = new_directory
                        self.conversation.post_message(
                            CurrentWorkingDirectoryChanged(current_directory)
                        )
                if (
                    self.terminal is not None
                    and self.terminal.is_finalized
                    and self.terminal.state.scrollback_buffer.is_blank
                ):
                    self.terminal.finalize()
                    self.terminal = None

                if not data:
                    break
        except asyncio.CancelledError:
            aborted = True
            raise
        finally:
            self.master = None
            self._reported_count = self._sent_count
            if startup_timer is not None:
                startup_timer.cancel()
            self._finished = True
            self._ready_event.set()
            if (
                (not ready or aborted)
                and _process is not None
                and _process.returncode is None
            ):
                with suppress(ProcessLookupError, OSError):
                    _process.terminate()
            if slave is not None:
                with suppress(OSError):
                    os.close(slave)
            if transport is not None:
                transport.close()
            elif master_file is not None:
                with suppress(OSError):
                    master_file.close()
            elif master is not None:
                with suppress(OSError):
                    os.close(master)
            self.conversation.post_message(ShellFinished())
