#!/bin/sh
# The Rust Room, as a macOS app: build the shell for one architecture, bundle a matching relocatable Python and
# the room source, wrap it with an icon, sign it ad hoc, and say where it is.
#
#     frame-rs/bundle.sh                                      -> dist/<host arch>/The Rust Room.app
#     frame-rs/bundle.sh --arch x86_64 --python <intel python>
#     frame-rs/bundle.sh --sign "Developer ID Application: Name (TEAM)"
#     frame-rs/bundle.sh --sign ... --notarize <keychain-profile>
#     open "dist/arm64/The Rust Room.app"
#
# One app per architecture, so each download stays as small as it can: the runtime is the bulk of it and an
# arm64 runtime cannot run on Intel. The default is the host architecture. The Python runtime is a standalone
# (python-build-standalone) install, found with --python, PYTHON_RUNTIME, or `uv python find 3.13`; a cross
# architecture needs an explicit one (uv only fetches its own host's). The room source is room/, web/ and
# pushbroker/ from this checkout; the owner's canon/ and profiles are NOT copied. The launcher runs the bundled
# interpreter against the bundled source, so the app needs no Python and no checkout on the receiving machine.
#
# No notarization by default: this is an app for handing to someone to try, signed ad hoc. A quarantined
# copy still meets Gatekeeper ("unidentified developer"): right-click, Open, or move it to /Applications
# and clear the quarantine. Pass --sign with a Developer ID and --notarize with a notarytool keychain
# profile to make a copy that opens without that.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
repo=$(cd "$here/.." && pwd)
cd "$here"

arch=$(uname -m)
python=${PYTHON_RUNTIME:-}
sign=${SIGN_IDENTITY:-}
notary=${NOTARY_PROFILE:-}
while [ $# -gt 0 ]; do
    case "$1" in
        --arch) arch=$2; shift 2 ;;
        --python) python=$2; shift 2 ;;
        --sign) sign=$2; shift 2 ;;
        --notarize) notary=$2; shift 2 ;;
        *) echo "bundle: unknown argument $1" >&2; exit 2 ;;
    esac
done
if [ -n "$notary" ] && [ -z "$sign" ]; then
    echo "bundle: --notarize needs --sign with a Developer ID identity" >&2
    exit 2
fi
case "$arch" in
    arm64) target=aarch64-apple-darwin ;;
    x86_64) target=x86_64-apple-darwin ;;
    *) echo "bundle: --arch takes arm64 or x86_64, got $arch" >&2; exit 2 ;;
esac

# A shell started outside an interactive login may not have ~/.cargo/bin on PATH.
if command -v cargo >/dev/null 2>&1; then cargo=cargo; else cargo="$HOME/.cargo/bin/cargo"; fi
if [ ! -x "$cargo" ]; then
    echo "bundle: cargo not found (looked on PATH and in ~/.cargo/bin)" >&2
    exit 1
fi
if ! "$cargo" build --release --target "$target"; then
    echo "bundle: the $target target is missing (rustup target add $target)" >&2
    exit 1
fi

# A relocatable interpreter of the same architecture: its own tree, linked only against system frameworks.
if [ -z "$python" ] && command -v uv >/dev/null 2>&1; then
    python=$(uv python find 3.13 2>/dev/null || true)
fi
if [ -z "$python" ] || [ ! -x "$python" ]; then
    echo "bundle: no standalone Python runtime (set PYTHON_RUNTIME, or install one with uv python install 3.13)" >&2
    exit 1
fi
python=$(cd "$(dirname "$python")" && pwd)/$(basename "$python")
python_root=$(cd "$(dirname "$python")/.." && pwd)
if [ ! -d "$python_root/lib" ]; then
    echo "bundle: $python is not a standalone runtime (no lib/ beside bin/)" >&2
    exit 1
fi
want=$([ "$arch" = arm64 ] && echo arm64 || echo x86_64)
if ! file -b "$python" | grep -q "$want"; then
    echo "bundle: $python is not a $arch runtime (pass --python with a $arch standalone Python)" >&2
    exit 1
fi

app="$here/dist/$arch/The Rust Room.app"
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

cp "$here/target/$target/release/frame-rs" "$app/Contents/MacOS/frame-rs"

# The interpreter, whole. ditto keeps the runtime's own links and (already ad-hoc) signatures intact.
resources="$app/Contents/Resources"
ditto "$python_root" "$resources/python"

# The room source, without caches or a JavaScript dependency tree. canon/ is the owner's, never shipped.
mkdir -p "$resources/room-src"
for part in room web pushbroker; do
    ditto "$repo/$part" "$resources/room-src/$part"
done
find "$resources/room-src" -name __pycache__ -type d -prune -exec rm -rf {} + 2>/dev/null || true
find "$resources/room-src" -name node_modules -type d -prune -exec rm -rf {} + 2>/dev/null || true

# A bundled app is started from Finder, where there is no working directory and no flags: the launcher supplies
# them, and a PATH for the vendor CLIs a Finder launch would not have.
cat > "$app/Contents/MacOS/launch" <<'LAUNCH'
#!/bin/sh
here=$(cd "$(dirname "$0")" && pwd)
resources=$(cd "$here/../Resources" && pwd)
PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$PATH"
export PATH
exec "$here/frame-rs" --spawn --project-root "$resources/room-src" --python "$resources/python/bin/python3" "$@"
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

# Ad hoc by default: enough for this machine to run what it just built. Signing the shell and the bundle
# shallow keeps the runtime's own signatures on its many binaries; --deep would rewrite all of them.
# With --sign (a Developer ID), every Mach-O in the runtime is signed bottom-up under the hardened runtime,
# then the bundle; --notarize submits it and staples the ticket.
if [ -n "$sign" ]; then
    entitlements="$here/entitlements.plist"
    if [ ! -f "$entitlements" ]; then
        echo "bundle: $entitlements is missing" >&2
        exit 1
    fi
    find "$resources/python" -type f \( -name "*.so" -o -name "*.dylib" -o -path "*/bin/*" \) -print |
        while IFS= read -r file; do
            if file -b "$file" | grep -q "Mach-O"; then
                codesign --force --timestamp --options runtime --entitlements "$entitlements" \
                    --sign "$sign" "$file" >/dev/null || exit 1
            fi
        done
    codesign --force --timestamp --options runtime --sign "$sign" "$app/Contents/MacOS/frame-rs"
    codesign --force --timestamp --options runtime --sign "$sign" "$app/Contents/MacOS/launch"
    codesign --force --timestamp --options runtime --entitlements "$entitlements" --sign "$sign" "$app"
    codesign --verify --deep --strict --verbose=2 "$app"
    if [ -n "$notary" ]; then
        archive="$here/dist/$arch/notarize.zip"
        ditto -c -k --keepParent "$app" "$archive"
        xcrun notarytool submit "$archive" --keychain-profile "$notary" --wait
        xcrun stapler staple "$app"
        rm -f "$archive"
    fi
elif command -v codesign >/dev/null 2>&1; then
    codesign --force --sign - "$app/Contents/MacOS/frame-rs" >/dev/null 2>&1 || echo "bundle: ad-hoc signing the shell failed" >&2
    codesign --force --sign - "$app" >/dev/null 2>&1 || echo "bundle: ad-hoc signing failed; the app still runs here" >&2
fi

echo "$app"
