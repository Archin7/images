// SPDX-License-Identifier: GPL-3.0-or-later

use crate::fl;
use crate::homed;
use cosmic::iced::alignment::{Horizontal, Vertical};
use cosmic::iced::Length;
use cosmic::prelude::*;
use cosmic::widget;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Step {
    Welcome,
    Account,
    Creating,
    Done,
}

pub struct AppModel {
    core: cosmic::Core,
    step: Step,
    username: String,
    password: String,
    confirm: String,
    error: Option<String>,
}

#[derive(Debug, Clone)]
pub enum Message {
    UsernameChanged(String),
    PasswordChanged(String),
    ConfirmChanged(String),
    AccountCreated,
    CreateError(String),
    Exit,
}

impl cosmic::Application for AppModel {
    type Executor = cosmic::executor::Default;
    type Flags = ();
    type Message = Message;

    const APP_ID: &'static str = "com.operatorlinux.first-setup";

    fn core(&self) -> &cosmic::Core {
        &self.core
    }

    fn core_mut(&mut self) -> &mut cosmic::Core {
        &mut self.core
    }

    fn init(core: cosmic::Core, _flags: Self::Flags) -> (Self, Task<cosmic::Action<Self::Message>>) {
        let app = AppModel {
            core,
            step: Step::Welcome,
            username: String::new(),
            password: String::new(),
            confirm: String::new(),
            error: None,
        };
        (app, Task::none())
    }

    fn view(&self) -> Element<'_, Self::Message> {
        let space = cosmic::theme::spacing().space_l;
        let content: Element<_> = match self.step {
            Step::Welcome => widget::column::with_capacity(3)
                .push(widget::text::title1(fl!("welcome-title")))
                .push(widget::text::body(fl!("welcome-description")))
                .push(
                    widget::button::text(fl!("welcome-start"))
                        .on_press(Message::Exit),
                )
                .align_x(Horizontal::Center)
                .spacing(space)
                .into(),

            Step::Account => {
                let mut col = widget::column::with_capacity(5).spacing(space);
                col = col.push(widget::text::title1(fl!("account-title")));

                if let Some(ref err) = self.error {
                    col = col.push(widget::text::body(err.clone()));
                }

                col = col.push(
                    widget::column::with_capacity(3).spacing(space).push(
                        widget::text_input("", &self.username)
                            .label(fl!("account-username"))
                            .on_input(Message::UsernameChanged),
                    ),
                );
                col = col.push(
                    widget::text_input("", &self.password)
                        .label(fl!("account-password"))
                        .password()
                        .on_input(Message::PasswordChanged),
                );
                col = col.push(
                    widget::text_input("", &self.confirm)
                        .label(fl!("account-confirm"))
                        .password()
                        .on_input(Message::ConfirmChanged),
                );

                let can_proceed = !self.username.is_empty()
                    && !self.password.is_empty()
                    && !self.confirm.is_empty();

                col = col.push(
                    widget::row::with_capacity(2)
                        .push(
                            widget::button::text(fl!("account-back"))
                                .on_press(Message::Exit),
                        )
                        .push(
                            widget::button::text(fl!("account-create"))
                                .on_press_maybe(if can_proceed {
                                    Some(Message::Exit)
                                } else {
                                    None
                                }),
                        )
                        .spacing(space),
                );

                col.align_x(Horizontal::Center).into()
            }

            Step::Creating => widget::column::with_capacity(2)
                .push(widget::text::title1(fl!("creating-title")))
                .push(widget::text::body(fl!("creating-status")))
                .align_x(Horizontal::Center)
                .spacing(space)
                .into(),

            Step::Done => widget::column::with_capacity(3)
                .push(widget::text::title1(fl!("done-title")))
                .push(widget::text::body(fl!("done-description")))
                .push(
                    widget::button::text(fl!("done-finish"))
                        .on_press(Message::Exit),
                )
                .align_x(Horizontal::Center)
                .spacing(space)
                .into(),
        };

        widget::container(content)
            .width(400)
            .height(Length::Fill)
            .apply(widget::container)
            .width(Length::Fill)
            .align_x(Horizontal::Center)
            .align_y(Vertical::Center)
            .into()
    }

    fn update(&mut self, message: Self::Message) -> Task<cosmic::Action<Self::Message>> {
        match message {
            Message::UsernameChanged(s) => self.username = s,
            Message::PasswordChanged(s) => self.password = s,
            Message::ConfirmChanged(s) => self.confirm = s,

            Message::Exit => match self.step {
                Step::Welcome => {
                    self.step = Step::Account;
                }
                Step::Account => {
                    self.error = None;
                    if self.password != self.confirm {
                        self.error = Some(fl!("account-error-mismatch"));
                    } else if self.username.is_empty()
                        || self.password.is_empty()
                        || self.confirm.is_empty()
                    {
                        self.error = Some(fl!("account-error-empty"));
                    } else {
                        self.step = Step::Creating;
                        let username = self.username.clone();
                        let password = self.password.clone();
                        return cosmic::task::future(async move {
                            match tokio::task::spawn_blocking(move || {
                                homed::create_user(&username, &password)
                            })
                            .await
                            .unwrap()
                            {
                                Ok(()) => Message::AccountCreated,
                                Err(e) => Message::CreateError(e),
                            }
                        });
                    }
                }
                Step::Done => {
                    std::process::exit(0);
                }
                Step::Creating => {}
            },

            Message::AccountCreated => {
                self.step = Step::Done;
            }
            Message::CreateError(e) => {
                self.step = Step::Account;
                self.error = Some(fl!("account-error-create", error = e));
            }
        }
        Task::none()
    }
}
