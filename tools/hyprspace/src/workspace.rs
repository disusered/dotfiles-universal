use std::collections::HashSet;
use std::process::Command as ProcessCommand;
use std::thread;
use std::time::{Duration, Instant};

use crate::config::{Config, ContextType, WorkspaceConfig};
use crate::context;
use crate::hyprctl::{
    self, ActiveWindow, Client, dispatch_focus_window, dispatch_toggle_special,
    find_window_by_class_and_title, get_active_window, get_clients,
    get_focused_special_workspace, get_monitors,
};
use crate::lock::SpawnLock;
use crate::notify;
use crate::nvim_parent;
use crate::scratchpads;

pub fn raw(workspace_name: &str) -> Result<(), String> {
    dispatch_toggle_special(workspace_name)
}

pub fn spawn(workspace_name: &str, config: &Config) -> Result<(), String> {
    let ws = match config.get_workspace(workspace_name) {
        Some(ws) => ws,
        None => {
            notify::notify(
                notify::Urgency::Critical,
                "hyprspace",
                &format!("Unknown workspace: {}", workspace_name),
            );
            return Err(format!("Unknown workspace: {}", workspace_name));
        }
    };

    if !ws.multi_instance {
        notify::notify(
            notify::Urgency::Normal,
            "hyprspace",
            &format!("{} is single-instance", workspace_name),
        );
        return Ok(());
    }

    if ws.dismiss_scratchpads {
        scratchpads::dismiss_all(&config.scratchpads.names);
    }

    let active_window = get_active_window()?;
    match detect_context(ws, &active_window) {
        Some(ctx) => spawn_and_wait(ws, workspace_name, Some(&ctx)),
        None => {
            notify::notify(
                notify::Urgency::Normal,
                "hyprspace",
                &format!("No context for spawn in {}", workspace_name),
            );
            Ok(())
        }
    }
}

pub fn toggle(workspace_name: &str, config: &Config) -> Result<(), String> {
    dispatch_toggle(workspace_name, config, false)
}

pub fn open(workspace_name: &str, config: &Config) -> Result<(), String> {
    dispatch_toggle(workspace_name, config, true)
}

fn dispatch_toggle(
    workspace_name: &str,
    config: &Config,
    force_spawn_on_miss: bool,
) -> Result<(), String> {
    let ws = match config.get_workspace(workspace_name) {
        Some(ws) => ws,
        None => {
            notify::notify(
                notify::Urgency::Critical,
                "hyprspace",
                &format!("Unknown workspace: {}", workspace_name),
            );
            return Err(format!("Unknown workspace: {}", workspace_name));
        }
    };

    let spawn_on_miss = ws.toggle_spawns || force_spawn_on_miss;

    let monitors = get_monitors()?;
    let focused_special = get_focused_special_workspace(&monitors);

    if focused_special.as_deref() == Some(workspace_name) {
        dispatch_toggle_special(workspace_name)?;
        return Ok(());
    }

    if focused_special.is_some() {
        let clients = get_clients()?;
        if let Some(client) = find_any_window(&clients, ws) {
            focus_and_show(workspace_name, &client.address)?;
        }
        return Ok(());
    }

    if ws.dismiss_scratchpads {
        scratchpads::dismiss_all(&config.scratchpads.names);
    }

    let clients = get_clients()?;

    match ws.context_type {
        ContextType::None => toggle_global(ws, workspace_name, &clients, spawn_on_miss),
        ContextType::Cwd => {
            let active_window = get_active_window()?;
            toggle_with_cwd(ws, workspace_name, &clients, &active_window, spawn_on_miss)
        }
        ContextType::GitRoot => {
            let active_window = get_active_window()?;
            toggle_with_git_root(ws, workspace_name, &clients, &active_window)
        }
    }
}

#[derive(Debug, PartialEq, Eq)]
enum MissAction {
    Spawn,
    FocusAny,
    Noop,
}

fn miss_action(toggle_spawns: bool, has_cwd: bool, has_any_existing: bool) -> MissAction {
    match (toggle_spawns, has_cwd, has_any_existing) {
        (true, true, _) => MissAction::Spawn,
        (true, false, true) => MissAction::FocusAny,
        (true, false, false) => MissAction::Noop,
        (false, _, true) => MissAction::FocusAny,
        (false, _, false) => MissAction::Noop,
    }
}

fn toggle_global(
    ws: &WorkspaceConfig,
    workspace_name: &str,
    clients: &[Client],
    spawn_on_miss: bool,
) -> Result<(), String> {
    if let Some(client) = find_any_window(clients, ws) {
        focus_and_show(workspace_name, &client.address)
    } else if spawn_on_miss {
        spawn_and_wait(ws, workspace_name, None)
    } else {
        Ok(())
    }
}

fn toggle_with_cwd(
    ws: &WorkspaceConfig,
    workspace_name: &str,
    clients: &[Client],
    active_window: &ActiveWindow,
    spawn_on_miss: bool,
) -> Result<(), String> {
    let cwd = context::detect_cwd(active_window);

    if let Some(ref cwd_path) = cwd {
        let cwd_str = cwd_path.to_string_lossy();
        let title = build_context_title(ws.title_prefix.as_deref(), &cwd_str);

        if let Some(client) =
            find_window_by_class_and_title(clients, &ws.window_class, &title)
        {
            return focus_and_show(workspace_name, &client.address);
        }

        if spawn_on_miss {
            return spawn_and_wait(ws, workspace_name, Some(&cwd_str));
        }
    }

    let has_any = find_any_window(clients, ws).is_some();
    match miss_action(spawn_on_miss, cwd.is_some(), has_any) {
        MissAction::FocusAny => {
            if let Some(client) = find_any_window(clients, ws) {
                focus_and_show(workspace_name, &client.address)?;
            }
            Ok(())
        }
        MissAction::Noop => Ok(()),
        MissAction::Spawn => unreachable!("spawn handled above when cwd is Some"),
    }
}

fn toggle_with_git_root(
    ws: &WorkspaceConfig,
    workspace_name: &str,
    clients: &[Client],
    active_window: &ActiveWindow,
) -> Result<(), String> {
    let cwd = match context::detect_cwd(active_window) {
        Some(cwd) => cwd,
        None => return Ok(()),
    };

    let git_root = match context::find_git_root(&cwd) {
        Some(root) => root,
        None => {
            notify::notify(notify::Urgency::Normal, "hyprspace", "Not a git repo");
            return Ok(());
        }
    };

    let root_str = git_root.to_string_lossy();
    let title = build_context_title(ws.title_prefix.as_deref(), &root_str);

    if let Some(client) =
        find_window_by_class_and_title(clients, &ws.window_class, &title)
    {
        return focus_and_show(workspace_name, &client.address);
    }

    spawn_and_wait(ws, workspace_name, Some(&root_str))
}

fn detect_context(ws: &WorkspaceConfig, active_window: &ActiveWindow) -> Option<String> {
    match ws.context_type {
        ContextType::None => Some(String::new()),
        ContextType::Cwd => {
            context::detect_cwd(active_window).map(|p| p.to_string_lossy().into_owned())
        }
        ContextType::GitRoot => {
            let cwd = context::detect_cwd(active_window)?;
            context::find_git_root(&cwd).map(|p| p.to_string_lossy().into_owned())
        }
    }
}

fn focus_and_show(workspace_name: &str, address: &str) -> Result<(), String> {
    hyprctl::dispatch_show_and_focus(workspace_name, address)
}

fn spawn_and_wait(
    ws: &WorkspaceConfig,
    workspace_name: &str,
    context: Option<&str>,
) -> Result<(), String> {
    let context_id = context.unwrap_or(workspace_name);
    let _lock = match SpawnLock::try_acquire(context_id) {
        Some(lock) => lock,
        None => return Ok(()),
    };

    let title = context
        .map(|ctx| build_context_title(ws.title_prefix.as_deref(), ctx))
        .unwrap_or_default();

    let cmd = interpolate_command(&ws.spawn_command, &title, context.unwrap_or(""));

    let pre_spawn_addrs: HashSet<String> = get_clients()
        .map(|clients| snapshot_matching_addrs(&clients, ws))
        .unwrap_or_default();

    dispatch_toggle_special(workspace_name)?;

    if cmd.is_empty() {
        return Err("Empty spawn command".to_string());
    }
    let mut process = ProcessCommand::new(&cmd[0]);
    process
        .args(&cmd[1..])
        .stdin(std::process::Stdio::null())
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null());
    apply_injected_env(&mut process, ws, context);
    process
        .spawn()
        .map_err(|e| format!("Failed to spawn '{}': {}", cmd[0], e))?;

    let deadline = Instant::now() + Duration::from_secs(2);
    while Instant::now() < deadline {
        if let Ok(clients) = get_clients() {
            if let Some(addr) = pick_new_window(&clients, ws, &title, &pre_spawn_addrs) {
                let _ = dispatch_focus_window(&addr);
                return Ok(());
            }
        }
        thread::sleep(Duration::from_millis(16));
    }

    notify::notify(
        notify::Urgency::Normal,
        "hyprspace",
        &format!("Spawn timeout for {}", workspace_name),
    );
    Ok(())
}

fn pick_new_window(
    clients: &[Client],
    ws: &WorkspaceConfig,
    title: &str,
    pre_spawn: &HashSet<String>,
) -> Option<String> {
    clients
        .iter()
        .filter(|c| {
            c.class == ws.window_class || ws.extra_classes.iter().any(|e| e == &c.class)
        })
        .filter(|c| title.is_empty() || c.initial_title == title)
        .map(|c| c.address.clone())
        .find(|addr| !pre_spawn.contains(addr))
}

fn snapshot_matching_addrs(clients: &[Client], ws: &WorkspaceConfig) -> HashSet<String> {
    clients
        .iter()
        .filter(|c| {
            c.class == ws.window_class || ws.extra_classes.iter().any(|e| e == &c.class)
        })
        .map(|c| c.address.clone())
        .collect()
}

fn find_any_window<'a>(clients: &'a [Client], ws: &WorkspaceConfig) -> Option<&'a Client> {
    let matches = hyprctl::find_windows_by_class(clients, &ws.window_class);
    if let Some(client) = matches.into_iter().next() {
        return Some(client);
    }
    for extra_class in &ws.extra_classes {
        let matches = hyprctl::find_windows_by_class(clients, extra_class);
        if let Some(client) = matches.into_iter().next() {
            return Some(client);
        }
    }
    None
}

fn build_context_title(title_prefix: Option<&str>, context_path: &str) -> String {
    match title_prefix {
        Some(prefix) => format!("{}{}", prefix, context_path),
        None => context_path.to_string(),
    }
}

fn interpolate_command(command: &[String], title: &str, context: &str) -> Vec<String> {
    command
        .iter()
        .map(|arg| arg.replace("{title}", title).replace("{context}", context))
        .collect()
}

fn apply_injected_env(cmd: &mut ProcessCommand, ws: &WorkspaceConfig, context: Option<&str>) {
    if let Some(tag) = ws.modal_tag.as_deref() {
        cmd.env("HYPRSPACE_MODAL", tag);
    }
    if ws.inject_parent_nvim {
        if let Some(ctx) = context {
            if let Some(sock) = nvim_parent::resolve(ctx) {
                cmd.env("NVIM", sock);
            }
        }
    }
    for key in &ws.pass_env {
        if let Ok(val) = std::env::var(key) {
            cmd.env(key, val);
        }
    }
}
