#!/usr/bin/env python3
"""GUI front-end for flprender: folder pickers, options, live progress log.

Runs flprender.py headless, automatic or assisted under the hood, so all behavior
(pre-scan, skip list, stall detection, web player) matches the CLI.
"""

import subprocess
import sys
import threading
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
from flstudio import installed_apps  # noqa: E402

CLI = HERE / "flprender.py"
DEFAULT_SRC = Path.home() / "Desktop" / "FL Studio Projects"
DEFAULT_DEST = Path.home() / "Desktop" / "rendered_tracks"


class App:
    def __init__(self, root):
        self.root = root
        self.proc = None
        self.serve_proc = None
        self.serve_dest = None
        root.title("FLP Render")
        root.minsize(560, 420)

        frm = ttk.Frame(root, padding=12)
        frm.pack(fill="both", expand=True)

        picks = ttk.Frame(frm)
        picks.pack(fill="x")
        picks.columnconfigure(1, weight=1)

        ttk.Label(picks, text="FLP projects folder:").grid(row=0, column=0, sticky="w", pady=3)
        self.src = tk.StringVar(value=str(DEFAULT_SRC) if DEFAULT_SRC.exists() else "")
        ttk.Entry(picks, textvariable=self.src).grid(row=0, column=1, sticky="ew", padx=6)
        ttk.Button(picks, text="Choose…", command=self.pick_src).grid(row=0, column=2)

        ttk.Label(picks, text="Output folder:").grid(row=1, column=0, sticky="w", pady=3)
        self.dest = tk.StringVar(value=str(DEFAULT_DEST))
        ttk.Entry(picks, textvariable=self.dest).grid(row=1, column=1, sticky="ew", padx=6)
        ttk.Button(picks, text="Choose…", command=self.pick_dest).grid(row=1, column=2)

        modes = ttk.Frame(frm)
        modes.pack(fill="x", pady=(10, 0))
        self.mode = tk.StringVar(value="headless")
        ttk.Radiobutton(modes, variable=self.mode, value="headless",
                        text="Fast (headless) — FL stays hidden, fully automatic, "
                             "draft quality").pack(anchor="w")
        ttk.Radiobutton(modes, variable=self.mode, value="auto",
                        text="Full quality (automatic) — FL opens each project and "
                             "is exported for you; mp3/wav only").pack(anchor="w")
        ttk.Radiobutton(modes, variable=self.mode, value="gui",
                        text="Full quality (assisted) — FL opens each project; "
                             "you do File → Export with HQ on").pack(anchor="w")

        opts = ttk.Frame(frm)
        opts.pack(fill="x", pady=(8, 0))
        ttk.Label(opts, text="Format:").pack(side="left")
        self.fmt = tk.StringVar(value="mp3")
        ttk.Combobox(opts, textvariable=self.fmt, state="readonly", width=6,
                     values=["mp3", "wav", "flac", "ogg"]).pack(side="left", padx=(4, 16))
        fl_versions = [Path(a).stem for a in installed_apps()]
        ttk.Label(opts, text="FL version:").pack(side="left")
        self.fl_app = tk.StringVar(value=fl_versions[0] if fl_versions else "")
        ttk.Combobox(opts, textvariable=self.fl_app, state="readonly", width=15,
                     values=fl_versions).pack(side="left", padx=(4, 16))
        self.force = tk.BooleanVar()
        ttk.Checkbutton(opts, text="Re-render everything", variable=self.force).pack(side="left", padx=(0, 12))
        self.retry = tk.BooleanVar()
        ttk.Checkbutton(opts, text="Retry previously skipped", variable=self.retry).pack(side="left")

        btns = ttk.Frame(frm)
        btns.pack(fill="x", pady=10)
        self.start_btn = ttk.Button(btns, text="Start Rendering", command=self.start)
        self.start_btn.pack(side="left")
        self.stop_btn = ttk.Button(btns, text="Stop", command=self.stop, state="disabled")
        self.stop_btn.pack(side="left", padx=8)
        self.skip_btn = ttk.Button(btns, text="Skip Current", command=self.skip,
                                   state="disabled")
        self.skip_btn.pack(side="left", padx=(0, 8))
        ttk.Button(btns, text="Open Player", command=lambda: webbrowser.open("http://localhost:8765/")).pack(side="left")

        self.log = tk.Text(frm, height=16, state="disabled", wrap="word",
                           font=("Menlo", 11))
        self.log.pack(fill="both", expand=True)

        self.status = tk.StringVar(value="ready")
        ttk.Label(frm, textvariable=self.status, foreground="#666").pack(anchor="w", pady=(6, 0))

        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.ensure_player()

    def ensure_player(self):
        dest = self.dest.get().strip()
        if not dest:
            return
        if self.serve_dest == dest and self.serve_proc and self.serve_proc.poll() is None:
            return
        if self.serve_proc and self.serve_proc.poll() is None:
            self.serve_proc.terminate()
        Path(dest).mkdir(parents=True, exist_ok=True)
        self.serve_proc = subprocess.Popen(
            [sys.executable, str(CLI), "--serve", "--dest", dest, "--port", "8765"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.serve_dest = dest

    def pick_src(self):
        d = filedialog.askdirectory(title="Folder with your .flp projects",
                                    initialdir=self.src.get() or str(Path.home()))
        if d:
            self.src.set(d)

    def pick_dest(self):
        d = filedialog.askdirectory(title="Where rendered files should go",
                                    initialdir=str(Path(self.dest.get()).parent))
        if d:
            self.dest.set(d)

    def append(self, text):
        self.log.configure(state="normal")
        self.log.insert("end", text)
        self.log.see("end")
        self.log.configure(state="disabled")

    def start(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
        src, dest = self.src.get().strip(), self.dest.get().strip()
        if not src or not Path(src).exists():
            messagebox.showerror("FLP Render", "Pick a valid FLP projects folder first.")
            return
        if not dest:
            messagebox.showerror("FLP Render", "Pick an output folder first.")
            return
        self.ensure_player()
        cmd = [sys.executable, "-u", str(CLI), src, "--dest", dest,
               "--format", self.fmt.get(), "--mode", self.mode.get()]
        if self.fl_app.get():
            cmd += ["--fl-app", self.fl_app.get()]
        if self.force.get():
            cmd.append("--force")
        if self.retry.get():
            cmd.append("--retry-skipped")

        self.log.configure(state="normal"); self.log.delete("1.0", "end"); self.log.configure(state="disabled")
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, text=True)
        self.start_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.skip_btn.configure(state="normal" if self.mode.get() == "gui" else "disabled")
        self.status.set("rendering…  (player: http://localhost:8765/)")
        threading.Thread(target=self.pump, daemon=True).start()

    def skip(self):
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.stdin.write("\n")
                self.proc.stdin.flush()
            except (BrokenPipeError, ValueError):
                pass

    def pump(self):
        for line in self.proc.stdout:
            self.root.after(0, self.append, line)
            if line.startswith("rendered "):
                self.root.after(0, self.summary_done)
        code = self.proc.wait()
        self.root.after(0, self.finished, code)

    def summary_done(self):
        self.start_btn.configure(state="normal")
        self.status.set("done — player still running at http://localhost:8765/ "
                        "(Stop ends it)")

    def finished(self, code):
        self.start_btn.configure(state="normal")
        self.stop_btn.configure(state="disabled")
        self.skip_btn.configure(state="disabled")
        self.status.set("finished" if code == 0 else f"stopped (exit {code})")

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            subprocess.run(["pkill", "-x", "OsxFL"], capture_output=True)
            self.append("\n--- stopped ---\n")

    def on_close(self):
        if self.proc and self.proc.poll() is None:
            if not messagebox.askyesno("FLP Render", "A render is running. Stop it and quit?"):
                return
            self.stop()
        if self.serve_proc and self.serve_proc.poll() is None:
            self.serve_proc.terminate()
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    App(root)
    root.mainloop()
