// SPDX-License-Identifier: GPL-3.0-or-later

mod app;
mod homed;
mod i18n;

fn main() -> cosmic::iced::Result {
    if homed::users_exist() {
        std::fs::write(homed::FLAG_FILE, b"").ok();
        std::process::exit(0);
    }

    let requested_languages = i18n_embed::DesktopLanguageRequester::requested_languages();
    i18n::init(&requested_languages);

    let settings = cosmic::app::Settings::default().size_limits(
        cosmic::iced::Limits::NONE
            .min_width(360.0)
            .min_height(180.0),
    );

    cosmic::app::run::<app::AppModel>(settings, ())
}
