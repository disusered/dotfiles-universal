use serde::Deserialize;
use std::process::{Command, Output};

#[derive(Deserialize, Debug)]
pub struct ActiveWindow {
    pub class: String,
    pub pid: i64,
    #[serde(rename = "initialTitle")]
    pub initial_title: String,
    #[serde(default)]
    pub address: String,
    #[serde(default)]
    pub workspace: WorkspaceRef,
}

#[derive(Deserialize, Debug)]
pub struct Client {
    pub address: String,
    pub class: String,
    #[serde(rename = "initialTitle")]
    pub initial_title: String,
    #[allow(dead_code)]
    pub workspace: WorkspaceRef,
}

#[derive(Deserialize, Debug, Default)]
pub struct WorkspaceRef {
    pub name: String,
}

#[derive(Deserialize, Debug)]
pub struct Monitor {
    pub focused: bool,
    #[serde(rename = "specialWorkspace")]
    pub special_workspace: SpecialWorkspace,
    #[serde(rename = "activeWorkspace")]
    pub active_workspace: ActiveWorkspace,
}

#[derive(Deserialize, Debug)]
pub struct SpecialWorkspace {
    pub name: String,
}

#[derive(Deserialize, Debug)]
pub struct ActiveWorkspace {
    pub id: i64,
    #[allow(dead_code)]
    pub name: String,
}

fn run_hyprctl(args: &[&str]) -> Result<String, String> {
    let output = Command::new("hyprctl")
        .args(args)
        .output()
        .map_err(|e| format!("Failed to run hyprctl: {}", e))?;
    if !output.status.success() {
        return Err(hyprctl_error(&output));
    }
    String::from_utf8(output.stdout).map_err(|e| format!("Invalid UTF-8 from hyprctl: {}", e))
}

fn hyprctl_error(output: &Output) -> String {
    let stderr = String::from_utf8_lossy(&output.stderr);
    let stdout = String::from_utf8_lossy(&output.stdout);
    let details = [stderr.trim(), stdout.trim()]
        .into_iter()
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>()
        .join("; ");
    format!("hyprctl failed ({}): {}", output.status, details)
}

fn lua_string(value: &str) -> String {
    let mut quoted = String::from("\"");
    for ch in value.chars() {
        match ch {
            '\\' => quoted.push_str("\\\\"),
            '"' => quoted.push_str("\\\""),
            ch if ch.is_ascii_control() => quoted.push_str(&format!("\\{:03}", ch as u32)),
            ch => quoted.push(ch),
        }
    }
    quoted.push('"');
    quoted
}

pub fn get_active_window() -> Result<ActiveWindow, String> {
    let json = run_hyprctl(&["activewindow", "-j"])?;
    serde_json::from_str(&json).map_err(|e| format!("Failed to parse activewindow: {}", e))
}

pub fn get_clients() -> Result<Vec<Client>, String> {
    let json = run_hyprctl(&["clients", "-j"])?;
    serde_json::from_str(&json).map_err(|e| format!("Failed to parse clients: {}", e))
}

pub fn get_monitors() -> Result<Vec<Monitor>, String> {
    let json = run_hyprctl(&["monitors", "-j"])?;
    serde_json::from_str(&json).map_err(|e| format!("Failed to parse monitors: {}", e))
}

pub fn dispatch_toggle_special(workspace: &str) -> Result<(), String> {
    let code = toggle_special_code(workspace);
    run_hyprctl(&["eval", &code])?;
    Ok(())
}

pub fn dispatch_focus_window(address: &str) -> Result<(), String> {
    let code = focus_window_code(address);
    run_hyprctl(&["eval", &code])?;
    Ok(())
}

pub fn dispatch_show_and_focus(workspace: &str, address: &str) -> Result<(), String> {
    let code = show_and_focus_code(workspace, address);
    run_hyprctl(&["eval", &code])?;
    Ok(())
}

fn show_and_focus_code(workspace: &str, address: &str) -> String {
    format!("{}; {}", toggle_special_code(workspace), focus_window_code(address))
}

pub fn dispatch_eject_to_workspace(workspace_id: i64, address: &str) -> Result<(), String> {
    let code = eject_to_workspace_code(workspace_id, address);
    run_hyprctl(&["eval", &code])?;
    Ok(())
}

fn toggle_special_code(workspace: &str) -> String {
    format!("hl.dispatch(hl.dsp.workspace.toggle_special({}))", lua_string(workspace))
}

fn focus_window_code(address: &str) -> String {
    let target = format!("address:{}", address);
    format!("hl.dispatch(hl.dsp.focus({{window = {}}}))", lua_string(&target))
}

fn eject_to_workspace_code(workspace_id: i64, address: &str) -> String {
    let target = lua_string(&format!("address:{}", address));
    format!(
        "hl.dispatch(hl.dsp.focus({{window = {target}}})); \
         hl.dispatch(hl.dsp.window.move({{out_of_group = true}})); \
         hl.dispatch(hl.dsp.window.move({{workspace = {workspace_id}, follow = false, window = {target}}}))"
    )
}

pub fn find_monitor_with_special<'a>(
    monitors: &'a [Monitor],
    special_name: &str,
) -> Option<&'a Monitor> {
    monitors.iter().find(|m| {
        let n = &m.special_workspace.name;
        let stripped = n.strip_prefix("special:").unwrap_or(n);
        stripped == special_name
    })
}

pub fn get_focused_special_workspace(monitors: &[Monitor]) -> Option<String> {
    monitors
        .iter()
        .find(|m| m.focused)
        .and_then(|m| {
            let name = &m.special_workspace.name;
            if name.is_empty() {
                None
            } else {
                Some(name.strip_prefix("special:").unwrap_or(name).to_string())
            }
        })
}

pub fn find_window_by_class_and_title<'a>(
    clients: &'a [Client],
    class: &str,
    title: &str,
) -> Option<&'a Client> {
    clients
        .iter()
        .find(|c| c.class == class && c.initial_title == title)
}

pub fn find_windows_by_class<'a>(clients: &'a [Client], class: &str) -> Vec<&'a Client> {
    clients.iter().filter(|c| c.class == class).collect()
}
