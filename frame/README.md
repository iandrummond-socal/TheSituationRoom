# frame: the room's own window

**Double-click `run.cmd`.** The first run builds its Python environment, which takes a minute; after that it opens
straight away. It needs the room running (`http://127.0.0.1:8787/`); if the room isn't up yet, the window says so
and picks it up when it starts.

- **Closing the window hides it to the tray.** Quit from the tray icon (right-click).
- **`Ctrl+Alt+R` brings it forward** from anywhere. If another app already owns that combo, the tray says "hotkey
  unavailable". Pick another with `run.cmd --hotkey Ctrl+Alt+Shift+R`.
- **It comes back where you left it,** per monitor setup. Unplug a monitor and it moves onto one that's there.
- **Windows 11 hides new tray icons behind the `^`.** To keep it on the taskbar: Settings → Personalization →
  Taskbar → Other system tray icons → The Rust Room.
- **It pops a Windows notification when the room is waiting on you:** a new ask on your Desk, or a phase passing.
  Nothing else. Asks that came in while it was closed arrive as one summary when it starts. Clicking a notification
  brings the window forward; one clicked after you've quit it does nothing.
- **Notifications show as "The Rust Room"** because the frame registers itself for your Windows user under
  `HKCU\Software\Classes\AppUserModelId\tsar.frame` (no admin, no installer). To remove it:
  `reg delete "HKCU\Software\Classes\AppUserModelId\tsar.frame" /f`.
- **Your saved workspaces don't carry over from the Chrome window.** This window keeps its own; save them once here.
- **For now it's opt-in, next to the Chrome window.** "Restore layout" still opens the Chrome one until the Phase 4
  walk passes.

Its state (window position, the page's saved workspaces, which notifications it has shown, a log) lives in
`%LOCALAPPDATA%\tsar\frame\`.

**Tests:** `frame\.venv\Scripts\python -m unittest discover -s frame/tests -t .` (geometry), and
`frame\.venv\Scripts\python frame\tests\smoke.py` (the real window, twice, with a throwaway state dir).
