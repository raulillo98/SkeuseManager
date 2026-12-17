# Skeuse Manager - the window. Standard-library Tk so it runs everywhere with no installs.
import datetime
import os
import sys
import queue
import threading
import tkinter as tk
from tkinter import filedialog, ttk

from . import core, restore, stages, updater, wsl_bridge

APP_NAME = "Skeuse Manager"
BG, CARD, SIDE = "#f4f5f8", "#ffffff", "#1d2029"
INK, MUTED, LINE = "#1c2030", "#6b7184", "#e3e6ee"
ACCENT, OK, WARN = "#3d7cf5", "#27ae60", "#e5484d"
SIDE_INK, SIDE_MUTED = "#f2f4fa", "#8b92a8"


def _font(size, weight="normal"):
    family = "Helvetica Neue" if core.IS_MAC else "Segoe UI" if core.IS_WINDOWS else "DejaVu Sans"
    return (family, size, weight)


class Dialog(tk.Toplevel):
    """Modal card used for every question the app asks."""

    def __init__(self, app, title, width=460):
        super().__init__(app, bg=CARD)
        self.app = app
        self.title(title)
        self.resizable(False, False)
        self.transient(app)
        self.result = None
        self.protocol("WM_DELETE_WINDOW", lambda: None)
        self.body = tk.Frame(self, bg=CARD, padx=28, pady=24)
        self.body.pack(fill="both", expand=True)
        tk.Label(self.body, text=title, font=_font(17, "bold"), bg=CARD, fg=INK, anchor="w", justify="left",
                 wraplength=width - 60).pack(fill="x")
        self.width = width

    def text(self, t):
        tk.Label(self.body, text=t, font=_font(12), bg=CARD, fg=MUTED, anchor="w", justify="left",
                 wraplength=self.width - 60).pack(fill="x", pady=(10, 0))

    def buttons(self, items):
        row = tk.Frame(self.body, bg=CARD)
        row.pack(fill="x", pady=(22, 0))
        for i, (label, value, primary) in enumerate(reversed(items)):
            style = "Danger.TButton" if primary == "danger" else ("Accent.TButton" if primary else "Quiet.TButton")
            b = ttk.Button(row, text=label, style=style,
                           command=lambda v=value: self.done(v))
            b.pack(side="right", padx=(8, 0))

    def done(self, v):
        self.result = v
        self.grab_release()
        self.destroy()

    def show(self):
        self.update_idletasks()
        x = self.app.winfo_rootx() + (self.app.winfo_width() - self.winfo_reqwidth()) // 2
        y = self.app.winfo_rooty() + max(40, (self.app.winfo_height() - self.winfo_reqheight()) // 3)
        self.geometry(f"+{x}+{y}")
        self.wait_visibility()
        self.grab_set()
        self.focus_set()
        self.wait_window(self)
        return self.result


class DfuWizard(Dialog):
    """The user's DFU timing: hold Top 3 s, Top+Home 10 s, release Top and keep Home 10 s."""
    PHASES = [(3, "Hold the TOP (power) button", "Keep holding it."),
              (10, "Keep holding TOP and also press and hold HOME", "Hold both buttons together."),
              (10, "Let go of TOP, keep holding HOME", "Keep holding the Home button.")]

    def __init__(self, app):
        super().__init__(app, "Put your iPhone into DFU mode", 500)
        self.text("1. Connect the iPhone SE to this computer with a USB-A to Lightning cable.\n"
                  "    (USB-C to Lightning cables don't work in DFU mode. Use a USB-A cable or a USB-A port adapter.)\n"
                  "2. Turn the phone completely off.\n"
                  "3. Find the TOP button (power) and the round HOME button.\n\n"
                  "Press Start, then follow the countdown.")
        self.cv = tk.Canvas(self.body, width=180, height=180, bg=CARD, highlightthickness=0)
        self.num = self.phase = self.hint = None
        self.btns = None
        self._buttons_start()
        self.running = False
        self.alive = True

    def _buttons_start(self):
        row = tk.Frame(self.body, bg=CARD)
        row.pack(fill="x", pady=(22, 0))
        self.row = row
        ttk.Button(row, text="Start", style="Accent.TButton", command=self.start).pack(side="right")
        ttk.Button(row, text="Cancel", style="Quiet.TButton", command=lambda: self.done("cancel")).pack(side="right", padx=8)

    def start(self):
        for w in self.body.winfo_children()[1:]:
            w.destroy()
        self.phase = tk.Label(self.body, text="", font=_font(15, "bold"), bg=CARD, fg=INK, wraplength=440, justify="center")
        self.phase.pack(pady=(14, 0))
        self.cv = tk.Canvas(self.body, width=180, height=180, bg=CARD, highlightthickness=0)
        self.cv.pack(pady=6)
        self.hint = tk.Label(self.body, text="", font=_font(12), bg=CARD, fg=MUTED)
        self.hint.pack()
        row = tk.Frame(self.body, bg=CARD)
        row.pack(pady=(14, 0))
        ttk.Button(row, text="Start over", style="Quiet.TButton", command=lambda: (setattr(self, "alive", False), self.done("again"))).pack(side="left", padx=6)
        ttk.Button(row, text="Cancel", style="Quiet.TButton", command=self._cancel).pack(side="left", padx=6)
        self.running = True
        self.i, self.left = 0, self.PHASES[0][0]
        self._tick()

    def _cancel(self):
        self.alive = False
        self.done("cancel")

    def _draw(self, frac, label):
        c = self.cv
        c.delete("all")
        c.create_oval(10, 10, 170, 170, outline=LINE, width=10)
        c.create_arc(10, 10, 170, 170, start=90, extent=-359.9 * frac, style="arc", outline=ACCENT, width=10)
        c.create_text(90, 90, text=label, font=_font(44, "bold"), fill=INK)

    def _tick(self):
        if not self.alive:
            return
        if core.device_mode() in ("dfu", "pwned-dfu"):  # already there: stop guiding
            self.alive = False
            self.done("ok")
            return
        total, title, hint = self.PHASES[self.i]
        self.phase.config(text=f"{self.i + 1}.  {title}")
        self.hint.config(text=hint)
        self._draw(1 - self.left / total, str(self.left))
        if self.left > 0:
            self.left -= 1
            self.after(1000, self._tick)
            return
        if self.i + 1 < len(self.PHASES):
            self.i += 1
            self.left = self.PHASES[self.i][0]
            self.after(0, self._tick)
            return
        self.phase.config(text="Release the Home button")
        self.hint.config(text="Checking for the phone...")
        self._draw(1, "✓")
        self.after(500, lambda: self._check(0))

    def _check(self, n):
        if not self.alive:
            return
        if core.device_mode() in ("dfu", "pwned-dfu"):
            self.alive = False
            self.done("ok")
        elif n < 10:
            self.after(1000, lambda: self._check(n + 1))
        else:
            self.alive = False
            for w in self.body.winfo_children()[1:]:
                w.destroy()
            tk.Label(self.body, text="The phone did not enter DFU mode. This is common on the first try: if you see the Apple logo, "
                     "the Top button was held too long; if you see 'Connect to iTunes', it went into Recovery instead.",
                     font=_font(12), bg=CARD, fg=MUTED, wraplength=440, justify="left").pack(pady=10)
            row = tk.Frame(self.body, bg=CARD)
            row.pack(fill="x")
            ttk.Button(row, text="Try again", style="Accent.TButton", command=lambda: self.done("again")).pack(side="right")
            ttk.Button(row, text="Cancel", style="Quiet.TButton", command=lambda: self.done("cancel")).pack(side="right", padx=8)


class App(tk.Tk):
    def __init__(self, state):
        super().__init__()
        self.state = state
        self.title(APP_NAME)
        self.geometry("1000x780")
        self.minsize(900, 700)
        self.configure(bg=BG)
        try:
            self._icon = tk.PhotoImage(file=os.path.join(core.APP_DIR, "assets", "icon.png"))
            self._logo = tk.PhotoImage(file=os.path.join(core.APP_DIR, "assets", "icon_small.png"))
            self.iconphoto(True, self._icon)
        except tk.TclError:
            self._logo = None
        self.q = queue.Queue()
        self.pipe = None
        self.logf = None
        self.begin_run("app")
        self._style()
        self._build()
        self.after(40, self._pump)
        self.update_info = None
        self.skeuse_update_info = None
        self._mode_picked = False
        self.protocol("WM_DELETE_WINDOW", self._close)
        self._welcome()
        self._build_picker()
        self._build_settings()
        self._hidden = []
        self._hide_main()
        self.bind("<Escape>", lambda e: self._close_settings() if self.settings.winfo_ismapped() else None)
        if not core.IS_WINDOWS:
            self.after(1500, self._auto_update)
        if os.environ.get("SKEUSE_AUTOSTART") and not core.IS_WINDOWS and self.state.get("installed") is None:
            self._choose_ios("6")
            self.after(800, self._start)

    # ------------------------------------------------------------ look
    def _style(self):
        s = ttk.Style(self)
        s.theme_use("clam")
        s.configure("Accent.TButton", background=ACCENT, foreground="white", borderwidth=0, focusthickness=0,
                    padding=(18, 9), font=_font(12, "bold"))
        s.map("Accent.TButton", background=[("active", "#2f6be0"), ("disabled", "#b9c6e6")])
        s.configure("Danger.TButton", background=WARN, foreground="white", borderwidth=0, focusthickness=0,
                    padding=(18, 9), font=_font(12, "bold"))
        s.map("Danger.TButton", background=[("active", "#cc383d"), ("disabled", "#e8a5a7")])
        s.configure("Quiet.TButton", background="#e9ecf4", foreground=INK, borderwidth=0, focusthickness=0,
                    padding=(16, 9), font=_font(12))
        s.map("Quiet.TButton", background=[("active", "#dce1ee")])
        s.configure("Bar.Horizontal.TProgressbar", troughcolor=LINE, background=ACCENT, borderwidth=0, thickness=10,
                    lightcolor=ACCENT, darkcolor=ACCENT)

    def _build(self):
        side = tk.Frame(self, bg=SIDE, width=310)
        side.pack(side="left", fill="y")
        side.pack_propagate(False)
        if self._logo:
            tk.Label(side, image=self._logo, bg=SIDE).pack(anchor="w", padx=28, pady=(28, 0))
        tk.Label(side, text="Skeuse Manager", font=_font(20, "bold"), bg=SIDE, fg=SIDE_INK, anchor="w").pack(fill="x", padx=28, pady=(10, 0))
        self.steps_cv = tk.Canvas(side, bg=SIDE, highlightthickness=0, width=310)
        self.steps_cv.pack(fill="both", expand=True, pady=(26, 10))
        self.cur = -1
        self.skipped = set()
        self._draw_steps()

        main = tk.Frame(self, bg=BG)
        main.pack(side="left", fill="both", expand=True)
        foot = tk.Frame(main, bg=BG)
        foot.pack(side="bottom", fill="x")
        self.step_lbl = tk.Label(main, text="", font=_font(11, "bold"), bg=BG, fg=ACCENT, anchor="w")
        self.step_lbl.pack(fill="x", padx=36, pady=(30, 0))
        self.title_lbl = tk.Label(main, text="", font=_font(25, "bold"), bg=BG, fg=INK, anchor="w", justify="left", wraplength=540)
        self.title_lbl.pack(fill="x", padx=36)
        self.sub_lbl = tk.Label(main, text="", font=_font(13), bg=BG, fg=MUTED, anchor="w", justify="left", wraplength=540)
        self.sub_lbl.pack(fill="x", padx=36, pady=(4, 0))

        self.card = tk.Frame(main, bg=CARD, highlightbackground=LINE, highlightthickness=1)
        self.card.pack_forget()
        self.subs_frame = tk.Frame(self.card, bg=CARD)
        self.subs_frame.pack(fill="x", padx=22, pady=(12, 2))
        self.bar = ttk.Progressbar(self.card, style="Bar.Horizontal.TProgressbar", mode="determinate", maximum=100)
        self.bar.pack(fill="x", padx=22, pady=(8, 4))
        self.bar_lbl = tk.Label(self.card, text="", font=_font(11), bg=CARD, fg=MUTED, anchor="w", justify="left", wraplength=560)
        self.bar_lbl.pack(fill="x", padx=22, pady=(0, 12))

        self.action = tk.Frame(main, bg=BG)
        self.action.pack(fill="x", padx=36)
        self.btn_main = ttk.Button(self.action, text="Start", style="Accent.TButton", command=self._start)
        self.btn_stop = ttk.Button(self.action, text="Stop", style="Quiet.TButton", command=self._stop)
        self.det_btn = tk.Label(foot, text="Show details ▸", font=_font(11), bg=BG, fg=MUTED, cursor="hand2", anchor="w")
        self.det_btn.pack(fill="x", padx=36, pady=(14, 4))
        self.det_btn.bind("<Button-1>", lambda e: self._toggle_details())
        mono = "Menlo" if core.IS_MAC else "Cascadia Mono" if core.IS_WINDOWS else "DejaVu Sans Mono"
        self.details = tk.Text(foot, height=7, font=(mono, 10), bg="#14161d",
                               fg="#cdd3e4", relief="flat", padx=10, pady=8, state="disabled", wrap="word",
                               cursor="arrow", insertwidth=0, takefocus=0)
        self.details_open = False
        self.sub_items = []
        self.sub_state = {}

    def _draw_steps(self):
        c = self.steps_cv
        c.delete("all")
        y = 8
        for i, (_, title, desc) in enumerate(stages.STEPS):
            done, active = i < self.cur, i == self.cur
            if stages.STEPS[i][0] in self.skipped:
                c.create_oval(28, y, 56, y + 28, outline="#3a4054", width=2)
                c.create_text(42, y + 14, text="–", fill=SIDE_MUTED, font=_font(12, "bold"))
                c.create_text(70, y + 8, text=self._ios_text(title), anchor="w", fill="#5b6177", font=_font(13))
                c.create_text(70, y + 27, text="Skipped", anchor="w", fill="#5b6177", font=_font(10))
                if i < len(stages.STEPS) - 1:
                    c.create_line(42, y + 32, 42, y + 56, fill="#3a4054", width=2)
                y += 64
                continue
            col = OK if done else ACCENT if active else "#3a4054"
            c.create_oval(28, y, 56, y + 28, fill=col if (done or active) else SIDE, outline=col, width=2)
            c.create_text(42, y + 14, text="✓" if done else str(i + 1), fill="white" if (done or active) else SIDE_MUTED, font=_font(12, "bold"))
            c.create_text(70, y + 8, text=self._ios_text(title), anchor="w", fill=SIDE_INK if (done or active) else SIDE_MUTED, font=_font(13, "bold" if active else "normal"))
            c.create_text(70, y + 27, text=self._ios_text(desc), anchor="w", fill=SIDE_MUTED, font=_font(10))
            if i < len(stages.STEPS) - 1:
                c.create_line(42, y + 32, 42, y + 56, fill=OK if done else "#3a4054", width=2)
            y += 64


    # ------------------------------------------------------------ iOS version picker, settings, updates
    def _full_page(self):
        f = tk.Frame(self, bg=BG)
        f.place(x=0, y=0, relwidth=1, relheight=1)
        return f

    def _top_bar(self, page, right_text, right_cmd):
        bar = tk.Frame(page, bg=BG)
        bar.pack(fill="x", padx=40, pady=(26, 0))
        if self._logo:
            tk.Label(bar, image=self._logo, bg=BG).pack(side="left")
        tk.Label(bar, text=APP_NAME, font=_font(18, "bold"), bg=BG, fg=INK).pack(side="left", padx=12)
        ttk.Button(bar, text=right_text, style="Quiet.TButton", command=right_cmd).pack(side="right")
        return bar

    def _build_picker(self):
        pg = self.picker = self._full_page()
        self._top_bar(pg, "Settings", self._show_settings)
        self.platform_notice = None
        self.wsl_btn = None
        if core.IS_WINDOWS:
            self.platform_notice = tk.Frame(pg, bg="#fff1dc", padx=16, pady=10)
            self.platform_notice.pack(fill="x", padx=40, pady=(18, 0))
            notice_row = tk.Frame(self.platform_notice, bg="#fff1dc")
            notice_row.pack(fill="x")
            tk.Label(
                notice_row,
                text="Native Windows opens the manager only. For phone operations, try the experimental Linux mode in WSL2. Setup on a supported system erases the phone's data.",
                font=_font(11), bg="#fff1dc", fg=INK, anchor="w", justify="left", wraplength=560,
            ).pack(side="left", fill="x", expand=True)
            self.wsl_btn = ttk.Button(
                notice_row, text="Launch WSL2 mode", style="Quiet.TButton", command=self._launch_wsl_mode,
            )
            self.wsl_btn.pack(side="right", padx=(12, 0))
        self.banner = tk.Frame(pg, bg="#e8f0fe", padx=16, pady=10)
        self.banner_lbl = tk.Label(self.banner, text="", font=_font(12), bg="#e8f0fe", fg=INK, anchor="w")
        self.banner_lbl.pack(side="left")
        self.banner_btn = ttk.Button(self.banner, text="Update now", style="Accent.TButton", command=self._install_update)
        self.banner_btn.pack(side="right")
        tk.Label(pg, text="Which iOS version would you like?", font=_font(28, "bold"), bg=BG, fg=INK, anchor="w").pack(fill="x", padx=40, pady=(36, 0))
        tk.Label(pg, text="Pick the version to put on your iPhone SE, or to start one you installed before.",
                 font=_font(13), bg=BG, fg=MUTED, anchor="w").pack(fill="x", padx=40, pady=(4, 22))
        row = self._picker_row = tk.Frame(pg, bg=BG)
        row.pack(fill="x", padx=40)
        self._ios_imgs = {}
        can_select_ios = not core.IS_WINDOWS
        self._ios6_card = self._ios_card(row, "6", "iOS 6.1.4", "The classic look, on today's hardware.", "ios6.png", can_select_ios)
        self._ios7_card = self._ios_card(row, "7", "iOS 7.1.2", "The flat redesign. Experimental beta with GPU, Wi-Fi, Camera, Maps & Safari.", "ios7.png", can_select_ios)
        self._more_lbl = tk.Label(row, text="More iOS versions are planned.", font=_font(12), bg=BG, fg=MUTED, anchor="nw",
                                  justify="left")
        self._refresh_picker()

    def _launch_wsl_mode(self):
        # This handler runs on Tk's UI thread. `confirm()` uses `_ask()`, which
        # waits for `_pump()` on that same thread and deadlocks here. Show the
        # modal directly so Tk can continue processing its nested event loop.
        if not self._dialog(
            "Start the Linux version in WSL2?",
            "This copies the current project into Ubuntu's Linux files at ~/SkeuseManager and opens its Linux app using WSLg. "
            "Ubuntu and its required packages must already be installed. It does not connect a phone.\n\n"
            "For USB, install usbipd-win and attach the phone to WSL manually. Its first bind requires an administrator "
            "PowerShell, and the phone may need to be attached again when it changes USB mode. DFU and restore have not "
            "been tested through WSL2. Setup on the phone erases its data.",
            [("Cancel", False, False), ("Continue", True, True)],
        ):
            return
        if self.wsl_btn:
            self.wsl_btn.config(state="disabled")
        self.sub_lbl.config(text="Checking WSL2 and preparing the Linux copy…")

        def work():
            try:
                wsl_bridge.launch()
            except core.StepError as e:
                self._post(self._wsl_launch_failed, str(e))
            except Exception as e:  # noqa: BLE001 - display unexpected WSL startup errors
                self._post(self._wsl_launch_failed, f"Could not start WSL2 mode ({e}).")
            else:
                self._post(self._wsl_launch_succeeded)

        threading.Thread(target=work, daemon=True).start()

    def _wsl_launch_failed(self, message):
        if self.wsl_btn:
            self.wsl_btn.config(state="normal")
        self.sub_lbl.config(text="WSL2 could not start. See the details below.")
        self.flog("WSL2 launch failed: " + message)
        self._dialog("Could not start WSL2 mode", message, [("OK", True, True)])

    def _wsl_launch_succeeded(self):
        if self.wsl_btn:
            self.wsl_btn.config(state="normal")
        self.sub_lbl.config(text="The Linux version is starting in WSLg. USB access remains experimental.")

    def _refresh_picker(self):
        self._ios7_card.pack_forget()
        self._more_lbl.pack_forget()
        if self.state.get("beta_images", False):
            self._ios7_card.pack(side="left", anchor="n", padx=(0, 20))
        self._more_lbl.pack(side="left", padx=30, anchor="n", pady=40)

    def _ios_card(self, row, ver, title, blurb, img, enabled):
        card = tk.Frame(row, bg=CARD, highlightbackground=LINE, highlightthickness=1, padx=26, pady=22, cursor="hand2" if enabled else "")
        card.pack(side="left", anchor="n", padx=(0, 20))
        try:
            im = tk.PhotoImage(file=os.path.join(core.APP_DIR, "assets", img))
            self._ios_imgs[ver] = im.zoom(2).subsample(3)
            tk.Label(card, image=self._ios_imgs[ver], bg=CARD).pack(side="left")
        except tk.TclError:
            pass
        txt = tk.Frame(card, bg=CARD)
        txt.pack(side="left", padx=(26, 10), anchor="n", pady=(40, 0))
        tk.Label(txt, text=title, font=_font(20, "bold"), bg=CARD, fg=INK, anchor="w").pack(fill="x")
        tk.Label(txt, text="iPhone SE (1st generation)", font=_font(12), bg=CARD, fg=MUTED, anchor="w").pack(fill="x")
        tk.Label(txt, text=blurb, font=_font(11), bg=CARD, fg=MUTED, anchor="w", justify="left", wraplength=200).pack(fill="x", pady=(10, 0))
        unavailable = "Unavailable on Windows" if core.IS_WINDOWS else "Coming soon"
        btn = ttk.Button(txt, text="Select" if enabled else unavailable, style="Accent.TButton",
                         command=(lambda: self._choose_ios(ver)) if enabled else None, state="normal" if enabled else "disabled")
        btn.pack(anchor="w", pady=(18, 0))
        if enabled:
            for w in (card,) + tuple(card.winfo_children()):
                if not isinstance(w, ttk.Button):
                    w.bind("<Button-1>", lambda e: self._choose_ios(ver))
        return card

    def _ios_text(self, s):
        return s.replace("iOS 6", "iOS 7") if self.state.get("ios") == "7" else s

    def _hide_main(self):
        """Unmap the install view while a full page is up: macOS Tk lets ttk buttons bleed through a placed frame."""
        if self._hidden:
            return
        pages = (self.picker, self.settings)
        for w in self.winfo_children():
            if w in pages or isinstance(w, tk.Toplevel):
                continue
            m = w.winfo_manager()
            if m == "pack":
                self._hidden.append((w, "pack", w.pack_info()))
                w.pack_forget()
            elif m == "grid":
                self._hidden.append((w, "grid", w.grid_info()))
                w.grid_remove()
            elif m == "place":
                self._hidden.append((w, "place", w.place_info()))
                w.place_forget()

    def _restore_main(self):
        for w, m, info in self._hidden:
            if m == "pack":
                w.pack(**{k: v for k, v in info.items() if k != "in"})
            elif m == "grid":
                w.grid()
            else:
                w.place(**{k: v for k, v in info.items() if k != "in"})
        self._hidden = []

    def _choose_ios(self, ver):
        if ver == "7":
            d = Dialog(self, "iOS 7 is an experimental beta", 460)
            d.text("iOS 7.1.2 for iPhone SE is still experimental (Skeuse v1.2.0: GPU, Wi-Fi, Bluetooth, Camera, Maps, Weather, Safari & Wallpapers work; AirDrop transfers and YouTube in-page video are still WIP).\n\n"
                   "Only continue if you are testing and okay with restoring your phone again.")
            d.buttons([("Back", False, False), ("Continue", True, "danger")])
            if not d.show():
                return
            self._mode_picked = False
        elif not (self.state.get("installed") or restore.boot_files_ready()):
            mode = self._activation_dialog(stages.ACTIVATION_INFO)
            if not mode:
                return
            enh = self._enhancements_dialog()
            if enh is None:
                return
            self.state.set("mode", mode)
            self.state.set("enhancements", enh)
            self._mode_picked = True
        else:
            self._mode_picked = False
        prev = self.state.get("ios")
        self.state.set("ios", ver)
        if prev and prev != ver:
            for k in ("step", "rd_done", "ios6_restored", "var_fixed"):
                self.state.set(k, 0 if k == "step" else False)
            self._welcome()
        self.skipped = set(stages.skipped(self.state))
        self.title_lbl.config(text=f"Put iOS {ver} on your iPhone SE")
        self._draw_steps()
        self.picker.place_forget()
        self._restore_main()
        self.update_idletasks()

    def _show_picker(self):
        self._hide_main()
        self.picker.place(x=0, y=0, relwidth=1, relheight=1)
        self.picker.lift()

    def _build_settings(self):
        pg = self.settings = self._full_page()
        self._top_bar(pg, "‹ Back", self._close_settings)

        wrap = tk.Frame(pg, bg=BG)
        wrap.pack(fill="both", expand=True)
        canvas = self._settings_canvas = tk.Canvas(wrap, bg=BG, highlightthickness=0, bd=0)
        sb = ttk.Scrollbar(wrap, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)

        body = tk.Frame(canvas, bg=BG)
        win = canvas.create_window((0, 0), window=body, anchor="nw")
        body.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(win, width=e.width))

        def _scroll(e):
            if not self.settings.winfo_ismapped():
                return
            if getattr(e, "num", None) == 4:
                canvas.yview_scroll(-3, "units")
            elif getattr(e, "num", None) == 5:
                canvas.yview_scroll(3, "units")
            elif e.delta:
                step = -e.delta if core.IS_MAC else int(-e.delta / 120)
                canvas.yview_scroll(step or (-1 if e.delta > 0 else 1), "units")

        self.bind_all("<MouseWheel>", _scroll, add="+")
        self.bind_all("<Button-4>", _scroll, add="+")
        self.bind_all("<Button-5>", _scroll, add="+")

        tk.Label(body, text="Settings", font=_font(28, "bold"), bg=BG, fg=INK, anchor="w").pack(fill="x", padx=40, pady=(24, 10))

        def section(title):
            box = tk.Frame(body, bg=CARD, highlightbackground=LINE, highlightthickness=1, padx=22, pady=16)
            box.pack(fill="x", padx=40, pady=(0, 14))
            tk.Label(box, text=title, font=_font(14, "bold"), bg=CARD, fg=INK, anchor="w").pack(fill="x", pady=(0, 6))
            return box

        def check(box, key, text, default):
            v = tk.BooleanVar(value=bool(self.state.get(key, default)))
            tk.Checkbutton(box, text=text, variable=v, bg=CARD, fg=INK, activebackground=CARD, anchor="w", font=_font(12),
                           command=lambda: self.state.set(key, v.get())).pack(fill="x")
            return v

        u = section("Updates")
        inst_rel = self.state.get("installed_release")
        rel_txt = f"Skeuse Manager {updater.VERSION}" + (f"  ·  Phone: Skeuse {inst_rel}" if inst_rel else "")
        self.ver_lbl = tk.Label(u, text=rel_txt, font=_font(12), bg=CARD, fg=MUTED, anchor="w")
        self.ver_lbl.pack(fill="x")
        if core.IS_WINDOWS:
            tk.Label(u, text="Windows source ZIP updates are manual. Rebuild or download a Windows ZIP to update this preview.",
                     font=_font(11), bg=CARD, fg=MUTED, anchor="w", justify="left", wraplength=760).pack(fill="x", pady=(8, 0))
        else:
            check(u, "auto_update", "Check for updates when Skeuse Manager starts", True)
            check(u, "auto_install", "Install updates automatically", True)
            r = tk.Frame(u, bg=CARD)
            r.pack(fill="x", pady=(8, 0))
            ttk.Button(r, text="Check now", style="Quiet.TButton", command=self._check_now).pack(side="left")
            self.upd_lbl = tk.Label(r, text="", font=_font(12), bg=CARD, fg=MUTED)
            self.upd_lbl.pack(side="left", padx=12)

        a = section("Apps")
        self.veteris_default = check(a, "veteris", "Install Veteris (an App Store workaround) during setup", True)
        beta_v = tk.BooleanVar(value=bool(self.state.get("beta_images", False)))
        def _toggle_beta():
            self.state.set("beta_images", beta_v.get())
            self._refresh_picker()
        tk.Checkbutton(a, text="Enable beta images (shows early work-in-progress iOS versions like iOS 7)",
                       variable=beta_v, bg=CARD, fg=INK, activebackground=CARD, anchor="w", font=_font(12),
                       command=_toggle_beta).pack(fill="x")

        f = section("Files")
        tk.Label(f, text=core.DATA, font=_font(11), bg=CARD, fg=MUTED, anchor="w").pack(fill="x")
        r = tk.Frame(f, bg=CARD)
        r.pack(fill="x", pady=(8, 0))
        ttk.Button(r, text="Open data folder", style="Quiet.TButton", command=lambda: self._open(core.DATA)).pack(side="left")
        ttk.Button(r, text="Open logs", style="Quiet.TButton", command=lambda: self._open(core.LOG_DIR)).pack(side="left", padx=10)

        dbg = section("Debug")
        debug_text = ("DFU and SSH ramdisk diagnostics require the macOS/Linux USB toolchain." if core.IS_WINDOWS else
                      "Guides you into DFU mode, boots the SSH ramdisk (read-only), checks NVRAM, SEP, and crash logs, "
                      "and saves everything into one file to share on GitHub.")
        tk.Label(dbg, text=debug_text,
                 font=_font(11), bg=CARD, fg=MUTED, anchor="w", justify="left", wraplength=780).pack(fill="x")
        r = tk.Frame(dbg, bg=CARD)
        r.pack(fill="x", pady=(8, 0))
        ttk.Button(r, text="Collect debug report", style="Quiet.TButton", command=self._collect_debug,
                   state="disabled" if core.IS_WINDOWS else "normal").pack(side="left")
        self.settings.place_forget()

    def _open(self, path):
        import subprocess
        os.makedirs(path, exist_ok=True)
        if core.IS_WINDOWS:
            os.startfile(path)
        else:
            subprocess.Popen(["open" if core.IS_MAC else "xdg-open", path])

    def _show_settings(self):
        # a real page switch: the picker is taken away, so its identical top-right button can never catch the click meant for Back
        self.picker.place_forget()
        self._settings_canvas.yview_moveto(0)
        self.settings.place(x=0, y=0, relwidth=1, relheight=1)
        self.settings.lift()

    def _close_settings(self):
        self.settings.place_forget()
        self._show_picker()

    def _busy(self):
        return bool(self.pipe and self.pipe.is_alive())

    def _auto_update(self):
        if core.IS_WINDOWS or not self.state.get("auto_update", True) or self._busy():
            return

        def work():
            info = updater.check()
            sk_info = updater.check_skeuse(self.state.get("installed_release"))
            if sk_info:
                self._post(self._skeuse_update_found, sk_info)
            if info:
                self._post(self._update_found, info, False)
            elif updater.last_error:  # offline: keep trying quietly until it comes back
                self._post(lambda: self.after(3000, self._auto_update))
        threading.Thread(target=work, daemon=True).start()

    def _check_now(self):
        self.upd_lbl.config(text="Checking...")

        def work():
            info = updater.check()
            sk_info = updater.check_skeuse(self.state.get("installed_release"))
            self._post(self._skeuse_update_found, sk_info)
            self._post(self._update_found, info, True)
        threading.Thread(target=work, daemon=True).start()

    def _skeuse_update_found(self, sk_info):
        self.skeuse_update_info = sk_info
        if sk_info and getattr(self, "btn_upd_phone", None) and self.btn_upd_phone.winfo_exists():
            self.btn_upd_phone.config(text=f"Update Skeuse ({sk_info['version']})")

    def _update_found(self, info, manual):
        if not manual and self._busy():  # never touch the app once a run has started
            return
        self.update_info = info
        if not info:
            if manual:
                if updater.last_error:
                    self.upd_lbl.config(text="Could not check: " + updater.last_error)
                elif self.skeuse_update_info:
                    self.upd_lbl.config(text=f"Manager is up to date. Skeuse {self.skeuse_update_info['version']} is available for your phone.")
                else:
                    self.upd_lbl.config(text="You have the latest version.")
            return
        self.upd_lbl.config(text=f"Version {info['version']} is available.")
        self.banner_lbl.config(text=f"Skeuse Manager {info['version']} is available.")
        self.banner.pack(fill="x", padx=40, pady=(16, 0), after=self.picker.winfo_children()[0])
        dev = os.path.isdir(os.path.join(core.APP_DIR, ".git"))
        if self.state.get("auto_install", True) and not manual and not dev and not self._busy():
            self._install_update()

    def _install_update(self):
        info = self.update_info
        if not info or self._busy():
            return
        self.banner_lbl.config(text=f"Updating to {info['version']}...")
        self.banner_btn.config(state="disabled")

        def work():
            try:
                updater.apply(info)
            except Exception as e:
                self._post(lambda: (self.banner_lbl.config(text="The update failed: " + str(e)), self.banner_btn.config(state="normal")))
                return
            self._post(self._restart_app)
        threading.Thread(target=work, daemon=True).start()

    def _restart_app(self):
        if self.logf:
            self.logf.close()
        updater.restart()

    # ------------------------------------------------------------ run control
    def _welcome(self):
        for nm in ("btn_chk", "btn_boot", "btn_upd_phone", "btn_over", "bootbox", "btn_ver", "btn_done"):
            w = getattr(self, nm, None)
            if w is not None:
                w.destroy()
                setattr(self, nm, None)
        resume = int(self.state.get("step", 0) or 0)
        self.title_lbl.config(text="Put iOS 6 on your iPhone SE")
        self.sub_lbl.config(text="Before you start:\n"
                                 "•  Have your iPhone SE (1st generation) and a USB-A to Lightning cable (USB-C to Lightning cables don't work in DFU mode).\n"
                                 "•  Free about 15 GB on this computer and stay online.\n"
                                 "•  Everything on the phone is erased. Back it up first.\n"
                                 "•  Have an Apple ID ready: you sign in to iCloud on the phone for iMessage and FaceTime.\n"
                                 "•  Allow about an hour, and keep the phone plugged in.\n"
                                 "•  Skeuse starts through this computer after every restart: use “Boot my phone” here.")
        self.step_lbl.config(text="WELCOME")
        if core.IS_WINDOWS:
            self.sub_lbl.config(text="The Windows 11 interface is available. iPhone DFU restore and tethered boot require host tools built for macOS or Linux. See the README for the experimental WSL2 option; its USB access has not been verified for this phone.")
            return
        if not (core.IS_MAC or core.IS_LINUX):
            self.sub_lbl.config(text="Skeuse Manager runs on macOS and Linux.")
            return
        self.start_at = resume if 0 < resume < len(stages.STEPS) else 0
        self.btn_main.config(text="Resume" if self.start_at else "Start")
        self.action.pack_configure(pady=(14, 0))
        if getattr(self, "chk_veteris", None):
            self.chk_veteris.destroy()
            self.chk_veteris = None
        if not self.state.get("installed"):
            self.veteris_var = tk.BooleanVar(value=bool(self.state.get("veteris", True)))
            self.state.set("veteris", self.veteris_var.get())
            self.chk_veteris = tk.Checkbutton(self.action.master, text="Also install Veteris (App Store workaround)", variable=self.veteris_var, bg=BG, fg=INK,
                                              activebackground=BG, anchor="w", font=_font(11),
                                              command=lambda: self.state.set("veteris", self.veteris_var.get()))
            self.chk_veteris.pack(fill="x", padx=36, pady=(10, 0), before=self.action)
        self.btn_main.pack(side="left")
        upd_label = f"Update Skeuse ({self.skeuse_update_info['version']})" if self.skeuse_update_info else "Update Skeuse"
        if self.state.get("installed") or restore.boot_files_ready():
            self.bootbox = tk.Frame(self.action.master, bg=CARD, padx=20, pady=14, highlightbackground=LINE, highlightthickness=1)
            self.bootbox.pack(fill="x", padx=36, pady=(18, 0))
            tk.Label(self.bootbox, text="Already running Skeuse", font=_font(14, "bold"), bg=CARD, fg=INK, anchor="w").pack(fill="x")
            tk.Label(self.bootbox, text="Skeuse starts through this computer after every power-off. "
                     "You can also update Skeuse in place without erasing your apps or data.",
                     font=_font(11), bg=CARD, fg=MUTED, anchor="w", justify="left", wraplength=540).pack(fill="x", pady=(6, 10))
            brow = tk.Frame(self.bootbox, bg=CARD)
            brow.pack(fill="x")
            self.btn_boot = ttk.Button(brow, text="Boot my phone", style="Accent.TButton", command=self._boot_only)
            self.btn_boot.pack(side="left")
            self.btn_upd_phone = ttk.Button(brow, text=upd_label, style="Quiet.TButton", command=self._update_phone)
            self.btn_upd_phone.pack(side="left", padx=(10, 0))
        else:
            self.btn_upd_phone = ttk.Button(self.action, text=upd_label, style="Quiet.TButton", command=self._update_phone)
            self.btn_upd_phone.pack(side="left", padx=(10, 0))
        self.btn_ver = ttk.Button(self.action, text="‹ iOS versions", style="Quiet.TButton", command=self._show_picker)
        self.btn_ver.pack(side="left", padx=(10, 0))
        self.btn_chk = ttk.Button(self.action, text="Check phone key", style="Quiet.TButton", command=self._check_key)
        self.btn_chk.pack(side="left", padx=10)
        if self.start_at:
            self.sub_lbl.config(text=self.sub_lbl.cget("text") + f"\n\nLast time you stopped at “{stages.STEPS[self.start_at][1]}”.")
            self.btn_over = ttk.Button(self.action, text="Start over", style="Quiet.TButton", command=self._start_over)
            self.btn_over.pack(side="left", padx=10)

    def _start_over(self):
        if not self._dialog("Start over", "Begin again from the first step?", [("Cancel", False, False), ("Start over", True, True)]):
            return
        for k in ("step", "rd_done", "ios6_restored", "var_fixed"):
            self.state.set(k, 0 if k == "step" else False)
        self.start_at = 0
        self.btn_main.config(text="Start")
        self.flog("start over")
        self._welcome()

    def _hide_welcome_controls(self):
        for nm in ("btn_ver", "chk_veteris", "btn_main", "btn_chk", "btn_upd_phone", "bootbox", "btn_over", "btn_done"):
            w = getattr(self, nm, None)
            if w is not None and w.winfo_exists():
                w.pack_forget()

    def _start(self):
        self._hide_welcome_controls()
        self.card.pack(fill="x", padx=36, pady=22, before=self.action)
        self.btn_stop.pack(side="left")
        self.pipe = stages.Pipeline(self, self.state, self.start_at)
        self.pipe.start()

    def _check_key(self):
        """Read-only: dump the phone's activation files and report whether the device key is there."""
        if not self._dialog("Check the phone", "The phone must be activated and at the Home screen on iOS 15.8.8. "
                            "A temporary tool starts on it and only reads files; nothing is erased.", [("Cancel", False, False), ("Check", True, True)]):
            return
        self._hide_welcome_controls()
        self.card.pack(fill="x", padx=36, pady=22, before=self.action)
        self.btn_stop.pack(side="left")
        self.step_lbl.config(text="CHECK")
        self.pipe = stages.CheckKey(self, self.state)
        self.pipe.start()

    def _boot_only(self):
        self._hide_welcome_controls()
        self.card.pack(fill="x", padx=36, pady=22, before=self.action)
        self.btn_stop.pack(side="left")
        self.step_lbl.config(text="BOOT MY PHONE")
        self.pipe = stages.BootOnly(self, self.state)
        self.pipe.start()

    def _collect_debug(self):
        if self._busy():
            return
        self.settings.place_forget()
        self.picker.place_forget()
        self._restore_main()
        self._hide_welcome_controls()
        self.card.pack(fill="x", padx=36, pady=22, before=self.action)
        self.btn_stop.pack(side="left")
        self.step_lbl.config(text="DEBUG REPORT")
        self.pipe = stages.DebugReport(self, self.state)
        self.pipe.start()

    def _update_phone(self):
        if self.state.get("ios") == "7":
            self._dialog("iOS 6 only", "In-place updates are only available for Skeuse (iOS 6.1.4).", [("OK", True, True)])
            return
        ver = self.skeuse_update_info["version"] if self.skeuse_update_info else "the latest release"
        if not self._dialog(
            "Update Skeuse without erasing",
            f"This updates your iPhone SE to Skeuse {ver} in place.\n\n"
            "•  Only Skeuse system files and the kernel are updated.\n"
            "•  Your apps, photos, settings, activation, and Cydia tweaks are kept.\n"
            "•  You'll be guided into DFU mode once to apply the update.",
            [("Cancel", False, False), ("Update Skeuse", True, True)],
        ):
            return
        self._hide_welcome_controls()
        self.card.pack(fill="x", padx=36, pady=22, before=self.action)
        self.btn_stop.pack(side="left")
        self.step_lbl.config(text="UPDATE SKEUSE")
        self.pipe = stages.UpdatePhone(self, self.state, self.skeuse_update_info)
        self.pipe.start()

    def _stop(self):
        if self.pipe and self.pipe.is_alive():
            self.pipe.cancel.set()
            self.btn_stop.config(state="disabled", text="Stopping...")

    def _close(self):
        if self.pipe and self.pipe.is_alive():
            self.pipe.cancel.set()
        self.destroy()

    def _toggle_details(self):
        if self.details_open:
            self.details_open = False
            self.details.pack_forget()
            self.det_btn.config(text="Show details ▸")
        else:
            self.details_open = True
            self.details.pack(fill="x", padx=36, pady=(0, 24))
            self.det_btn.config(text="Hide details ▾")

    # ------------------------------------------------------------ thread bridge
    def _pump(self):
        try:
            while True:
                fn, args, reply = self.q.get_nowait()
                r = fn(*args)
                if reply is not None:
                    reply.put(r)
        except queue.Empty:
            pass
        self.after(40, self._pump)

    def _post(self, fn, *args):
        self.q.put((fn, args, None))

    def _ask(self, fn, *args):
        reply = queue.Queue()
        self.q.put((fn, args, reply))
        while True:
            try:
                return reply.get(timeout=0.3)
            except queue.Empty:
                if self.pipe and self.pipe.cancel.is_set():
                    raise core.Cancelled()

    # ------------------------------------------------------------ ui API (called from the worker)
    def begin_run(self, kind):
        """One log file per run: data/logs/<kind>-<timestamp>.log."""
        if self.logf:
            self.logf.close()
        self.log_path = os.path.join(core.LOG_DIR, datetime.datetime.now().strftime(kind + "-%Y%m%d-%H%M%S.log"))
        self.logf = open(self.log_path, "a", buffering=1, encoding="utf-8", errors="replace")
        self.flog(f"Skeuse Manager log ({kind}); {sys.platform}, Python {sys.version.split()[0]}")

    def flog(self, s):
        """File only (events); log() also shows in the details panel."""
        try:
            self.logf.write(datetime.datetime.now().strftime("%H:%M:%S ") + s + "\n")
        except (ValueError, AttributeError):
            pass

    def log(self, s):
        self.flog(s)
        self._post(self._log, s)

    def _log(self, s):
        self.details.config(state="normal")
        self.details.insert("end", s + "\n")
        self.details.see("end")
        self.details.config(state="disabled")

    def set_skipped(self, keys):
        def f():
            self.skipped = set(keys)
            self._draw_steps()
        self._post(f)

    def pick_activation(self, options):
        if self._mode_picked and self.state.get("mode"):
            self._mode_picked = False
            return self.state.get("mode")
        return self._ask(self._activation_dialog, options)

    def _enhancements_dialog(self):
        d = Dialog(self, "Choose Skeuse enhancements", 560)
        d.text("Choose which built-in Skeuse enhancements to enable on first boot.\n"
               "You can toggle any of these later on the phone in Settings → Skeuse.")
        saved = self.state.get("enhancements") or {}
        vars_map = {}
        box = tk.Frame(d.body, bg=CARD)
        box.pack(fill="x", pady=(6, 8))
        for key, label, desc in stages.ENHANCEMENTS:
            v = tk.BooleanVar(value=bool(saved.get(key, True)))
            vars_map[key] = v
            row = tk.Frame(box, bg=CARD)
            row.pack(fill="x", pady=2)
            tk.Checkbutton(row, text=label, variable=v, bg=CARD, fg=INK, activebackground=CARD,
                           font=_font(12, "bold"), anchor="w").pack(anchor="w")
            tk.Label(row, text="    " + desc, font=_font(10), bg=CARD, fg=MUTED,
                     anchor="w", justify="left", wraplength=500).pack(anchor="w")
        d.buttons([("Back", False, False), ("Continue", True, True)])
        if not d.show():
            return None
        return {k: v.get() for k, v in vars_map.items()}

    def _activation_dialog(self, options):
        d = Dialog(self, "How should the phone be activated?", 720)
        row = tk.Frame(d.body, bg=CARD)
        row.pack(fill="x", pady=(14, 0))
        for i, (name, value, text) in enumerate(options):
            off = value == "activation"
            bg, fg = ("#eceded", "#a3a6ad") if off else ("#f4f5f8", INK)
            card = tk.Frame(row, bg=bg, padx=16, pady=14, highlightbackground=LINE, highlightthickness=1)
            card.pack(side="left", fill="both", expand=True, padx=(0, 10 if i == 0 else 0))
            tk.Label(card, text=name + ("  (coming soon)" if off else ""), font=_font(14, "bold"), bg=bg, fg=fg,
                     anchor="w").pack(fill="x")
            tk.Label(card, text=text, font=_font(11), bg=bg, fg="#a3a6ad" if off else MUTED, anchor="w", justify="left", wraplength=290).pack(fill="x", pady=(8, 12))
            b = ttk.Button(card, text="Coming soon" if off else f"Use {name.lower()}", style="Accent.TButton" if i == 1 else "Quiet.TButton",
                           command=lambda v=value: d.done(v))
            if off:
                b.state(["disabled"])
            b.pack(anchor="w")
        d.buttons([("Back", None, False)])
        return d.show()

    def set_step(self, i):
        self.flog(f"== step {i + 1}: {stages.STEPS[i][1] if i < len(stages.STEPS) else 'done'}")
        self._post(self._set_step, i)

    def _set_step(self, i):
        self.cur = i
        self._draw_steps()
        n = len(stages.STEPS)
        self.step_lbl.config(text=f"STEP {i + 1} OF {n}" if i < n else "DONE")

    def headline(self, title, sub=""):
        self.flog(f"-- {title}: {sub}")
        self._post(lambda: (self.title_lbl.config(text=title), self.sub_lbl.config(text=sub)))

    def set_subs(self, items, active):
        if active:
            self.flog(f"   > {active}")
        self._post(self._set_subs, items, active)

    def _set_subs(self, items, active):
        if items is not None:
            for w in self.subs_frame.winfo_children():
                w.destroy()
            self.sub_items = [k for k, _ in items]
            self.sub_labels = {}
            for k, name in items:
                l = tk.Label(self.subs_frame, text="", font=_font(13), bg=CARD, anchor="w")
                l.pack(fill="x", pady=2)
                self.sub_labels[k] = (l, name)
        if active is None and items is not None:
            active = "__none__"
        for idx, k in enumerate(self.sub_items):
            lbl, name = self.sub_labels[k]
            if active == "done" or (active in self.sub_items and idx < self.sub_items.index(active)):
                lbl.config(text=f"✓   {name}", fg=OK)
            elif k == active:
                lbl.config(text=f"●   {name}", fg=ACCENT, font=_font(13, "bold"))
            else:
                lbl.config(text=f"○   {name}", fg=MUTED, font=_font(13))

    def set_progress(self, pct, text):
        self._post(self._set_progress, pct, text)

    def _set_progress(self, pct, text):
        self.bar_lbl.config(text=text)
        if pct is None:
            self.bar.config(mode="indeterminate")
            self.bar.start(14)
        else:
            self.bar.stop()
            self.bar.config(mode="determinate", value=pct)

    def say(self, title, text):
        self.flog(f"[dialog] {title}: {text}")
        self._ask(self._dialog, title, text, [("OK", True, True)])

    def confirm(self, title, text, ok="Continue", cancel_label="Cancel"):
        r = bool(self._ask(self._dialog, title, text, [(cancel_label, False, False), (ok, True, True)]))
        self.flog(f"[dialog] {title}: {text} -> {ok if r else cancel_label}")
        return r

    def choice(self, title, text, options):
        items = [(l, v, i == 0) for i, (l, v) in enumerate(options)]
        return self._ask(self._dialog, title, text, items)

    def _dialog(self, title, text, buttons):
        d = Dialog(self, title)
        d.text(text)
        d.buttons(buttons)
        return d.show()

    def pick_file(self, title, text):
        if not self._ask(self._dialog, title, text, [("Cancel", False, False), ("Choose file…", True, True)]):
            return None
        return self._ask(lambda: filedialog.askopenfilename(title=title, filetypes=[("IPSW", "*.ipsw"), ("All", "*")]) or None)

    def dfu_wizard(self):
        while True:
            r = self._ask(lambda: DfuWizard(self).show())
            if r == "ok":
                return
            if r == "cancel":
                raise core.Cancelled()

    def ask_password(self):
        return self._ask(self._password_dialog)

    def ask_sudo_password(self, prompt_text=""):
        return self._ask(self._sudo_password_dialog, prompt_text)

    def _sudo_password_dialog(self, prompt_text=""):
        d = Dialog(self, "Administrator password required", 460)
        d.text("Legacy iOS Kit needs your Linux user password (sudo) to start its bundled usbmuxd for the SSH ramdisk.\n\n"
               "Your password is sent directly to sudo and is never saved or logged.")
        v = tk.StringVar()
        ent = ttk.Entry(d.body, textvariable=v, show="•", font=_font(12))
        ent.pack(fill="x", pady=(6, 4))
        ent.focus_set()

        def ok(_e=None):
            d.result = v.get()
            d.destroy()

        ent.bind("<Return>", ok)
        row = tk.Frame(d.body, bg=CARD)
        row.pack(fill="x", pady=(14, 0))
        ttk.Button(row, text="Continue", style="Accent.TButton", command=ok).pack(side="right")
        ttk.Button(row, text="Cancel", style="Quiet.TButton", command=lambda: (setattr(d, "result", None), d.destroy())).pack(side="right", padx=(0, 10))
        d.wait_window()
        return d.result

    def _password_dialog(self):
        d = Dialog(self, "Protect your phone's SSH", 500)
        d.text("SSH lets a computer log in to your phone over USB or Wi-Fi. Skeuse ships with it on and a well-known password, "
               "so please pick your own.\n\nNot sure what SSH is? You don't need it. Choose “Turn SSH off”.")
        v1, v2 = tk.StringVar(), tk.StringVar()
        err = tk.Label(d.body, text="", font=_font(11), bg=CARD, fg=WARN, anchor="w")
        for lab, var in (("New password", v1), ("Type it again", v2)):
            tk.Label(d.body, text=lab, font=_font(11), bg=CARD, fg=MUTED, anchor="w").pack(fill="x", pady=(12, 2))
            tk.Entry(d.body, textvariable=var, show="•", font=_font(13), relief="solid", bd=1).pack(fill="x", ipady=5)
        err.pack(fill="x", pady=(6, 0))

        def ok():
            a, b = v1.get(), v2.get()
            if len(a) < 6 or " " in a:
                err.config(text="Use at least 6 characters, with no spaces.")
            elif a != b:
                err.config(text="The two passwords don't match.")
            else:
                d.done(a)
        row = tk.Frame(d.body, bg=CARD)
        row.pack(fill="x", pady=(14, 0))
        ttk.Button(row, text="Set password", style="Accent.TButton", command=ok).pack(side="right")
        ttk.Button(row, text="Turn SSH off", style="Quiet.TButton", command=lambda: d.done(None)).pack(side="right", padx=8)
        return d.show()

    def finished(self):
        def f():
            self.title_lbl.config(text="Skeuse is installed")
            self.sub_lbl.config(text="Finish the setup screens on the phone and enjoy iOS " + ("7 (experimental: it may sit on the activation screen)" if self.state.get("ios") == "7" else "6") + ".\n\n"
                                     "Skeuse boots through your computer. After the phone is powered off or restarted, open this "
                                     "app and choose “Boot my phone”.")
            self.step_lbl.config(text="DONE")
            self.bar.stop()
            self.bar.config(mode="determinate", value=100)
            self.bar_lbl.config(text="")
            self.btn_stop.pack_forget()
            ttk.Button(self.action, text="Close", style="Accent.TButton", command=self.destroy).pack(side="left")
        self._post(f)

    def finished_update(self, version, booted=True):
        def f():
            self.skeuse_update_info = None
            if getattr(self, "ver_lbl", None):
                self.ver_lbl.config(text=f"Skeuse Manager {updater.VERSION}  ·  Phone: Skeuse {version}")
            self.title_lbl.config(text=f"Skeuse updated to {version}")
            msg = ("Your phone is starting up with the updated Skeuse system. Your apps, data, and settings were kept."
                   if booted else
                   "Skeuse has been updated on the phone without erasing your data. Now boot it from the computer that holds your boot files.")
            self.sub_lbl.config(text=msg)
            self.step_lbl.config(text="DONE")
            self.bar.stop()
            self.bar.config(mode="determinate", value=100)
            self.bar_lbl.config(text="")
            self.btn_stop.pack_forget()
            self.btn_done = ttk.Button(self.action, text="Back", style="Accent.TButton",
                                       command=lambda: (self.card.pack_forget(), self._welcome()))
            self.btn_done.pack(side="left")
        self._post(f)

    def finished_check(self):
        def f():
            self.bar.stop()
            self.btn_stop.pack_forget()
            self.card.pack_forget()
            self._welcome()
        self._post(f)

    def finished_debug(self, report_path):
        def f():
            self.bar.stop()
            self.btn_stop.pack_forget()
            self.card.pack_forget()
            open_dir = self._dialog(
                "Debug report saved",
                f"Saved all host and phone diagnostics to one file:\n\n{report_path}\n\n"
                "Attach this file to your GitHub issue so we can inspect it.",
                [("Done", False, False), ("Open folder", True, True)],
            )
            if open_dir:
                self._open(os.path.dirname(report_path))
            self._welcome()
            self._show_picker()
        self._post(f)

    def stopped(self):
        def f():
            self.bar.stop()
            self.btn_stop.pack_forget()
            self.btn_main.config(text="Resume")
            self.btn_main.pack(side="left")
            self.start_at = int(self.state.get("step", 0) or 0)
            self.sub_lbl.config(text="Stopped. Your progress is saved; Resume picks up at the current step.")
            self.btn_stop.config(state="normal", text="Stop")
        self._post(f)

    def fatal(self, msg):
        self._post(lambda: (self.title_lbl.config(text="Something unexpected happened"),
                            self.sub_lbl.config(text=msg + "\n\nThe details panel has the log.")))
        self.stopped()
