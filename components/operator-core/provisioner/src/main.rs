// SPDX-License-Identifier: GPL-3.0-or-later

//! CLI surface. Keep parsing hand-rolled: the crate deliberately has no
//! dependencies beyond libc.

use std::io;
use std::io::Read;
use std::process::ExitCode;

use operator_provision::{creds::Creds, run, settings, user};

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    match args.first().map(String::as_str) {
        Some("run") => cmd_run(),
        Some("create-user") => cmd_create_user(&args[1..]),
        Some("apply-settings") => cmd_apply_settings(&args[1..]),
        Some("install-ssh-keys") => cmd_install_ssh_keys(&args[1..]),
        _ => {
            eprintln!("{}", usage());
            ExitCode::FAILURE
        }
    }
}

fn usage() -> String {
    format!(
        "Usage:
  {bin} run
  {bin} create-user [--hashed] <username>   (password/hash on stdin)
  {bin} apply-settings [--locale L] [--keymap K] [--timezone TZ] [--hostname H]
  {bin} install-ssh-keys <username>

Headless provisioning reads systemd credentials from
$CREDENTIALS_DIRECTORY (set by ImportCredential= in the calling unit).
The create-user secret is read from stdin so it never appears in the
process table.
",
        bin = operator_provision::BIN
    )
}

fn cmd_run() -> ExitCode {
    match run::run_headless() {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("{bin}: {e}", bin = operator_provision::BIN);
            ExitCode::FAILURE
        }
    }
}

fn cmd_create_user(args: &[String]) -> ExitCode {
    let mut hashed = false;
    let mut positional: Vec<&str> = Vec::new();
    for arg in args {
        match arg.as_str() {
            "--hashed" => hashed = true,
            _ => positional.push(arg),
        }
    }
    let [username] = positional[..] else {
        eprintln!(
            "{bin}: create-user needs <username> (secret on stdin)",
            bin = operator_provision::BIN
        );
        return ExitCode::FAILURE;
    };

    // The secret arrives on stdin so it never lands in the process table
    // (the caller pipes it; see the wizards and run.rs).
    let secret = match read_secret_stdin() {
        Ok(s) => s,
        Err(e) => {
            eprintln!("{bin}: {e}", bin = operator_provision::BIN);
            return ExitCode::FAILURE;
        }
    };

    match user::create_user(username, &secret, hashed) {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("{bin}: {e}", bin = operator_provision::BIN);
            ExitCode::FAILURE
        }
    }
}

/// Read the create-user secret from stdin, dropping the trailing newline the
/// callers usually append.
fn read_secret_stdin() -> io::Result<String> {
    let mut buf = String::new();
    io::stdin().read_to_string(&mut buf)?;
    Ok(buf.trim_end_matches(['\r', '\n']).to_owned())
}

fn cmd_apply_settings(args: &[String]) -> ExitCode {
    let mut opts: Vec<(&str, &str)> = Vec::new();
    let mut it = args.iter();
    while let Some(flag) = it.next() {
        let Some(value) = it.next() else {
            eprintln!(
                "{bin}: missing value for {flag}",
                bin = operator_provision::BIN
            );
            return ExitCode::FAILURE;
        };
        opts.push((flag.as_str(), value));
    }

    // Strict: unlike `run`, an invalid explicit value is a caller bug.
    for (flag, value) in &opts {
        let ok = match *flag {
            "--locale" => settings::valid_locale(value),
            "--keymap" => settings::valid_keymap(value),
            "--timezone" => settings::valid_timezone(value),
            "--hostname" => settings::valid_hostname(value),
            _ => false,
        };
        if !ok {
            eprintln!(
                "{bin}: invalid or unknown: {flag} {value}",
                bin = operator_provision::BIN
            );
            return ExitCode::FAILURE;
        }
    }

    let apply = |r: io::Result<()>| r.map(|_| ()).map_err(|e| e.to_string());
    let result: Result<(), String> = opts.iter().try_for_each(|(flag, value)| {
        match *flag {
            "--locale" => apply(settings::set_locale(value)),
            "--keymap" => apply(settings::set_keymap(value)),
            "--timezone" => apply(settings::set_timezone(value)),
            "--hostname" => apply(settings::set_hostname(value)),
            _ => Ok(()), // already rejected above
        }
    });

    match result {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("{bin}: {e}", bin = operator_provision::BIN);
            ExitCode::FAILURE
        }
    }
}

fn cmd_install_ssh_keys(args: &[String]) -> ExitCode {
    let Some(username) = args.first() else {
        eprintln!(
            "{bin}: install-ssh-keys needs <username>",
            bin = operator_provision::BIN
        );
        return ExitCode::FAILURE;
    };
    let Some(creds) = Creds::from_env() else {
        eprintln!(
            "{bin}: CREDENTIALS_DIRECTORY not set",
            bin = operator_provision::BIN
        );
        return ExitCode::FAILURE;
    };

    match user::install_authorized_keys(&creds, username) {
        Ok(true) | Ok(false) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("{bin}: {e}", bin = operator_provision::BIN);
            ExitCode::FAILURE
        }
    }
}
