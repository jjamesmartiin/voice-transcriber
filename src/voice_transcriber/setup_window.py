"""First-run window: get the speech model onto the machine before the TUI opens.

A double-clicked Windows EXE has no terminal to explain itself in, and the
weights are a ~2.9 GB one-time download. This shows that up front and offers the
two paths ``model_download`` already implements: fetch the split parts from the
PREREQUISITES release, or install from a bundle folder the user already has (a
USB stick holds ``model-bundle/``).

A courtesy layered over normal startup, never a gate: if tkinter is missing, the
window is disabled by env, or anything raises, ``run()`` returns ``"skipped"``
and the engine starts exactly as it did before. Only ``"quit"`` — the user
pressed Quit or closed the window — stops the launch.
"""
from __future__ import annotations

import os
import threading

MODEL = "cohere"
TITLE = "Voice Transcriber — first run"

#: Set to 0 to never show the window (unattended installs, `vt run` in a script).
_DISABLE_VALUES = ("0", "false", "no", "off")

_STARTED = "Starting the download…"


def _model_download():
    """The installer module, imported lazily so this file stays import-cheap."""
    from voice_transcriber import model_download
    return model_download


def bundle_dir(path):
    """The bundle inside a folder the user picked.

    A stick or airgapped copy is shipped as ``<folder>/model-bundle``, but
    pointing straight at the directory that holds the ``.partN.xz`` files is
    just as valid, so a nested bundle wins and anything else is used as-is.
    """
    nested = os.path.join(path, "model-bundle")
    return nested if os.path.isdir(nested) else path


def window_enabled():
    """False when disabled by env or when there is no toolkit to draw with."""
    if os.environ.get("VT_SETUP_WINDOW", "").strip().lower() in _DISABLE_VALUES:
        return False
    try:
        import tkinter  # noqa: F401
    except Exception:
        return False
    return True


def should_prompt():
    """True only on a run that still needs the weights and can show a window."""
    if not window_enabled():
        return False
    try:
        return not _model_download().is_model_complete(MODEL)
    except Exception:
        return False


def run():
    """Show the first-run window.

    Returns ``"installed"`` (weights are now on disk), ``"skipped"`` (nothing was
    drawn; carry on with normal startup) or ``"quit"``.
    """
    if not window_enabled():
        return "skipped"
    try:
        import tkinter as tk
        from tkinter import filedialog, font as tkfont, messagebox, ttk
    except Exception:
        return "skipped"

    md = _model_download()
    progress = {"pct": 0, "text": ""}
    job = {"thread": None, "result": None, "error": None}
    state = {"outcome": None, "closed": False}

    root = tk.Tk()
    root.title(TITLE)
    root.resizable(False, False)
    frame = ttk.Frame(root, padding=18)
    frame.grid(sticky="nsew")

    ttk.Label(frame, text="Voice Transcriber needs its speech model.",
              font=tkfont.Font(size=11, weight="bold")).grid(
                  columnspan=3, sticky="w")
    ttk.Label(frame, justify="left", wraplength=430, text=(
        "About 2.9 GB, downloaded once. Everything runs offline afterwards. "
        "If you already downloaded it (or carry it on a USB stick), point at "
        "that folder instead."
    )).grid(columnspan=3, sticky="w", pady=(4, 12))

    bar = ttk.Progressbar(frame, length=430, maximum=100)
    bar.grid(columnspan=3, sticky="we")
    status = ttk.Label(frame, justify="left", wraplength=430, text="")
    status.grid(columnspan=3, sticky="w", pady=(4, 12))

    def close(outcome):
        state["outcome"] = outcome
        state["closed"] = True
        try:
            root.destroy()
        except Exception:
            pass

    buttons = []

    def set_buttons(state_name):
        for button in buttons:
            button.configure(state=state_name)

    def on_status(stage, pct, text):
        # Called from the install thread; the poll loop copies it into widgets.
        progress["pct"], progress["text"] = pct, text

    def start(work, label):
        """Run one install on a thread so the window keeps repainting."""
        if job["thread"] is not None and job["thread"].is_alive():
            return
        set_buttons("disabled")
        progress.update(pct=0, text=label)
        job.update(result=None, error=None)

        def runner():
            md.set_status_handler(on_status)
            md.set_prompt_allowed(False)
            try:
                job["result"] = work()
            except Exception as exc:  # surfaced in a dialog, never a traceback
                job["error"] = exc
            finally:
                md.set_status_handler(None)
                md.set_prompt_allowed(None)
                progress.update(pct=100, text="Done.")

        job["thread"] = threading.Thread(target=runner, name="vt-setup-window",
                                        daemon=True)
        job["thread"].start()

    def installed_or_failed(dest, source):
        if dest:
            return dest
        raise RuntimeError(f"the model was not installed from {source}")

    def download():
        start(lambda: installed_or_failed(md.ensure_model(MODEL), "the network"),
              _STARTED)

    def pick_folder():
        folder = filedialog.askdirectory(
            parent=root, title="Select the folder holding the model bundle")
        if not folder:
            return
        source = bundle_dir(folder)
        start(lambda: installed_or_failed(
                  md.install_model_from_local_bundle(MODEL, source), source),
              # Deliberately not the path: a long one wraps the label to two
              # lines, which grows a resizable(False) window mid-job. The path
              # is still in the message if the install fails.
              "Installing from the selected folder…")

    buttons.append(ttk.Button(frame, text="Download now", command=download))
    buttons.append(ttk.Button(frame, text="I already have the files…",
                              command=pick_folder))
    buttons.append(ttk.Button(frame, text="Quit", command=lambda: close("quit")))
    # Row 4, not 3: the status label owns row 3, and a shared row would draw the
    # progress text underneath the buttons.
    for column, button in enumerate(buttons):
        button.grid(row=4, column=column, sticky="we",
                    padx=(0 if column == 0 else 6, 0))

    root.protocol("WM_DELETE_WINDOW", lambda: close("quit"))

    def poll():
        if state["closed"]:
            return
        bar["value"] = progress["pct"]
        text = progress["text"]
        status["text"] = f"{text}  {progress['pct']}%" if progress["pct"] else text
        if job["result"]:
            close("installed")
            return
        if job["error"] is not None:
            error, job["error"] = job["error"], None
            set_buttons("normal")
            messagebox.showerror(TITLE, f"Could not install the model:\n\n{error}",
                                 parent=root)
        root.after(150, poll)

    root.after(150, poll)
    root.mainloop()
    return state["outcome"] or "quit"
