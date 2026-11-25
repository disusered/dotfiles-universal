use crate::config::Config;
use crate::hyprctl::{
    ActiveWindow, Monitor, dispatch_eject_to_workspace, find_monitor_with_special,
    get_active_window, get_monitors,
};

pub fn run(config: &Config) -> Result<(), String> {
    let win = get_active_window()?;
    let monitors = get_monitors()?;
    eject_window(&win, &monitors, config)
}

pub fn eject_window(
    win: &ActiveWindow,
    monitors: &[Monitor],
    config: &Config,
) -> Result<(), String> {
    let Some(ws_name) = hyprspace_special_name(&win.workspace.name, config) else {
        return Ok(());
    };

    let target_id = find_monitor_with_special(monitors, ws_name)
        .or_else(|| monitors.iter().find(|m| m.focused))
        .map(|m| m.active_workspace.id)
        .ok_or_else(|| "no target monitor".to_string())?;

    if win.address.is_empty() {
        return Err("active window has no address".to_string());
    }

    dispatch_eject_to_workspace(target_id, &win.address)?;
    Ok(())
}

fn hyprspace_special_name<'a>(ws_name: &'a str, config: &Config) -> Option<&'a str> {
    let stripped = ws_name.strip_prefix("special:")?;
    if config.workspaces.contains_key(stripped) {
        Some(stripped)
    } else {
        None
    }
}
