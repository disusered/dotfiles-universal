use std::fs;
use std::os::unix::fs::FileTypeExt;
use std::path::{Path, PathBuf};

use crate::context;

#[derive(Debug, serde::Deserialize)]
struct Entry {
    pid: i32,
    socket: String,
    git_root: String,
    started_at: i64,
}

pub fn resolve(context: &str) -> Option<PathBuf> {
    let git_root = context::find_git_root(Path::new(context))?;
    let git_root_str = git_root.to_string_lossy().into_owned();
    let entries = read_entries(&cache_dir())?;
    pick_earliest_alive(entries, &git_root_str).map(PathBuf::from)
}

fn cache_dir() -> PathBuf {
    let base = std::env::var("XDG_CACHE_HOME").ok().unwrap_or_else(|| {
        let home = std::env::var("HOME").unwrap_or_default();
        format!("{}/.cache", home)
    });
    PathBuf::from(base).join("nvim-servers")
}

fn read_entries(dir: &Path) -> Option<Vec<Entry>> {
    let rd = fs::read_dir(dir).ok()?;
    let mut out = Vec::new();
    for item in rd.flatten() {
        let path = item.path();
        if path.extension().and_then(|s| s.to_str()) != Some("json") {
            continue;
        }
        if let Ok(content) = fs::read_to_string(&path) {
            if let Ok(entry) = serde_json::from_str::<Entry>(&content) {
                out.push(entry);
            }
        }
    }
    Some(out)
}

fn pick_earliest_alive(mut entries: Vec<Entry>, git_root: &str) -> Option<String> {
    entries.retain(|e| e.git_root == git_root);
    entries.sort_by_key(|e| e.started_at);
    for entry in entries {
        if is_live_socket(&entry.socket) && is_live_pid(entry.pid) {
            return Some(entry.socket);
        }
    }
    None
}

fn is_live_socket(path: &str) -> bool {
    fs::metadata(path)
        .map(|m| m.file_type().is_socket())
        .unwrap_or(false)
}

fn is_live_pid(pid: i32) -> bool {
    Path::new(&format!("/proc/{}", pid)).exists()
}
