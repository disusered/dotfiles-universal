use serde::Deserialize;
use std::collections::HashMap;
use std::fs;

#[derive(Deserialize, Debug)]
pub struct Config {
    pub scratchpads: ScratchpadConfig,
    #[serde(default)]
    pub workspaces: HashMap<String, WorkspaceConfig>,
}

#[derive(Deserialize, Debug)]
pub struct ScratchpadConfig {
    pub names: Vec<String>,
}

#[derive(Deserialize, Debug)]
pub struct WorkspaceConfig {
    pub window_class: String,
    #[allow(dead_code)]
    pub window_title: Option<String>,
    pub title_prefix: Option<String>,
    #[serde(default)]
    pub context_type: ContextType,
    #[serde(default)]
    pub multi_instance: bool,
    #[serde(default = "default_true")]
    pub dismiss_scratchpads: bool,
    pub spawn_command: Vec<String>,
    #[serde(default)]
    pub extra_classes: Vec<String>,
    #[serde(default)]
    #[allow(dead_code)]
    pub spawn_via_desktop: bool,
    #[serde(default = "default_true")]
    pub toggle_spawns: bool,
    #[serde(default)]
    pub modal_tag: Option<String>,
    #[serde(default)]
    pub inject_parent_nvim: bool,
    #[serde(default)]
    pub pass_env: Vec<String>,
}

fn default_true() -> bool {
    true
}

#[derive(Deserialize, Debug, Default, PartialEq)]
#[serde(rename_all = "snake_case")]
pub enum ContextType {
    #[default]
    None,
    Cwd,
    GitRoot,
}

impl Config {
    pub fn load() -> Result<Self, String> {
        let path = std::env::var("HYPRSPACE_CONFIG").unwrap_or_else(|_| {
            let home = std::env::var("HOME").unwrap_or_default();
            format!("{}/.config/hyprspace/config.toml", home)
        });
        let content = fs::read_to_string(&path)
            .map_err(|e| format!("Failed to read config '{}': {}", path, e))?;
        toml::from_str(&content)
            .map_err(|e| format!("Failed to parse config '{}': {}", path, e))
    }

    pub fn get_workspace(&self, name: &str) -> Option<&WorkspaceConfig> {
        self.workspaces.get(name)
    }
}
