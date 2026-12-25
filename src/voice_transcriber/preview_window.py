"""The live preview box: recording indicator plus the words heard so far.

Runs as its own process. Each stdin line is a JSON string holding the whole
running transcript. It follows the newest words unless the user has scrolled up.
"""

import json
import queue
import sys
import threading

# The red bar is the same size as the plain recording box, and stays that size;
# the text drops down below it once there are words.
WIDTH, BAR_HEIGHT, TEXT_HEIGHT = 440, 60, 150  # text height is approximate


def main():
    import tkinter as tk
    from tkinter import font as tkfont

    root = tk.Tk()
    root.title("Voice Transcriber preview")
    root.overrideredirect(True)
    root.attributes('-topmost', True)
    root.attributes('-alpha', 0.85)  # as the plain box, so the red matches
    root.configure(bg='#333333')

    # Queried here, in the child, so monitor discovery cannot delay hotkeys.
    from voice_transcriber import hal
    left, top, width, height = hal.get_overlay_monitor_bounds() or (
        0, 0, root.winfo_screenwidth(), root.winfo_screenheight())
    # Whole lines only, so the oldest visible line is never cut in half.
    text_font = tkfont.Font(root, family='Arial', size=13)
    line = text_font.metrics('linespace')
    full_height = BAR_HEIGHT + max(2, round(TEXT_HEIGHT / line)) * line + 14  # padding
    # Same position as the plain box, unless the text would fall off the screen.
    top_edge = top + min(max(0, height - full_height),
                         max(80, (height - BAR_HEIGHT) // 6))

    def place(box_width, box_height):
        x = left + max(0, (width - box_width) // 2)
        x_offset = f"+{x}" if x >= 0 else f"-{root.winfo_screenwidth() - x - box_width}"
        y_offset = (f"+{top_edge}" if top_edge >= 0
                    else f"-{root.winfo_screenheight() - top_edge - box_height}")
        root.geometry(f"{box_width}x{box_height}{x_offset}{y_offset}")

    place(WIDTH, BAR_HEIGHT)

    # Drawn like the plain box (see notifications._create_tkinter_overlay).
    bar = tk.Frame(root, width=WIDTH, height=BAR_HEIGHT, bg='#333333')
    bar.pack(fill='x')
    bar.pack_propagate(False)
    edge = tk.Frame(bar, bg='#ff4444')
    edge.pack(fill='both', expand=True)
    ring = tk.Frame(edge, bg='#333333')
    ring.pack(fill='both', expand=True, padx=1, pady=1)
    tk.Label(ring, text="RECORDING", bg='#ff6666', fg='white',
             font=('Arial', 12)).pack(fill='both', expand=True, padx=2, pady=2)
    body = tk.Frame(root, bg='#1e1e1e')
    text = tk.Text(body, bg='#1e1e1e', fg='#eeeeee', font=text_font,
                   wrap='word', borderwidth=0, highlightthickness=0,
                   padx=10, pady=6, state='disabled')
    latest = tk.Button(body, text="▼ Latest", font=('Arial', 9),
                       command=lambda: text.see('end'))

    def on_scroll(_first, last):
        if float(last) >= 0.999:
            latest.place_forget()
        else:
            latest.place(relx=1.0, rely=1.0, x=-6, y=-4, anchor='se')

    text.configure(yscrollcommand=on_scroll)
    text.pack(fill='both', expand=True)

    updates = queue.Queue()

    def read():
        for line in sys.stdin:
            updates.put(line)
        updates.put(None)

    threading.Thread(target=read, daemon=True).start()

    def poll():
        line = None
        try:
            while True:
                line = updates.get_nowait()
                if line is None:  # the engine is gone
                    root.destroy()
                    return
        except queue.Empty:
            pass
        if line and json.loads(line):
            if not body.winfo_manager():
                body.pack(fill='both', expand=True, padx=2, pady=(0, 2))
                place(WIDTH, full_height)
            following = text.yview()[1] >= 0.999
            position = text.yview()[0]
            text.configure(state='normal')
            text.delete('1.0', 'end')
            text.insert('end', json.loads(line))
            text.configure(state='disabled')
            text.update_idletasks()
            if following:
                text.see('end')
            else:
                text.yview_moveto(position)
        root.after(100, poll)

    poll()
    root.mainloop()


if __name__ == "__main__":
    main()
