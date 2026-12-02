"""
Clover Macro  (Windows)
-----------------------
Watches the study minigame, clicks Bronze / Silver / Gold clovers, then presses
"Study again" on the "Study finished" window and repeats.  Roblox error popups
with a single wide "Ok" button (e.g. "Teleport Failed", error 773) are dismissed.

Install once:   pip install mss numpy opencv-python
Run:            python clover_macro.py

Hotkeys (work even while the game is focused):
    F6  Start / Stop
    F8  Calibrate the "Study again" button (hover the button, press F8)
    F9  Save a debug screenshot (clover_debug.png) showing what the macro sees
"""
import copy
import ctypes
import json
import math
import os
import queue
import threading
import time
from ctypes import wintypes

import cv2
import mss
import numpy as np
import tkinter as tk
from tkinter import ttk

try:  # make coordinates match real screen pixels on scaled displays
    ctypes.windll.user32.SetProcessDPIAware()
except Exception:
    pass
user32 = getattr(getattr(ctypes, "windll", None), "user32", None)

CONFIG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "clover_macro_config.json")
DEBUG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "clover_debug.png")
TIERS = ["gold", "silver", "bronze"]  # click priority

DEFAULT_CFG = {
    # HSV ranges (OpenCV scale: H 0-179, S 0-255, V 0-255), measured from your screenshots
    "ranges": {
        "bronze": [[0, 170, 120], [8, 255, 255]],
        "silver": [[60, 0, 110], [110, 60, 235]],
        "gold": [[14, 150, 150], [27, 255, 255]],
    },
    "area0_factor": 0.0047,   # expected clover area = factor * window_height^2
    "min_area_scale": 0.35,   # accepted blob area range, relative to expected area
    "max_area_scale": 3.0,
    "button_frac": [0.4003, 0.5979],  # "Study again" button, as a fraction of the game window
    "button_rgb": [27, 38, 45],       # colour of the button face
    "button_tol": 14,
    "settings": {
        "gold": True, "silver": True, "bronze": True,
        "auto_again": True, "dismiss_popups": True, "full_screen": False, "topmost": True,
        "scan_ms": 30, "click_delay_ms": 40, "clicks_per_clover": 2, "again_delay_s": 1.0, "max_rounds": 0,
    },
}


# ----------------------------------------------------------------------------
# config
# ----------------------------------------------------------------------------
def load_cfg():
    cfg = copy.deepcopy(DEFAULT_CFG)
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            saved = json.load(f)
        for k, v in saved.items():
            if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                cfg[k].update(v)
            else:
                cfg[k] = v
    except Exception:
        pass
    return cfg


def save_cfg(cfg):
    try:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
    except Exception:
        pass


# ----------------------------------------------------------------------------
# windows helpers
# ----------------------------------------------------------------------------
def roblox_region():
    """Client area of the Roblox window as an mss region, or None."""
    if user32 is None:
        return None
    hwnd = user32.FindWindowW(None, "Roblox")
    if not hwnd or user32.IsIconic(hwnd):
        return None
    rect = wintypes.RECT()
    user32.GetClientRect(hwnd, ctypes.byref(rect))
    pt = wintypes.POINT(0, 0)
    user32.ClientToScreen(hwnd, ctypes.byref(pt))
    w, h = rect.right - rect.left, rect.bottom - rect.top
    if w < 200 or h < 200:
        return None
    return {"left": pt.x, "top": pt.y, "width": w, "height": h, "hwnd": hwnd}


def cursor_pos():
    pt = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


def click(x, y, delay=0.02):
    user32.SetCursorPos(int(x), int(y))
    user32.mouse_event(0x0001, 1, 0, 0, 0)    # tiny move so the game registers hover
    user32.mouse_event(0x0001, -1, 0, 0, 0)
    time.sleep(delay)
    user32.mouse_event(0x0002, 0, 0, 0, 0)    # left down
    time.sleep(0.025)
    user32.mouse_event(0x0004, 0, 0, 0, 0)    # left up


# ----------------------------------------------------------------------------
# detection (pure functions - they only need a BGR numpy frame)
# ----------------------------------------------------------------------------
def find_clovers(bgr, tier, cfg):
    """Return [(cx, cy, area), ...] of clover-shaped blobs of this tier."""
    h = bgr.shape[0]
    a0 = cfg["area0_factor"] * h * h
    min_a, max_a = a0 * cfg["min_area_scale"], a0 * cfg["max_area_scale"]
    lo, hi = cfg["ranges"][tier]
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, np.array(lo, np.uint8), np.array(hi, np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    found = []
    for c in contours:
        area = cv2.contourArea(c)
        if not (min_a <= area <= max_a):
            continue
        x, y, w, hh = cv2.boundingRect(c)
        if not (0.55 <= w / hh <= 1.8):
            continue
        hull = cv2.contourArea(cv2.convexHull(c))
        if hull <= 0 or area / hull < 0.40:
            continue
        m = cv2.moments(c)
        cx, cy = (int(m["m10"] / m["m00"]), int(m["m01"] / m["m00"])) if m["m00"] else (x + w // 2, y + hh // 2)
        found.append((cx, cy, area))
    return found


def is_study_screen(bgr):
    """The study minigame has black cinematic bars at the top of the screen."""
    h, w = bgr.shape[:2]
    strip = bgr[0:max(4, int(h * 0.04)), int(w * 0.15):int(w * 0.85)]
    return float(strip.mean()) < 10


def button_patch(bgr, frac):
    h, w = bgr.shape[:2]
    cx, cy = int(frac[0] * w), int(frac[1] * h)
    return bgr[max(0, cy - 6):cy + 7, max(0, cx - 30):cx + 31]


def dialog_visible(bgr, cfg):
    """True if the 'Study again' button face colour is found where we expect it."""
    patch = button_patch(bgr, cfg["button_frac"])
    if patch.size == 0:
        return False
    sig_bgr = np.array(cfg["button_rgb"][::-1], dtype=int)
    diff = np.abs(patch.astype(int) - sig_bgr).max(axis=2)
    return float((diff <= cfg["button_tol"]).mean()) >= 0.35


def dominant_rgb(patch_bgr):
    q = (patch_bgr // 4).reshape(-1, 3)
    vals, counts = np.unique(q, axis=0, return_counts=True)
    b, g, r = (vals[counts.argmax()] * 4 + 2).tolist()
    return [int(r), int(g), int(b)]


def find_ok_popup(bgr):
    """Find a Roblox error popup (dark grey panel, one wide white 'Ok' button).
    Returns the button centre (x, y) or None.  Two-button popups such as
    'Disconnected' (Leave / Reconnect) are deliberately ignored."""
    h, w = bgr.shape[:2]
    white = (bgr.min(axis=2) >= 248).astype(np.uint8) * 255
    contours, _ = cv2.findContours(white, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    panel = np.array([61, 59, 57], dtype=int)  # BGR of the popup panel (57, 59, 61)
    for c in contours:
        x, y, bw, bh = cv2.boundingRect(c)
        if bh < 12 or not (0.10 * w <= bw <= 0.70 * w) or not (6.5 <= bw / bh <= 14):
            continue
        if cv2.contourArea(c) < 0.75 * bw * bh:
            continue
        # the button must sit on the popup's grey panel: check left, right and above it
        strips = [bgr[y:y + bh, max(0, x - 12):max(0, x - 4)],
                  bgr[y:y + bh, x + bw + 4:x + bw + 12],
                  bgr[max(0, y - 14):max(0, y - 4), x + bw // 4:x + 3 * bw // 4]]
        ok = True
        for st in strips:
            if st.size == 0 or float((np.abs(st.astype(int) - panel).max(axis=2) <= 10).mean()) < 0.8:
                ok = False
                break
        if ok:
            return x + bw // 2, y + bh // 2
    return None


def classify(bgr, cfg):
    if dialog_visible(bgr, cfg):
        return "dialog"
    if is_study_screen(bgr):
        return "study"
    return "unknown"


def annotate(bgr, cfg):
    img = bgr.copy()
    colors = {"gold": (0, 215, 255), "silver": (255, 255, 0), "bronze": (0, 0, 255)}
    for t in TIERS:
        for cx, cy, a in find_clovers(bgr, t, cfg):
            cv2.circle(img, (cx, cy), int(math.sqrt(a)), colors[t], 3)
            cv2.putText(img, t, (cx + 50, cy), cv2.FONT_HERSHEY_SIMPLEX, 0.9, colors[t], 2)
    h, w = img.shape[:2]
    bx, by = int(cfg["button_frac"][0] * w), int(cfg["button_frac"][1] * h)
    cv2.drawMarker(img, (bx, by), (0, 255, 0), cv2.MARKER_CROSS, 30, 2)
    pop = find_ok_popup(bgr)
    if pop:
        cv2.circle(img, pop, 30, (0, 255, 0), 3)
        cv2.putText(img, "popup Ok", (pop[0] + 40, pop[1]), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 255, 0), 2)
    cv2.putText(img, "state: " + classify(bgr, cfg), (20, 40), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 255, 0), 2)
    return img


# ----------------------------------------------------------------------------
# macro thread
# ----------------------------------------------------------------------------
class Macro(threading.Thread):
    def __init__(self, app):
        super().__init__(daemon=True)
        self.app = app
        self.stop_evt = threading.Event()
        self.stats = {"state": "-", "rounds": 0, "gold": 0, "silver": 0, "bronze": 0, "popups": 0}

    def log(self, msg):
        self.app.log_q.put(msg)

    def grab(self, sct, s):
        if s["full_screen"]:
            mon = sct.monitors[1]
            region = {"left": mon["left"], "top": mon["top"], "width": mon["width"], "height": mon["height"]}
        else:
            region = roblox_region()
            if region is None:
                return None, None
            if user32 is not None and not self.app.focus_done:
                user32.SetForegroundWindow(region["hwnd"])
                self.app.focus_done = True
        mon = {k: region[k] for k in ("left", "top", "width", "height")}
        frame = np.ascontiguousarray(np.array(sct.grab(mon))[:, :, :3])
        return frame, mon

    def run(self):
        sct = mss.mss()
        cfg = self.app.cfg
        recent = []                       # (x, y, t) of recent clicks
        dialog_since = None
        counted = False                   # round already counted for this dialog
        again_tries, last_again = 0, 0.0
        unknown_since = None
        last_popup_check, popup_times = 0.0, []
        self.log("Macro started.")
        while not self.stop_evt.is_set():
            s = dict(self.app.live)
            frame, mon = self.grab(sct, s)
            if frame is None:
                self.stats["state"] = "game window not found"
                time.sleep(0.5)
                continue
            now = time.time()
            if s["dismiss_popups"] and now - last_popup_check > 0.4:
                last_popup_check = now
                pop = find_ok_popup(frame)
                if pop:
                    click(mon["left"] + pop[0], mon["top"] + pop[1])
                    self.stats["popups"] += 1
                    popup_times = [t for t in popup_times if now - t < 60] + [now]
                    self.log("Dismissed a Roblox popup (clicked Ok).")
                    if len(popup_times) >= 5:
                        self.log("Roblox keeps showing popups (5 in a minute) - stopping.")
                        break
                    time.sleep(0.6)
                    continue
            state = classify(frame, cfg)
            self.stats["state"] = state

            if state == "study":
                dialog_since, counted, again_tries, unknown_since = None, False, 0, None
                h = frame.shape[0]
                recent = [r for r in recent if now - r[2] < 0.6]
                for tier in TIERS:
                    if not s[tier]:
                        continue
                    for cx, cy, _a in find_clovers(frame, tier, cfg):
                        if any(abs(cx - rx) + abs(cy - ry) < 0.05 * h for rx, ry, _t in recent):
                            continue
                        for n in range(max(1, int(s["clicks_per_clover"]))):
                            click(mon["left"] + cx - 5 * n, mon["top"] + cy)
                        recent.append((cx, cy, time.time()))
                        self.stats[tier] += 1
                        time.sleep(s["click_delay_ms"] / 1000)
                        if self.stop_evt.is_set():
                            break
                time.sleep(s["scan_ms"] / 1000)

            elif state == "dialog":
                unknown_since = None
                dialog_since = dialog_since or now
                if not counted:
                    counted = True
                    self.stats["rounds"] += 1
                    if s["max_rounds"] > 0 and self.stats["rounds"] >= s["max_rounds"]:
                        self.log("Reached max rounds - stopping.")
                        break
                if not s["auto_again"]:
                    time.sleep(0.2)
                    continue
                if now - dialog_since >= s["again_delay_s"] and now - last_again > 2.5:
                    if again_tries >= 3:
                        self.log("'Study again' isn't working (not enough gold?) - stopping.")
                        break
                    bx = mon["left"] + cfg["button_frac"][0] * mon["width"]
                    by = mon["top"] + cfg["button_frac"][1] * mon["height"]
                    click(bx, by)
                    again_tries += 1
                    last_again = time.time()
                    self.log("Clicked 'Study again'.")
                time.sleep(0.15)

            else:  # unknown
                unknown_since = unknown_since or now
                if now - unknown_since > 60:
                    self.log("Lost track (not on study screen or results window for 60s) - stopping.")
                    break
                time.sleep(0.25)
        self.stats["state"] = "stopped"
        self.log("Macro stopped.")


# ----------------------------------------------------------------------------
# UI
# ----------------------------------------------------------------------------
class App:
    def __init__(self):
        self.cfg = load_cfg()
        self.log_q = queue.Queue()
        self.macro = None
        self.focus_done = False
        self.live = {}
        self._prev = {}

        self.root = tk.Tk()
        self.root.title("Clover Macro")
        self.root.resizable(False, False)
        s = self.cfg["settings"]
        self.vars = {}
        for k in ("gold", "silver", "bronze", "auto_again", "dismiss_popups", "full_screen", "topmost"):
            self.vars[k] = tk.BooleanVar(value=s[k])
        for k in ("scan_ms", "click_delay_ms", "clicks_per_clover", "max_rounds"):
            self.vars[k] = tk.IntVar(value=s[k])
        self.vars["again_delay_s"] = tk.DoubleVar(value=s["again_delay_s"])
        for k, v in self.vars.items():
            v.trace_add("write", lambda *_a: self.sync())
        self.sync()

        pad = {"padx": 8, "pady": 3}
        f = ttk.Frame(self.root, padding=8)
        f.grid()
        ttk.Label(f, text="Click these clovers:", font=("Segoe UI", 10, "bold")).grid(row=0, column=0, columnspan=3, sticky="w", **pad)
        ttk.Checkbutton(f, text="Bronze", variable=self.vars["bronze"]).grid(row=1, column=0, sticky="w", **pad)
        ttk.Checkbutton(f, text="Silver", variable=self.vars["silver"]).grid(row=1, column=1, sticky="w", **pad)
        ttk.Checkbutton(f, text="Gold", variable=self.vars["gold"]).grid(row=1, column=2, sticky="w", **pad)

        ttk.Checkbutton(f, text="Auto press 'Study again'", variable=self.vars["auto_again"]).grid(row=2, column=0, columnspan=3, sticky="w", **pad)
        ttk.Checkbutton(f, text="Use full screen (instead of the Roblox window)", variable=self.vars["full_screen"]).grid(row=3, column=0, columnspan=3, sticky="w", **pad)
        ttk.Checkbutton(f, text="Keep this window on top", variable=self.vars["topmost"], command=self.apply_topmost).grid(row=4, column=0, columnspan=3, sticky="w", **pad)

        ttk.Checkbutton(f, text="Auto-dismiss Roblox popups (single 'Ok' button)", variable=self.vars["dismiss_popups"]).grid(row=5, column=0, columnspan=3, sticky="w", **pad)

        def spin(row, label, var, lo, hi, inc):
            ttk.Label(f, text=label).grid(row=row, column=0, columnspan=2, sticky="w", **pad)
            ttk.Spinbox(f, from_=lo, to=hi, increment=inc, textvariable=var, width=7).grid(row=row, column=2, sticky="e", **pad)
        spin(6, "Scan every (ms)", self.vars["scan_ms"], 20, 1000, 10)
        spin(7, "Delay between clovers (ms)", self.vars["click_delay_ms"], 10, 1000, 10)
        spin(8, "Clicks per clover", self.vars["clicks_per_clover"], 1, 3, 1)
        spin(9, "Wait before 'Study again' (s)", self.vars["again_delay_s"], 0, 10, 0.5)
        spin(10, "Stop after N rounds (0 = never)", self.vars["max_rounds"], 0, 9999, 1)

        self.btn = ttk.Button(f, text="Start (F6)", command=self.toggle)
        self.btn.grid(row=11, column=0, columnspan=3, sticky="ew", **pad)
        ttk.Button(f, text="Calibrate 'Study again' button (F8)", command=self.calibrate).grid(row=12, column=0, columnspan=3, sticky="ew", **pad)
        ttk.Button(f, text="Save debug screenshot (F9)", command=self.debug_shot).grid(row=13, column=0, columnspan=3, sticky="ew", **pad)

        self.status = ttk.Label(f, text="State: idle", font=("Segoe UI", 10, "bold"))
        self.status.grid(row=14, column=0, columnspan=3, sticky="w", **pad)
        self.counts = ttk.Label(f, text="Rounds: 0   Bronze: 0   Silver: 0   Gold: 0   Popups: 0")
        self.counts.grid(row=15, column=0, columnspan=3, sticky="w", **pad)
        self.logbox = tk.Text(f, width=46, height=7, state="disabled", wrap="word")
        self.logbox.grid(row=16, column=0, columnspan=3, **pad)

        self.apply_topmost()
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.log("Open the study minigame, then press F6.")
        self.root.after(40, self.poll)

    # -- helpers
    def sync(self):
        try:
            self.live = {k: v.get() for k, v in self.vars.items()}
        except tk.TclError:
            pass  # a spinbox is momentarily empty while typing

    def apply_topmost(self):
        self.root.attributes("-topmost", bool(self.vars["topmost"].get()))

    def log(self, msg):
        self.logbox.configure(state="normal")
        self.logbox.insert("end", time.strftime("%H:%M:%S  ") + msg + "\n")
        self.logbox.see("end")
        self.logbox.configure(state="disabled")

    def current_region(self):
        with mss.mss() as sct:
            if self.live.get("full_screen"):
                m = sct.monitors[1]
                return {"left": m["left"], "top": m["top"], "width": m["width"], "height": m["height"]}
        r = roblox_region()
        return None if r is None else {k: r[k] for k in ("left", "top", "width", "height")}

    # -- actions
    def toggle(self):
        if self.macro and self.macro.is_alive():
            self.macro.stop_evt.set()
            return
        self.focus_done = False
        self.sync()
        self.macro = Macro(self)
        self.macro.start()
        self.btn.configure(text="Stop (F6)")

    def calibrate(self):
        region = self.current_region()
        if region is None:
            self.log("Game window not found.")
            return
        x, y = cursor_pos()
        fx, fy = (x - region["left"]) / region["width"], (y - region["top"]) / region["height"]
        if not (0 <= fx <= 1 and 0 <= fy <= 1):
            self.log("Cursor is outside the game window - hover the button first.")
            return
        with mss.mss() as sct:
            frame = np.ascontiguousarray(np.array(sct.grab(region))[:, :, :3])
        rgb = dominant_rgb(button_patch(frame, (fx, fy)))
        self.cfg["button_frac"] = [round(fx, 4), round(fy, 4)]
        self.cfg["button_rgb"] = rgb
        save_cfg(self.cfg)
        self.log(f"Button saved at ({fx:.3f}, {fy:.3f}), colour {tuple(rgb)}.")

    def debug_shot(self):
        region = self.current_region()
        if region is None:
            self.log("Game window not found.")
            return
        with mss.mss() as sct:
            frame = np.ascontiguousarray(np.array(sct.grab(region))[:, :, :3])
        cv2.imwrite(DEBUG_FILE, annotate(frame, self.cfg))
        self.log("Saved clover_debug.png next to the script.")

    def poll(self):
        if user32 is not None:
            for vk, fn in ((0x75, self.toggle), (0x77, self.calibrate), (0x78, self.debug_shot)):
                down = bool(user32.GetAsyncKeyState(vk) & 0x8000)
                if down and not self._prev.get(vk):
                    fn()
                self._prev[vk] = down
        try:
            while True:
                self.log(self.log_q.get_nowait())
        except queue.Empty:
            pass
        if self.macro and not self.macro.is_alive():
            self.btn.configure(text="Start (F6)")
        if self.macro:
            st = self.macro.stats
            self.status.configure(text="State: " + st["state"])
            self.counts.configure(text=f"Rounds: {st['rounds']}   Bronze: {st['bronze']}   Silver: {st['silver']}   Gold: {st['gold']}   Popups: {st['popups']}")
        self.root.after(40, self.poll)

    def close(self):
        if self.macro:
            self.macro.stop_evt.set()
        self.cfg["settings"].update({k: v for k, v in self.live.items()})
        save_cfg(self.cfg)
        self.root.destroy()


if __name__ == "__main__":
    App().root.mainloop()
