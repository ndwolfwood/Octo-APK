#!/usr/bin/env python3
"""
Octo-APK 2.2.6 - GTK 3 package manager GUI for Alpine Linux.

"""

import os
import pty
import re
import select
import shutil
import signal
import queue
import subprocess
import threading
import time

import gi

gi.require_version("Gtk", "3.0")

from gi.repository import Gtk, GLib

APP_NAME = "Octo-APK"

# =====================================================
# Utilities
# =====================================================

def find_executable(name):
    """Return the executable path, or None if unavailable."""
    return shutil.which(name)

def clean_terminal_output(text):
    """Remove common ANSI terminal escape sequences."""

    text = re.sub(
        r"\x1b(?:\[[0-?]*[ -/]*[@-~]|"
        r"\][^\x07]*(?:\x07|\x1b\\))",
        "",
        text
    )

    text = text.replace("\r\n", "\n")
    text = text.replace("\r", "\n")

    return text

def run_command(command, timeout=60):
    """
    Run an unprivileged command.

    Raises RuntimeError on failure.
    """

    try:
        result = subprocess.run(
            command,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False
        )

    except subprocess.TimeoutExpired:
        raise RuntimeError(
            f"Command timed out: {command[0]}"
        )

    except OSError as error:
        raise RuntimeError(
            f"Unable to execute {command[0]}: {error}"
        )

    if result.returncode != 0:
        message = (
            result.stderr.strip()
            or result.stdout.strip()
            or f"Command exited with code {result.returncode}"
        )

        raise RuntimeError(message)

    return result.stdout

def package_name_from_version(package):
    """
    Extract a package name from an APK name-version string.

    Uses the last hyphen followed by a digit as the
    likely version separator.
    """

    match = re.match(
        r"^(.+)-([0-9][^\s]*)$",
        package
    )

    if match:
        return match.group(1)

    return package

def parse_apk_info(text):
    """
    Parse the output of 'apk info -a <name>' into a dict.

    Keys are lowercased field names ('version', 'description',
    'depends', ...). Continuation lines (indented) are appended
    to the previous field, separated by ', '.
    """

    info = {}
    last_key = None

    for raw in text.splitlines():

        if not raw.strip():
            continue

        if raw.startswith((" ", "\t")):

            if last_key and info.get(last_key):
                info[last_key] += ", " + raw.strip()

            continue

        match = re.match(
            r"^([\w-]+)\s*:\s*(.*)$",
            raw
        )

        if match:
            last_key = match.group(1).lower()
            info[last_key] = match.group(2).strip()

    return info

def format_size(value):
    """Format a size in bytes as a human-readable string."""

    try:
        size = int(value)
    except (TypeError, ValueError):
        return value or "-"

    if size < 1024:
        return f"{size} B"

    for unit in ("KiB", "MiB", "GiB"):
        size /= 1024.0

        if size < 1024 or unit == "GiB":
            return f"{size:.1f} {unit}"

    return f"{size:.1f} GiB"

# =====================================================
# Package manager backend
# =====================================================

class PackageManager:

    def __init__(self):
        self.apk = "apk"

    # -------------------------
    # Installed packages
    # -------------------------

    def get_installed(self):

        output = run_command(
            [self.apk, "info"],
            timeout=60
        )

        packages = sorted(set(
            line.strip()
            for line in output.splitlines()
            if line.strip()
        ))

        return packages

    # -------------------------
    # Descriptions for installed packages
    # -------------------------

    def get_descriptions(self, names):

        """
        Return {name: description} for the given installed
        packages using a single 'apk info -d' call, which
        reads local metadata instead of scanning the whole
        repository index. Returns an empty dict on failure.
        """

        descriptions = {}

        if not names:
            return descriptions

        try:

            output = run_command(
                [self.apk, "info", "-d"] + list(names),
                timeout=60
            )

        except Exception:
            return descriptions

        # Output format per package:
        #
        #   name-version description:
        #   The description text, possibly wrapped
        #   over several lines.
        #

        current = None
        chunks = []

        def flush():

            if current is not None:

                text = " ".join(chunks).strip()

                if text:
                    descriptions[current] = text

        for raw in output.splitlines():

            line = raw.strip()

            header = re.match(
                r"^(\S+)\s+description:\s*$",
                line
            )

            if header:

                flush()

                current = package_name_from_version(
                    header.group(1)
                )

                chunks = []

            elif current is not None and line:
                chunks.append(line)

        flush()

        # Keep only the packages that were requested.

        return {
            name: text
            for name, text in descriptions.items()
            if name in names
        }

    # -------------------------
    # Repository search
    # -------------------------

    def search(self, query):

        if not query or not query.strip():
            return []

        output = run_command(
            [
                self.apk,
                "search",
                "-v",
                query.strip()
            ],
            timeout=120
        )

        # A failure of the installed-packages snapshot
        # should not fail the whole search; degrade to
        # "nothing marked as installed".

        try:
            installed = set(self.get_installed())

        except Exception:
            installed = set()

        entries = []

        for line in output.splitlines():

            line = line.strip()

            if not line:
                continue

            if " - " in line:
                package_version, description = line.split(
                    " - ", 1
                )
            else:
                package_version = line
                description = ""

            name = package_name_from_version(
                package_version
            )

            entries.append((
                name,
                description.strip(),
                name in installed
            ))

        # Remove duplicate package names.
        unique = {}

        for entry in entries:
            unique[entry[0]] = entry

        return sorted(
            unique.values(),
            key=lambda item: item[0].lower()
        )

    # -------------------------
    # Package information
    # -------------------------

    def get_package_info(self, name):

        if not name:
            return ""

        return run_command(
            [
                self.apk,
                "info",
                "-a",
                name
            ],
            timeout=60
        )

# =====================================================
# Privileged command runner and doas authentication
# =====================================================

class AuthRunner:

    MAX_PASSWORD_ATTEMPTS = 3
    PASSWORD_TIMEOUT = 300
    TERMINATION_TIMEOUT = 3

    def __init__(
        self,
        ask_password,
        log,
        status_update
    ):
        self.ask_password = ask_password
        self.log = log
        self.status_update = status_update

    # -----------------------------------------------------
    # Public interface
    # -----------------------------------------------------

    def run(self, command, callback=None):

        if not command or command[0] != "apk":
            raise ValueError(
                "Only APK commands are supported."
            )

        worker = threading.Thread(
            target=self._worker,
            args=(command.copy(), callback),
            daemon=True
        )

        worker.start()

    # -----------------------------------------------------
    # Password dialog
    # -----------------------------------------------------

    def _request_password(self):

        result_queue = queue.Queue(maxsize=1)

        def show_dialog():

            try:
                password = self.ask_password()
                result_queue.put(password)

            except Exception:
                result_queue.put(None)

            return False

        GLib.idle_add(show_dialog)

        try:
            return result_queue.get(
                timeout=self.PASSWORD_TIMEOUT
            )

        except queue.Empty:
            return None

    # -----------------------------------------------------
    # Process termination and reaping
    # -----------------------------------------------------

    @staticmethod
    def _reap_process(child_pid, timeout=3):

        if child_pid is None:
            return True

        deadline = time.monotonic() + timeout

        while time.monotonic() < deadline:

            try:
                result, _ = os.waitpid(
                    child_pid,
                    os.WNOHANG
                )

                if result == child_pid:
                    return True

            except ChildProcessError:
                return True

            except InterruptedError:
                continue

            time.sleep(0.1)

        return False

    def _terminate_process(self, child_pid):

        if child_pid is None:
            return True

        # pty.fork() creates a separate session.
        # Terminate the complete process group first.

        try:
            os.killpg(
                child_pid,
                signal.SIGTERM
            )

        except ProcessLookupError:
            # The process may already have exited.
            return self._reap_process(child_pid)

        except OSError:
            try:
                os.kill(
                    child_pid,
                    signal.SIGTERM
                )
            except ProcessLookupError:
                return self._reap_process(child_pid)

            except OSError:
                pass

        # Give the process time to terminate.

        if self._reap_process(
            child_pid,
            self.TERMINATION_TIMEOUT
        ):
            return True

        # Escalate if graceful termination failed.

        try:
            os.killpg(
                child_pid,
                signal.SIGKILL
            )

        except OSError:
            try:
                os.kill(
                    child_pid,
                    signal.SIGKILL
                )
            except OSError:
                pass

        # Bounded reap: never block the worker forever,
        # even if the child ignores SIGKILL (e.g. stuck
        # in uninterruptible kernel I/O).

        return self._reap_process(
            child_pid,
            self.TERMINATION_TIMEOUT
        )

    @staticmethod
    def _terminate_reap(child_pid):

        while True:
            try:
                os.waitpid(child_pid, 0)
                return True

            except InterruptedError:
                continue

            except ChildProcessError:
                return True

    # -----------------------------------------------------
    # Password transmission
    # -----------------------------------------------------

    @staticmethod
    def _send_password(master, password):

        secret = bytearray(
            password.encode("utf-8")
        )

        password = None

        try:
            data = bytes(secret) + b"\n"

            offset = 0

            while offset < len(data):

                written = os.write(
                    master,
                    data[offset:]
                )

                if written <= 0:
                    raise OSError(
                        "Unable to write password to PTY"
                    )

                offset += written

        finally:

            for index in range(len(secret)):
                secret[index] = 0

            secret.clear()

    # -----------------------------------------------------
    # Background worker
    # -----------------------------------------------------

    def _worker(self, command, callback):

        master = None
        child_pid = None

        output = bytearray()
        prompt_buffer = bytearray()

        text = ""
        exit_code = 1
        cancelled = False
        error = None

        password_attempts = 0

        try:

            child_pid, master = pty.fork()

            if child_pid == 0:

                args = [
                    "doas",
                    "apk",
                    "--no-progress"
                ] + command[1:]

                try:
                    os.execvp(
                        "doas",
                        args
                    )

                except OSError:
                    os._exit(127)

            prompt_pattern = re.compile(
                rb"(?i)password[^:\r\n]*:\s*$"
            )

            while True:

                try:
                    ready, _, _ = select.select(
                        [master],
                        [],
                        [],
                        0.2
                    )

                except InterruptedError:
                    continue

                except OSError:
                    break

                if not ready:
                    continue

                try:
                    chunk = os.read(
                        master,
                        4096
                    )

                except OSError:
                    # Linux PTY can return EIO after
                    # the child closes its terminal.
                    break

                if not chunk:
                    break

                output.extend(chunk)
                prompt_buffer.extend(chunk)

                # Keep prompt detection memory bounded.

                if len(prompt_buffer) > 1024:
                    del prompt_buffer[:-1024]

                if prompt_pattern.search(
                    bytes(prompt_buffer)
                ):

                    password_attempts += 1
                    prompt_buffer.clear()

                    if (
                        password_attempts
                        > self.MAX_PASSWORD_ATTEMPTS
                    ):

                        self.status_update(
                            "Too many failed "
                            "authentication attempts"
                        )

                        cancelled = True
                        break

                    self.status_update(
                        "Authentication required"
                    )

                    password = self._request_password()

                    if password is None:
                        cancelled = True
                        break

                    try:
                        self._send_password(
                            master,
                            password
                        )

                    except OSError as send_error:
                        error = str(send_error)
                        cancelled = True
                        break

                    finally:
                        password = None

            # ---------------------------------------------
            # Wait for process completion
            # ---------------------------------------------

            if cancelled:

                self._terminate_process(
                    child_pid
                )

                child_pid = None

            else:

                while True:

                    try:
                        _, status = os.waitpid(
                            child_pid,
                            0
                        )

                        break

                    except InterruptedError:
                        continue

                child_pid = None

                if os.WIFEXITED(status):

                    exit_code = os.WEXITSTATUS(
                        status
                    )

                elif os.WIFSIGNALED(status):

                    exit_code = (
                        128 + os.WTERMSIG(status)
                    )

            # ---------------------------------------------
            # Decode output
            # ---------------------------------------------

            text = clean_terminal_output(
                output.decode(
                    "utf-8",
                    errors="replace"
                )
            )

        except Exception as exception:

            error = str(exception)
            exit_code = 1

        finally:

            # Do not leave a child process behind.

            if child_pid is not None:

                self._terminate_process(
                    child_pid
                )

                child_pid = None

            if master is not None:

                try:
                    os.close(master)

                except OSError:
                    pass

        # -------------------------------------------------
        # Return results to GTK main thread
        # -------------------------------------------------

        def finish():

            if text.strip():
                self.log(text.strip())

            else:
                self.log("(No output)")

            if error:
                self.log("ERROR: " + error)

            if cancelled:
                message = "Operation cancelled"

            elif exit_code == 0:
                message = "Operation completed"

            else:
                message = "Operation failed"

            self.status_update(message)

            if callback:
                callback(exit_code)

            return False

        GLib.idle_add(finish)

# =====================================================
# Main window
# =====================================================

class OctoAPK(Gtk.Window):

    def __init__(self):

        super().__init__(title=APP_NAME)

        self.set_default_size(900, 620)
        self.set_border_width(10)

        self.packages = Gtk.ListStore(
            str, str, bool
        )

        self.selected_package = None
        self.search_mode = False
        self.busy = False

        # Shared request counters prevent stale
        # background operations updating the UI.

        self.data_request_id = 0
        self.info_request_id = 0

        # Lazy description loading state.

        self.desc_pending = set()
        self.desc_source_id = None

        self.package_manager = PackageManager()

        self.build_ui()

        self.auth = AuthRunner(
            ask_password=self.ask_password,
            log=self.log,
            status_update=self.status_update
        )

        self.load_installed()

    # -------------------------
    # User interface
    # -------------------------

    def build_ui(self):

        root = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=8
        )

        self.add(root)

        # Header

        header = Gtk.Box(spacing=8)
        root.pack_start(header, False, False, 0)

        title = Gtk.Label()
        title.set_markup("<big><b>Octo-APK</b></big>")

        header.pack_start(
            title, False, False, 5
        )

        self.search_entry = Gtk.SearchEntry()

        self.search_entry.set_placeholder_text(
            "Search Alpine packages..."
        )

        self.search_entry.connect(
            "activate", self.on_search
        )

        header.pack_start(
            self.search_entry, True, True, 0
        )

        self.search_button = Gtk.Button(
            label="Search"
        )

        self.search_button.connect(
            "clicked", self.on_search
        )

        header.pack_start(
            self.search_button, False, False, 0
        )

        self.installed_button = Gtk.Button(
            label="Installed"
        )

        self.installed_button.connect(
            "clicked", self.on_installed
        )

        header.pack_start(
            self.installed_button, False, False, 0
        )

        # Toolbar

        toolbar = Gtk.Box(spacing=8)

        root.pack_start(
            toolbar, False, False, 0
        )

        self.update_button = Gtk.Button(
            label="Update repositories"
        )

        self.update_button.connect(
            "clicked", self.on_update
        )

        toolbar.pack_start(
            self.update_button, False, False, 0
        )

        self.upgrade_button = Gtk.Button(
            label="Upgrade all"
        )

        self.upgrade_button.connect(
            "clicked", self.on_upgrade
        )

        toolbar.pack_start(
            self.upgrade_button, False, False, 0
        )

        # Package list

        self.tree = Gtk.TreeView(
            model=self.packages
        )

        self.tree.set_headers_visible(True)

        renderer = Gtk.CellRendererText()

        column = Gtk.TreeViewColumn(
            "Package",
            renderer,
            text=0
        )

        column.set_expand(True)

        self.tree.append_column(column)

        renderer = Gtk.CellRendererText()

        column = Gtk.TreeViewColumn(
            "Description",
            renderer,
            text=1
        )

        column.set_expand(True)

        self.tree.append_column(column)

        renderer = Gtk.CellRendererToggle()
        renderer.set_activatable(False)

        column = Gtk.TreeViewColumn(
            "Installed",
            renderer,
            active=2
        )

        self.tree.append_column(column)

        self.tree.get_selection().connect(
            "changed",
            self.on_selection_changed
        )

        # Trigger lazy description loading whenever the
        # list receives a new size allocation: first
        # realization, window resizes, scrollbar
        # appearance, etc. Unlike 'draw', this does not
        # require the PyCairo foreign struct converter.

        self.tree.connect(
            "size-allocate",
            self.on_tree_allocated
        )

        scroll = Gtk.ScrolledWindow()
        scroll.set_vexpand(True)
        scroll.add(self.tree)

        root.pack_start(
            scroll, True, True, 0
        )

        # React to viewport scrolling so descriptions
        # can be loaded lazily for newly visible rows.

        scroll.get_vadjustment().connect(
            "value-changed",
            self.on_list_scrolled
        )

        # Package information

        frame = Gtk.Frame(
            label="Package information"
        )

        root.pack_start(
            frame, False, False, 0
        )

        # Scrollable, height-capped info area: long
        # descriptions scroll instead of resizing the
        # window.

        details_scroll = Gtk.ScrolledWindow()

        details_scroll.set_policy(
            Gtk.PolicyType.NEVER,
            Gtk.PolicyType.AUTOMATIC
        )

        details_scroll.set_max_content_height(150)

        self.details = Gtk.Label(
            label="Select a package to see information."
        )

        self.details.set_xalign(0)
        self.details.set_line_wrap(True)
        self.details.set_line_wrap_mode(
            Gtk.WrapMode.WORD_CHAR
        )

        self.details.set_margin_start(8)
        self.details.set_margin_end(8)
        self.details.set_margin_top(8)
        self.details.set_margin_bottom(8)

        details_scroll.add(self.details)
        frame.add(details_scroll)

        # Actions

        actions = Gtk.Box(spacing=8)

        root.pack_start(
            actions, False, False, 0
        )

        self.action_button = Gtk.Button(
            label="Install"
        )

        self.action_button.set_sensitive(False)

        self.action_button.connect(
            "clicked",
            self.on_package_action
        )

        actions.pack_start(
            self.action_button, False, False, 0
        )

        self.status = Gtk.Label(
            label="Ready"
        )

        self.status.set_xalign(1)

        actions.pack_start(
            self.status, True, True, 0
        )

        # Transaction output

        output_frame = Gtk.Frame(
            label="Transaction output"
        )

        root.pack_start(
            output_frame, False, False, 0
        )

        self.output = Gtk.TextView()

        self.output.set_editable(False)
        self.output.set_cursor_visible(False)
        self.output.set_monospace(True)

        self.output.set_wrap_mode(
            Gtk.WrapMode.WORD_CHAR
        )

        self.output.set_size_request(
            -1, 120
        )

        output_scroll = Gtk.ScrolledWindow()

        output_scroll.set_policy(
            Gtk.PolicyType.AUTOMATIC,
            Gtk.PolicyType.AUTOMATIC
        )

        output_scroll.add(self.output)
        output_frame.add(output_scroll)

        # Controls disabled during transactions.

        self.operation_controls = [
            self.search_entry,
            self.search_button,
            self.installed_button,
            self.update_button,
            self.upgrade_button,
            self.action_button
        ]

    # -------------------------
    # Output and status
    # -------------------------

    def log(self, message):

        buffer = self.output.get_buffer()

        end = buffer.get_end_iter()

        buffer.insert(
            end,
            str(message) + "\n"
        )

        mark = buffer.create_mark(
            None,
            buffer.get_end_iter(),
            False
        )

        self.output.scroll_to_mark(
            mark, 0, False, 0, 0
        )

    def status_update(self, message):

        GLib.idle_add(
            self._set_status,
            message
        )

    def _set_status(self, message):

        self.status.set_text(message)

        return False

    def set_busy(self, busy, message="Ready"):

        self.busy = busy

        self.status.set_text(message)

        for control in self.operation_controls:
            control.set_sensitive(not busy)

        self.action_button.set_sensitive(
            not busy
            and self.selected_package is not None
        )

    # -------------------------
    # Authentication dialog
    # -------------------------

    def ask_password(self):

        dialog = Gtk.Dialog(
            title="Octo-APK Authentication",
            transient_for=self,
            modal=True
        )

        dialog.set_default_size(360, -1)

        dialog.add_buttons(
            "Cancel",
            Gtk.ResponseType.CANCEL,
            "Authenticate",
            Gtk.ResponseType.OK
        )

        dialog.set_default_response(
            Gtk.ResponseType.OK
        )

        content = dialog.get_content_area()

        content.set_spacing(12)
        content.set_border_width(15)

        icon = Gtk.Image.new_from_icon_name(
            "dialog-password",
            Gtk.IconSize.DIALOG
        )

        content.pack_start(
            icon, False, False, 0
        )

        label = Gtk.Label(
            label="Administrator authentication required."
        )

        content.pack_start(
            label, False, False, 0
        )

        password_entry = Gtk.Entry()

        password_entry.set_visibility(False)

        password_entry.set_placeholder_text(
            "Enter your system password"
        )

        password_entry.set_activates_default(True)

        content.pack_start(
            password_entry, False, False, 0
        )

        dialog.show_all()

        response = dialog.run()

        password = None

        if response == Gtk.ResponseType.OK:
            password = password_entry.get_text()

        password_entry.set_text("")

        dialog.destroy()

        if not password:
            return None

        return password

    # -------------------------
    # Lazy description loading
    # -------------------------

    def on_tree_allocated(self, widget, allocation):

        # The tree now has a real allocation, so
        # get_visible_range() returns valid paths.
        # This is a cheap no-op when nothing needs
        # fetching (rows already filled or pending).

        if self.desc_source_id is None:
            self.queue_visible_descriptions()

        return False

    def on_list_scrolled(self, adjustment):

        # Debounce: coalesce bursts of scroll
        # events into a single fetch.

        if self.desc_source_id is not None:
            GLib.source_remove(self.desc_source_id)

        self.desc_source_id = GLib.timeout_add(
            200,
            self.queue_visible_descriptions
        )

        return False

    def queue_visible_descriptions(self):

        self.desc_source_id = None

        if self.search_mode or self.busy:
            return False

        # Rows currently visible in the viewport.

        visible = self.tree.get_visible_range()

        if visible is None:
            return False

        start, end = visible

        names = []
        paths = []

        for index in range(
            start.get_indices()[0],
            end.get_indices()[0] + 1
        ):

            row = self.packages[index]

            name = row[0]
            description = row[1]

            if (
                description
                or name in self.desc_pending
            ):
                continue

            self.desc_pending.add(name)
            names.append(name)
            paths.append(index)

        if not names:
            return False

        request_id = self.data_request_id

        def worker():

            descriptions = (
                self.package_manager.get_descriptions(
                    names
                )
            )

            def finish():

                if request_id != self.data_request_id:
                    return False

                for position, name in zip(
                    paths, names
                ):

                    text = descriptions.get(name, "")

                    if text:

                        row = self.packages[position]
                        row[1] = text

                    else:

                        # Not found: allow a retry
                        # after the next draw or
                        # scroll.

                        self.desc_pending.discard(
                            name
                        )

                return False

            GLib.idle_add(finish)

        threading.Thread(
            target=worker,
            daemon=True
        ).start()

        return False

    # -------------------------
    # Package information
    # -------------------------

    def fetch_package_info(self, name):

        self.info_request_id += 1
        request_id = self.info_request_id

        def worker():

            try:

                raw = self.package_manager.get_package_info(
                    name
                )

                info = parse_apk_info(raw)
                error_message = ""

            except Exception as error:

                info = {}
                error_message = str(error)

            def finish():

                if request_id != self.info_request_id:
                    return False

                if info:
                    self.details.set_text(
                        self._format_info(name, info)
                    )

                elif error_message:
                    self.details.set_text(
                        f"{name}\n\n"
                        "Could not load package "
                        "information: " + error_message
                    )

                return False

            GLib.idle_add(finish)

        threading.Thread(
            target=worker,
            daemon=True
        ).start()

    def _format_info(self, name, info):

        lines = [name, ""]

        description = info.get("description")

        if description:
            lines.append(description)
            lines.append("")

        rows = [
            ("version", "Version"),
            ("license", "License"),
            ("url", "Website"),
            ("size", "Download size"),
            ("installed-size", "Installed size"),
            ("origin", "Origin"),
            ("depends", "Depends on")
        ]

        for key, label in rows:

            value = info.get(key)

            if not value:
                continue

            if key in ("size", "installed-size"):
                value = format_size(value)

            lines.append(f"{label}: {value}")

        if len(lines) <= 2:
            lines.append(
                "No additional information available."
            )

        return "\n".join(lines)

    # -------------------------
    # Installed packages
    # -------------------------

    def load_installed(self):

        if self.busy:
            return

        self.data_request_id += 1
        request_id = self.data_request_id

        self.search_mode = False
        self.selected_package = None

        self.desc_pending.clear()

        self.packages.clear()

        self.details.set_text(
            "Installed packages"
        )

        self.action_button.set_label("Install")
        self.action_button.set_sensitive(False)

        self.status.set_text(
            "Loading installed packages..."
        )

        def worker():

            try:

                names = self.package_manager.get_installed()
                error_message = ""

            except Exception as error:

                names = []
                error_message = str(error)

            def finish():

                if request_id != self.data_request_id:
                    return False

                self.packages.clear()

                for name in names:

                    self.packages.append([
                        name,
                        "",
                        True
                    ])

                if error_message:

                    self.status.set_text(
                        "Error: " + error_message
                    )

                else:

                    self.status.set_text(
                        f"{len(names)} installed packages"
                    )

                # Fill in descriptions for whatever is
                # currently on screen. Before the window
                # is realized this aborts harmlessly; the
                # first draw then takes over.

                self.queue_visible_descriptions()

                return False

            GLib.idle_add(finish)

        threading.Thread(
            target=worker,
            daemon=True
        ).start()

    def on_installed(self, button):
        self.load_installed()

    # -------------------------
    # Repository search
    # -------------------------

    def on_search(self, widget):

        if self.busy:
            return

        query = self.search_entry.get_text().strip()

        if not query:
            return

        self.data_request_id += 1
        request_id = self.data_request_id

        self.search_mode = True
        self.selected_package = None

        self.desc_pending.clear()

        self.packages.clear()

        self.details.set_text(
            "Searching repositories..."
        )

        self.action_button.set_sensitive(False)

        self.status.set_text("Searching...")

        def worker():

            try:

                entries = self.package_manager.search(
                    query
                )

                error_message = ""

            except Exception as error:

                entries = []
                error_message = str(error)

            def finish():

                if request_id != self.data_request_id:
                    return False

                self.packages.clear()

                for entry in entries:
                    self.packages.append(list(entry))

                if error_message:

                    self.status.set_text(
                        "Search failed: " + error_message
                    )

                else:

                    self.status.set_text(
                        f"{len(entries)} search results"
                    )

                return False

            GLib.idle_add(finish)

        threading.Thread(
            target=worker,
            daemon=True
        ).start()

    # -------------------------
    # Package selection
    # -------------------------

    def on_selection_changed(self, selection):

        model, iterator = selection.get_selected()

        if iterator is None:

            self.selected_package = None

            self.action_button.set_sensitive(
                not self.busy
            )

            return

        name = model[iterator][0]
        description = model[iterator][1]
        installed = model[iterator][2]

        self.selected_package = name

        self.details.set_text(
            f"{name}\n\n"
            f"{description or 'No description available.'}"
            "\n\nLoading package information..."
        )

        self.action_button.set_label(
            "Remove" if installed else "Install"
        )

        self.action_button.set_sensitive(
            not self.busy
        )

        self.fetch_package_info(name)

    # -------------------------
    # Confirmation
    # -------------------------

    def confirm(self, message):

        dialog = Gtk.MessageDialog(
            transient_for=self,
            flags=0,
            message_type=Gtk.MessageType.QUESTION,
            buttons=Gtk.ButtonsType.YES_NO,
            text=message
        )

        response = dialog.run()

        dialog.destroy()

        return response == Gtk.ResponseType.YES

    # -------------------------
    # Package transactions
    # -------------------------

    def run_privileged(self, command, callback=None):

        if self.busy:
            return

        self.set_busy(
            True,
            "Waiting for authentication..."
        )

        try:

            self.auth.run(
                command,
                callback=self._transaction_finished(
                    callback
                )
            )

        except Exception as error:

            self.set_busy(
                False,
                "Unable to start operation"
            )

            self.log("ERROR: " + str(error))

    def _transaction_finished(self, callback):

        def finished(code):

            self.set_busy(False)

            if callback:
                callback(code)

        return finished

    # -------------------------
    # Install / Remove
    # -------------------------

    def on_package_action(self, button):

        if self.busy or not self.selected_package:
            return

        model, iterator = (
            self.tree.get_selection().get_selected()
        )

        if iterator is None:
            return

        name = model[iterator][0]
        installed = model[iterator][2]

        if installed:

            operation = "remove"
            command = ["apk", "del", name]

        else:

            operation = "install"
            command = ["apk", "add", name]

        if not self.confirm(
            f"Are you sure you want to {operation} {name}?"
        ):
            return

        def finished(code):

            if code == 0:

                if self.search_mode:
                    self.on_search(None)

                else:
                    self.load_installed()

        self.run_privileged(
            command,
            finished
        )

    # -------------------------
    # Repository update
    # -------------------------

    def on_update(self, button):

        if self.busy:
            return

        if not self.confirm(
            "Update Alpine repository indexes?"
        ):
            return

        self.run_privileged([
            "apk",
            "update"
        ])

    # -------------------------
    # System upgrade
    # -------------------------

    def on_upgrade(self, button):

        if self.busy:
            return

        if not self.confirm(
            "Upgrade all installed packages?"
        ):
            return

        def finished(code):

            if code == 0:
                self.load_installed()

        self.run_privileged(
            ["apk", "upgrade"],
            finished
        )

# =====================================================
# Entry point
# =====================================================

def main():

    app = OctoAPK()

    app.connect(
        "destroy",
        Gtk.main_quit
    )

    app.show_all()

    Gtk.main()

if __name__ == "__main__":
    main()
