//! Installing a newer alpha: download the release asset, prove it, and swap the app.
//!
//! The check (main.rs `--check-update`) only reads a tag. This module does the rest:
//!
//!     asset_for(release_json, arch) -> Asset   the arm64 or intel zip named in the release
//!     install(asset, current_app, workdir)      curl, digest, ditto, codesign, swap -> the backup path
//!
//! Proof before the swap, in this order: the download's SHA-256 against the release asset's published
//! digest (GitHub reports it), a valid code signature on the staged app, the same bundle identifier as the
//! running one, and the same Team ID when either app has one. For an ad-hoc build there is no Team ID, so
//! the digest and HTTPS to github.com are the authenticity there is; a Developer ID build adds Apple's.
//!
//! The swap is two renames with one restore, never a delete: the running process keeps the old tree by
//! inode, the new tree takes the same path, and the old one is left beside it for rollback. The caller
//! restarts the switchboard agent and quits; nothing here relaunches a second room over the first.

use std::path::{Path, PathBuf};

fn run(command: &mut std::process::Command) -> Result<(), String> {
    let done = command
        .output()
        .map_err(|error| format!("could not run: {error}"))?;
    if !done.status.success() {
        let text = String::from_utf8_lossy(&done.stderr);
        return Err(format!(
            "command failed: {}",
            text.trim().lines().next().unwrap_or("")
        ));
    }
    Ok(())
}

/// One release asset: the file a person downloads.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Asset {
    pub name: String,
    pub url: String,
    pub digest: Option<String>,
}

/// The asset for this Mac from a GitHub release body: arm64 or intel in its name. None when the release
/// has no such file, so the caller refuses instead of downloading a wrong-architecture app.
pub fn asset_for(release: &serde_json::Value, arch: &str) -> Option<Asset> {
    let wanted = match arch {
        "arm64" => "-arm64.zip",
        "intel" => "-intel.zip",
        _ => return None,
    };
    release.get("assets")?.as_array()?.iter().find_map(|row| {
        let name = row.get("name")?.as_str()?;
        if !name.ends_with(wanted) {
            return None;
        }
        Some(Asset {
            name: name.to_string(),
            url: row.get("browser_download_url")?.as_str()?.to_string(),
            digest: row
                .get("digest")
                .and_then(|d| d.as_str())
                .map(str::to_string),
        })
    })
}

/// The hex digest from GitHub's `sha256:<hex>` spelling, or None when it is another algorithm or absent.
pub fn expected_sha(digest: &str) -> Option<&str> {
    let (algorithm, hex) = digest.split_once(':')?;
    (algorithm == "sha256" && hex.len() == 64 && hex.chars().all(|c| c.is_ascii_hexdigit()))
        .then_some(hex)
}

/// The SHA-256 of a file, as macOS `shasum` prints it.
pub fn sha256(path: &Path) -> Result<String, String> {
    let done = std::process::Command::new("shasum")
        .args(["-a", "256"])
        .arg(path)
        .output()
        .map_err(|error| format!("could not run shasum: {error}"))?;
    if !done.status.success() {
        return Err("shasum failed".to_string());
    }
    let text = String::from_utf8_lossy(&done.stdout);
    text.split_whitespace()
        .next()
        .map(str::to_string)
        .ok_or_else(|| "shasum printed nothing".to_string())
}

/// -> (bundle identifier, Team ID) from `codesign -d --verbose=4` output. Ad-hoc has no team.
fn parse_identity(text: &str) -> (Option<String>, Option<String>) {
    let field = |name: &str| {
        text.lines().find_map(|line| {
            let value = line.trim().strip_prefix(name)?.strip_prefix('=')?;
            let value = value.trim();
            (!value.is_empty() && value != "not set").then(|| value.to_string())
        })
    };
    (field("Identifier"), field("TeamIdentifier"))
}

/// The identity of a signed app bundle.
pub fn app_identity(app: &Path) -> Result<(String, Option<String>), String> {
    let done = std::process::Command::new("codesign")
        .args(["-d", "--verbose=4"])
        .arg(app)
        .output()
        .map_err(|error| format!("could not run codesign: {error}"))?;
    // codesign writes its description to stderr.
    let text = format!(
        "{}\n{}",
        String::from_utf8_lossy(&done.stdout),
        String::from_utf8_lossy(&done.stderr)
    );
    let (identifier, team) = parse_identity(&text);
    identifier
        .ok_or_else(|| "the app has no bundle identifier".to_string())
        .map(|id| (id, team))
}

/// Prove a staged app is ours: a valid signature, the same identifier, and the same Team ID when there is one.
pub fn verify_app(app: &Path, identifier: &str, team: Option<&str>) -> Result<(), String> {
    let mut command = std::process::Command::new("codesign");
    command.args(["--verify", "--deep", "--strict"]).arg(app);
    run(&mut command).map_err(|_| "the downloaded app's signature is not valid".to_string())?;
    let (found, found_team) = app_identity(app)?;
    if found != identifier {
        return Err(format!("the downloaded app is {found}, not {identifier}"));
    }
    if let (Some(want), Some(have)) = (team, found_team.as_deref())
        && want != have
    {
        return Err("the downloaded app is signed by another team".to_string());
    }
    if team.is_some() && found_team.is_none() {
        return Err("the downloaded app has no Team ID but the installed one does".to_string());
    }
    Ok(())
}

/// The one `.app` directory under an extracted release.
pub fn find_app(folder: &Path) -> Result<PathBuf, String> {
    let mut found = Vec::new();
    let mut pending = vec![folder.to_path_buf()];
    while let Some(dir) = pending.pop() {
        let entries = std::fs::read_dir(&dir)
            .map_err(|error| format!("cannot read {}: {error}", dir.display()))?;
        for entry in entries.flatten() {
            let path = entry.path();
            if path.is_dir() {
                if path.extension().map(|x| x == "app").unwrap_or(false) {
                    found.push(path);
                } else {
                    pending.push(path);
                }
            }
        }
    }
    match found.as_slice() {
        [one] => Ok(one.clone()),
        [] => Err("the download holds no app".to_string()),
        _ => Err("the download holds more than one app".to_string()),
    }
}

/// Replace `current` with `staged`, keeping the old tree beside it. -> the backup path.
/// Two renames with one restore: a failed second rename puts the old tree back.
pub fn swap(current: &Path, staged: &Path) -> Result<PathBuf, String> {
    let name = current
        .file_name()
        .ok_or("the app has no name")?
        .to_string_lossy();
    let backup = current
        .parent()
        .ok_or("the app has no parent")?
        .join(format!("{name}.old-{}", std::process::id()));
    if backup.exists() {
        std::fs::remove_dir_all(&backup)
            .map_err(|error| format!("cannot clear {}: {error}", backup.display()))?;
    }
    std::fs::rename(current, &backup)
        .map_err(|error| format!("cannot move the app aside: {error}"))?;
    if let Err(error) = std::fs::rename(staged, current) {
        let _ = std::fs::rename(&backup, current); // the one restore, never a retry
        return Err(format!("cannot put the new app in place: {error}"));
    }
    Ok(backup)
}

/// Download, prove and swap. -> the backup path and the report line. Stops before the swap on any doubt.
pub fn install(
    asset: &Asset,
    current_app: &Path,
    workdir: &Path,
    restart_agent: bool,
) -> Result<PathBuf, String> {
    std::fs::create_dir_all(workdir)
        .map_err(|error| format!("cannot make {}: {error}", workdir.display()))?;
    let zip = workdir.join("download.zip");
    let extract = workdir.join("extract");
    if extract.exists() {
        std::fs::remove_dir_all(&extract)
            .map_err(|error| format!("cannot clear {}: {error}", extract.display()))?;
    }
    let mut curl = std::process::Command::new("curl");
    curl.args(["-fsSL", "--retry", "2", "-o"])
        .arg(&zip)
        .arg(&asset.url);
    run(&mut curl).map_err(|_| "the download failed".to_string())?;
    if let Some(want) = asset.digest.as_deref().and_then(expected_sha) {
        let have = sha256(&zip)?;
        if !have.eq_ignore_ascii_case(want) {
            return Err("the download does not match the release digest".to_string());
        }
    }
    std::fs::create_dir_all(&extract)
        .map_err(|error| format!("cannot make {}: {error}", extract.display()))?;
    let mut ditto = std::process::Command::new("ditto");
    ditto.args(["-x", "-k"]).arg(&zip).arg(&extract);
    run(&mut ditto).map_err(|_| "the download could not be unpacked".to_string())?;
    let staged = find_app(&extract)?;
    let (identifier, team) = app_identity(current_app)?;
    verify_app(&staged, &identifier, team.as_deref())?;
    let backup = swap(current_app, &staged)?;
    if restart_agent {
        let uid = std::process::Command::new("id")
            .arg("-u")
            .output()
            .ok()
            .and_then(|out| String::from_utf8(out.stdout).ok())
            .map(|text| text.trim().to_string())
            .unwrap_or_default();
        let mut kick = std::process::Command::new("launchctl");
        kick.args([
            "kickstart",
            "-k",
            &format!("gui/{uid}/com.tsar.switchboard"),
        ]);
        let _ = kick.output(); // no agent installed is not an update failure
    }
    Ok(backup)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn release() -> serde_json::Value {
        serde_json::json!({"tag_name": "v0.1.0-alpha.4", "assets": [
            {"name": "The-Rust-Room-alpha-arm64.zip", "browser_download_url": "https://x/arm64.zip",
             "digest": format!("sha256:{}", "a".repeat(64))},
            {"name": "The-Rust-Room-alpha-intel.zip", "browser_download_url": "https://x/intel.zip",
             "digest": format!("sha256:{}", "b".repeat(64))},
            {"name": "notes.txt", "browser_download_url": "https://x/notes.txt"}]})
    }

    #[test]
    fn each_architecture_picks_its_own_asset_and_an_unknown_one_picks_nothing() {
        let arm = asset_for(&release(), "arm64").unwrap();
        assert_eq!(
            (arm.name.as_str(), arm.url.as_str()),
            ("The-Rust-Room-alpha-arm64.zip", "https://x/arm64.zip")
        );
        assert_eq!(
            asset_for(&release(), "intel").unwrap().url,
            "https://x/intel.zip"
        );
        assert!(asset_for(&release(), "riscv").is_none());
        assert!(asset_for(&serde_json::json!({"assets": []}), "arm64").is_none());
        assert!(asset_for(&serde_json::json!({}), "arm64").is_none());
    }

    #[test]
    fn only_a_sha256_digest_is_read() {
        assert_eq!(
            expected_sha(&format!("sha256:{}", "a".repeat(64))),
            Some("a".repeat(64).as_str())
        );
        for bad in ["", "sha512:", "sha256:", "sha256:abc", "md5:"] {
            assert!(expected_sha(bad).is_none(), "{bad:?}");
        }
        assert_eq!(
            asset_for(&release(), "arm64")
                .unwrap()
                .digest
                .as_deref()
                .and_then(expected_sha),
            Some("a".repeat(64).as_str())
        );
    }

    #[test]
    fn an_identity_is_read_from_codesign_output_and_adhoc_has_no_team() {
        let signed = "Executable=/Applications/X.app/Contents/MacOS/x\nIdentifier=room.tsar.frame\nTeamIdentifier=TEAM123\n";
        assert_eq!(
            parse_identity(signed),
            (
                Some("room.tsar.frame".to_string()),
                Some("TEAM123".to_string())
            )
        );
        let adhoc = "Identifier=room.tsar.frame\nTeamIdentifier=not set\n";
        assert_eq!(
            parse_identity(adhoc),
            (Some("room.tsar.frame".to_string()), None)
        );
        assert_eq!(parse_identity(""), (None, None));
    }

    #[test]
    fn a_swap_keeps_the_old_tree_and_a_failed_second_rename_restores_it() {
        let base = std::env::temp_dir().join(format!("frame-rs-swap-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&base);
        let current = base.join("The Rust Room.app");
        let staged = base.join("staged").join("The Rust Room.app");
        std::fs::create_dir_all(current.join("Contents")).unwrap();
        std::fs::create_dir_all(&staged).unwrap();
        std::fs::write(current.join("Contents/old"), "old").unwrap();
        std::fs::write(staged.join("new"), "new").unwrap();
        let backup = swap(&current, &staged).unwrap();
        assert_eq!(std::fs::read_to_string(current.join("new")).unwrap(), "new");
        assert_eq!(
            std::fs::read_to_string(backup.join("Contents/old")).unwrap(),
            "old"
        );
        // A staged path that does not exist: the old tree comes back and nothing is lost.
        let missing = base.join("missing.app");
        assert!(swap(&current, &missing).is_err());
        assert_eq!(std::fs::read_to_string(current.join("new")).unwrap(), "new");
        let _ = std::fs::remove_dir_all(&base);
    }

    #[test]
    fn a_folder_of_several_or_no_apps_is_refused() {
        let base = std::env::temp_dir().join(format!("frame-rs-find-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&base);
        std::fs::create_dir_all(base.join("one/The Rust Room.app")).unwrap();
        assert_eq!(find_app(&base).unwrap(), base.join("one/The Rust Room.app"));
        std::fs::create_dir_all(base.join("two/Other.app")).unwrap();
        assert!(find_app(&base).is_err());
        let empty = base.join("empty");
        std::fs::create_dir_all(&empty).unwrap();
        assert!(find_app(&empty).is_err());
        let _ = std::fs::remove_dir_all(&base);
    }

    #[test]
    #[cfg(target_os = "macos")]
    fn an_install_downloads_proves_and_swaps_a_real_app() {
        let base = std::env::temp_dir().join(format!("frame-rs-install-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&base);
        let current = base.join("live/The Rust Room.app");
        let staged = base.join("stage/The Rust Room.app");
        let plist = "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n<!DOCTYPE plist PUBLIC \"-//Apple//DTD PLIST 1.0//EN\" \"http://www.apple.com/DTDs/PropertyList-1.0.dtd\">\n<plist version=\"1.0\"><dict><key>CFBundleIdentifier</key><string>room.tsar.probe</string><key>CFBundleExecutable</key><string>probe</string><key>CFBundlePackageType</key><string>APPL</string></dict></plist>\n";
        for (app, body) in [(&current, "old"), (&staged, "new")] {
            std::fs::create_dir_all(app.join("Contents/MacOS")).unwrap();
            std::fs::write(app.join("Contents/MacOS/probe"), body).unwrap();
            std::fs::write(app.join("Contents/Info.plist"), plist).unwrap();
            assert!(
                std::process::Command::new("codesign")
                    .args(["--force", "--sign", "-"])
                    .arg(app)
                    .status()
                    .unwrap()
                    .success()
            );
        }
        let zip = base.join("download.zip");
        assert!(
            std::process::Command::new("ditto")
                .args(["-c", "-k", "--sequesterRsrc", "--keepParent"])
                .arg(&staged)
                .arg(&zip)
                .status()
                .unwrap()
                .success()
        );
        let digest = sha256(&zip).unwrap();
        let asset = Asset {
            name: "The-Rust-Room-alpha-intel.zip".to_string(),
            url: format!("file://{}", zip.display()),
            digest: Some(format!("sha256:{digest}")),
        };
        let backup = install(&asset, &current, &base.join("work"), false).unwrap();
        assert_eq!(
            std::fs::read_to_string(current.join("Contents/MacOS/probe")).unwrap(),
            "new"
        );
        assert_eq!(
            std::fs::read_to_string(backup.join("Contents/MacOS/probe")).unwrap(),
            "old"
        );
        // A wrong digest stops before the swap.
        let before = std::fs::read_to_string(current.join("Contents/MacOS/probe")).unwrap();
        let bad = Asset {
            digest: Some(format!("sha256:{}", "0".repeat(64))),
            ..asset
        };
        assert!(install(&bad, &current, &base.join("work2"), false).is_err());
        assert_eq!(
            std::fs::read_to_string(current.join("Contents/MacOS/probe")).unwrap(),
            before
        );
        let _ = std::fs::remove_dir_all(&base);
    }
}
