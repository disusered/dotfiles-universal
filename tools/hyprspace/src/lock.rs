use std::fs::{self, File};
use std::path::PathBuf;

use fs2::FileExt;

pub struct SpawnLock {
    file: File,
    path: PathBuf,
}

impl SpawnLock {
    pub fn try_acquire(context_id: &str) -> Option<Self> {
        let sanitized = context_id.replace(['/', ' '], "_");
        let path = PathBuf::from(format!("/tmp/hyprspace-{}.lock", sanitized));
        let file = File::create(&path).ok()?;
        file.try_lock_exclusive().ok()?;
        Some(SpawnLock { file, path })
    }
}

impl Drop for SpawnLock {
    fn drop(&mut self) {
        let _ = self.file.unlock();
        let _ = fs::remove_file(&self.path);
    }
}
