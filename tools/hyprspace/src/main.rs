mod config;
mod context;
mod eject;
mod hyprctl;
mod lock;
mod notify;
mod nvim_parent;
mod scratchpads;
mod watch;
mod workspace;

use clap::{Parser, Subcommand};

#[derive(Parser)]
#[command(name = "hyprspace")]
#[command(about = "Hyprland special workspace manager")]
struct Cli {
    #[command(subcommand)]
    command: Command,
}

#[derive(Subcommand)]
enum Command {
    #[command(about = "Context-aware show/hide of a special workspace")]
    Toggle {
        #[arg(help = "Name of the workspace to toggle")]
        workspace: String,
    },
    #[command(about = "Ensure a workspace is visible and focused, spawning on miss")]
    Open {
        #[arg(help = "Name of the workspace to open")]
        workspace: String,
    },
    #[command(about = "Explicitly spawn a new instance in a special workspace")]
    Spawn {
        #[arg(help = "Name of the workspace to spawn into")]
        workspace: String,
    },
    #[command(about = "Bare togglespecialworkspace (no context logic)")]
    Raw {
        #[arg(help = "Name of the workspace to toggle")]
        workspace: String,
    },
    #[command(about = "List configured workspaces")]
    List,
    #[command(about = "Dismiss all pyprland scratchpads")]
    DismissScratchpads,
    #[command(about = "Auto-eject stray windows from managed special workspaces")]
    Watch,
    #[command(about = "Eject the focused window from its special workspace")]
    Eject,
}

fn main() {
    let cli = Cli::parse();

    match cli.command {
        Command::Toggle { workspace } => {
            let config = config::Config::load().unwrap_or_else(|e| {
                eprintln!("hyprspace: {}", e);
                std::process::exit(1);
            });
            if let Err(e) = workspace::toggle(&workspace, &config) {
                notify::notify(notify::Urgency::Critical, "hyprspace", &e);
                std::process::exit(1);
            }
        }
        Command::Open { workspace } => {
            let config = config::Config::load().unwrap_or_else(|e| {
                eprintln!("hyprspace: {}", e);
                std::process::exit(1);
            });
            if let Err(e) = workspace::open(&workspace, &config) {
                notify::notify(notify::Urgency::Critical, "hyprspace", &e);
                std::process::exit(1);
            }
        }
        Command::Spawn { workspace } => {
            let config = config::Config::load().unwrap_or_else(|e| {
                eprintln!("hyprspace: {}", e);
                std::process::exit(1);
            });
            if let Err(e) = workspace::spawn(&workspace, &config) {
                notify::notify(notify::Urgency::Critical, "hyprspace", &e);
                std::process::exit(1);
            }
        }
        Command::Raw { workspace } => {
            if let Err(e) = workspace::raw(&workspace) {
                notify::notify(notify::Urgency::Critical, "hyprspace", &e);
                std::process::exit(1);
            }
        }
        Command::List => {
            let config = config::Config::load().unwrap_or_else(|e| {
                eprintln!("hyprspace: {}", e);
                std::process::exit(1);
            });
            let mut names: Vec<&String> = config.workspaces.keys().collect();
            names.sort();
            for name in names {
                println!("{}", name);
            }
        }
        Command::DismissScratchpads => {
            let config = config::Config::load().unwrap_or_else(|e| {
                eprintln!("hyprspace: {}", e);
                std::process::exit(1);
            });
            scratchpads::dismiss_all(&config.scratchpads.names);
        }
        Command::Watch => {
            let config = config::Config::load().unwrap_or_else(|e| {
                eprintln!("hyprspace: {}", e);
                std::process::exit(1);
            });
            if let Err(e) = watch::run(&config) {
                eprintln!("hyprspace watch: {}", e);
                std::process::exit(1);
            }
        }
        Command::Eject => {
            let config = config::Config::load().unwrap_or_else(|e| {
                eprintln!("hyprspace: {}", e);
                std::process::exit(1);
            });
            if let Err(e) = eject::run(&config) {
                notify::notify(notify::Urgency::Critical, "hyprspace", &e);
                std::process::exit(1);
            }
        }
    }
}
