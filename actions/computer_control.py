#computer_control.py
import io
import json
import platform
import re
import string
import subprocess
import sys

if platform.system() == "Windows":
    _WIN_HIDE: dict = {"creationflags": subprocess.CREATE_NO_WINDOW}
else:
    _WIN_HIDE: dict = {}
import time
import random
from pathlib import Path

from core import appidentity, outcome
from core.lazyimport import LazyModule, installed

# pyautogui and pyperclip are imported on first USE, not at launch — see
# core/lazyimport.py for why and for what stays the same. The flags still mean
# "is it installed?" and still answer without importing anything.
_PYAUTOGUI = installed("pyautogui")
_PYPERCLIP = installed("pyperclip")


def _configure_pyautogui(module) -> None:
    """Settings that used to sit beside the import, run once when it happens."""
    module.FAILSAFE = True
    module.PAUSE    = 0.05


pyautogui = LazyModule("pyautogui", _configure_pyautogui)
pyperclip = LazyModule("pyperclip")

def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


_BASE         = _base_dir()
_CONFIG_PATH  = _BASE / "config" / "api_keys.json"
_MEMORY_PATH  = _BASE / "memory" / "long_term.json"

def _load_config() -> dict:
    try:
        return json.loads(_CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}

def _platform_os() -> str:
    return {"Windows": "windows", "Darwin": "mac", "Linux": "linux"}.get(
        platform.system(), "linux"
    )

def _get_os() -> str:
    return _load_config().get("os_system", _platform_os()).lower()


def _get_api_key() -> str:
    return _load_config().get("gemini_api_key", "")

_SAFE_SCREENSHOT_ROOTS = (
    Path.home(),
)

def _safe_screenshot_path(requested: str | None) -> Path:
    fallback = Path.home() / "Desktop" / "jarvis_screenshot.png"
    if not requested:
        return fallback
    try:
        p = Path(requested).expanduser().resolve()
        for root in _SAFE_SCREENSHOT_ROOTS:
            if p.is_relative_to(root.resolve()):
                p.parent.mkdir(parents=True, exist_ok=True)
                return p
    except Exception:
        pass
    return fallback

def _require_pyautogui():
    """Refuse early, with the sentence that says what to install.

    The import itself is the module `__getattr__`'s job; this stays exactly
    what it was — the check that turns a missing optional dependency into an
    instruction rather than a traceback.
    """
    if not _PYAUTOGUI:
        raise RuntimeError("PyAutoGUI not installed. Run: pip install pyautogui")


def _require_pyperclip() -> bool:
    """Is the clipboard usable? Returns a bool rather than raising, because
    every caller already has a hotkey fallback written for the case where it
    is not — turning that into an exception would break the path built to
    survive it."""
    return _PYPERCLIP

_FIRST_NAMES = [
    "Alex", "Jordan", "Taylor", "Morgan", "Casey", "Riley", "Drew", "Quinn",
    "Avery", "Blake", "Cameron", "Dakota", "Emerson", "Finley", "Harper",
]
_LAST_NAMES = [
    "Smith", "Johnson", "Williams", "Brown", "Jones", "Garcia", "Miller",
    "Davis", "Wilson", "Moore", "Taylor", "Anderson", "Thomas", "Jackson",
]
_DOMAINS = ["gmail.com", "yahoo.com", "outlook.com", "proton.me", "mail.com"]


def _random_data(data_type: str) -> str:
    dt = data_type.lower().strip()

    if dt == "first_name":
        return random.choice(_FIRST_NAMES)

    if dt == "last_name":
        return random.choice(_LAST_NAMES)

    if dt == "name":
        return f"{random.choice(_FIRST_NAMES)} {random.choice(_LAST_NAMES)}"

    if dt == "email":
        first = random.choice(_FIRST_NAMES).lower()
        last  = random.choice(_LAST_NAMES).lower()
        num   = random.randint(10, 999)
        return f"{first}.{last}{num}@{random.choice(_DOMAINS)}"

    if dt == "username":
        return f"{random.choice(_FIRST_NAMES).lower()}{random.randint(100, 9999)}"

    if dt == "password":
        chars = string.ascii_letters + string.digits + "!@#$%"
        raw   = (
            random.choice(string.ascii_uppercase)
            + random.choice(string.digits)
            + random.choice("!@#$%")
            + "".join(random.choices(chars, k=9))
        )
        return "".join(random.sample(raw, len(raw)))

    if dt == "phone":
        return f"+1{random.randint(200,999)}{random.randint(1_000_000, 9_999_999)}"

    if dt == "birthday":
        y = random.randint(1980, 2000)
        m = random.randint(1, 12)
        d = random.randint(1, 28)
        return f"{m:02d}/{d:02d}/{y}"

    if dt == "address":
        num    = random.randint(100, 9999)
        street = random.choice(["Main St", "Oak Ave", "Park Blvd", "Elm St", "Cedar Ln"])
        return f"{num} {street}"

    if dt == "zip_code":
        return str(random.randint(10000, 99999))

    if dt == "city":
        return random.choice(["New York", "Los Angeles", "Chicago", "Houston", "Phoenix"])

    return f"random_{data_type}_{random.randint(1000, 9999)}"

def _user_profile() -> dict:
    """Read identity fields from long-term memory."""
    try:
        if _MEMORY_PATH.exists():
            data     = json.loads(_MEMORY_PATH.read_text(encoding="utf-8"))
            identity = data.get("identity", {})
            return {k: v.get("value", "") for k, v in identity.items()}
    except Exception:
        pass
    return {}

def _front_app_name() -> str:
    """The process name of the window that has the keyboard, e.g. 'brave'."""
    try:
        from core import screenview
        wins = screenview.front_windows(1)
        if wins:
            return (wins[0][1] or "").rsplit("\\", 1)[-1].removesuffix(".exe")
    except Exception:
        pass
    return ""


_TARGET = {"hwnd": 0, "t": 0.0}      # the window the current task is working in
_TARGET_TTL = 180.0                    # seconds a remembered window stays the target


def forget_target() -> None:
    """Another app was opened or switched to - stop steering keys to the old one."""
    _TARGET["hwnd"], _TARGET["t"] = 0, 0.0


def _fg_hwnd() -> int:
    try:
        import ctypes
        return int(ctypes.windll.user32.GetForegroundWindow() or 0)
    except Exception:
        return 0


def _remember_target() -> None:
    """Remember the window in front as the one this task works in - unless it
    is the assistant's own."""
    try:
        from core import screenact
        if screenact._self_has_keyboard():
            return
        h = _fg_hwnd()
        if h:
            _TARGET["hwnd"], _TARGET["t"] = h, time.monotonic()
    except Exception:
        pass


def _bring_forward(hwnd: int) -> bool:
    """Put a window in front (restoring it if minimised). Windows only."""
    try:
        import ctypes
        if not ctypes.windll.user32.IsWindow(hwnd):
            return False
        from core import appidentity
        # Through the foreground lock (AttachThreadInput, then an Alt tap):
        # a plain SetForegroundWindow from a background process is refused.
        for _ in range(2):
            appidentity.raise_hwnd(hwnd)
            time.sleep(0.3)
            if _fg_hwnd() == hwnd:
                return True
        return False
    except Exception:
        return False


def _focus_target() -> None:
    """Keystrokes go to the window in front. Make that the window this task
    is working in: the one Jarvis last clicked into (WhatsApp, the browser),
    if that was recent - otherwise, if the assistant's own window has the
    keyboard, the app the user was using. Never types into the HUD.

    Measured before this existed: after clicking into WhatsApp Web, Jarvis
    stepped aside to "the window behind it" - which was another app - and
    typed the message and pressed Enter there."""
    try:
        from core import screenact
        h = _TARGET["hwnd"]
        if h and time.monotonic() - _TARGET["t"] < _TARGET_TTL and _fg_hwnd() != h:
            if _bring_forward(h):
                return
        if screenact._self_has_keyboard():
            screenact.step_aside()
            time.sleep(0.45)
    except Exception as e:
        print(f"[ComputerControl] focus: {e}")


def _type(text: str, clear_first: bool = False, description: str = "") -> str:
    """Type into the focused field (or into `description`, clicked first) in
    ANY language: characters are sent as Unicode, not as US-keyboard keys -
    the old pyautogui.typewrite silently dropped Telugu, Hindi, emoji and
    accented letters, and typed wrong symbols on non-US layouts."""
    from core import screenact, outcome
    text = str(text or "")
    if not text:
        return outcome.failed("type", "no text was given to type")
    if description:
        ok, _how = _locate_and_click(description)
        if not ok:
            return outcome.failed("type", f"could not find '{description}' on screen",
                                  target=description)
        time.sleep(0.2)
    else:
        _focus_target()
    if clear_first:
        screenact.press("ctrl+a")
        screenact.press("delete")
    act = screenact.type_text(text)
    app = _front_app_name()
    shown = text if len(text) <= 60 else text[:60] + "..."
    if not act.ok:
        return outcome.failed("type", act.error or "the text could not be typed", app=app)
    # Read the field back where that is safe (single-line, short text) - the
    # keyboard saying "sent" is not the field saying "got it".
    if len(text) <= 200 and "\n" not in text:
        try:
            got = screenact.field_text()
            if got is not None:
                if screenact.text_landed(text, got):
                    return outcome.done("type", typed=shown, app=app, verified=True)
                return outcome.unverified("type", "the keystrokes were sent but the "
                                          "field does not show the text - the wrong "
                                          "box may have had the cursor", app=app)
        except Exception:
            pass
    return outcome.done("type", typed=shown, app=app, delivered=True)


def _smart_type(text: str, clear_first: bool = False, description: str = "") -> str:
    return _type(text, clear_first=clear_first, description=description)


def _click(x=None, y=None, button: str = "left", clicks: int = 1) -> str:
    _require_pyautogui()
    if x is not None and y is not None:
        pyautogui.click(x, y, button=button, clicks=clicks)
        return f"{'Double-c' if clicks == 2 else 'C'}licked ({x}, {y}) [{button}]"
    pyautogui.click(button=button, clicks=clicks)
    return f"Clicked at current position [{button}]"


def _keys(keys: str, presses: int = 1) -> str:
    """A key or chord ("enter", "ctrl+t", "alt+tab") to the app the user is
    using - never to the assistant's own window."""
    from core import screenact, outcome
    _focus_target()
    act = screenact.press(keys, presses=presses)
    app = _front_app_name()
    if not act.ok:
        return outcome.failed("press", act.error or "the key could not be pressed",
                              keys=keys, app=app)
    return outcome.done("press", keys=act.target or keys, app=app)


def _hotkey(*keys) -> str:
    return _keys("+".join(k for k in keys if k))


def _press(key: str, presses: int = 1) -> str:
    return _keys(key, presses)


def _scroll(direction: str = "down", amount: int = 3) -> str:
    _require_pyautogui()
    vertical   = direction in ("up", "down")
    amount     = max(1, min(60, abs(int(amount))))
    # `amount` is wheel notches. pyautogui counts 1/120 of a notch on Windows and
    # whole notches elsewhere, so "scroll 3" moved the page by nothing on Windows.
    units      = amount * 120 if sys.platform == "win32" else amount
    clicks     = units if direction in ("up", "right") else -units
    pyautogui.scroll(clicks) if vertical else pyautogui.hscroll(clicks)
    return f"Scrolled {direction} ×{amount}"


def _move(x: int, y: int, duration: float = 0.3) -> str:
    _require_pyautogui()
    pyautogui.moveTo(x, y, duration=duration)
    return f"Mouse → ({x}, {y})"


def _drag(x1: int, y1: int, x2: int, y2: int, duration: float = 0.5) -> str:
    _require_pyautogui()
    pyautogui.moveTo(x1, y1, duration=0.2)
    pyautogui.dragTo(x2, y2, duration=duration, button="left")
    return f"Dragged ({x1},{y1}) → ({x2},{y2})"


def _screen_read(description: str) -> str:
    """The exact text of what `description` names on screen (a link, a
    message, a code), read by the vision model. '' when it cannot be read."""
    try:
        from google.genai import types as gtypes
        from core import gemini
        _require_pyautogui()
        img = pyautogui.screenshot()
        img.thumbnail((1600, 1600))
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="JPEG", quality=85)
        prompt = (f"On this screenshot, find: {description}. Reply with ONLY its exact "
                  "text, character for character (a full link if it is a link), with no "
                  "quotes and nothing else. If it is not visible, reply: NOT_FOUND")
        r = gemini.call([gtypes.Part.from_bytes(data=buf.getvalue(), mime_type="image/jpeg"),
                         prompt], tier=gemini.SMART, timeout_ms=30_000)
        txt = ((r.text if r else "") or "").strip().strip('"').strip()
        return "" if not txt or "NOT_FOUND" in txt.upper() else txt
    except Exception as e:
        print(f"[ComputerControl] screen_read failed: {e}")
        return ""


def _clipboard_get(text: str = "", description: str = "") -> str:
    """COPY.
    - `text`: put exactly that on the clipboard.
    - `description` ("the last link in the chat"): read that thing's text -
      from the app's control list when it is there, otherwise from the
      screen - and put it on the clipboard.
    - neither: copy what is selected (Ctrl+C).
    Never reports an empty copy as done, and never leaves the user's
    clipboard emptied: measured, "copy the last link" pressed Ctrl+C with
    nothing selected, wiped what the user had copied, and said "done"."""
    from core import outcome
    if not _require_pyperclip():
        return outcome.failed("copy", "the clipboard is not available (pip install pyperclip)")
    if not text and description:
        _focus_target()
        el = _fast_element(description)
        if el is not None:
            text = (el.value or "").strip() or (el.name or "").strip()
        if not text:
            text = _screen_read(description)
        if not text:
            return outcome.failed("copy", f"could not read '{description}' on screen - "
                                  "call screen_process to look, then copy with 'text'")
    if text:
        pyperclip.copy(text)
        time.sleep(0.1)
        ok = pyperclip.paste() == text
        shown = text if len(text) <= 80 else text[:80] + "..."
        return (outcome.done("copy", copied=shown, verified=True) if ok
                else outcome.failed("copy", "the clipboard did not take the text"))
    before = pyperclip.paste()
    marker = "⁣" + str(time.monotonic_ns())
    pyperclip.copy(marker)
    _keys("ctrl+c")
    time.sleep(0.3)
    got = pyperclip.paste()
    if got == marker or not (got or "").strip():
        pyperclip.copy(before)                     # give the user's clipboard back
        return outcome.failed("copy", "nothing was selected to copy - say WHAT to copy "
                              "('description', e.g. 'the last link in the chat') or give 'text'")
    shown = got if len(got) <= 80 else got[:80] + "..."
    return outcome.done("copy", copied=shown, verified=True)


def _clipboard_paste(text: str = "", description: str = "") -> str:
    """PASTE into the app in front - or into `description`, clicked first.
    With `text`, that text is put on the clipboard first."""
    from core import outcome
    if text and _require_pyperclip():
        pyperclip.copy(text)
        time.sleep(0.1)
    if _require_pyperclip() and not (pyperclip.paste() or "").strip():
        return outcome.failed("paste", "the clipboard is empty - nothing to paste. "
                              "Copy something first (copy with 'description' or 'text')")
    if description:
        ok, _how = _locate_and_click(description)
        if not ok:
            return outcome.failed("paste", f"could not find '{description}' on screen")
        time.sleep(0.2)
    res = _keys("command+v" if _get_os() == "mac" else "ctrl+v")
    if not res.startswith("status=done"):
        return res
    want = text or (pyperclip.paste() if _require_pyperclip() else "")
    try:
        from core import screenact
        if want and len(want) <= 300 and "\n" not in want:
            got = screenact.field_text()
            if got is not None:
                if screenact.text_landed(want, got):
                    return outcome.done("paste", pasted=want[:80], app=_front_app_name(), verified=True)
                return outcome.unverified("paste", "Ctrl+V was pressed but the field does not "
                                          "show the text - the cursor may be in the wrong box",
                                          app=_front_app_name())
    except Exception:
        pass
    return outcome.done("paste", pasted=(want or "clipboard")[:80], app=_front_app_name())


def _screenshot(save_path: str | None = None) -> str:
    _require_pyautogui()
    path = _safe_screenshot_path(save_path)
    img  = pyautogui.screenshot()
    img.save(str(path))
    return f"Screenshot saved: {path}"


def _clear_field() -> str:
    _require_pyautogui()
    select_key = "command" if _get_os() == "mac" else "ctrl"
    pyautogui.hotkey(select_key, "a")
    time.sleep(0.1)
    pyautogui.press("delete")
    return "Field cleared"

def _focus_window(title: str) -> str:
    os_name = _get_os()

    if os_name == "windows":
        try:
            script = f'(New-Object -ComObject WScript.Shell).AppActivate("{title}")'
            subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True, timeout=5, **_WIN_HIDE,
            )
            time.sleep(0.3)
            return f"Focused window: {title}"
        except Exception as e:
            return f"focus_window (Windows) failed: {e}"

    if os_name == "mac":
        script = (
            f'tell application "System Events" to '
            f'set frontmost of (first process whose name contains "{title}") to true'
        )
        try:
            subprocess.run(
                ["osascript", "-e", script],
                capture_output=True, timeout=5,
            )
            time.sleep(0.3)
            return f"Focused window: {title}"
        except Exception as e:
            return f"focus_window (macOS) failed: {e}"

    if os_name == "linux":
        try:
            result = subprocess.run(
                ["wmctrl", "-a", title],
                capture_output=True, timeout=5,
            )
            if result.returncode == 0:
                time.sleep(0.3)
                return f"Focused window: {title}"
        except FileNotFoundError:
            pass
        try:
            result = subprocess.run(
                ["xdotool", "search", "--name", title, "windowactivate"],
                capture_output=True, timeout=5,
            )
            time.sleep(0.3)
            return f"Focused window: {title}"
        except FileNotFoundError:
            return "focus_window (Linux) requires wmctrl or xdotool"
        except Exception as e:
            return f"focus_window (Linux) failed: {e}"

    return f"focus_window: unknown OS '{os_name}'"

def _close_app(app_name: str, confirmed_index: int | None = None) -> str:
    """Close the application the user named — that one, and never this one.

    THE BUG THIS REPLACES
        `computer_settings.close_app` was two lines:

            if _OS == "Darwin": pyautogui.hotkey("command", "q")
            else:               pyautogui.hotkey("alt", "f4")

        No target. It sent Alt+F4 to whatever window had focus, and while
        somebody is talking to the assistant the window with focus is very
        often the assistant — which is why people reported that asking it to
        close an app closed JARVIS itself. It also returned nothing at all, so
        the model announced a success it had no information about.

        The keystroke is not fixable by aiming it better. "The focused window"
        is the wrong idea: the user named an application, so the application is
        what should be found and asked to close.

    HOW THIS ONE BEHAVES
        * The name is matched against what is actually RUNNING — no list of
          applications, so anything on any machine in any country works.
        * The assistant's own process tree is never a candidate. When the only
          thing matching is the assistant, that is said out loud rather than
          obeyed.
        * Two equally good matches is a question, not a coin toss. Closing the
          wrong window loses somebody's unsaved work.
        * It asks politely — WM_CLOSE on Windows, SIGTERM elsewhere — so an
          application with unsaved changes gets to say so, and it NEVER
          escalates to a kill.
        * It then checks whether the process is gone, and answers `done` only
          if it is.
    """
    app_name = (app_name or "").strip()
    if not app_name:
        return outcome.failed("close_app", "no application name was given")

    if not appidentity._PSUTIL:
        return outcome.failed(
            "close_app",
            "psutil is not installed, so running applications cannot be found "
            "- run: pip install psutil",
            app=app_name,
        )

    matches = appidentity.running(app_name)

    if not matches:
        # Nothing, or nothing that is not us. Telling those two apart matters:
        # "it is not running" and "the only thing by that name is me" need
        # completely different sentences.
        including_self = appidentity.running(app_name, include_self=True)
        if any(m.is_self for m in including_self):
            return outcome.failed(
                "close_app",
                "the only thing matching that name is the assistant itself, "
                "and it will not close itself - if the user really wants the "
                "assistant closed they should close its window themselves",
                app=app_name,
            )
        return outcome.failed(
            "close_app",
            "no running application matches that name - it may already be "
            "closed, or be running under a different name",
            app=app_name,
        )

    # Group by process NAME, because twenty `opera.exe` are one application
    # with nineteen helpers, not twenty applications — and closing "Opera"
    # means all of them. `matches` is already best-first, so insertion order
    # here ranks the groups.
    by_name: dict[str, list] = {}
    for match in matches:
        by_name.setdefault(match.label, []).append(match)

    ranked = list(by_name.items())          # [(name, [matches...]), ...]
    target_name, group = ranked[0]

    # Two DIFFERENT applications that answer equally well is a question, not a
    # coin toss. Only when they tie: "discord" beating "discordcanary" on an
    # exact match is a clear winner and interrupting the user to confirm it
    # would be the assistant refusing to do an unambiguous thing.
    if len(ranked) > 1 and not confirmed_index:
        best_score = group[0].score
        tied = [name for name, ms in ranked if ms[0].score == best_score]
        if len(tied) > 1:
            return outcome.ask(
                "close_app",
                f"more than one application matches '{app_name}' equally well: "
                f"{', '.join(tied[:4])} - which one should be closed?",
                app=app_name, candidates=len(tied),
            )
        print(f"[ComputerControl] close_app: '{app_name}' -> {target_name} "
              f"(also matched: {', '.join(n for n, _ in ranked[1:5])})")

    closed, still_open, reason = 0, 0, ""
    for match in group:
        gone, detail = appidentity.request_close(match)
        if gone:
            closed += 1
        else:
            still_open += 1
            reason = reason or detail

    if closed and not still_open:
        return outcome.done(
            "close_app", app=app_name, closed=target_name,
            processes=closed, verified=True,
        )

    if still_open:
        # Browsers, Teams, Discord... keep helper processes alive after their
        # windows close (startup boost, updaters). What the user means by
        # "closed" is: no window of it left on screen. Check exactly that.
        if not _app_has_visible_window(target_name):
            return outcome.done(
                "close_app", app=app_name, closed=target_name,
                processes=closed, verified=True,
                note="all its windows are closed; only background helpers remain",
            )

    if closed and still_open:
        # Partly gone. Common and benign for multi-process applications: the
        # window is shut and a background helper is taking its time. Said as
        # `unverified` because that is exactly what it is.
        return outcome.unverified(
            "close_app",
            f"{closed} of {closed + still_open} processes closed; the rest are "
            f"still running - {reason}",
            app=app_name, closed=target_name,
        )

    return outcome.failed(
        "close_app", reason or "the application did not close",
        app=app_name, matched=target_name,
    )


def _app_has_visible_window(process_name: str, wait: float = 3.0) -> bool:
    """True while any ordinary on-screen window belongs to a process with this
    name. Waits up to `wait` seconds for windows that are still closing."""
    import time as _t
    want = (process_name or "").lower().removesuffix(".exe")
    if not want:
        return True
    deadline = _t.monotonic() + wait
    while True:
        try:
            from core import screenview
            wins = screenview.front_windows(60)
        except Exception:
            return True          # cannot tell -> do not claim it closed
        if not any((exe or "").lower().rsplit("\\", 1)[-1].removesuffix(".exe") == want
                   for _pid, exe, _title in wins):
            return False
        if _t.monotonic() >= deadline:
            return True
        _t.sleep(0.5)


_GENERIC = {
    "the", "a", "an", "chat", "chats", "named", "called", "titled", "with", "button",
    "link", "tab", "icon", "item", "in", "on", "of", "at", "to", "for", "list",
    "whatsapp", "browser", "page", "window", "screen", "conversation", "contact",
    "profile", "group", "option", "menu", "entry", "click", "open", "left",
    "right", "top", "bottom", "panel", "sidebar", "app", "application",
    "folder", "file", "files", "document", "video", "song", "photo", "image",
    "picture", "post", "result", "first", "row", "card", "thread", "label",
}
# Controls named after an ACTION on something ("More options for X", "Delete
# X", "Mute X") are never clicked when the user only named X.
_ACTION_WORDS = {
    "more", "options", "actions", "menu", "close", "delete", "remove", "block",
    "mute", "unmute", "archive", "pin", "unpin", "report", "exit", "leave",
    "mark", "call", "video", "voice", "clear", "hide", "dismiss", "unfollow",
    "follow", "like", "share", "forward", "reply", "react", "star", "edit",
}
# What people say -> what the control is called in the app's own labels.
_SYNONYMS = {
    "message box": ["Type a message", "Message", "Write a message", "Send a message"],
    "message field": ["Type a message", "Message"],
    "search box": ["Search", "Search or start a new chat", "Search input textbox"],
    "search bar": ["Search", "Search or start a new chat"],
    "address bar": ["Address and search bar", "Search or enter address", "Address bar"],
    "send button": ["Send"],
}


def _fast_candidates(description: str) -> list[str]:
    d = (description or "").strip()
    out: list[str] = []
    low = d.lower()
    for phrase, names in _SYNONYMS.items():
        if phrase in low:
            out.extend(names)
    out.extend(re.findall(r"['\"“”‘’]([^'\"“”‘’]{2,})['\"“”‘’]", d))
    words = [w for w in re.split(r"\s+", d) if w and w.lower().strip(".,:;!?") not in _GENERIC]
    phrase = " ".join(words).strip(" .,:;!?\"'")
    if len(phrase) >= 2:
        out.append(phrase)
    seen, uniq = set(), []
    for c in out:
        if c.lower() not in seen:
            seen.add(c.lower()); uniq.append(c)
    return uniq


def _sounds_like(want: str, name: str) -> bool:
    """Close spelling of the START of a control's name: 'bhalu' ~ 'balu',
    'charan teja' ~ 'charanteja'. Compared without spaces and h's, which
    speech-to-text adds and drops freely."""
    import difflib
    norm = lambda s: re.sub(r"[\sh]", "", s)
    w, n = norm(want), norm(name)
    if len(w) < 3 or not n or w[0] != n[0]:      # "aura" is not "laura"
        return False
    head = n[:len(w) + 1]
    return difflib.SequenceMatcher(None, w, head).ratio() >= 0.8


_BROWSERS = ("chrome", "msedge", "brave", "opera", "firefox", "vivaldi")


def _fast_element(description: str):
    """See _fast_element_once. A browser builds its page's control list only
    after the first time something asks for it, so in a browser a miss is
    tried once more, half a second later (measured: the first chat click in
    WhatsApp Web fell back to the 6-8 s vision path, the next one took 0.9 s)."""
    el = _fast_element_once(description)
    if el is None and any(b in _front_app_name().lower() for b in _BROWSERS):
        time.sleep(0.5)
        el = _fast_element_once(description)
    return el


def _fast_element_once(description: str):
    """The control the description names, read from the app's accessibility
    tree - no screenshot, no model, a fraction of a second. None when there
    is no confident match (then the vision model is asked instead).

    Measured before: every 'click the chat named X' took 4.1-4.5 s, almost all
    of it the vision model thinking; the tree answers in ~0.3 s."""
    try:
        from core import screenview
        cands = _fast_candidates(description)
        if not cands:
            return None
        view = screenview.look(budget_s=1.0, allow_ocr=False)
        if getattr(view, "degraded", False) or not view.elements:
            return None
        sw, sh = pyautogui.size() if _PYAUTOGUI_OK() else (1920, 1080)
        desc_low = (description or "").lower()
        for key in cands:
            want = screenview.fold(key)
            if len(want) < 2:
                continue
            best, best_rank = None, 9
            found = view.find(key, limit=10)
            if not found:
                # No spelling match at all: consider every named control, for
                # the sounds-like rule below.
                found = [e for e in view.elements if (e.name or "").strip()][:400]
            for el in found:
                raw = (el.name or "").strip()
                name = screenview.fold(raw)
                if not name or not el.enabled:
                    continue
                if el.width <= 0 or el.height <= 0 or el.area > 0.4 * sw * sh:
                    continue
                # A control whose name merely MENTIONS the target is a different
                # control: "More options for Charan Teja" is a menu button, not
                # the profile (measured: the fast path clicked exactly that).
                first = raw.lower().split()[0] if raw.split() else ""
                if first in _ACTION_WORDS and first not in desc_low:
                    continue
                if name == want:
                    rank = 0
                elif name.startswith(want):
                    rank = 1
                elif want in name and len(want) / max(1, len(name)) >= 0.6:
                    rank = 2
                elif len(want) >= 4 and _sounds_like(want, name):
                    # Speech recognition spells names its own way ("Bhalu"
                    # for a chat called "Balu"); measured, that sent every
                    # click to the 6-8 s vision path.
                    rank = 3
                else:
                    continue
                if not el.interactable:
                    rank += 3
                if rank < best_rank:
                    best, best_rank = el, rank
            if best is not None:
                return best
    except Exception as e:
        print(f"[ComputerControl] fast find: {e}")
    return None


def _PYAUTOGUI_OK() -> bool:
    try:
        _require_pyautogui()
        return True
    except Exception:
        return False


def _locate_and_click(description: str) -> tuple[bool, str]:
    """Click what `description` names: fast path through the accessibility
    tree, the vision model only when that has no confident answer.
    -> (clicked, how)."""
    _focus_target()
    t0 = time.monotonic()
    el = _fast_element(description)
    if el is not None:
        try:
            from core import screenact
            act = screenact.click(el)
            if act.ok:
                time.sleep(0.2)
                _remember_target()
                return True, f"'{el.name[:60]}' from the app's control list ({time.monotonic() - t0:.1f}s)"
        except Exception as e:
            print(f"[ComputerControl] fast click: {e}")
    coords = _screen_find(description, _focused=True)
    if not coords:
        return False, ""
    time.sleep(0.15)
    _click(x=coords[0], y=coords[1])
    time.sleep(0.25)
    _remember_target()
    return True, f"at {coords} by looking at the screen ({time.monotonic() - t0:.1f}s)"


def _screen_find(description: str, _focused: bool = False) -> tuple[int, int] | None:
    api_key = _get_api_key()
    if not api_key:
        print("[ComputerControl] ⚠️ No API key for screen_find")
        return None

    try:
        from google import genai
        from google.genai import types as gtypes

        _require_pyautogui()
        # The window this task works in (or the user's app, not the HUD) must
        # be the one in the picture.
        if not _focused:
            _focus_target()
        w, h  = pyautogui.size()
        img   = pyautogui.screenshot()
        # A 1280-wide JPEG: the answer is a 0-1000 box, so resolution costs
        # nothing in accuracy, and the upload is about half the size.
        small = img.copy()
        small.thumbnail((1280, 1280))
        buf   = io.BytesIO()
        small.convert("RGB").save(buf, format="JPEG", quality=80)
        image_bytes = buf.getvalue()

        # Gemini locates things reliably as a box normalised to 0-1000
        # ([ymin, xmin, ymax, xmax]) - the format it was trained on. Asked for
        # raw pixels it guessed x=85 for an icon at x=168 on a 1920-wide screen.
        prompt = (
            f"Find the UI element described as: '{description}'. "
            f"Reply with ONLY its bounding box as [ymin, xmin, ymax, xmax] "
            f"normalized to 0-1000. If it is not visible, reply: NOT_FOUND"
        )

        from core import gemini
        response = gemini.call(
            [gtypes.Part.from_bytes(data=image_bytes, mime_type="image/jpeg"), prompt],
            tier=gemini.SMART, timeout_ms=30_000,
        )
        if response is None:
            print("[ComputerControl] ⚠️ screen_find: no answer from the model")
            return None

        text = (response.text or "").strip()
        print(f"[ComputerControl] screen_find '{description}' -> {text[:80]}")
        if "NOT_FOUND" in text.upper():
            return None

        nums = [int(n) for n in re.findall(r"\d+", text)[:4]]
        if len(nums) == 4:
            ymin, xmin, ymax, xmax = nums
            x = int((xmin + xmax) / 2 / 1000 * w)
            y = int((ymin + ymax) / 2 / 1000 * h)
            return max(0, min(w - 1, x)), max(0, min(h - 1, y))

    except Exception as e:
        print(f"[ComputerControl] ⚠️ screen_find failed: {e}")

    return None

def computer_control(
    parameters: dict,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    """
    Dispatch table for all computer control actions.

    parameters keys (all optional unless noted):
      action        : (required) one of the actions listed below
      text          : text to type or paste
      x, y          : screen coordinates
      button        : 'left' | 'right' (default: left)
      keys          : hotkey string, e.g. 'ctrl+c'
      key           : single key name, e.g. 'enter'
      direction     : 'up' | 'down' | 'left' | 'right'
      amount        : scroll amount (default: 3)
      seconds       : wait duration
      title         : window title fragment for focus_window
      description   : natural-language element description for screen_find/click
      type          : data type for random_data
      field         : memory field name for user_data
      clear_first   : bool, clear field before typing (default: true)
      path          : save path for screenshot (must be inside home dir)

    Actions:
      type          — type text at cursor
      smart_type    — clear field + type (clipboard-backed)
      click         — left click
      double_click  — double left click
      right_click   — right click
      move          — move mouse
      drag          — click-drag between two points
      hotkey        — key combination
      press         — single key
      scroll        — scroll the wheel
      copy          — read clipboard
      paste         — write + paste clipboard
      screenshot    — capture screen (safe path only)
      wait          — sleep N seconds
      clear_field   — select-all + delete
      focus_window  — bring window to foreground
      screen_find   — AI element finder (returns x,y)
      screen_click  — AI element finder + click
      random_data   — generate fake form data
      user_data     — pull real data from memory
    """
    params = parameters or {}
    action = params.get("action", "").lower().strip()

    if not action:
        return "No action specified for computer_control."

    if player:
        # Terminal, not the HUD: the activity log is for the conversation and
        # for problems, not a receipt for every keystroke. See
        # core/outcome.is_problem().
        print(f"[ComputerControl] {action}")

    print(f"[ComputerControl] ▶ {action}  {params}")

    try:

        if action in ("type", "smart_type", "type_text", "write", "enter_text"):
            return _type(
                params.get("text", ""),
                clear_first=bool(params.get("clear_first", False)),
                description=params.get("description", "") or "",
            )

        if action in ("click", "left_click"):
            return _click(params.get("x"), params.get("y"), "left", 1)

        if action == "double_click":
            return _click(params.get("x"), params.get("y"), "left", 2)

        if action == "right_click":
            return _click(params.get("x"), params.get("y"), "right", 1)

        if action == "move":
            return _move(int(params.get("x", 0)), int(params.get("y", 0)))

        if action == "drag":
            return _drag(
                int(params.get("x1", 0)), int(params.get("y1", 0)),
                int(params.get("x2", 0)), int(params.get("y2", 0)),
            )

        if action == "hotkey":
            raw  = params.get("keys", "")
            keys = [k.strip() for k in raw.split("+")] if isinstance(raw, str) else raw
            return _hotkey(*keys)

        _shortcuts = {"undo": "ctrl+z", "redo": "ctrl+y", "select_all": "ctrl+a",
                      "save": "ctrl+s", "new_tab": "ctrl+t", "close_tab": "ctrl+w",
                      "refresh": "f5", "reload": "f5", "find": "ctrl+f",
                      "zoom_in": "ctrl+plus", "zoom_out": "ctrl+minus", "back": "alt+left",
                      "forward": "alt+right", "cut": "ctrl+x"}
        if action in _shortcuts:
            return _keys(_shortcuts[action])

        if action in ("press", "key", "press_key"):
            return _press(params.get("key") or params.get("keys") or "enter",
                          int(params.get("presses", 1) or 1))

        if action == "scroll":
            return _scroll(
                direction=params.get("direction", "down"),
                amount=int(params.get("amount", 3)),
            )

        if action == "copy":
            return _clipboard_get(params.get("text", "") or "",
                                  params.get("description", "") or "")

        if action == "paste":
            return _clipboard_paste(params.get("text", "") or "",
                                    params.get("description", "") or "")

        if action == "screenshot":
            return _screenshot(params.get("path"))

        if action == "screen_find":
            coords = _screen_find(params.get("description", ""))
            return f"{coords[0]},{coords[1]}" if coords else "NOT_FOUND"

        if action == "screen_click":
            from core import outcome
            desc = params.get("description", "")
            ok, how = _locate_and_click(desc)          # typing/pasting next goes HERE
            if ok:
                return outcome.done("screen_click", clicked=desc, how=how,
                                    app=_front_app_name())
            return outcome.failed("screen_click", f"'{desc}' was not found on screen - "
                                  "call screen_process to look, then describe it better")

        if action == "wait":
            secs = float(params.get("seconds", 1.0))
            secs = min(secs, 30.0)
            time.sleep(secs)
            return f"Waited {secs}s"

        if action == "clear_field":
            return _clear_field()

        if action == "focus_window":
            return _focus_window(params.get("title", ""))

        if action in ("close_app", "close_application", "quit_app"):
            target = (params.get("app_name") or params.get("text") or "").strip()
            # "Close this window" / "close it": the app the user was looking at
            # before speaking - the front window that is not the assistant's.
            if target.lower() in ("", "this", "it", "this window", "current",
                                  "current window", "front", "active",
                                  "active window", "that", "that window",
                                  "the window", "window"):
                try:
                    from core import screenview
                    wins = screenview.front_windows(5)
                    if wins:
                        pid, exe, title = wins[0]
                        target = (exe or "").rsplit("\\", 1)[-1].removesuffix(".exe") or title
                        print(f"[ComputerControl] 'this window' -> {target} ({title})")
                except Exception as e:
                    print(f"[ComputerControl] front window lookup failed: {e}")
            return _close_app(target, confirmed_index=params.get("confirmed"))

        if action == "random_data":
            dt     = params.get("type", "name")
            result = _random_data(dt)
            print(f"[ComputerControl] 🎲 random {dt} → {result}")
            return result

        if action == "user_data":
            field   = params.get("field", "name")
            profile = _user_profile()
            value   = profile.get(field, "")
            if not value:
                value = _random_data(field)
                print(f"[ComputerControl] ⚠️ No '{field}' in memory, using random: {value}")
            return value

        return f"Unknown action: '{action}'"

    except Exception as e:
        print(f"[ComputerControl] ❌ {action}: {e}")
        return f"computer_control '{action}' failed: {e}"


# ── Tool declaration (auto-discovered by core/action_loader.py) ──────────────
TOOL = {
    "name": "computer_control",
    "description": (
        "Direct computer control: type, click, hotkeys, scroll, move mouse, "
        "screenshots, find elements on screen, and CLOSE an application. "
        "Use action='close_app' with 'app_name' whenever the user asks to "
        "close, quit or exit a program - 'close Spotify', 'quit Chrome', "
        "'Ferme Steam', 'Schließ Word', 'Discord'u kapat' - in any language. "
        "Closing a program is ALWAYS this tool, even when a plugin deals with "
        "that program (a game updater for Steam, a music plugin for Spotify): "
        "those plugins do their own jobs, they do not close the program. "
        "Name the application in 'app_name'. For 'close this window', 'close "
        "it' or 'close this' use app_name='this' - it closes the app the user "
        "was looking at, never the assistant. To close the ASSISTANT itself "
        "('close Jarvis') use hide_jarvis, not this tool. "
        "To OPEN an application use the open_app tool instead. "
        "THIS IS THE TOOL FOR ACTING ON WHAT IS ON THE USER'S REAL SCREEN: any "
        "desktop app (WhatsApp, Settings, File Explorer, Spotify, Word, games) "
        "and the user's OWN browser (Chrome, Brave, Edge...) - ALL typing, "
        "clicking and key presses on the PC go through this tool. "
        "TYPE: action='type' with 'text' (any language) types into the app in "
        "front; add 'description' (e.g. 'the message box at the bottom of "
        "WhatsApp', 'the browser address bar', 'the search box') to click that "
        "field first. KEYS: action='press' with 'key' ('enter', 'tab', 'esc', "
        "'ctrl+t' for a new tab, 'ctrl+l' for the address bar, 'ctrl+w', "
        "'alt+tab'). CLICK: action='screen_click' with 'description' = what it "
        "looks like or says on screen. Typical flows: search the web in the "
        "user's browser = open_app the browser, press 'ctrl+l', type the query, "
        "press 'enter'. WhatsApp message = open_app WhatsApp, screen_click the "
        "chat (e.g. 'the chat named Classmates'), type the message with "
        "description 'the message box', press 'enter'. "
        "COPY/PASTE: to copy something on screen use action='copy' with "
        "'description' (e.g. 'the last link in the chat', 'the OTP code') - "
        "Jarvis reads its exact text and puts it on the clipboard; or 'text' "
        "when you already know the exact text. action='copy' with neither "
        "copies the user's current selection. When the user says THEY copied "
        "something, do NOT copy again - just paste. action='paste' with 'description' (e.g. 'the "
        "message box') clicks that box and pastes; add 'text' to paste that "
        "text directly. After clicking into an app, typing, pasting and keys "
        "keep going to THAT window. If a click says not "
        "found, call screen_process to look, then try a better description. "
        "The assistant's own window is moved aside automatically. "
        "Read the status the tool returns: 'done' means it was confirmed, "
        "'unverified' means it was requested and could NOT be confirmed - say "
        "so rather than claiming success - and 'ask' means nothing was done "
        "and the question must go to the user first."
    ),
    # Used in place of `description` only when a small model is on a tool
    # budget - Gemini still gets the full text. See providers/schema.py.
    "brief": (
        "Controls the computer: type, click, hotkeys, scroll, screenshots, and close_app to close a named application (put its name in 'app_name'). Use open_app to open one."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "type | smart_type | click | double_click | right_click | hotkey | press | scroll | move | copy | paste | screenshot | wait | clear_field | focus_window | close_app | screen_find | screen_click | random_data | user_data"
            },
            "app_name": {
                "type": "STRING",
                "description": (
                    "For close_app: the application to close, named as the "
                    "user said it. Any application running on the machine "
                    "works - there is no fixed list. Never leave this empty."
                )
            },
            "confirmed": {
                "type": "BOOLEAN",
                "description": (
                    "For close_app: set true only after the tool asked which "
                    "application was meant AND the user answered. Pass their "
                    "answer in 'app_name'."
                )
            },
            "text": {
                "type": "STRING",
                "description": "Text to type or paste"
            },
            "x": {
                "type": "INTEGER",
                "description": "X coordinate"
            },
            "y": {
                "type": "INTEGER",
                "description": "Y coordinate"
            },
            "keys": {
                "type": "STRING",
                "description": "Key combination e.g. 'ctrl+c'"
            },
            "key": {
                "type": "STRING",
                "description": "Single key e.g. 'enter'"
            },
            "direction": {
                "type": "STRING",
                "description": "up | down | left | right"
            },
            "amount": {
                "type": "INTEGER",
                "description": "Scroll amount (default: 3)"
            },
            "seconds": {
                "type": "NUMBER",
                "description": "Seconds to wait"
            },
            "title": {
                "type": "STRING",
                "description": "Window title for focus_window"
            },
            "description": {
                "type": "STRING",
                "description": "What to click (screen_click/screen_find), or for type: the field to click before typing"
            },
            "type": {
                "type": "STRING",
                "description": "Data type for random_data"
            },
            "field": {
                "type": "STRING",
                "description": "Field for user_data: name|email|city"
            },
            "clear_first": {
                "type": "BOOLEAN",
                "description": "Clear field before typing (default: true)"
            },
            "path": {
                "type": "STRING",
                "description": "Save path for screenshot"
            }
        },
        "required": [
            "action"
        ]
    },
    "handler": computer_control,
}
