# The Rust Room — alpha build notes

This is a self-contained macOS app: the shell plus its own Python and the room source.
Nothing needs to be installed first, but read the two setup notes before opening it.

## Requirements

- A Mac on macOS 12 or later: **Apple Silicon** or **Intel**. Download the build for your
  Mac (`arm64` or `intel`), or the `universal` one if you are unsure: it runs on both,
  but it is about twice the size.
- The app is **ad-hoc signed, not notarized**, so Gatekeeper will object the first time.

## Open it

1. Move `The Rust Room.app` to `/Applications` (or anywhere stable). Do this before the
   first run: first run registers login agents whose paths point inside the app, so moving
   it later breaks them.
2. Right-click the app and choose **Open**, then **Open** again in the dialog. (Or run
   `xattr -d com.apple.quarantine "The Rust Room.app"` once.)
3. The first-run form asks two things: which seat vendors to enable, and where your
   universal rules live (a folder of `.md` files, or a starter it writes for you). It
   then writes your profile and starts the room.

Your rules are the one thing it cannot invent: a chair is given them at boot, and the
first run writes none of them for you unless you choose the starter.

## What it writes

- `~/Library/Application Support/TSaR/` — your profile, machine registry, and the
  room's app files.
- `~/Library/LaunchAgents/com.tsar.switchboard.plist` — a login agent that keeps the
  switchboard running. (The push broker and client are installed separately, by
  `tools/push_broker_admin.py`, and only when you set them up.)

## Quit and uninstall

Quit from the tray menu. To remove it completely:

```sh
launchctl bootout gui/$(id -u)/com.tsar.switchboard
rm ~/Library/LaunchAgents/com.tsar.switchboard.plist
rm -rf ~/Library/Application\ Support/TSaR     # this is your profile: it deletes your setup and canon
rm -rf "/Applications/The Rust Room.app"
```

## Known limits of this alpha

- The cockpit **terminal** pane is available when the app started the room (the normal
  bundled launch); a room started from a shell refuses it.
- The push broker's Windows-only verbs (`update`, `inventory`) are ported, but the
  account/Keychain setup is a separate admin step.
- The Intel build runs under Rosetta only on Apple Silicon; it is native on Intel. The
  universal build carries both.
- No auto-update: a new build is a new app.

Report problems with: what you did, what you expected, what happened, and any text in
the window. Do not paste keys or tokens.
