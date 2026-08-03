#!/usr/bin/env pythonw
"""
Hismith Funscript Capture - a click-through wizard around hismith_ble_decode.py.

Double-click this file (or the "Hismith Capture.bat" launcher next to it) to run it.
No terminal, no remembering commands - just the buttons in order.
"""
import contextlib
import datetime
import io
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hismith_ble_decode as decoder

APP_DIR = os.path.dirname(os.path.abspath(__file__))
OUTPUT_DIR = os.path.join(APP_DIR, "Hismith Captures")

PHONE_SETUP_TEXT = (
    "One-time phone setup (skip anything you've already done):\n"
    "  1. Settings → About phone → tap \"Build number\" 7 times to unlock Developer Options.\n"
    "  2. Settings → Developer options → turn on \"USB debugging\".\n"
    "  3. Settings → Developer options → turn on \"Enable Bluetooth HCI snoop log\",\n"
    "     then toggle Bluetooth off and back on so it actually starts logging.\n"
    "  4. Plug the phone into this PC with a USB cable and tap \"Allow\" on the\n"
    "     \"Allow USB debugging?\" prompt that appears on the phone."
)

# NOTE on widget choice: ttk.Button and ttk.LabelFrame don't reliably respect custom
# background/foreground colors on Windows - Tk falls back to native (always-light) rendering
# for those two regardless of ttk theme (confirmed empirically: clam and alt both do this).
# ttk.Frame/ttk.Label/ttk.Progressbar don't have that problem. So this file deliberately mixes
# classic tk widgets (for Button/LabelFrame/Checkbutton, which need real color control) with
# ttk (for everything else) rather than using one or the other everywhere.

THEMES = {
    "dark": {
        "bg": "#1e1e1e",
        "panel_bg": "#1e1e1e",
        "widget_bg": "#2d2d30",
        "widget_active": "#3e3e42",
        "fg": "#e0e0e0",
        "fg_muted": "#9d9d9d",
        "border": "#3f3f46",
        "accent": "#4da3ff",
        "success": "#6bcb6b",
        "error": "#f2777a",
        "log_bg": "#161616",
        "log_fg": "#d4d4d4",
        "log_cursor": "#ffffff",
        "select_bg": "#264f78",
    },
    "light": {
        "bg": "#f0f0f0",
        "panel_bg": "#f0f0f0",
        "widget_bg": "#e4e4e4",
        "widget_active": "#d6d6d6",
        "fg": "#1a1a1a",
        "fg_muted": "#555555",
        "border": "#c0c0c0",
        "accent": "#0066cc",
        "success": "#2e7d32",
        "error": "#c62828",
        "log_bg": "#ffffff",
        "log_fg": "#000000",
        "log_cursor": "#000000",
        "select_bg": "#3399ff",
    },
}


class Wizard(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Hismith Funscript Capture")
        self.geometry("760x660")
        self.minsize(680, 560)

        self.msg_queue = queue.Queue()
        self.bugreport_path = None
        self.funscript_path = None
        self.adb_path = None
        self.tshark_path = None
        self.style = ttk.Style(self)
        self.style.theme_use("clam")  # required on Windows for ttk custom colors to apply
        self.dark_mode = tk.BooleanVar(value=True)

        # widgets that need per-theme color updates get registered here as they're built,
        # so _apply_theme doesn't need to know the whole tree shape
        self._labelframes = []
        self._buttons = []

        self._build_ui()
        self._apply_theme()
        self._check_tools()
        self.after(100, self._poll_queue)

    # ---- UI construction ----------------------------------------------

    def _make_labelframe(self, parent, text):
        lf = tk.LabelFrame(parent, text=text, font=("Segoe UI", 9, "bold"), bd=1)
        self._labelframes.append(lf)
        return lf

    def _make_button(self, parent, **kw):
        btn = tk.Button(parent, relief="flat", bd=0, padx=10, pady=5, cursor="hand2", **kw)
        self._buttons.append(btn)
        return btn

    def _build_ui(self):
        pad = {"padx": 12, "pady": 6}

        top_bar = ttk.Frame(self)
        top_bar.pack(fill="x", padx=12, pady=(8, 0))
        self.dark_toggle = tk.Checkbutton(
            top_bar,
            text="🌙 Dark mode",
            variable=self.dark_mode,
            command=self._apply_theme,
            bd=0,
            highlightthickness=0,
            activeforeground="black",
        )
        self.dark_toggle.pack(side="right")

        tools_frame = self._make_labelframe(self, "Requirements")
        tools_frame.pack(fill="x", **pad)
        self.adb_status = tk.Label(tools_frame, text="Checking for adb...", anchor="w")
        self.adb_status.pack(fill="x", padx=8, pady=2)
        self.tshark_status = tk.Label(tools_frame, text="Checking for tshark...", anchor="w")
        self.tshark_status.pack(fill="x", padx=8, pady=2)

        setup_frame = self._make_labelframe(self, "Phone setup (one-time)")
        setup_frame.pack(fill="x", **pad)
        tk.Label(setup_frame, text=PHONE_SETUP_TEXT, justify="left", anchor="w").pack(
            fill="x", padx=8, pady=6
        )

        steps_frame = self._make_labelframe(self, "Capture a session")
        steps_frame.pack(fill="x", **pad)

        step1 = ttk.Frame(steps_frame)
        step1.pack(fill="x", padx=8, pady=6)
        self.btn_check_phone = self._make_button(
            step1, text="1. Check Phone Connection", command=self.on_check_phone
        )
        self.btn_check_phone.pack(side="left")
        self.phone_status = tk.Label(step1, text="Not checked yet")
        self.phone_status.pack(side="left", padx=10)

        step2 = ttk.Frame(steps_frame)
        step2.pack(fill="x", padx=8, pady=6)
        tk.Label(
            step2,
            text="Now go connect your Hismith device in the app and play through a scene.\n"
            "When you're done, come back and pull the capture:",
            justify="left",
            anchor="w",
        ).pack(fill="x")
        self.btn_pull = self._make_button(
            step2, text="2. Pull Capture From Phone", command=self.on_pull, state="disabled"
        )
        self.btn_pull.pack(anchor="w", pady=(4, 0))

        step3 = ttk.Frame(steps_frame)
        step3.pack(fill="x", padx=8, pady=6)
        self.btn_decode = self._make_button(
            step3, text="3. Decode to Funscript", command=self.on_decode, state="disabled"
        )
        self.btn_decode.pack(side="left")

        step4 = ttk.Frame(steps_frame)
        step4.pack(fill="x", padx=8, pady=6)
        self.btn_open_folder = self._make_button(
            step4, text="Open Output Folder", command=self.on_open_folder, state="disabled"
        )
        self.btn_open_folder.pack(side="left")
        self.btn_reset = self._make_button(
            step4, text="Start Another Capture", command=self.on_reset
        )
        self.btn_reset.pack(side="left", padx=8)

        self.progress = ttk.Progressbar(self, mode="indeterminate")
        self.progress.pack(fill="x", padx=12, pady=(0, 4))

        log_frame = self._make_labelframe(self, "Log")
        log_frame.pack(fill="both", expand=True, **pad)
        self.log = scrolledtext.ScrolledText(log_frame, height=12, state="disabled", wrap="word")
        self.log.pack(fill="both", expand=True, padx=6, pady=6)

    # ---- theming ------------------------------------------------------

    def _apply_theme(self) -> None:
        t = THEMES["dark" if self.dark_mode.get() else "light"]
        s = self.style

        self.configure(bg=t["bg"])

        s.configure(".", background=t["panel_bg"], foreground=t["fg"], font=("Segoe UI", 9))
        s.configure("TFrame", background=t["panel_bg"])
        s.configure("TLabel", background=t["panel_bg"], foreground=t["fg"])
        s.configure(
            "Horizontal.TProgressbar", background=t["accent"], troughcolor=t["widget_bg"],
            bordercolor=t["border"], lightcolor=t["accent"], darkcolor=t["accent"],
        )

        for lf in self._labelframes:
            lf.configure(
                bg=t["panel_bg"], fg=t["fg_muted"],
                highlightbackground=t["border"], highlightcolor=t["border"],
            )
            for child in lf.winfo_children():
                self._recolor_tree(child, t)

        for btn in self._buttons:
            btn.configure(
                bg=t["widget_bg"], fg=t["fg"],
                activebackground=t["widget_active"], activeforeground=t["fg"],
                disabledforeground=t["fg_muted"],
            )

        self.dark_toggle.configure(
            bg=t["panel_bg"], fg=t["fg"], activebackground=t["panel_bg"],
            selectcolor=t["widget_bg"],
        )

        self.log.configure(
            background=t["log_bg"], foreground=t["log_fg"], insertbackground=t["log_cursor"],
            selectbackground=t["select_bg"], relief="flat", borderwidth=0,
        )
        # ScrolledText wraps the Text widget in a plain Frame+Scrollbar that ttk doesn't touch
        self.log.master.configure(background=t["panel_bg"])
        self.log.vbar.configure(
            background=t["widget_bg"], troughcolor=t["panel_bg"],
            activebackground=t["widget_active"],
        )

        self._theme = t
        # re-apply status colors so switching themes doesn't lose them
        self._check_tools(refresh_only=True)
        self._refresh_status_colors()

    def _recolor_tree(self, widget, t) -> None:
        # plain tk.Label/tk.Frame children of a LabelFrame - not tracked individually, just
        # walk whatever's there and recolor anything that has bg/fg options
        cls = widget.winfo_class()
        try:
            if cls in ("Label", "Frame"):
                widget.configure(bg=t["panel_bg"])
                if cls == "Label":
                    widget.configure(fg=t["fg"])
        except tk.TclError:
            pass
        for child in widget.winfo_children():
            self._recolor_tree(child, t)

    def _refresh_status_colors(self) -> None:
        # adb_status/tshark_status are recolored directly in _check_tools
        t = getattr(self, "_theme", THEMES["dark"])
        current = self.phone_status.cget("text")
        if current.startswith("✓"):
            self.phone_status.configure(fg=t["success"], bg=t["panel_bg"])
        elif current.startswith("✗"):
            self.phone_status.configure(fg=t["error"], bg=t["panel_bg"])
        else:
            self.phone_status.configure(fg=t["fg"], bg=t["panel_bg"])

    # ---- helpers ----------------------------------------------------

    def log_line(self, text: str) -> None:
        self.msg_queue.put(("log", text))

    def _poll_queue(self) -> None:
        try:
            while True:
                kind, payload = self.msg_queue.get_nowait()
                if kind == "log":
                    self.log.configure(state="normal")
                    self.log.insert("end", payload + "\n")
                    self.log.see("end")
                    self.log.configure(state="disabled")
                elif kind == "done":
                    payload()
        except queue.Empty:
            pass
        self.after(100, self._poll_queue)

    def _run_in_background(self, work, on_done) -> None:
        self.progress.start(12)
        self._set_buttons_enabled(False)

        def target():
            captured = io.StringIO()
            error = None
            try:
                with contextlib.redirect_stdout(captured):
                    result = work()
            except SystemExit as e:
                error = str(e) if e.args else "Failed - see log above."
                result = None
            except Exception as e:  # noqa: BLE001 - surface anything to the log, not a crash
                error = f"Unexpected error: {e}"
                result = None

            for line in captured.getvalue().splitlines():
                self.log_line(line)
            if error:
                self.log_line(f"ERROR: {error}")

            def finish():
                self.progress.stop()
                self._set_buttons_enabled(True)
                on_done(result, error)

            self.msg_queue.put(("done", finish))

        threading.Thread(target=target, daemon=True).start()

    def _set_buttons_enabled(self, enabled: bool) -> None:
        state = "normal" if enabled else "disabled"
        for btn in (self.btn_check_phone, self.btn_reset):
            btn.configure(state=state)
        if enabled:
            self.btn_pull.configure(state="normal" if self._phone_ok else "disabled")
            self.btn_decode.configure(state="normal" if self.bugreport_path else "disabled")
            self.btn_open_folder.configure(state="normal" if self.funscript_path else "disabled")
        else:
            self.btn_pull.configure(state="disabled")
            self.btn_decode.configure(state="disabled")
            self.btn_open_folder.configure(state="disabled")

    # ---- tool detection ----------------------------------------------

    def _check_tools(self, refresh_only: bool = False) -> None:
        if refresh_only and not getattr(self, "_tools_checked", False):
            return  # nothing to recolor yet - initial detection hasn't run

        if not refresh_only:
            self._phone_ok = False
            self.adb_path = decoder.find_adb()
            self.tshark_path = decoder.find_tshark()
            self._tools_checked = True

            if self.adb_path:
                self.adb_status.configure(text=f"✓ adb found ({self.adb_path})")
            else:
                self.adb_status.configure(
                    text="✗ adb NOT found - install Android platform-tools first"
                )
            if self.tshark_path:
                self.tshark_status.configure(text=f"✓ tshark found ({self.tshark_path})")
            else:
                self.tshark_status.configure(
                    text="✗ tshark NOT found - install Wireshark first"
                )

        t = getattr(self, "_theme", THEMES["dark"])
        self.adb_status.configure(
            fg=t["success"] if self.adb_path else t["error"], bg=t["panel_bg"]
        )
        self.tshark_status.configure(
            fg=t["success"] if self.tshark_path else t["error"], bg=t["panel_bg"]
        )

    # ---- step 1: check phone ----------------------------------------

    def on_check_phone(self) -> None:
        if not self.adb_path:
            messagebox.showerror("adb not found", "Install Android platform-tools first.")
            return
        self.log_line("Checking for a connected phone...")

        def work():
            result = subprocess.run(
                [self.adb_path, "devices"], capture_output=True, text=True
            )
            print(result.stdout.strip())
            lines = [l for l in result.stdout.splitlines()[1:] if l.strip()]
            return lines

        def done(lines, error):
            t = getattr(self, "_theme", THEMES["dark"])
            if error:
                self.phone_status.configure(text="Error - see log", fg=t["error"])
                return
            if not lines:
                self.phone_status.configure(text="✗ No device found", fg=t["error"])
                self._phone_ok = False
                messagebox.showwarning(
                    "No device found",
                    "No phone showed up. Make sure it's plugged in via USB, USB debugging "
                    "is enabled, and you've tapped \"Allow\" on the phone's debugging prompt.",
                )
            elif any("unauthorized" in l for l in lines):
                self.phone_status.configure(
                    text="✗ Unauthorized - check phone screen", fg=t["error"]
                )
                self._phone_ok = False
                messagebox.showwarning(
                    "Authorize this computer",
                    "Your phone is connected but hasn't authorized this computer yet. "
                    "Look for a prompt on the phone's screen and tap Allow.",
                )
            else:
                self.phone_status.configure(text="✓ Phone connected", fg=t["success"])
                self._phone_ok = True
            self.btn_pull.configure(state="normal" if self._phone_ok else "disabled")

        self._run_in_background(work, done)

    # ---- step 2: pull bugreport --------------------------------------

    def on_pull(self) -> None:
        if not messagebox.askyesno(
            "Ready to pull?",
            "Have you already played through the scene you want to capture on the phone?\n\n"
            "This step just grabs the Bluetooth log after the fact - it doesn't record "
            "anything new from this point on.",
        ):
            return
        os.makedirs(OUTPUT_DIR, exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        out_base = os.path.join(OUTPUT_DIR, f"bugreport_{stamp}")
        self.log_line("Pulling bugreport from phone (this can take a minute or two)...")

        def work():
            return decoder.pull_bugreport(self.adb_path, out_base)

        def done(path, error):
            if error or not path:
                messagebox.showerror("Pull failed", "See the log for details.")
                return
            self.bugreport_path = path
            self.log_line(f"Bugreport saved: {path}")
            self.btn_decode.configure(state="normal")

        self._run_in_background(work, done)

    # ---- step 3: decode -----------------------------------------------

    def on_decode(self) -> None:
        if not self.bugreport_path:
            return
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        default_name = f"hismith_{stamp}.funscript"
        out_path = filedialog.asksaveasfilename(
            title="Save funscript as",
            initialdir=OUTPUT_DIR,
            initialfile=default_name,
            defaultextension=".funscript",
            filetypes=[("Funscript", "*.funscript"), ("All files", "*.*")],
        )
        if not out_path:
            return
        self.log_line("Decoding capture into a funscript...")

        def work():
            import tempfile

            with tempfile.TemporaryDirectory() as workdir:
                snoop_log_path = decoder.extract_snoop_log(self.bugreport_path, workdir)
                count, warning = decoder.build_funscript(snoop_log_path, self.tshark_path, out_path)
            return count, warning

        def done(result, error):
            count, warning = result if result else (0, None)
            if error:
                messagebox.showerror("Decode failed", "See the log for details.")
                return
            if not count:
                messagebox.showwarning(
                    "No commands found",
                    "The capture didn't contain any Hismith speed commands. Double-check "
                    "the HCI snoop log was enabled (with Bluetooth restarted) before you "
                    "played the scene, and that the device was actually moving.",
                )
                return
            self.funscript_path = out_path
            self.log_line(f"Done - {count} actions saved to {out_path}")
            self.btn_open_folder.configure(state="normal")
            if warning:
                messagebox.showwarning("Capture may be incomplete", warning)
            messagebox.showinfo(
                "Done!",
                f"Saved {count} actions to:\n{out_path}\n\n"
                "Remember: timestamps start at 0 from the first captured command, not the "
                "video's timeline - select-all and nudge it into place in OFS.",
            )

        self._run_in_background(work, done)

    # ---- misc -----------------------------------------------------

    def on_open_folder(self) -> None:
        target = os.path.dirname(self.funscript_path) if self.funscript_path else OUTPUT_DIR
        os.startfile(target)  # noqa: S606 - Windows-only tool, this is the standard way

    def on_reset(self) -> None:
        self.bugreport_path = None
        self.funscript_path = None
        self._phone_ok = False
        t = getattr(self, "_theme", THEMES["dark"])
        self.phone_status.configure(text="Not checked yet", fg=t["fg"])
        self.btn_pull.configure(state="disabled")
        self.btn_decode.configure(state="disabled")
        self.btn_open_folder.configure(state="disabled")
        self.log_line("\n--- Ready for another capture ---\n")


if __name__ == "__main__":
    app = Wizard()
    app.mainloop()
