//! The Rust Room's macOS shell: a native window around the room's own web cockpit.
//!
//! This replaces the Windows pywebview frame (frame/host.py). The room daemon is unchanged;
//! this process only hosts its page, keeps a menu-bar icon and a global hotkey, hides to the
//! menu bar on close, and remembers where the window was.
//!
//!     tsar-frame [--url http://127.0.0.1:8787/] [--spawn] [--project-root DIR] [--python PATH]
//!
//! --spawn starts `python -m room --room tsar` in the project root and stops it on quit.

use std::{
    path::PathBuf,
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
}

fn parse_args() -> Args {
    let mut args = Args {
        url: DEFAULT_URL.to_string(),
        spawn: false,
        project_root: std::env::current_dir().unwrap_or_else(|_| PathBuf::from(".")),
        python: "python3".to_string(),
    };
    let mut it = std::env::args().skip(1);
    while let Some(arg) = it.next() {
        match arg.as_str() {
            "--url" => args.url = it.next().unwrap_or_default(),
            "--spawn" => args.spawn = true,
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

fn data_dir() -> PathBuf {
    std::env::home_dir()
        .unwrap_or_else(|| PathBuf::from("."))
        .join("Library")
        .join("Application Support")
        .join("TSaR")
        .join("frame")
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

fn spawn_room(args: &Args) -> Result<Child> {
    Command::new(&args.python)
        .args(["-m", "room", "--room", "tsar"])
        .current_dir(&args.project_root)
        .spawn()
        .with_context(|| {
            format!(
                "starting {} -m room in {}",
                args.python,
                args.project_root.display()
            )
        })
}

fn raise(window: &Window) {
    window.set_visible(true);
    window.set_minimized(false);
    window.set_focus();
}

fn main() -> Result<()> {
    let args = parse_args();
    let mut room: Option<Child> = if args.spawn {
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
    let quit = MenuItem::new("Quit", true, None);
    tray_menu.append_items(&[&show, &reload, &PredefinedMenuItem::separator(), &quit])?;
    let icon = tray_icon::Icon::from_rgba(menu_bar_icon(), 22, 22)?;
    let _tray = TrayIconBuilder::new()
        .with_menu(Box::new(tray_menu))
        .with_icon_templated(icon)
        .with_tooltip("The Rust Room")
        .build()?;

    let hotkey_manager = GlobalHotKeyManager::new()?;
    let hotkey = HotKey::new(Some(Modifiers::CONTROL | Modifiers::ALT), Code::KeyR);
    let _ = hotkey_manager.register(hotkey);

    let quitting = Arc::new(AtomicBool::new(false));
    let show_id = show.id().clone();
    let reload_id = reload.id().clone();
    let quit_id = quit.id().clone();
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
