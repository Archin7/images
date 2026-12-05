// SPDX-License-Identifier: GPL-3.0-or-later

//! Recovery-key enrollment for the first-boot wizard.
//!
//! On first boot the Operator volumes are LUKS (created by systemd-repart) and
//! already unlocked by the TPM, so we can enroll a human recovery key on each:
//! ask systemd-cryptenroll to generate one and add it as a new keyslot.
//! `systemd-cryptenroll --recovery-key` prints the freshly generated key to
//! stdout; we capture it and render key + QR inside the wizard so the user
//! can actually see and store it.
//!
//! Swap needs one as much as root does: `operator-pcrlock-enroll` removes the
//! value-based repart token from every Operator volume once the pcrlock token
//! carries the boot, and it refuses to do so while a volume has no recovery
//! keyslot, because a broken pcrlock policy would then leave the volume with no
//! way in at all.

use std::io;
use std::path::Path;
use std::process::{Command, Stdio};

/// The LUKS volumes systemd-repart creates, in the order keys are shown.
pub const VOLUMES: [&str; 2] = ["Operator-root", "Operator-swap"];

fn device(part: &str) -> String {
    format!("/dev/disk/by-partlabel/{part}")
}

/// Is the volume a LUKS volume at all? (If the machine boots from an
/// unencrypted disk, e.g. a live shell, there is nothing to enroll.)
fn is_luks(part: &str) -> bool {
    let path = device(part);
    if !Path::new(&path).exists() {
        return false;
    }
    Command::new("cryptsetup")
        .arg("isLuks")
        .arg(&path)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .map(|s| s.success())
        .unwrap_or(false)
}

/// Is a recovery key already enrolled? Mirrors the old script's
/// `luksDump | grep -qi systemd-recovery` check.
fn has_recovery_key(part: &str) -> bool {
    let Ok(out) = Command::new("cryptsetup")
        .arg("luksDump")
        .arg(device(part))
        .stdin(Stdio::null())
        .stderr(Stdio::null())
        .output()
    else {
        return false;
    };
    // cryptsetup 2.8 splits luksDump: the header goes to stdout, the token and
    // keyslot details (where systemd-recovery appears) go to stderr.
    let dump = format!(
        "{}{}",
        String::from_utf8_lossy(&out.stdout),
        String::from_utf8_lossy(&out.stderr)
    );
    dump.to_lowercase().contains("systemd-recovery")
}

/// The volumes that still need a recovery key.
pub fn missing() -> Vec<&'static str> {
    VOLUMES
        .into_iter()
        .filter(|part| is_luks(part) && !has_recovery_key(part))
        .collect()
}

/// Enroll a fresh recovery key on one volume and return the key as printed by
/// the tool. Unlocks the volume through the TPM (the same mechanism the initrd
/// used to unlock it), so no password is prompted.
pub fn enroll(part: &str) -> io::Result<String> {
    let dev = device(part);
    let out = Command::new("systemd-cryptenroll")
        .arg(&dev)
        .arg("--unlock-tpm2-device=auto")
        .arg("--recovery-key")
        .stdin(Stdio::null())
        .output()?;
    if !out.status.success() {
        let err = String::from_utf8_lossy(&out.stderr).trim().to_string();
        return Err(io::Error::other(format!(
            "systemd-cryptenroll failed for {part}: {err}"
        )));
    }
    let key = String::from_utf8_lossy(&out.stdout).trim().to_string();
    if key.is_empty() {
        return Err(io::Error::other(format!(
            "systemd-cryptenroll printed no recovery key for {part}"
        )));
    }
    Ok(key)
}
/// Split a recovery key into two display lines of four dash-separated groups
/// each. Tolerates unexpected group counts (short or long) so the wizard
/// never panics on unexpected tool output.
pub fn split_for_display(key: &str) -> (String, String) {
    let groups: Vec<&str> = key.split('-').collect();
    let split = groups.len().min(4);
    let line1 = groups[..split].join("-");
    let line2 = groups.get(split..).map(|g| g.join("-")).unwrap_or_default();
    (line1, line2)
}

#[cfg(test)]
mod tests {
    use super::split_for_display;

    // The recovery key format (8 groups of 8 modhex chars, dashed) never
    // changes; keep an eye on it here.
    #[test]
    fn recovery_key_shape() {
        let key: String = (0..8)
            .map(|i| format!("{}{}", if i > 0 { "-" } else { "" }, "cbdcefgh"))
            .collect();
        assert_eq!(key.len(), 8 * 8 + 7);
        assert_eq!(key.split('-').count(), 8);
        assert!(key.split('-').all(|g| g.len() == 8));

        let (line1, line2) = split_for_display(&key);
        assert_eq!(line1.split('-').count(), 4);
        assert_eq!(line2.split('-').count(), 4);
        assert_eq!(format!("{line1}-{line2}"), key);
    }

    #[test]
    fn split_tolerates_unexpected_shapes() {
        // Fewer than four groups must not panic and must round-trip.
        let (line1, line2) = split_for_display("abcd");
        assert_eq!(line1, "abcd");
        assert_eq!(line2, "");
        let (line1, line2) = split_for_display("a-b");
        assert_eq!(line1, "a-b");
        assert_eq!(line2, "");
        let (line1, line2) = split_for_display("");
        assert_eq!((line1.as_str(), line2.as_str()), ("", ""));
    }
}
