// SPDX-License-Identifier: GPL-3.0-or-later

use std::ffi::CString;
use std::fs;
use std::path::Path;
use std::process::Command;

#[derive(Default, Clone)]
pub struct Settings {
    pub locale: Option<String>,
    pub keymap: Option<String>,
    pub timezone: Option<String>,
    pub hostname: Option<String>,
}

impl Settings {
    pub fn is_complete(&self) -> bool {
        self.locale.is_some()
            && self.keymap.is_some()
            && self.timezone.is_some()
            && self.hostname.is_some()
    }
}

// --- Validation ------------------------------------------------------------

pub fn valid_locale(locale: &str) -> bool {
    if locale.is_empty() || locale.len() > 128 {
        return false;
    }
    if locale == "C" || locale == "POSIX" {
        return true;
    }
    if !locale
        .chars()
        .all(|c| c.is_ascii_alphanumeric() || matches!(c, '_' | '.' | '-' | '@'))
    {
        return false;
    }
    // en_US.UTF-8 -> the glibc source lives in /usr/share/i18n/locales/en_US
    let base = locale.split('.').next().unwrap_or(locale);
    Path::new("/usr/share/i18n/locales").join(base).is_file()
}

/// The syntactic part of keymap validation, independent of which keymaps
/// happen to be installed. Keep this in lockstep with the engine's validator:
/// a value containing '/', whitespace or control characters must not be
/// probed as a path or written to /etc/vconsole.conf.
fn keymap_charset_ok(keymap: &str) -> bool {
    !keymap.is_empty()
        && keymap.len() <= 64
        && keymap
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, '_' | '-'))
}

pub fn valid_keymap(keymap: &str) -> bool {
    if !keymap_charset_ok(keymap) {
        return false;
    }
    for dir in ["/usr/lib/kbd/keymaps/xkb", "/usr/lib/kbd/keymaps/legacy"] {
        if Path::new(dir).join(format!("{keymap}.map.gz")).is_file() {
            return true;
        }
    }
    false
}

/// The `KEYMAP=` value from a vconsole.conf body, if it is syntactically
/// valid. Existence is checked when the value is actually applied.
fn parse_vconsole_keymap(conf: &str) -> Option<String> {
    conf.lines().find_map(|line| {
        let value = line.strip_prefix("KEYMAP=")?.trim().trim_matches('"');
        keymap_charset_ok(value).then(|| value.to_owned())
    })
}

/// The keyboard layout in effect at the console, used to preselect the list
/// instead of dropping the user on an arbitrary entry. UEFI does not expose
/// the firmware's layout to the OS, so this is the best available proxy: the
/// configured vconsole keymap, else the kernel's compiled-in default `us`
/// (also the near-universal firmware default).
pub fn default_keymap() -> Option<String> {
    if let Ok(conf) = fs::read_to_string("/etc/vconsole.conf") {
        if let Some(keymap) = parse_vconsole_keymap(&conf) {
            return Some(keymap);
        }
    }
    if valid_keymap("us") {
        return Some("us".to_owned());
    }
    list_keymaps().into_iter().next()
}

/// The hostname the machine already has. systemd expands the `?` wildcards
/// in `DEFAULT_HOSTNAME` from the machine ID at boot, so this is a concrete,
/// stable per-machine default; offering it lets the user edit rather than
/// invent one.
pub fn default_hostname() -> Option<String> {
    let name = fs::read_to_string("/proc/sys/kernel/hostname").ok()?;
    let name = name.trim();
    valid_hostname(name).then(|| name.to_owned())
}

pub fn valid_timezone(zone: &str) -> bool {
    !zone.is_empty()
        && zone.split('/').all(|p| {
            !p.is_empty()
                && p.chars()
                    .all(|c| c.is_ascii_alphanumeric() || matches!(c, '_' | '-' | '+'))
        })
        && Path::new("/usr/share/zoneinfo").join(zone).is_file()
}

pub fn valid_hostname(hostname: &str) -> bool {
    !hostname.is_empty()
        && hostname.len() <= 253
        && hostname.split('.').all(|label| {
            !label.is_empty()
                && label.len() <= 63
                && label
                    .chars()
                    .next()
                    .is_some_and(|c| c.is_ascii_alphanumeric())
                && label
                    .chars()
                    .last()
                    .is_some_and(|c| c.is_ascii_alphanumeric())
                && label.chars().all(|c| c.is_ascii_alphanumeric() || c == '-')
        })
}

pub fn valid_username(username: &str) -> bool {
    let mut chars = username.chars();
    match chars.next() {
        Some(c) if c.is_ascii_lowercase() || c == '_' => {}
        _ => return false,
    }
    // The 32-char cap mirrors the engine; without it the wizard marks an
    // over-long name available and the engine rejects it only after settings
    // have already been applied.
    username.len() <= 32
        && chars.all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '_' || c == '-')
}

/// Usernames that must never be assigned to the admin account, even though
/// they may not exist as a user yet (e.g. system names that are not in
/// /etc/passwd).
const RESERVED_USERNAMES: &[&str] = &["root", "operator"];

/// Is this one of the names the admin account must never take? Kept separate
/// from the passwd and /home probes so the policy can be tested independently
/// of the host the tests happen to run on.
pub fn reserved_username(username: &str) -> bool {
    RESERVED_USERNAMES.contains(&username)
}

/// Is the username already taken — either reserved, an existing account, or
/// an existing /home directory?
pub fn username_taken(username: &str) -> bool {
    if reserved_username(username) {
        return true;
    }
    if let Ok(name) = CString::new(username) {
        // Safety: getpwnam reads a NUL-terminated struct from the caller.
        unsafe {
            if !libc::getpwnam(name.as_ptr()).is_null() {
                return true;
            }
        }
    }
    Path::new("/home").join(username).exists()
}

/// Is the username available (valid format and not taken) for the admin user?
pub fn username_available(username: &str) -> bool {
    valid_username(username) && !username_taken(username)
}

/// Human-readable summary of a password's strength, used to gate the admin
/// user form and to print live zxcvbn feedback while typing.
pub struct PasswordInfo {
    /// zxcvbn score, 0-4.
    pub score: u8,
    /// True when the password clears the policy (min length + zxcvbn >= 3).
    pub strong: bool,
    /// Estimated online crack time (rate-limited, 100/hour), humanized.
    pub crack_time: String,
    /// zxcvbn warning + suggestions as plain strings.
    pub feedback: Vec<String>,
}

pub fn password_info(password: &str, user_inputs: &[&str]) -> PasswordInfo {
    let entropy = zxcvbn::zxcvbn(password, user_inputs);
    let score = entropy.score() as u8;
    let mut feedback = Vec::new();
    if let Some(fb) = entropy.feedback() {
        if let Some(warning) = fb.warning() {
            feedback.push(warning.to_string());
        }
        for suggestion in fb.suggestions() {
            feedback.push(suggestion.to_string());
        }
    }
    PasswordInfo {
        score,
        strong: password.chars().count() >= 8 && score >= 3,
        crack_time: entropy
            .crack_times()
            .online_throttling_100_per_hour()
            .to_string(),
        feedback,
    }
}

// --- Candidate lists -------------------------------------------------------

pub fn list_locales() -> Vec<String> {
    if let Ok(out) = Command::new("localectl").arg("list-locales").output() {
        if out.status.success() {
            return String::from_utf8_lossy(&out.stdout)
                .lines()
                .map(str::trim)
                .filter(|s| !s.is_empty())
                .map(str::to_owned)
                .collect();
        }
    }
    let mut list = vec!["C".to_owned(), "POSIX".to_owned()];
    if let Ok(dir) = fs::read_dir("/usr/share/i18n/locales") {
        for e in dir.flatten() {
            let name = e.file_name().to_string_lossy().into_owned();
            if !name.contains('.') {
                list.push(name);
            }
        }
    }
    list.sort();
    list
}

pub fn list_keymaps() -> Vec<String> {
    if let Ok(out) = Command::new("localectl").arg("list-keymaps").output() {
        if out.status.success() {
            return String::from_utf8_lossy(&out.stdout)
                .lines()
                .map(str::trim)
                .filter(|s| !s.is_empty())
                .map(str::to_owned)
                .collect();
        }
    }
    let mut list = Vec::new();
    for dir in ["/usr/lib/kbd/keymaps/xkb", "/usr/lib/kbd/keymaps/legacy"] {
        if let Ok(rd) = fs::read_dir(dir) {
            for e in rd.flatten() {
                if let Some(name) = e.file_name().to_string_lossy().strip_suffix(".map.gz") {
                    list.push(name.to_owned());
                }
            }
        }
    }
    list.sort();
    list.dedup();
    list
}

pub fn list_timezones() -> Vec<String> {
    let mut list = Vec::new();
    walk_zoneinfo(Path::new("/usr/share/zoneinfo"), "", &mut list);
    list.into_iter()
        .map(|z| z.trim_start_matches('/').to_owned())
        .collect()
}

fn walk_zoneinfo(dir: &Path, prefix: &str, out: &mut Vec<String>) {
    let Ok(rd) = fs::read_dir(dir) else {
        return;
    };
    let mut entries: Vec<_> = rd.flatten().collect();
    entries.sort_by_key(|e| e.file_name());
    for e in entries {
        let name = e.file_name().to_string_lossy().into_owned();
        if name == "posix" || name == "right" || name.starts_with('.') {
            continue;
        }
        let full = format!("{prefix}/{name}");
        if e.path().is_dir() {
            walk_zoneinfo(&e.path(), &full, out);
        } else {
            out.push(full);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn usernames() {
        assert!(valid_username("bob"));
        assert!(valid_username("_service"));
        assert!(valid_username("a-b_1"));
        assert!(!valid_username("Bob"));
        assert!(!valid_username("-lead"));
        assert!(!valid_username("1st"));
        assert!(!valid_username(""));
        assert!(!valid_username("with space"));
        assert!(!valid_username("a".repeat(33).as_str()));
        assert!(valid_username("a".repeat(32).as_str()));
    }

    #[test]
    fn hostnames() {
        assert!(valid_hostname("operator-aaaa-1111"));
        assert!(valid_hostname("foo.bar.example"));
        assert!(!valid_hostname("-lead"));
        assert!(!valid_hostname("trail-"));
        assert!(!valid_hostname("under_score"));
        assert!(!valid_hostname(""));
        assert!(!valid_hostname("a..b"));
    }

    #[test]
    fn timezones() {
        assert!(valid_timezone("UTC"));
        assert!(valid_timezone("America/New_York"));
        assert!(valid_timezone("Europe/Berlin"));
        assert!(!valid_timezone("not/a/zone"));
        assert!(!valid_timezone("../etc/passwd"));
        assert!(!valid_timezone(""));
    }

    #[test]
    fn locales() {
        assert!(valid_locale("C"));
        assert!(valid_locale("POSIX"));
        assert!(!valid_locale("../../etc/passwd"));
        assert!(!valid_locale(""));
    }

    #[test]
    fn keymaps_reject_bad_charset() {
        // Rejected before the existence probe, regardless of the host tree.
        assert!(!valid_keymap("../etc/passwd"));
        assert!(!valid_keymap("us intl"));
        assert!(!valid_keymap(".hidden"));
        assert!(!valid_keymap(""));
        assert!(!valid_keymap("a".repeat(65).as_str()));
    }

    #[test]
    fn vconsole_keymap_parsing() {
        // The first valid KEYMAP wins; quoted values and junk are tolerated.
        assert_eq!(
            parse_vconsole_keymap("FONT=latarcyrheb-sun16\nKEYMAP=uk\n"),
            Some("uk".to_owned())
        );
        assert_eq!(
            parse_vconsole_keymap("KEYMAP=\"de\"\n"),
            Some("de".to_owned())
        );
        assert_eq!(parse_vconsole_keymap("KEYMAP=../etc/passwd\n"), None);
        assert_eq!(parse_vconsole_keymap("FONT=foo\n"), None);
    }

    #[test]
    fn usernames_taken() {
        // The reserved-name policy must hold regardless of whether the
        // account exists on the machine running the tests: getpwnam would
        // answer for `operator` on a host that has that user, so check the
        // policy itself before the combined predicate.
        assert!(reserved_username("root"));
        assert!(reserved_username("operator"));
        assert!(!reserved_username("operator-aaaa-1111"));
        assert!(username_taken("root"));
        assert!(username_taken("operator"));
        // Existing system users are taken.
        assert!(username_taken("nobody"));
        // Unknown names are available.
        assert!(!username_taken("operator-aaaa-1111"));
    }

    #[test]
    fn usernames_available() {
        assert!(username_available("operator-aaaa-1111"));
        assert!(username_available("_zzq-test-admin"));
        assert!(username_available("zzq-test-a-b-1"));
        assert!(!username_available("Bob"));
        assert!(!username_available("-lead"));
        assert!(!username_available(""));
    }

    #[test]
    fn passwords() {
        assert!(!password_info("", &[]).strong);
        assert!(!password_info("password", &[]).strong); // common, weak
        assert!(password_info("correcthorsebatterystaple", &[]).strong);
        assert!(password_info("r0sebudmaelstrom11/20/91aaaa", &[]).strong);
    }

    #[test]
    fn password_feedback() {
        let info = password_info("password", &[]);
        assert!(info.score <= 2);
        assert!(!info.feedback.is_empty());
        let info = password_info("r0sebudmaelstrom11/20/91aaaa", &[]);
        assert_eq!(info.score, 4);
    }
}
