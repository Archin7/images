// SPDX-License-Identifier: GPL-3.0-or-later

//! GTK4/libadwaita UI for the first-setup wizard: a simple page stack
//! (Welcome → Account → Creating → Done). User creation runs off the main
//! thread through the shared operator-provision engine.

use std::rc::Rc;

use crate::users;
use gtk4::prelude::*;

const PAGE_WELCOME: &str = "welcome";
const PAGE_ACCOUNT: &str = "account";
const PAGE_CREATING: &str = "creating";
const PAGE_DONE: &str = "done";

struct Wizard {
    stack: gtk4::Stack,
    username: gtk4::Entry,
    password: gtk4::Entry,
    confirm: gtk4::Entry,
    error: gtk4::Label,
    create_btn: gtk4::Button,
}

fn show_page(stack: &gtk4::Stack, name: &str) {
    stack.set_visible_child_name(name);
}

fn account_error(error: &gtk4::Label, msg: &str) {
    error.set_label(msg);
    error.set_visible(!msg.is_empty());
}

fn update_create_button(w: &Wizard) {
    let ready = !w.username.text().is_empty()
        && !w.password.text().is_empty()
        && !w.confirm.text().is_empty();
    w.create_btn.set_sensitive(ready);
}

fn on_create(w: Rc<Wizard>) {
    let username = w.username.text().to_string();
    let password = w.password.text().to_string();
    let confirm = w.confirm.text().to_string();

    if !users::valid_username(&username) {
        account_error(
            &w.error,
            "Username must start with a lowercase letter and contain only letters, digits, _ or -.",
        );
        return;
    }
    if password.chars().count() < 8 {
        account_error(&w.error, "Password must be at least 8 characters.");
        return;
    }
    if password != confirm {
        account_error(&w.error, "Passwords do not match.");
        return;
    }

    account_error(&w.error, "");
    show_page(&w.stack, PAGE_CREATING);

    // The blocking engine call runs on a worker thread. The result comes
    // back over a std mpsc channel, polled from the main context with a
    // short timeout source (which is allowed to capture the widget Rc).
    let (sender, receiver) = std::sync::mpsc::channel();
    glib::timeout_add_local(
        std::time::Duration::from_millis(100),
        move || match receiver.try_recv() {
            Ok(Ok(())) => {
                show_page(&w.stack, PAGE_DONE);
                glib::ControlFlow::Break
            }
            Ok(Err(e)) => {
                account_error(&w.error, &format!("Could not create the user: {e}"));
                show_page(&w.stack, PAGE_ACCOUNT);
                glib::ControlFlow::Break
            }
            Err(std::sync::mpsc::TryRecvError::Empty) => glib::ControlFlow::Continue,
            Err(std::sync::mpsc::TryRecvError::Disconnected) => {
                account_error(&w.error, "User creation worker disappeared.");
                show_page(&w.stack, PAGE_ACCOUNT);
                glib::ControlFlow::Break
            }
        },
    );
    std::thread::spawn(move || {
        let _ = sender.send(users::create_user(&username, &password));
    });
}

fn page(label: &str, message: &str) -> gtk4::Box {
    let box_ = gtk4::Box::new(gtk4::Orientation::Vertical, 12);
    box_.set_halign(gtk4::Align::Center);
    box_.set_valign(gtk4::Align::Center);

    let title = gtk4::Label::new(Some(label));
    title.add_css_class("title-1");

    let body = gtk4::Label::new(Some(message));
    body.set_justify(gtk4::Justification::Center);
    body.set_wrap(true);
    body.set_max_width_chars(44);

    box_.append(&title);
    box_.append(&body);
    box_
}

pub fn run() -> glib::ExitCode {
    let app = libadwaita::Application::new(
        Some("com.operatorlinux.gnome-first-setup"),
        gio::ApplicationFlags::default(),
    );

    app.connect_activate(|app| {
        let window = gtk4::ApplicationWindow::new(app);
        window.set_title(Some("Operator First Setup"));
        window.set_default_size(520, 420);

        let stack = gtk4::Stack::new();
        stack.set_transition_type(gtk4::StackTransitionType::Crossfade);

        // --- Welcome ----------------------------------------------------
        let welcome = page(
            "Welcome to Operator",
            "Let's create the admin user for this machine.\n\n\
             Your home directory will be encrypted and unlocked automatically \
             when you sign in.",
        );
        let start = gtk4::Button::with_label("Start");
        start.add_css_class("suggested-action");
        welcome.append(&start);
        stack.add_named(&welcome, Some(PAGE_WELCOME));

        // --- Account -----------------------------------------------------
        let account = page("Create your account", "");

        let username = gtk4::Entry::new();
        username.set_placeholder_text(Some("Username"));
        username.set_width_chars(28);
        let password = gtk4::Entry::new();
        password.set_placeholder_text(Some("Password"));
        password.set_visibility(false);
        password.set_width_chars(28);
        let confirm = gtk4::Entry::new();
        confirm.set_placeholder_text(Some("Confirm password"));
        confirm.set_visibility(false);
        confirm.set_width_chars(28);

        let error = gtk4::Label::new(None);
        error.add_css_class("error");
        error.set_visible(false);
        error.set_wrap(true);
        error.set_max_width_chars(44);

        let back = gtk4::Button::with_label("Back");
        let create = gtk4::Button::with_label("Create account");
        create.add_css_class("suggested-action");
        create.set_sensitive(false);

        let row = gtk4::Box::new(gtk4::Orientation::Horizontal, 12);
        row.set_halign(gtk4::Align::Center);
        row.append(&back);
        row.append(&create);

        account.append(&username);
        account.append(&password);
        account.append(&confirm);
        account.append(&error);
        account.append(&row);
        stack.add_named(&account, Some(PAGE_ACCOUNT));

        // --- Creating ----------------------------------------------------
        let creating = page("Creating your account…", "");
        let spinner = gtk4::Spinner::new();
        spinner.start();
        creating.prepend(&spinner);
        stack.add_named(&creating, Some(PAGE_CREATING));

        // --- Done ---------------------------------------------------------
        let done = page(
            "You're all set",
            "Your account is ready. Sign in with your password to unlock \
             your encrypted home.",
        );
        let finish = gtk4::Button::with_label("Finish");
        finish.add_css_class("suggested-action");
        done.append(&finish);
        stack.add_named(&done, Some(PAGE_DONE));

        let wizard = Rc::new(Wizard {
            stack: stack.clone(),
            username: username.clone(),
            password: password.clone(),
            confirm: confirm.clone(),
            error: error.clone(),
            create_btn: create.clone(),
        });

        start.connect_clicked({
            let stack = stack.clone();
            move |_| show_page(&stack, PAGE_ACCOUNT)
        });

        back.connect_clicked({
            let stack = stack.clone();
            move |_| show_page(&stack, PAGE_WELCOME)
        });

        create.connect_clicked({
            let w = wizard.clone();
            move |_| on_create(w.clone())
        });

        {
            let w = wizard.clone();
            username.connect_changed(move |_| update_create_button(&w));
        }
        {
            let w = wizard.clone();
            password.connect_changed(move |_| update_create_button(&w));
        }
        {
            let w = wizard.clone();
            confirm.connect_changed(move |_| update_create_button(&w));
        }

        finish.connect_clicked({
            let window = window.clone();
            move |_| window.close()
        });

        let clamp = libadwaita::Clamp::new();
        clamp.set_maximum_size(520);
        clamp.set_tightening_threshold(480);
        clamp.set_child(Some(&stack));

        window.set_child(Some(&clamp));
        window.present();
    });

    app.run()
}
