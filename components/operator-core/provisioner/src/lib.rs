// SPDX-License-Identifier: GPL-3.0-or-later

//! Operator first-boot provisioning engine.
//!
//! One implementation of everything "make this machine usable" means:
//! system settings, the admin account, and SSH keys. Consumers:
//!
//! - `operator-provision.service` (cosmic profile): headless credential
//!   runs — when provisioning credentials are present the admin user is
//!   created before greetd starts, so the greeter shows a login prompt
//!   instead of the graphical wizard.
//! - `operator-firstboot` (terminal wizard): validates/collects values in
//!   its TUI, then delegates every mutation to this engine's CLI.
//! - `operator-first-setup` (graphical wizard): calls `create-user`
//!   through sudo.

pub mod creds;
pub mod run;
pub mod settings;
pub mod user;

pub const BIN: &str = "operator-provision";

/// The shared helper binary's installed location inside the image.
pub const BIN_PATH: &str = "/usr/lib/operator/operator-provision";
