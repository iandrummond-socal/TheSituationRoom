//! The Rust Room's macOS shell: a native window around the room's own web cockpit.
//!
//! This replaces the Windows pywebview frame (frame/host.py). The room daemon is unchanged;
//! this process only hosts its page, keeps a menu-bar icon and a global hotkey, hides to the
//! menu bar on close, and remembers where the window was.
//!
//!     tsar-frame [--url http://127.0.0.1:8787/] [--spawn] [--project-root DIR] [--python PATH]
//!                [--check-setup]
//!
//! --spawn starts `python -m room --room tsar` in the project root and stops it on quit.
//! On a machine with no profile (no app root, no registry) it offers the first run in a
//! Terminal — `python -m room.firstrun` asks for the person's universal docs and the vendor
//! consent there, because neither is a thing a shell can answer for them. `--check-setup`
//! prints `set up` or `not set up` and exits, so the check is testable without a window.

use std::{
    path::{Path, PathBuf},
    process::{Child, Command},
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
    },
    time::{Duration, Instant},
};

use anyhow::{Context, Result};
use global_hotkey::{
    GlobalHotKeyEvent, GlobalHotKeyManager,
    hotkey::{Code, HotKey, Modifiers},
};
use serde_json::json;
use tao::{
    dpi::{LogicalSize, PhysicalPosition},
    event::{Event, WindowEvent},
    event_loop::{ControlFlow, EventLoopBuilder},
    window::{Window, WindowBuilder},
};
use tray_icon::{
    TrayIconBuilder,
    menu::{Menu, MenuEvent, MenuItem, PredefinedMenuItem},
};
use wry::WebViewBuilder;

const DEFAULT_URL: &str = "http://127.0.0.1:8787/";
const WINDOW_FILE: &str = "window.json";
const DEFAULT_SIZE: (f64, f64) = (1280.0, 860.0);

struct Args {
    url: String,
    spawn: bool,
    project_root: PathBuf,
    python: String,
    check_setup: bool,
    check_notify: bool,
}

/// The clone the machine profile names (`config.json`'s product_root), for a launch that has no useful working
/// directory — Finder starts a bundled app in "/".
fn configured_project_root() -> Option<PathBuf> {
    let text = std::fs::read(tsar_dir().join("machine").join("config.json")).ok()?;
    let value: serde_json::Value = serde_json::from_slice(&text).ok()?;
    value.get("product_root")?.as_str().map(PathBuf::from)
}

fn parse_args() -> Args {
    let mut args = Args {
        url: DEFAULT_URL.to_string(),
        spawn: false,
        project_root: configured_project_root()
            .or_else(|| std::env::current_dir().ok())
            .unwrap_or_else(|| PathBuf::from(".")),
        python: "python3".to_string(),
        check_setup: false,
        check_notify: false,
    };
    let mut it = std::env::args().skip(1);
    while let Some(arg) = it.next() {
        match arg.as_str() {
            "--url" => args.url = it.next().unwrap_or_default(),
            "--spawn" => args.spawn = true,
            "--check-setup" => args.check_setup = true,
            "--check-notify" => args.check_notify = true,
            "--project-root" => {
                if let Some(value) = it.next() {
                    args.project_root = PathBuf::from(value);
                }
            }
            "--python" => {
                if let Some(value) = it.next() {
                    args.python = value;
                }
            }
            other => eprintln!("tsar-frame: ignoring unknown argument {other:?}"),
        }
    }
    args
}

fn local_appdata() -> PathBuf {
    if let Ok(base) = std::env::var("LOCALAPPDATA") {
        if !base.is_empty() {
            return PathBuf::from(base);            // room/userdirs binds it; a scratch profile sets it
        }
    }
    std::env::home_dir()
        .unwrap_or_else(|| PathBuf::from("."))
        .join("Library")
        .join("Application Support")
}

fn tsar_dir() -> PathBuf {
    local_appdata().join("TSaR")
}

fn data_dir() -> PathBuf {
    tsar_dir().join("frame")
}

/// True once first run has written the interpreter file and the machine registry: the two files that say a
/// profile exists. The canon entry and the switchboard are checked by first run itself, not by the shell.
fn is_set_up() -> bool {
    let dir = tsar_dir();
    dir.join("app").join("python.txt").is_file() && dir.join("machine").join("rooms.json").is_file()
}

/// One AppleScript string literal's contents: a backslash or a quote would end the script early.
fn applescript_string(text: &str) -> String {
    text.replace('\\', "\\\\").replace('"', "\\\"")
}

/// One AppleScript dialog: `buttons` in order, the first the default; -> the button pressed, or None on Cancel.
fn ask_choice(title: &str, prompt: &str, buttons: &[&str]) -> Option<String> {
    let list = buttons
        .iter()
        .map(|b| format!("\"{}\"", applescript_string(b)))
        .collect::<Vec<_>>()
        .join(", ");
    let script = format!(
        "display dialog \"{}\" with title \"{}\" buttons {{{}}} default button \"{}\"",
        applescript_string(prompt),
        applescript_string(title),
        list,
        applescript_string(buttons[0])
    );
    let out = Command::new("osascript").args(["-e", &script]).output().ok()?;
    let text = String::from_utf8_lossy(&out.stdout);
    text.split("button returned:").nth(1).map(|b| b.trim().to_string())
}

/// The POSIX path a person picked in a folder dialog, or None when they cancelled.
fn ask_folder(prompt: &str) -> Option<PathBuf> {
    let script = format!(
        "POSIX path of (choose folder with prompt \"{}\")",
        applescript_string(prompt)
    );
    let out = Command::new("osascript").args(["-e", &script]).output().ok()?;
    if !out.status.success() {
        return None;
    }
    let path = String::from_utf8_lossy(&out.stdout).trim().to_string();
    (!path.is_empty()).then(|| PathBuf::from(path))
}

/// The `.md` files at a folder's top level, sorted: what a person's universal docs are made of.
fn docs_in(folder: &Path) -> Vec<String> {
    let Ok(entries) = std::fs::read_dir(folder) else { return Vec::new() };
    let mut names: Vec<String> = entries
        .filter_map(|e| e.ok())
        .filter(|e| e.path().extension().map(|x| x == "md").unwrap_or(false))
        .filter_map(|e| e.file_name().into_string().ok())
        .collect();
    names.sort();
    names
}

/// The command a first run runs from the shell. `universal` is a folder and the doc names found there; None means a
/// starter is written for the person instead. Pure, so the choice-to-argv mapping is testable without a dialog.
fn firstrun_argv(python: &str, vendors: &str, universal: Option<(&Path, &[String])>) -> Vec<String> {
    let mut argv: Vec<String> = vec![
        python.to_string(),
        "-m".to_string(),
        "room.firstrun".to_string(),
        "--yes".to_string(),
        "--vendors".to_string(),
        vendors.to_string(),
        "--bundled-room".to_string(),
    ];
    match universal {
        Some((folder, docs)) if !docs.is_empty() => {
            argv.push("--universal".to_string());
            argv.push(folder.display().to_string());
            argv.push("--universal-docs".to_string());
            argv.extend(docs.iter().cloned());
        }
        _ => argv.push("--starter-docs".to_string()),
    }
    argv
}

/// The first run, asked for and reported in dialogs: vendor choice, where the rules are (or a starter), then the
/// command's own outcome. Returns the report text, or None if the person backed out.
fn first_run_setup(project_root: &Path, python: &str) -> Option<String> {
    let go = ask_choice(
        "The Rust Room",
        "This Mac is not set up yet. First run writes your machine profile, starts the switchboard, and puts the room's canon server where the seats can reach it. Set it up now?",
        &["Set up", "Later"],
    )?;
    if go != "Set up" {
        return None;
    }
    let vendors = match ask_choice(
        "Which seats?",
        "Which coding vendor should chairs run? OpenCode Go needs no Claude or Codex account.",
        &["Claude and Codex", "OpenCode Go only", "Cancel"],
    ) {
        Some(choice) if choice == "OpenCode Go only" => "opencode",
        Some(choice) if choice == "Cancel" => return None,
        Some(_) => "claude,codex",
        None => return None,
    };
    let docs = match ask_choice(
        "Your rules",
        "room.init needs your universal docs — the rules file a chair is given, in your words — and authors none of them.",
        &["Choose a folder", "Write me a starter", "Cancel"],
    ) {
        Some(choice) if choice == "Choose a folder" => ask_folder("Choose the folder holding your rules (.md files)"),
        Some(choice) if choice == "Cancel" => return None,
        Some(_) => None,
        None => return None,
    };
    let argv = match docs {
        Some(folder) => {
            let names = docs_in(&folder);
            firstrun_argv(python, vendors, Some((&folder, &names)))
        }
        None => firstrun_argv(python, vendors, None),
    };
    let done = Command::new(&argv[0]).args(&argv[1..]).current_dir(project_root).output().ok()?;
    let report = if done.status.success() {
        format!(
            "The room is set up.\n\n{}",
            one_line(&String::from_utf8_lossy(&done.stdout), 600)
        )
    } else {
        format!(
            "The first run stopped.\n\n{}",
            one_line(&String::from_utf8_lossy(&done.stderr), 600)
        )
    };
    let _ = ask_choice("The Rust Room", &report, &["OK"]);
    Some(report)
}

/// Ask before doing anything: a machine that is not set up still opens the window it was asked for.
fn offer_first_run(project_root: &Path, python: &str) {
    let _ = first_run_setup(project_root, python);
}

#[derive(Clone, Copy, Default)]
struct Geometry {
    x: Option<i32>,
    y: Option<i32>,
    width: Option<f64>,
    height: Option<f64>,
}

fn load_geometry() -> Geometry {
    let Ok(text) = std::fs::read_to_string(data_dir().join(WINDOW_FILE)) else {
        return Geometry::default();
    };
    let Ok(value) = serde_json::from_str::<serde_json::Value>(&text) else {
        return Geometry::default();
    };
    Geometry {
        x: value["x"].as_i64().map(|v| v as i32),
        y: value["y"].as_i64().map(|v| v as i32),
        width: value["width"].as_f64(),
        height: value["height"].as_f64(),
    }
}

fn save_geometry(window: &Window) {
    let position = window.outer_position().ok();
    let size = window.inner_size();
    let scale = window.scale_factor();
    let value = json!({
        "x": position.map(|p| p.x),
        "y": position.map(|p| p.y),
        "width": size.width as f64 / scale,
        "height": size.height as f64 / scale,
    });
    let dir = data_dir();
    let _ = std::fs::create_dir_all(&dir);
    let _ = std::fs::write(
        dir.join(WINDOW_FILE),
        serde_json::to_vec_pretty(&value).unwrap_or_default(),
    );
}

/// True when the cockpit is already answering: a machine running a scratch or manual profile is functional even
/// without the machine-level profile, and the shell must not nag about a setup that is not blocking anything.
fn url_port(url: &str) -> Option<u16> {
    let rest = url.split("://").nth(1).unwrap_or(url);
    let authority = rest.split('/').next().unwrap_or(rest);
    match authority.rsplit_once(':') {
        Some((_, port)) => port.parse::<u16>().ok(),
        None => Some(80),
    }
}

fn url_answers(url: &str) -> bool {
    let rest = url.split("://").nth(1).unwrap_or(url);
    let authority = rest.split('/').next().unwrap_or(rest);
    let (host, port) = match authority.rsplit_once(':') {
        Some((host, port)) => (host, port.parse::<u16>().unwrap_or(80)),
        None => (authority, 80),
    };
    let Ok(address) = format!("{host}:{port}").parse::<std::net::SocketAddr>() else {
        return false;
    };
    std::net::TcpStream::connect_timeout(&address, Duration::from_millis(300)).is_ok()
}

fn room_home_from(registry: &Path, room_id: &str) -> Option<PathBuf> {
    let text = std::fs::read(registry).ok()?;
    let value: serde_json::Value = serde_json::from_slice(&text).ok()?;
    value.get("rooms")?.get(room_id)?.get("room_home")?.as_str().map(PathBuf::from)
}

/// Where to poll and with which token: this clone's room, its home from the registry, and the room's own token.
fn notification_target(args: &Args) -> Option<(u16, String)> {
    let port = url_port(&args.url)?;
    // ROOM_HOME names the home outright: a scratch or hand-run profile has no machine registry row, and its token is
    // still the only thing needed to read the room's own state.
    let home = match std::env::var("ROOM_HOME") {
        Ok(value) if !value.is_empty() => PathBuf::from(value),
        _ => {
            if !is_set_up() {
                return None;
            }
            let registry = tsar_dir().join("machine").join("rooms.json");
            let room = room_id_from(&registry, &args.project_root)?;
            room_home_from(&registry, &room)?
        }
    };
    let token = std::fs::read_to_string(home.join("state").join("room.token")).ok()?;
    Some((port, token.trim().to_string()))
}

/// The room this project root is registered as: the row whose project_dir is this clone, else the only row there is,
/// else `tsar`. A machine's own room is not always named tsar (the bundled room takes its id from the clone's folder),
/// and `--spawn` must start the room that exists rather than one it assumes.
fn room_id_from(registry: &Path, project_root: &Path) -> Option<String> {
    let text = std::fs::read(registry).ok()?;
    let value: serde_json::Value = serde_json::from_slice(&text).ok()?;
    let rooms = value.get("rooms")?.as_object()?;
    let here = std::fs::canonicalize(project_root).unwrap_or_else(|_| project_root.to_path_buf());
    let mut names: Vec<&String> = rooms.keys().collect();
    for (name, row) in rooms {
        let Some(dir) = row.get("project_dir").and_then(|v| v.as_str()) else { continue };
        let there = std::fs::canonicalize(dir).unwrap_or_else(|_| PathBuf::from(dir));
        if there == here {
            return Some(name.clone());
        }
    }
    if names.len() == 1 {
        return names.pop().cloned();
    }
    None
}

fn spawn_room(args: &Args) -> Result<Child> {
    let registry = tsar_dir().join("machine").join("rooms.json");
    let room = room_id_from(&registry, &args.project_root).unwrap_or_else(|| "tsar".to_string());
    Command::new(&args.python)
        .args(["-m", "room", "--room", &room])
        .current_dir(&args.project_root)
        .spawn()
        .with_context(|| {
            format!(
                "starting {} -m room --room {} in {}",
                args.python,
                room,
                args.project_root.display()
            )
        })
}


// ---- notifications ---------------------------------------------------------------------------------------------
// The Windows frame toasts three things (frame/toasts.py): a Desk ask waiting on the owner, a phase passing, and a
// seat's `say to=desktop`. The macOS shell does the first and the third: those are the two where silence costs
// something. A phase passing is visible on the board the moment the window is looked at, so it does not page anyone.
//
// No dependency for HTTP: the room is 127.0.0.1, HTTP/1.1, and `Connection: close`, so a thirty-line GET is enough.
// The token is the room's own (state/room.token), read from the home the registry gives this clone.

fn http_get(port: u16, path: &str, token: &str) -> Option<String> {
    use std::io::{Read, Write};
    let mut stream = std::net::TcpStream::connect(("127.0.0.1", port)).ok()?;
    let _ = stream.set_read_timeout(Some(Duration::from_secs(5)));
    let request = format!(
        "GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nX-Room-Token: {token}\r\nConnection: close\r\n\r\n"
    );
    stream.write_all(request.as_bytes()).ok()?;
    let mut raw = Vec::new();
    stream.read_to_end(&mut raw).ok()?;
    let split = raw.windows(4).position(|w| w == b"\r\n\r\n")?;
    let (head, rest) = raw.split_at(split + 4);
    let text = String::from_utf8_lossy(head).to_ascii_lowercase();
    if !text.starts_with("http/1.1 200") && !text.starts_with("http/1.0 200") {
        return None;
    }
    let length = text
        .lines()
        .find_map(|line| line.strip_prefix("content-length:")?.trim().parse::<usize>().ok());
    let body = match length {
        Some(n) if n <= rest.len() => &rest[..n],
        _ => rest,
    };
    Some(String::from_utf8_lossy(body).into_owned())
}

/// The open Desk asks as (id, one line for a person): the first open item's text, capped, from whom.
fn desk_asks(state: &str) -> Vec<(String, String)> {
    let Ok(value) = serde_json::from_str::<serde_json::Value>(state) else {
        return Vec::new();
    };
    let Some(rows) = value.get("desk").and_then(|v| v.as_array()) else {
        return Vec::new();
    };
    let mut out = Vec::new();
    for row in rows {
        let Some(id) = row.get("id").and_then(|v| v.as_str()) else { continue };
        let item = row
            .get("items")
            .and_then(|v| v.as_array())
            .and_then(|items| items.iter().find(|i| i.get("state").and_then(|s| s.as_str()) == Some("open")))
            .and_then(|i| i.get("text"))
            .and_then(|v| v.as_str())
            .unwrap_or("an ask");
        let from = row.get("from").and_then(|v| v.as_str()).unwrap_or("the room");
        out.push((id.to_string(), format!("{from} asks: {}", one_line(item, 180))));
    }
    out
}

/// A desktop notice: (texts, the highest seq seen). `/api/notices` answers {"notices": [{id, seq, from, body}]}.
fn desktop_notices(body: &str) -> (Vec<String>, u64) {
    let Ok(value) = serde_json::from_str::<serde_json::Value>(body) else {
        return (Vec::new(), 0);
    };
    let Some(rows) = value.get("notices").and_then(|v| v.as_array()) else {
        return (Vec::new(), 0);
    };
    let mut texts = Vec::new();
    let mut seq = 0;
    for row in rows {
        seq = seq.max(row.get("seq").and_then(|v| v.as_u64()).unwrap_or(0));
        let from = row.get("from").and_then(|v| v.as_str()).unwrap_or("the room");
        let body = row.get("body").and_then(|v| v.as_str()).unwrap_or("");
        if !body.is_empty() {
            texts.push(format!("{from}: {}", one_line(body, 180)));
        }
    }
    (texts, seq)
}

fn one_line(text: &str, cap: usize) -> String {
    let flat = text.split_whitespace().collect::<Vec<_>>().join(" ");
    if flat.chars().count() <= cap {
        return flat;
    }
    let cut: String = flat.chars().take(cap.saturating_sub(1)).collect();
    format!("{cut}…")
}

/// One macOS notification. The body is escaped for the AppleScript string; nothing else about it is interpreted.
fn notify(title: &str, body: &str) {
    let script = format!(
        "display notification \"{}\" with title \"{}\"",
        applescript_string(body),
        applescript_string(title)
    );
    let _ = Command::new("osascript").args(["-e", &script]).spawn();
}

#[derive(Default)]
struct Notified {
    /// The asks already shown, so a relaunch does not repeat the ones still open.
    asks: std::collections::BTreeSet<String>,
    /// The last desktop notice picked up, and whether the first poll has happened (a first run says nothing).
    after: u64,
    seeded: bool,
}

fn notified_path() -> PathBuf {
    data_dir().join("notified.json")
}

fn load_notified(path: &Path) -> Notified {
    let Ok(text) = std::fs::read_to_string(path) else { return Notified::default() };
    let Ok(value) = serde_json::from_str::<serde_json::Value>(&text) else { return Notified::default() };
    Notified {
        asks: value
            .get("asks")
            .and_then(|v| v.as_array())
            .map(|a| a.iter().filter_map(|v| v.as_str().map(str::to_string)).collect())
            .unwrap_or_default(),
        after: value.get("after").and_then(|v| v.as_u64()).unwrap_or(0),
        seeded: true,
    }
}

fn save_notified(path: &Path, notified: &Notified) {
    let value = json!({"asks": notified.asks.iter().collect::<Vec<_>>(), "after": notified.after});
    if let Some(parent) = path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let _ = std::fs::write(path, serde_json::to_vec(&value).unwrap_or_default());
}

/// Poll the room and notify: a Desk ask the owner has not seen, and a seat's `say to=desktop`.
/// `stop` is set when the shell quits; nothing is sent after it.
fn notify_loop(port: u16, token: String, stop: Arc<AtomicBool>) {
    let path = notified_path();
    let mut notified = load_notified(&path);
    let mut first = !notified.seeded;
    while !stop.load(Ordering::SeqCst) {
        std::thread::sleep(Duration::from_secs(10));
        if stop.load(Ordering::SeqCst) {
            break;
        }
        if let Some(state) = http_get(port, "/api/state", &token) {
            let asks = desk_asks(&state);
            let open: std::collections::BTreeSet<String> = asks.iter().map(|(id, _)| id.clone()).collect();
            if !first {
                for (id, line) in &asks {
                    if !notified.asks.contains(id) {
                        notify("The room is waiting on you", line);
                    }
                }
            }
            notified.asks = open;                      // bounded: only what is open right now
        }
        if let Some(body) = http_get(port, &format!("/api/notices?after={}", notified.after), &token) {
            let (texts, seq) = desktop_notices(&body);
            if !first {
                for line in texts {
                    notify("The Rust Room", &line);
                }
            }
            if seq > notified.after {
                notified.after = seq;
            }
        }
        first = false;
        save_notified(&path, &notified);
    }
}

fn raise(window: &Window) {
    window.set_visible(true);
    window.set_minimized(false);
    window.set_focus();
}

fn main() -> Result<()> {
    let args = parse_args();
    if args.check_setup {
        println!("{}", if is_set_up() { "set up" } else { "not set up" });
        return Ok(());
    }
    if args.check_notify {
        // One poll, printed: what a notification would say, without sending one. The same parse the loop uses.
        let Some((port, token)) = notification_target(&args) else {
            println!("no room to notify about");
            return Ok(());
        };
        let asks = http_get(port, "/api/state", &token).map(|s| desk_asks(&s)).unwrap_or_default();
        let (notices, seq) = http_get(port, &format!("/api/notices?after=0"), &token)
            .map(|b| desktop_notices(&b))
            .unwrap_or((Vec::new(), 0));
        println!("{}", json!({"asks": asks, "notices": notices, "after": seq}));
        return Ok(());
    }
    if !is_set_up() && !url_answers(&args.url) {
        offer_first_run(&args.project_root, &args.python);      // a cockpit already answering is not blocked by it
    }
    let mut room: Option<Child> = if args.spawn && is_set_up() && !url_answers(&args.url) {
        Some(spawn_room(&args)?)
    } else {
        None
    };

    let geometry = load_geometry();
    let event_loop = EventLoopBuilder::new().build();
    let mut builder = WindowBuilder::new()
        .with_title("The Rust Room")
        .with_inner_size(LogicalSize::new(
            geometry.width.unwrap_or(DEFAULT_SIZE.0),
            geometry.height.unwrap_or(DEFAULT_SIZE.1),
        ));
    if let (Some(x), Some(y)) = (geometry.x, geometry.y) {
        builder = builder.with_position(PhysicalPosition::new(x, y));
    }
    let window = builder.build(&event_loop)?;
    let webview = WebViewBuilder::new()
        .with_url(&args.url)
        .with_new_window_req_handler(|url, _features| {
            if url.starts_with("http://127.0.0.1") || url.starts_with("http://localhost") {
                wry::NewWindowResponse::Allow
            } else {
                let _ = Command::new("open").arg(&url).spawn();
                wry::NewWindowResponse::Deny
            }
        })
        .build(&window)?;

    let tray_menu = Menu::new();
    let show = MenuItem::new("Show The Rust Room", true, None);
    let reload = MenuItem::new("Reload", true, None);
    let setup = MenuItem::new("First run…", true, None);
    let quit = MenuItem::new("Quit", true, None);
    tray_menu.append_items(&[&show, &reload, &setup, &PredefinedMenuItem::separator(), &quit])?;
    let icon = tray_icon::Icon::from_rgba(menu_bar_icon(), 22, 22)?;
    let _tray = TrayIconBuilder::new()
        .with_menu(Box::new(tray_menu))
        .with_icon_templated(icon)
        .with_tooltip("The Rust Room")
        .build()?;

    let hotkey_manager = GlobalHotKeyManager::new()?;
    let hotkey = HotKey::new(Some(Modifiers::CONTROL | Modifiers::ALT), Code::KeyR);
    let _ = hotkey_manager.register(hotkey);

    let notify_stop = Arc::new(AtomicBool::new(false));
    if let Some((port, token)) = notification_target(&args) {
        let stop = notify_stop.clone();
        std::thread::spawn(move || notify_loop(port, token, stop));
    }

    let quitting = Arc::new(AtomicBool::new(false));
    let show_id = show.id().clone();
    let reload_id = reload.id().clone();
    let setup_id = setup.id().clone();
    let quit_id = quit.id().clone();
    let setup_root = args.project_root.clone();
    let setup_python = args.python.clone();
    let menu_events = MenuEvent::receiver();
    let hotkey_events = GlobalHotKeyEvent::receiver();

    event_loop.run(move |event, _target, control_flow| {
        let mut deadline = Instant::now() + Duration::from_millis(100);
        *control_flow = ControlFlow::WaitUntil(deadline);
        match event {
            Event::WindowEvent {
                event: WindowEvent::CloseRequested,
                ..
            } => {
                save_geometry(&window);
                window.set_visible(false);
            }
            Event::MainEventsCleared => {
                while let Ok(event) = menu_events.try_recv() {
                    if event.id == show_id {
                        raise(&window);
                    } else if event.id == reload_id {
                        let _ = webview.reload();
                    } else if event.id == setup_id {
                        let _ = first_run_setup(&setup_root, &setup_python);
                    } else if event.id == quit_id {
                        quitting.store(true, Ordering::SeqCst);
                        *control_flow = ControlFlow::Exit;
                    }
                }
                while let Ok(event) = hotkey_events.try_recv() {
                    if event.state == global_hotkey::HotKeyState::Pressed && event.id == hotkey.id()
                    {
                        if window.is_visible() {
                            window.set_visible(false);
                        } else {
                            raise(&window);
                        }
                    }
                }
                deadline = Instant::now();
            }
            Event::LoopDestroyed => {
                notify_stop.store(true, Ordering::SeqCst);
                save_geometry(&window);
                if let Some(child) = room.as_mut() {
                    let _ = child.kill();
                    let _ = child.wait();
                }
            }
            _ => {}
        }
        if quitting.load(Ordering::SeqCst) {
            *control_flow = ControlFlow::Exit;
        }
    });

    #[allow(unreachable_code)]
    Ok(())
}

/// A 22x22 template image: a rounded speech-square, the room's window in miniature.
fn menu_bar_icon() -> Vec<u8> {
    const S: usize = 22;
    let mut rgba = vec![0u8; S * S * 4];
    for y in 0..S {
        for x in 0..S {
            let inside = (3..19).contains(&x) && (3..17).contains(&y);
            let tail = (7..13).contains(&x)
                && (17..20).contains(&y)
                && (x as i32 - 10).abs() < (19 - y) as i32;
            if inside || tail {
                let i = (y * S + x) * 4;
                rgba[i] = 0;
                rgba[i + 1] = 0;
                rgba[i + 2] = 0;
                rgba[i + 3] = 255;
            }
        }
    }
    rgba
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_applescript_literal_keeps_its_own_quotes() {
        assert_eq!(applescript_string(r#"a"b\c"#), r#"a\"b\\c"#);
    }

    fn registry_with(rooms: serde_json::Value) -> (PathBuf, PathBuf) {
        let dir = std::env::temp_dir().join(format!("frame-rs-rooms-{}-{}", std::process::id(), fastrand()));
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("rooms.json");
        std::fs::write(&path, serde_json::json!({"version": 1, "rooms": rooms}).to_string()).unwrap();
        (path, dir)
    }

    fn fastrand() -> u128 {
        std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos()
    }

    #[test]
    fn the_room_is_the_one_registered_for_this_clone() {
        let clone = std::env::temp_dir().join("frame-rs-clone");
        let (path, dir) = registry_with(serde_json::json!({
            "cloneprobe": {"id": "cloneprobe", "project_dir": "/tmp/frame-rs-other"},
            "tsar": {"id": "tsar", "project_dir": clone.display().to_string()}
        }));
        assert_eq!(room_id_from(&path, &clone).as_deref(), Some("tsar"));
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn one_row_is_used_even_when_the_path_does_not_match() {
        let (path, dir) = registry_with(serde_json::json!({"only": {"id": "only", "project_dir": "/nowhere"}}));
        assert_eq!(room_id_from(&path, Path::new("/somewhere/else")).as_deref(), Some("only"));
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn two_rows_and_no_match_names_none_so_the_caller_falls_back() {
        let (path, dir) = registry_with(serde_json::json!({
            "a": {"id": "a", "project_dir": "/a"}, "b": {"id": "b", "project_dir": "/b"}
        }));
        assert_eq!(room_id_from(&path, Path::new("/c")), None);
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn the_first_run_argv_follows_the_two_answers() {
        let starter = firstrun_argv("/py", "opencode", None);
        assert_eq!(&starter[1..3], ["-m", "room.firstrun"]);
        assert!(starter.contains(&"--starter-docs".to_string()));
        assert!(starter.contains(&"--bundled-room".to_string()));
        assert_eq!(starter.windows(2).find(|w| w[0] == "--vendors").unwrap()[1], "opencode");
        assert!(!starter.iter().any(|a| a == "--universal"));

        let names = vec!["NOTES.md".to_string(), "RULES.md".to_string()];
        let with_docs = firstrun_argv("/py", "claude,codex", Some((Path::new("/my r\u{00f}c"), &names)));
        let at = with_docs.iter().position(|a| a == "--universal").unwrap();
        assert_eq!(with_docs[at + 1], "/my r\u{00f}c");
        let docs_at = with_docs.iter().position(|a| a == "--universal-docs").unwrap();
        assert_eq!(&with_docs[docs_at + 1..], ["NOTES.md", "RULES.md"]);
        assert!(!with_docs.contains(&"--starter-docs".to_string()));
    }

    #[test]
    fn a_folder_with_no_md_files_gets_a_starter_instead() {
        let names: Vec<String> = Vec::new();
        let argv = firstrun_argv("/py", "claude,codex", Some((Path::new("/tmp/empty"), &names)));
        assert!(argv.contains(&"--starter-docs".to_string()));
    }

    #[test]
    fn docs_in_reads_only_markdown_sorted() {
        let dir = std::env::temp_dir().join(format!("frame-rs-docs-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        std::fs::write(dir.join("RULES.md"), "# r").unwrap();
        std::fs::write(dir.join("NOTES.md"), "# n").unwrap();
        std::fs::write(dir.join("ignore.txt"), "x").unwrap();
        assert_eq!(docs_in(&dir), vec!["NOTES.md".to_string(), "RULES.md".to_string()]);
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn a_desk_ask_becomes_one_line_for_a_person() {
        let state = r#"{"desk":[{"id":"room:7","from":"revw","items":[{"state":"closed","text":"old"},{"state":"open","text":"Is the  pipeline working?"}]}]}"#;
        let asks = desk_asks(state);
        assert_eq!(asks, vec![("room:7".to_string(), "revw asks: Is the pipeline working?".to_string())]);
    }

    #[test]
    fn a_desktop_notice_carries_its_text_and_high_seq() {
        let body = r#"{"notices":[{"id":"d1","seq":4,"from":"orch","body":"hello"},{"id":"d2","seq":9,"from":"orch","body":"again"}]}"#;
        let (texts, seq) = desktop_notices(body);
        assert_eq!(seq, 9);
        assert_eq!(texts, vec!["orch: hello".to_string(), "orch: again".to_string()]);
    }

    #[test]
    fn a_long_line_is_flattened_and_cut() {
        assert_eq!(one_line("a\n\n  b", 40), "a b");
        assert_eq!(one_line("abcdefghij", 5), "abcd…");
    }

    #[test]
    fn the_port_comes_from_the_url() {
        assert_eq!(url_port("http://127.0.0.1:8787/"), Some(8787));
        assert_eq!(url_port("http://127.0.0.1/"), Some(80));
    }

    #[test]
    fn http_get_reads_a_body_with_a_content_length() {
        use std::io::{Read, Write};
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        std::thread::spawn(move || {
            let (mut socket, _) = listener.accept().unwrap();
            let mut raw = [0u8; 512];
            let _ = socket.read(&mut raw);
            let body = "{\"ok\":true}";
            let _ = write!(socket, "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}", body.len());
        });
        assert_eq!(http_get(port, "/x", "t").as_deref(), Some("{\"ok\":true}"));
    }

    #[test]
    fn a_closed_port_does_not_answer() {
        assert!(!url_answers("http://127.0.0.1:1/"), "nothing listens on 1");
    }
}
