// SPDX-License-Identifier: GPL-3.0-or-later

//! Operator first-boot provisioning engine.
//!
//! One implementation of everything "make this machine usable" means:
//! system settings, the admin account, and SSH keys. The consumer is
//! `operator-firstboot` (the terminal wizard): it validates/collects values
//! in its TUI and delegates the mutations to this engine's CLI, and uses
//! the headless `run` path when everything was provisioned via credentials.

pub mod creds;
pub mod run;
pub mod settings;
pub mod user;

pub const BIN: &str = "operator-provision";

/// The shared helper binary's installed location inside the image.
pub const BIN_PATH: &str = "/usr/lib/operator/operator-provision";
