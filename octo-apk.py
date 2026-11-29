#!/usr/bin/env python3
#
# Octo-APK v2.1.1 - GUI package manager for Alpine Linux (apk)

import gi
import os
import re
import pty
import tty
import select
import signal
import subprocess
import threading

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, GLib


APP_NAME = "Octo-APK"


class OctoAPK(Gtk.Window):

    def __init__(self):
        super().__init__(title=APP_NAME)

        self.set_default_size(900, 620)
        self.set_border_width(10)

        self.packages = Gtk.ListStore(str, str, bool)
        self.selected_package = None
        self.search_mode = False
        self.busy = False

        self.build_ui()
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
        header.pack_start(title, False, False, 5)

        self.search_entry = Gtk.SearchEntry()
        self.search_entry.set_placeholder_text(
            "Search Alpine packages..."
        )
        self.search_entry.connect(
            "activate", self.on_search
        )
        header.pack_start(self.search_entry, True, True, 0)

        search_button = Gtk.Button(label="Search")
        search_button.connect("clicked", self.on_search)
        header.pack_start(search_button, False, False, 0)

        installed_button = Gtk.Button(label="Installed")
        installed_button.connect(
            "clicked", self.on_installed
        )
        header.pack_start(installed_button, False, False, 0)

        # Toolbar

        toolbar = Gtk.Box(spacing=8)
        root.pack_start(toolbar, False, False, 0)

        update_button = Gtk.Button(
            label="Update repositories"
        )
        update_button.connect("clicked", self.on_update)
        toolbar.pack_start(update_button, False, False, 0)

        upgrade_button = Gtk.Button(label="Upgrade all")
        upgrade_button.connect("clicked", self.on_upgrade)
        toolbar.pack_start(upgrade_button, False, False, 0)

        # Package list

        self.tree = Gtk.TreeView(model=self.packages)
        self.tree.set_headers_visible(True)

        renderer = Gtk.CellRendererText()
        column = Gtk.TreeViewColumn(
            "Package", renderer, text=0
        )
        column.set_expand(True)
        self.tree.append_column(column)

        renderer = Gtk.CellRendererText()
        column = Gtk.TreeViewColumn(
            "Description", renderer, text=1
        )
        column.set_expand(True)
        self.tree.append_column(column)

        renderer = Gtk.CellRendererToggle()
        self.tree.append_column(
            Gtk.TreeViewColumn(
                "Installed", renderer, active=2
            )
        )

        self.tree.get_selection().connect(
            "changed", self.on_selection_changed
        )

        scroll = Gtk.ScrolledWindow()
        scroll.set_vexpand(True)
        scroll.add(self.tree)

        root.pack_start(scroll, True, True, 0)

        # Package information

        frame = Gtk.Frame(label="Package information")
        root.pack_start(frame, False, False, 0)

        self.details = Gtk.Label(
            label="Select a package to see information."
        )
        self.details.set_xalign(0)
        self.details.set_line_wrap(True)
        self.details.set_margin_start(8)
        self.details.set_margin_end(8)
        self.details.set_margin_top(8)
        self.details.set_margin_bottom(8)

        frame.add(self.details)

        # Actions

        actions = Gtk.Box(spacing=8)
        root.pack_start(actions, False, False, 0)

        self.action_button = Gtk.Button(label="Install")
        self.action_button.set_sensitive(False)
        self.action_button.connect(
            "clicked", self.on_package_action
        )
        actions.pack_start(
            self.action_button, False, False, 0
        )

        self.status = Gtk.Label(label="Ready")
        self.status.set_xalign(1)

        actions.pack_start(
            self.status, True, True, 0
        )

        # Transaction output

        output_frame = Gtk.Frame(label="Transaction output")
        root.pack_start(output_frame, False, False, 0)

        self.output = Gtk.TextView()
        self.output.set_editable(False)
        self.output.set_cursor_visible(False)
        self.output.set_monospace(True)
        self.output.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.output.set_size_request(-1, 120)

        output_scroll = Gtk.ScrolledWindow()
        output_scroll.set_policy(
            Gtk.PolicyType.AUTOMATIC,
            Gtk.PolicyType.AUTOMATIC
        )
        output_scroll.add(self.output)

        output_frame.add(output_scroll)

    # -------------------------
    # Output and status
    # -------------------------

    def log(self, message):

        buffer = self.output.get_buffer()
        end = buffer.get_end_iter()

        buffer.insert(end, message + "\n")

        mark = buffer.create_mark(
            None, buffer.get_end_iter(), False
        )
        self.output.scroll_to_mark(
            mark, 0, False, 0, 0
        )

    def set_busy(self, busy, message="Ready"):

        self.busy = busy
        self.status.set_text(message)

        self.action_button.set_sensitive(
            not busy and self.selected_package is not None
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
            "Cancel", Gtk.ResponseType.CANCEL,
            "Authenticate", Gtk.ResponseType.OK
        )

        dialog.set_default_response(Gtk.ResponseType.OK)

        content = dialog.get_content_area()
        content.set_spacing(12)
        content.set_border_width(15)

        icon = Gtk.Image.new_from_icon_name(
            "dialog-password",
            Gtk.IconSize.DIALOG
        )
        content.pack_start(icon, False, False, 0)

        label = Gtk.Label(
            label="Administrator authentication required."
        )
        content.pack_start(label, False, False, 0)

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

        if password == "":
            password = None

        return password

    # -------------------------
    # Privileged command runner
    # -------------------------


    def run_privileged(self, command, callback=None):

        if self.busy:
            return

        self.set_busy(True, "Waiting for authentication...")
        self.log("$ doas " + " ".join(command))

        def worker():

            import queue

            master = None
            output = bytearray()
            exit_code = 1
            child_pid = None

            try:
                # Create a real controlling terminal.
                # Unlike openpty(), pty.fork() gives doas
                # a controlling terminal for /dev/tty.

                child_pid, master = pty.fork()

                if child_pid == 0:
                    # Child process: replace ourselves with doas.
                    args = [
                        "doas",
                        "apk",
                        "--no-progress"
                    ] + command[1:]

                    os.execvp("doas", args)
                    os._exit(127)

                prompt_shown = False
                cancelled = False

                while True:

                    try:
                        ready, _, _ = select.select(
                            [master], [], [], 0.2
                        )

                        if ready:
                            chunk = os.read(master, 4096)

                            if not chunk:
                                break

                            output.extend(chunk)

                            # Detect the doas password prompt.
                            recent = bytes(output[-300:])

                            if (
                                not prompt_shown
                                and re.search(
                                    rb"(?i)password[^:\r\n]*:\s*$",
                                    recent
                                )
                            ):

                                prompt_shown = True
                                result_queue = queue.Queue()

                                self.status_update(
                                    "Authentication required"
                                )

                                def show_dialog():
                                    result_queue.put(
                                        self.ask_password()
                                    )
                                    return False

                                GLib.idle_add(show_dialog)

                                password = result_queue.get()

                                if password is None:
                                    cancelled = True
                                    os.write(master, b"\x03")
                                    break

                                # Send password through the PTY.
                                # doas disables terminal echo
                                # while reading authentication.

                                secret = bytearray(
                                    password.encode("utf-8")
                                )

                                password = None

                                try:
                                    os.write(
                                        master,
                                        bytes(secret) + b"\n"
                                    )
                                finally:
                                    for i in range(len(secret)):
                                        secret[i] = 0
                                    secret.clear()

                    except OSError:
                        break

                # Wait for doas / apk to finish.

                if cancelled:
                    try:
                        os.kill(child_pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass

                _, status = os.waitpid(child_pid, 0)

                if os.WIFEXITED(status):
                    exit_code = os.WEXITSTATUS(status)
                elif os.WIFSIGNALED(status):
                    exit_code = 128 + os.WTERMSIG(status)

                # Decode output and remove terminal control sequences.
                text = output.decode(
                    "utf-8", errors="replace"
                )

                text = re.sub(
                    r"\x1b(?:\[[0-?]*[ -/]*[@-~]|"
                    r"\][^\x07]*(?:\x07|\x1b\\))",
                    "",
                    text
                )

                text = text.replace("\r", "\n")

            except Exception as error:

                text = "ERROR: " + str(error)
                exit_code = 1

            finally:

                if master is not None:
                    try:
                        os.close(master)
                    except OSError:
                        pass

            def finish():

                if text.strip():
                    self.log(text.strip())
                else:
                    self.log("(No output)")

                if exit_code == 0:
                    message = "Operation completed"
                elif cancelled:
                    message = "Operation cancelled"
                else:
                    message = "Operation failed"

                self.set_busy(False, message)

                if callback:
                    callback(exit_code)

                return False

            GLib.idle_add(finish)

        threading.Thread(
            target=worker,
            daemon=True
        ).start()


    def status_update(self, message):
        GLib.idle_add(
            lambda: (
                self.status.set_text(message),
                False
            )[1]
        )

    # -------------------------
    # Installed packages
    # -------------------------

    def load_installed(self):

        if self.busy:
            return

        self.search_mode = False
        self.selected_package = None
        self.packages.clear()

        self.details.set_text("Installed packages")
        self.action_button.set_sensitive(False)
        self.action_button.set_label("Install")

        self.status.set_text("Loading installed packages...")

        def worker():

            try:
                result = subprocess.run(
                    ["apk", "info"],
                    capture_output=True,
                    text=True
                )

                names = sorted(set(
                    line.strip()
                    for line in result.stdout.splitlines()
                    if line.strip()
                ))

            except Exception:
                names = []

            def finish():

                self.packages.clear()

                for name in names:
                    self.packages.append([
                        name, "", True
                    ])

                self.status.set_text(
                    f"{len(names)} installed packages"
                )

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

        self.search_mode = True
        self.selected_package = None
        self.packages.clear()

        self.details.set_text("Searching repositories...")
        self.action_button.set_sensitive(False)

        self.status.set_text("Searching...")

        def worker():

            try:

                result = subprocess.run(
                    ["apk", "search", "-v", query],
                    capture_output=True,
                    text=True
                )

                installed_result = subprocess.run(
                    ["apk", "info"],
                    capture_output=True,
                    text=True
                )

                installed = set(
                    line.strip()
                    for line in installed_result.stdout.splitlines()
                    if line.strip()
                )

                entries = []

                for line in result.stdout.splitlines():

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

                    match = re.match(
                        r"^(.+)-([0-9][^\s]*)$",
                        package_version
                    )

                    name = (
                        match.group(1)
                        if match
                        else package_version
                    )

                    entries.append((
                        name,
                        description,
                        name in installed
                    ))

                entries.sort(key=lambda x: x[0])

            except Exception as error:
                entries = []
                error_message = str(error)
            else:
                error_message = ""

            def finish():

                self.packages.clear()

                for entry in entries:
                    self.packages.append(list(entry))

                self.status.set_text(
                    error_message
                    if error_message
                    else f"{len(entries)} search results"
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
            self.action_button.set_sensitive(False)
            return

        name = model[iterator][0]
        description = model[iterator][1]
        installed = model[iterator][2]

        self.selected_package = name

        self.details.set_text(
            f"{name}\n\n"
            f"{description or 'No description available.'}"
        )

        self.action_button.set_label(
            "Remove" if installed else "Install"
        )

        self.action_button.set_sensitive(not self.busy)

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

        self.run_privileged(command, finished)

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

        self.run_privileged(
            ["apk", "update"]
        )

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


# -------------------------
# Application entry point
# -------------------------

if __name__ == "__main__":

    app = OctoAPK()

    app.connect("destroy", Gtk.main_quit)

    app.show_all()

    Gtk.main()
