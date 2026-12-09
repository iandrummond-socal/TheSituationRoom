#!/bin/sh
# The Rust Room, as a macOS app: build the shell, wrap it in a bundle with an icon, sign it ad hoc, and say where it is.
#
#     frame-rs/bundle.sh            -> dist/The Rust Room.app
#     open "dist/The Rust Room.app"
#
# No notarization: this is an app for the person's own machine, signed ad hoc so the system runs it locally. A copy
# handed to someone else still meets Gatekeeper ("unidentified developer"), which is a signing decision, not a build one.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
cd "$here"

# A shell started outside an interactive login may not have ~/.cargo/bin on PATH.
if command -v cargo >/dev/null 2>&1; then cargo=cargo; else cargo="$HOME/.cargo/bin/cargo"; fi
if [ ! -x "$cargo" ]; then
    echo "bundle: cargo not found (looked on PATH and in ~/.cargo/bin)" >&2
    exit 1
fi
"$cargo" build --release

app="$here/dist/The Rust Room.app"
rm -rf "$app"
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources"

# The icon is generated, not committed as a binary: one PNG from make-icon.py, then the iconset sips and iconutil want.
if [ ! -f "$here/dist/AppIcon.icns" ]; then
    mkdir -p "$here/dist"
    python3 "$here/make-icon.py" "$here/dist/AppIcon-1024.png"
    iconset="$here/dist/AppIcon.iconset"
    rm -rf "$iconset"
    mkdir -p "$iconset"
    for size in 16 32 128 256 512; do
        sips -z $size $size "$here/dist/AppIcon-1024.png" --out "$iconset/icon_${size}x${size}.png" >/dev/null
        double=$((size * 2))
        sips -z $double $double "$here/dist/AppIcon-1024.png" --out "$iconset/icon_${size}x${size}@2x.png" >/dev/null
    done
    iconutil -c icns "$iconset" -o "$here/dist/AppIcon.icns"
    rm -rf "$iconset"
fi
cp "$here/dist/AppIcon.icns" "$app/Contents/Resources/AppIcon.icns"

cp "$here/target/release/frame-rs" "$app/Contents/MacOS/frame-rs"

# A bundled app is started from Finder, where there is no working directory and no flags: the launcher supplies both.
cat > "$app/Contents/MacOS/launch" <<'LAUNCH'
#!/bin/sh
exec "$(dirname "$0")/frame-rs" --spawn "$@"
LAUNCH
chmod +x "$app/Contents/MacOS/launch"

cat > "$app/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleName</key><string>The Rust Room</string>
    <key>CFBundleDisplayName</key><string>The Rust Room</string>
    <key>CFBundleIdentifier</key><string>room.tsar.frame</string>
    <key>CFBundleExecutable</key><string>launch</string>
    <key>CFBundleIconFile</key><string>AppIcon</string>
    <key>CFBundlePackageType</key><string>APPL</string>
    <key>CFBundleShortVersionString</key><string>0.1.0</string>
    <key>CFBundleVersion</key><string>1</string>
    <key>LSMinimumSystemVersion</key><string>12.0</string>
    <key>NSHighResolutionCapable</key><true/>
    <key>LSApplicationCategoryType</key><string>public.app-category.developer-tools</string>
    <key>NSHumanReadableCopyright</key><string>The Rust Room</string>
</dict>
</plist>
PLIST

# Ad hoc: enough for this machine to run what it just built. Not a notarization.
if command -v codesign >/dev/null 2>&1; then
    codesign --force --deep --sign - "$app" >/dev/null 2>&1 || echo "bundle: ad-hoc signing failed; the app still runs here" >&2
fi

echo "$app"
