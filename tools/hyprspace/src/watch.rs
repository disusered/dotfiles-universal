use std::env;
use std::io::{BufRead, BufReader, Write};
use std::os::unix::net::UnixStream;

use crate::config::{Config, WorkspaceConfig};
use crate::hyprctl::{dispatch_eject_to_workspace, find_monitor_with_special, get_monitors};

pub fn run(config: &Config) -> Result<(), String> {
    let path = event_socket_path()?;
    let stream = UnixStream::connect(&path)
        .map_err(|e| format!("Failed to connect to {}: {}", path, e))?;
    let reader = BufReader::new(stream);
    log_line(&format!("listening on {}", path));

    for line in reader.lines() {
        let line = match line {
            Ok(l) => l,
            Err(e) => {
                log_line(&format!("read error: {}", e));
                return Err(format!("socket read error: {}", e));
            }
        };
        if let Some(ev) = parse_open_window(&line) {
            log_line(&format!(
                "openwindow addr={} ws={} class={} title={}",
                ev.address, ev.workspace_name, ev.class, ev.title
            ));
            if let Err(e) = handle_open_window(&ev, config) {
                log_line(&format!("handler error for {:?}: {}", ev, e));
            }
        }
    }

    Err("socket stream ended".to_string())
}

fn log_line(msg: &str) {
    let mut stderr = std::io::stderr().lock();
    let _ = writeln!(stderr, "hyprspace watch: {}", msg);
    let _ = stderr.flush();
}

fn event_socket_path() -> Result<String, String> {
    let sig = env::var("HYPRLAND_INSTANCE_SIGNATURE")
        .map_err(|_| "HYPRLAND_INSTANCE_SIGNATURE not set".to_string())?;
    let runtime = env::var("XDG_RUNTIME_DIR")
        .map_err(|_| "XDG_RUNTIME_DIR not set".to_string())?;
    Ok(format!("{}/hypr/{}/.socket2.sock", runtime, sig))
}

#[derive(Debug, PartialEq, Eq)]
pub struct OpenWindowEvent {
    pub address: String,
    pub workspace_name: String,
    pub class: String,
    pub title: String,
}

pub fn parse_open_window(line: &str) -> Option<OpenWindowEvent> {
    let rest = line.strip_prefix("openwindow>>")?;
    let mut parts = rest.splitn(4, ',');
    let address = parts.next()?.to_string();
    let workspace_name = parts.next()?.to_string();
    let class = parts.next()?.to_string();
    let title = parts.next().unwrap_or("").to_string();
    if address.is_empty() {
        return None;
    }
    Some(OpenWindowEvent {
        address,
        workspace_name,
        class,
        title,
    })
}

pub fn should_eject<'a>(
    ev: &OpenWindowEvent,
    config: &'a Config,
) -> Option<(&'a str, &'a WorkspaceConfig)> {
    let stripped = ev
        .workspace_name
        .strip_prefix("special:")
        .unwrap_or(&ev.workspace_name);
    if stripped == ev.workspace_name {
        return None;
    }
    let (name, ws) = config
        .workspaces
        .iter()
        .find(|(name, _)| name.as_str() == stripped)?;
    if class_is_allowed(&ev.class, ws) {
        return None;
    }
    Some((name.as_str(), ws))
}

fn class_is_allowed(class: &str, ws: &WorkspaceConfig) -> bool {
    if class == ws.window_class {
        return true;
    }
    ws.extra_classes.iter().any(|c| c == class)
}

fn handle_open_window(ev: &OpenWindowEvent, config: &Config) -> Result<(), String> {
    let Some((ws_name, _ws)) = should_eject(ev, config) else {
        return Ok(());
    };

    let monitors = get_monitors()?;
    let target_id = find_monitor_with_special(&monitors, ws_name)
        .or_else(|| monitors.iter().find(|m| m.focused))
        .map(|m| m.active_workspace.id)
        .ok_or_else(|| "no target monitor".to_string())?;

    let addr = format_address(&ev.address);
    dispatch_eject_to_workspace(target_id, &addr)?;
    log_line(&format!(
        "ejected class={} from special:{} -> ws={}",
        ev.class, ws_name, target_id
    ));
    Ok(())
}

fn format_address(raw: &str) -> String {
    if raw.starts_with("0x") {
        raw.to_string()
    } else {
        format!("0x{}", raw)
    }
}
