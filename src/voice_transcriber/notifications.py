#!/usr/bin/env python3
"""
Visual Notifications Module
A reusable module for creating visual notifications across different display environments.
Supports Wayland, X11, and terminal-based notifications with fallback options.

Features:
- Cross-platform visual overlays (tkinter, zenity)
- Terminal-based colored notifications
- Automatic display environment detection
- Persistent and timed notifications
- Clean process management
"""

import json
import os
import sys
import threading
import subprocess
import html
import importlib.util
import logging

from voice_transcriber import visualizer

# Setup logger for this module
logger = logging.getLogger(__name__)

# Check for tkinter availability. The overlay window itself runs in a child
# process (`python -c ...`), so this is only an availability probe — there is
# nothing to import into this process.
TKINTER_AVAILABLE = importlib.util.find_spec("tkinter") is not None
if not TKINTER_AVAILABLE:
    logger.debug("tkinter not available, falling back to other notification methods")


class VisualNotification:
    """
    Enhanced visual notification system with cross-platform support.

    Automatically detects the display environment and available tools,
    then uses the best available method for showing notifications.

    Supports:
    - Tkinter-based overlays (cross-platform)
    - Zenity dialogs (Linux)
    - Terminal-based colored notifications
    """

    def __init__(self, app_name="Application", enable_logging=True, tui=None):
        """
        Initialize the visual notification system.

        Args:
            app_name (str): Name of the application for notification titles
            enable_logging (bool): Whether to enable debug logging
            tui: Optional VoiceTranscriberTUI instance for rich terminal integration
        """
        self.app_name = app_name
        self.active = False
        self.tui = tui
        self.overlay_processes = []
        # Overlays are spawned from worker threads and reaped from the main
        # thread, so the list needs a lock.
        self._overlay_lock = threading.Lock()
        self._preview_text = ''
        #: Set by the engine: True while a recording owns the box.
        self.recording_active = lambda: False
        self._preview_ready = threading.Event()
        self.display_env = self._detect_display_environment()
        self.available_tools = self._detect_available_tools()
        self.active_device = None
        self._notification_timers = []  # Track timers for cleanup
        self._cleanup_overlays()  # Clean up any leftover overlay processes from prior sessions

        if enable_logging:
            logger.debug(f"Display environment: {self.display_env}")
            logger.debug(f"Available tools: {self.available_tools}")

    def set_active_device(self, device_name):
        """Set the active audio device name for display in notifications."""
        self.active_device = device_name

    def _detect_display_environment(self):
        """Detect the current display environment."""
        if os.environ.get('WAYLAND_DISPLAY'):
            return 'wayland'
        elif os.environ.get('DISPLAY'):
            return 'x11'
        else:
            return 'terminal'

    def _detect_available_tools(self):
        """Detect available system notification tools."""
        tools = []
        for tool in ['zenity', 'yad', 'kdialog', 'xmessage']:
            try:
                subprocess.run(['which', tool], capture_output=True, check=True)
                tools.append(tool)
            except Exception:
                pass
        return tools

    def update_preview(self, text):
        """Hand the running transcript to the preview box. Never blocks."""
        self._preview_text = text
        self._preview_ready.set()

    def _preview_died(self, process):
        with self._overlay_lock:
            # Boxes we close ourselves are taken off this list first.
            if process not in self.overlay_processes:
                return
            self.overlay_processes.remove(process)
        if self.recording_active():
            logger.warning("Live preview closed unexpectedly; showing the plain box")
            self._create_overlay("RECORDING", "#ff4444", persistent=True)

    def _refresh_display(self):
        """The overlay child inherits our environment, so it must be current."""
        from voice_transcriber import hal
        hal.refresh_display_auth()

    def update_level(self, frame):
        """Note one block's loudness. Called on the audio thread: never blocks."""
        samples = frame.ravel()
        if samples.size:
            samples = samples - samples.mean()  # some mics sit off zero
            self._level = visualizer.level_from_rms(
                float(samples.dot(samples) / samples.size) ** 0.5)

    def _open_preview(self, style="off"):
        script = (f"import sys; sys.path[:0] = {[os.path.dirname(os.path.abspath(__file__)), os.path.dirname(os.path.dirname(os.path.abspath(__file__)))]!r}; "
                  "from voice_transcriber.preview_window import main; main()")
        self._level = 0.0
        self._refresh_display()
        process = subprocess.Popen([sys.executable, '-c', script, style], stdin=subprocess.PIPE,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        with self._overlay_lock:
            self.overlay_processes.append(process)

        # A stuck child must not stall transcription, so only this thread writes.
        def feed():
            sent, sent_level = '', None
            animate = style != "off"
            while process.poll() is None:
                self._preview_ready.wait(0.033 if animate else 0.2)
                self._preview_ready.clear()
                text, level = self._preview_text, self._level
                lines = [] if text == sent else [text]
                if animate and level != sent_level:
                    lines.append(round(level, 3))
                if not lines:
                    continue
                try:
                    process.stdin.write("".join(json.dumps(v) + "\n" for v in lines).encode())
                    process.stdin.flush()
                except (OSError, ValueError):
                    break
                sent, sent_level = text, level
            process.wait()
            self._preview_died(process)

        threading.Thread(target=feed, daemon=True).start()

    def _cancel_timers(self):
        """An earlier result's pending "hide" must not close a newer box."""
        timers, self._notification_timers = self._notification_timers, []
        for timer in timers:
            try:
                timer.cancel()
            except Exception:
                pass

    def show_recording(self, text="RECORDING", preview=False, visualizer_style="off"):
        """Show a recording notification."""
        if self.active and not self.tui:
            return
        self.active = True
        self._cancel_timers()

        if self.tui:
            self.tui.update_state("RECORDING")

        display_text = "RECORDING"
        terminal_text = f"{text} - Recording in progress"

        if self.active_device:
            terminal_text += f" (Device: {self.active_device})"

        self._cleanup_overlays()  # an earlier "COMPLETED" box would cover this one
        opened = False
        if (preview or visualizer_style != "off") and TKINTER_AVAILABLE:
            try:
                if not preview:
                    self._preview_text = ''
                self._open_preview(visualizer_style)
                opened = True
            except OSError as e:
                logger.warning("Live preview could not open: %s", e)
        if not opened:
            self._create_overlay(display_text, "#ff4444", persistent=True)
        if not self.tui:
            self._show_terminal_notification(terminal_text)

    def show_processing(self, text="PROCESSING"):
        """Show a processing notification."""
        if self.recording_active():
            return
        self._cancel_timers()
        self._cleanup_overlays()
        self.active = True

        if self.tui:
            self.tui.update_state("PROCESSING", text)

        # Run overlay in background thread so it doesn't block
        def create_overlay_bg():
            try:
                if self.recording_active():
                    return
                self._create_overlay(f"LOADING {text}", "#ffaa00", persistent=True)
            except Exception:
                pass

        overlay_thread = threading.Thread(target=create_overlay_bg, daemon=True)
        overlay_thread.start()

        if not self.tui:
            self._show_terminal_notification(f"Loading {text}...")

    def show_completed(self, text="COMPLETED", sub_text=None, elapsed_sec=None, rec_duration=None, proc_time=None, time_saved=0.0, session_time_saved=0.0, lifetime_time_saved=0.0, copy_success=True, typed_success=None, **kwargs):
        """Show a completion notification."""
        busy = self.recording_active()
        if not busy:
            self._cleanup_overlays()
            self._create_overlay("COMPLETED", "#00aaff", persistent=False)

        if self.tui and sub_text:
            import t2
            typed = getattr(t2, 'AUTO_TYPE', False) if typed_success is None else typed_success
            self.tui.print_transcription(
                sub_text,
                elapsed_sec=elapsed_sec or 0.0,
                copy_success=copy_success,
                typed_success=typed,
                device_name=self.active_device,
                rec_duration=rec_duration or 0.0,
                proc_time=proc_time or 0.0,
                time_saved=time_saved,
                session_time_saved=session_time_saved,
                lifetime_time_saved=lifetime_time_saved,
            )
            if not busy:
                self.tui.update_state("READY")
        elif not self.tui:
            self._show_terminal_notification(text, sub_text=sub_text, elapsed_sec=elapsed_sec, rec_duration=rec_duration, proc_time=proc_time)

        timer = threading.Timer(2.0, self.hide_notification)
        timer.start()
        self._notification_timers.append(timer)

    def show_error(self, text="ERROR"):
        """Show an error notification."""
        if self.recording_active():
            # The box belongs to the new recording, but the failure must be told.
            if self.tui:
                self.tui.print_error("ERROR", text)
            else:
                self._show_terminal_notification(text)
            return
        self._cleanup_overlays()
        self._create_overlay("ERROR", "#ff0000", persistent=False)
        if self.tui:
            self.tui.print_error("ERROR", text)
            self.tui.update_state("READY")
        else:
            self._show_terminal_notification(text)
        timer = threading.Timer(3.0, self.hide_notification)
        timer.start()
        self._notification_timers.append(timer)

    def show_warning(self, title_or_text="WARNING", message=None):
        """Show a warning notification."""
        if message is not None:
            title = title_or_text
            text = message
        else:
            title = "WARNING"
            text = title_or_text
        if self.recording_active():
            if self.tui:
                self.tui.print_warning(title, text)
            else:
                self._show_terminal_notification(text)
            return
        self._cleanup_overlays()
        self._create_overlay(title, "#ff8800", persistent=False)
        if self.tui:
            self.tui.print_warning(title, text)
            self.tui.update_state("READY")
        else:
            self._show_terminal_notification(text)
        timer = threading.Timer(3.0, self.hide_notification)
        timer.start()
        self._notification_timers.append(timer)

    def _create_overlay(self, text, color, persistent=False):
        """Create a visual overlay using the best available method."""
        if TKINTER_AVAILABLE:
            try:
                self._create_tkinter_overlay(text, color, persistent)
                return
            except Exception as e:
                logger.debug(f"Tkinter overlay failed: {e}")

        if 'zenity' in self.available_tools:
            try:
                self._create_zenity_notification(text, persistent)
                return
            except Exception as e:
                logger.debug(f"Zenity overlay failed: {e}")

    def _create_tkinter_overlay(self, text, color, persistent):
        """Create a tkinter-based overlay window."""
        overlay_script = f'''
import tkinter as tk
import time
import sys
sys.path.insert(0, {os.path.dirname(os.path.dirname(os.path.abspath(__file__)))!r})

def create_overlay():
    try:
        root = tk.Tk()
        root.title({self.app_name!r})
        root.overrideredirect(True)
        root.attributes('-topmost', True)
        root.attributes('-alpha', 0.85)
        root.configure(bg={color!r})

        # Query here, in the child, so monitor discovery cannot delay hotkeys.
        from voice_transcriber import hal
        bounds = hal.get_overlay_monitor_bounds()
        screen_x, screen_y, screen_width, screen_height = bounds or (
            0, 0, root.winfo_screenwidth(), root.winfo_screenheight()
        )
        window_width = 440
        window_height = 60
        x = screen_x + max(0, (screen_width - window_width) // 2)
        y = screen_y + min(max(0, screen_height - window_height),
                          max(80, (screen_height - window_height) // 6))

        # Tk's negative offsets are distances from the right/bottom edge.
        x_offset = f"+{{x}}" if x >= 0 else f"-{{root.winfo_screenwidth() - x - window_width}}"
        y_offset = f"+{{y}}" if y >= 0 else f"-{{root.winfo_screenheight() - y - window_height}}"
        root.geometry(f"{{window_width}}x{{window_height}}{{x_offset}}{{y_offset}}")

        # Minimal border frame
        border_frame = tk.Frame(root, bg='#333333', bd=1)
        border_frame.pack(fill='both', expand=True, padx=1, pady=1)

        # Create inner frame with more subtle colors
        bg_color = {color!r}
        if bg_color == '#ff4444':  # Recording red
            bg_color = '#ff6666'
        elif bg_color == '#ffaa00':  # Processing orange
            bg_color = '#ffcc66'
        elif bg_color == '#00aaff':  # Completed blue
            bg_color = '#66ccff'
        elif bg_color == '#ff0000':  # Error red
            bg_color = '#ff4444'
        elif bg_color == '#ff8800':  # Warning orange
            bg_color = '#ffaa44'

        inner_frame = tk.Frame(border_frame, bg=bg_color)
        inner_frame.pack(fill='both', expand=True, padx=1, pady=1)

        # Create label with smaller, less bold font
        text_color = 'white' if bg_color in ['#ff6666', '#ff4444'] else '#333333'
        label = tk.Label(
            inner_frame,
            text={text!r},
            bg=bg_color,
            fg=text_color,
            font=('Arial', 12, 'normal'),  # Smaller, non-bold font
            pady=8,
            wraplength=420
        )
        label.pack(expand=True)

        # Handle persistence
        if {persistent!r}:
            root.mainloop()
        else:
            root.after(2500, root.quit)  # Slightly shorter display time
            root.mainloop()

    except Exception as e:
        print(f"Overlay error: {{e}}")
        sys.exit(1)

if __name__ == "__main__":
    create_overlay()
'''

        # Launch overlay process directly using the -c flag
        self._refresh_display()
        process = subprocess.Popen([sys.executable, '-c', overlay_script],
                                 stderr=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL)
        if hasattr(process, "wait"):
            threading.Thread(target=process.wait, daemon=True).start()
        with self._overlay_lock:
            self.overlay_processes.append(process)

    def _create_zenity_notification(self, text, persistent):
        """Create a zenity-based notification."""
        escaped_text = html.escape(str(text))
        cmd = [
            'zenity', '--info',
            f'--title={self.app_name}',
            f'--text=<span font="12">{escaped_text}</span>',  # Smaller font, removed bold
            '--width=300', '--height=80'  # Smaller dimensions
        ]
        if not persistent:
            cmd.append('--timeout=2')  # Shorter timeout

        process = subprocess.Popen(cmd, stderr=subprocess.DEVNULL)
        if hasattr(process, "wait"):
            threading.Thread(target=process.wait, daemon=True).start()
        with self._overlay_lock:
            self.overlay_processes.append(process)

    def _cleanup_overlays(self):
        """Clean up all active overlay child processes."""
        with self._overlay_lock:
            processes, self.overlay_processes = self.overlay_processes, []
        running = []
        for process in processes:
            try:
                if process.poll() is None:
                    process.terminate()
                    running.append(process)
            except Exception:
                pass
        if running:
            # Reap on another thread: the caller may be the one that forwards
            # the mouse, which must not wait for a window to close.
            threading.Thread(target=self._reap, args=(running,), daemon=True).start()

    @staticmethod
    def _reap(processes):
        for process in processes:
            try:
                try:
                    process.wait(timeout=0.5)
                except Exception:
                    process.kill()
                    process.wait(timeout=0.5)
            except Exception:
                pass

    def _show_terminal_notification(self, text, sub_text=None, elapsed_sec=None, rec_duration=None, proc_time=None):
        """Show a colorful terminal notification."""
        try:
            # Choose colors based on text content
            if "RECORDING" in text.upper():
                color_code = "\033[91m"  # Red
                symbol = "*"
            elif "PROCESSING" in text.upper() or "TRANSCRIBING" in text.upper():
                color_code = "\033[93m"  # Yellow
                symbol = ">"
            elif "COMPLETED" in text.upper() or "TYPED" in text.upper():
                color_code = "\033[94m"  # Blue
                symbol = "="
            elif "ERROR" in text.upper():
                color_code = "\033[95m"  # Magenta
                symbol = "!"
            elif "WARNING" in text.upper():
                color_code = "\033[96m"  # Cyan
                symbol = "!"
            else:
                color_code = "\033[92m"  # Green
                symbol = "i"

            # For completion with sub_text (transcription), use a cleaner, non-boxed output
            if sub_text:
                print(f"\n{color_code}{symbol} {text}\033[0m")
                # Print the full transcription in white, no truncation
                print(f"{sub_text}")
                timing_parts = []
                if rec_duration and rec_duration > 0.0:
                    timing_parts.append(f"rec: {rec_duration:.2f}s")
                if proc_time and proc_time > 0.0:
                    timing_parts.append(f"proc: {proc_time:.2f}s")
                if elapsed_sec is not None:
                    timing_parts.append(f"ready: {elapsed_sec:.2f}s" if proc_time else f"proc: {elapsed_sec:.2f}s")
                if timing_parts:
                    print(f"\033[90m⏱️ [{' │ '.join(timing_parts)}]\033[0m")
                print()
            else:
                # Create minimal notification line for status updates
                box_width = 70
                border = "─" * box_width

                print(f"\n{color_code}┌{border}┐")
                # Center the main text
                main_text = text[:box_width - 4]  # Ensure text fits
                print(f"│ {symbol} {main_text:<{box_width-5}} │")
                print(f"└{border}┘\033[0m")

        except Exception as e:
            logger.debug(f"Terminal notification failed: {e}")
            # Fallback to safe print with ASCII marker
            try:
                import console_text
                console_text.safe_print(f"\n* {text}")
            except Exception:
                pass

    def hide_notification(self):
        """Hide all active notifications."""
        if self.recording_active():
            return
        if self.tui:
            self.tui.update_state("READY")
        self.active = False
        self._cleanup_overlays()


    def cleanup(self):
        """Clean up all resources and processes."""
        for timer in self._notification_timers:
            try:
                timer.cancel()
            except Exception:
                pass
        self._notification_timers = []
        self.hide_notification()
        self._cleanup_overlays()
