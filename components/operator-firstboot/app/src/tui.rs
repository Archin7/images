// SPDX-License-Identifier: GPL-3.0-or-later

use std::io::{self, Write};

use crossterm::cursor::{Hide, MoveTo, Show};
use crossterm::event::{Event, KeyCode, KeyEventKind, KeyModifiers};
use crossterm::style::{Print, PrintStyledContent, Stylize};
use crossterm::terminal::{disable_raw_mode, enable_raw_mode, Clear, ClearType};
use crossterm::{event, execute, queue, terminal};

use crate::settings::{self, Settings};
use crate::user::UserPlan;

const HEADER: &str = "Operator first boot";
const SUBTITLE: &str = "Configure your system";
const MENU_FOOTER: &str = "↑/↓ move · Enter edit · Esc abort";
const SELECT_FOOTER: &str = "↑/↓ move · type to filter · Enter pick · Esc back";
const INPUT_FOOTER: &str = "←/→ move cursor · Enter confirm · Esc cancel";

/// Raw-mode terminal guard: restores the console when dropped.
struct Term;

impl Term {
    fn enter() -> io::Result<Self> {
        enable_raw_mode()?;
        let mut stdout = io::stdout();
        execute!(stdout, Hide, Clear(ClearType::All), MoveTo(0, 0))?;
        Ok(Self)
    }

    fn leave(&self) -> io::Result<()> {
        let mut stdout = io::stdout();
        execute!(stdout, Show, Clear(ClearType::All), MoveTo(0, 0))?;
        disable_raw_mode()
    }
}

impl Drop for Term {
    fn drop(&mut self) {
        let _ = self.leave();
    }
}

fn size() -> (u16, u16) {
    let (cols, rows) = terminal::size().unwrap_or((80, 24));
    (cols.clamp(20, u16::MAX), rows.clamp(8, u16::MAX))
}

fn interrupted() -> io::Error {
    io::Error::new(io::ErrorKind::Interrupted, "aborted")
}

enum Key {
    Up,
    Down,
    Left,
    Right,
    Enter,
    Esc,
    Backspace,
    Char(char),
    CtrlC,
    Ignore,
}

fn read_key() -> io::Result<Key> {
    loop {
        let Event::Key(k) = event::read()? else {
            continue;
        };
        if k.kind != KeyEventKind::Press && k.kind != KeyEventKind::Repeat {
            continue;
        }
        return Ok(match k.code {
            KeyCode::Up => Key::Up,
            KeyCode::Down => Key::Down,
            KeyCode::Left => Key::Left,
            KeyCode::Right => Key::Right,
            KeyCode::Enter => Key::Enter,
            KeyCode::Esc => Key::Esc,
            KeyCode::Backspace => Key::Backspace,
            KeyCode::Char(c) if c == 'c' && k.modifiers.contains(KeyModifiers::CONTROL) => {
                Key::CtrlC
            }
            KeyCode::Char(c) => Key::Char(c),
            _ => Key::Ignore,
        });
    }
}

fn truncate(s: &str, max: usize) -> String {
    if s.len() <= max {
        s.to_owned()
    } else {
        let mut out: String = s.chars().take(max.saturating_sub(1)).collect();
        out.push('…');
        out
    }
}

/// Draw a bordered box spanning the whole screen.
fn draw_box(cols: u16, rows: u16) -> io::Result<()> {
    let mut stdout = io::stdout();
    queue!(stdout, Clear(ClearType::All))?;
    queue!(
        stdout,
        MoveTo(0, 0),
        Print('┌'),
        MoveTo(cols - 1, 0),
        Print('┐'),
        MoveTo(0, rows - 1),
        Print('└'),
        MoveTo(cols - 1, rows - 1),
        Print('┘'),
    )?;
    for x in 1..cols.saturating_sub(1) {
        queue!(stdout, MoveTo(x, 0), Print('─'), MoveTo(x, rows - 1), Print('─'))?;
    }
    for y in 1..rows.saturating_sub(1) {
        queue!(stdout, MoveTo(0, y), Print('│'), MoveTo(cols - 1, y), Print('│'))?;
    }
    Ok(())
}

fn put(row: u16, col: u16, text: &str, reverse: bool) -> io::Result<()> {
    let mut stdout = io::stdout();
    queue!(stdout, MoveTo(col, row))?;
    if reverse {
        queue!(stdout, PrintStyledContent(text.reverse()))?;
    } else {
        queue!(stdout, Print(text))?;
    }
    Ok(())
}

fn put_centered(row: u16, cols: u16, text: &str, reverse: bool) -> io::Result<()> {
    let x = cols.saturating_sub(text.len() as u16).saturating_div(2);
    put(row, x, text, reverse)
}

fn flush() -> io::Result<()> {
    io::stdout().flush()
}

// --- Wizard -----------------------------------------------------------------

#[derive(Clone, Copy)]
enum ItemKind {
    Locale,
    Keymap,
    Timezone,
    Hostname,
    User,
    Done,
}

const ITEMS: [(ItemKind, &str); 6] = [
    (ItemKind::Locale, "Locale"),
    (ItemKind::Keymap, "Keyboard layout"),
    (ItemKind::Timezone, "Time zone"),
    (ItemKind::Hostname, "Host name"),
    (ItemKind::User, "Admin user"),
    (ItemKind::Done, "Done"),
];

pub struct Wizard<'a> {
    settings: &'a mut Settings,
    user: &'a mut Option<UserPlan>,
    selected: usize,
    error: Option<String>,
}

/// Run the interactive fullscreen wizard, collecting the settings and user
/// plan that weren't already provisioned by credentials.
pub fn run(settings: &mut Settings, user: &mut Option<UserPlan>) -> io::Result<()> {
    let mut wizard = Wizard {
        settings,
        user,
        selected: 0,
        error: None,
    };
    wizard.loop_()
}

impl Wizard<'_> {
    fn value(&self, kind: ItemKind) -> Option<String> {
        match kind {
            ItemKind::Locale => self.settings.locale.clone(),
            ItemKind::Keymap => self.settings.keymap.clone(),
            ItemKind::Timezone => self.settings.timezone.clone(),
            ItemKind::Hostname => self.settings.hostname.clone(),
            ItemKind::User => self.user.as_ref().map(|u| u.username().to_owned()),
            ItemKind::Done => None,
        }
    }

    fn loop_(&mut self) -> io::Result<()> {
        let _term = Term::enter()?;
        loop {
            let (cols, rows) = size();
            self.draw_menu(cols, rows)?;
            match read_key()? {
                Key::Up => self.selected = self.selected.saturating_sub(1),
                Key::Down => {
                    if self.selected + 1 < ITEMS.len() {
                        self.selected += 1;
                    }
                }
                Key::Enter => {
                    let (kind, _) = ITEMS[self.selected];
                    match kind {
                        ItemKind::Locale => {
                            if let Some(v) = select_dialog(
                                "Select locale",
                                settings::list_locales(),
                                self.settings.locale.as_deref(),
                            )? {
                                self.settings.locale = Some(v);
                            }
                        }
                        ItemKind::Keymap => {
                            if let Some(v) = select_dialog(
                                "Select keyboard layout",
                                settings::list_keymaps(),
                                self.settings.keymap.as_deref(),
                            )? {
                                self.settings.keymap = Some(v);
                            }
                        }
                        ItemKind::Timezone => {
                            if let Some(v) = select_dialog(
                                "Select time zone",
                                settings::list_timezones(),
                                self.settings.timezone.as_deref(),
                            )? {
                                self.settings.timezone = Some(v);
                            }
                        }
                        ItemKind::Hostname => {
                            if let Some(v) = input_dialog(
                                "Host name",
                                self.settings.hostname.as_deref().unwrap_or(""),
                                false,
                                &settings::valid_hostname,
                            )? {
                                self.settings.hostname = Some(v);
                            }
                        }
                        ItemKind::User => {
                            if let Some(plan) = user_dialog(self.user.as_ref().map(|u| u.username()))? {
                                *self.user = Some(plan);
                            }
                        }
                        ItemKind::Done => {
                            if self.user.is_none() {
                                self.error = Some("Admin user is required — set it before finishing.".into());
                            } else {
                                return Ok(());
                            }
                        }
                    }
                }
                Key::Esc => return Err(interrupted()),
                Key::CtrlC => return Err(interrupted()),
                _ => {}
            }
        }
    }

    fn draw_menu(&self, cols: u16, rows: u16) -> io::Result<()> {
        draw_box(cols, rows)?;
        put_centered(1, cols, HEADER, true)?;
        put_centered(2, cols, SUBTITLE, false)?;

        let list_top = 4;
        for (i, (kind, label)) in ITEMS.iter().enumerate() {
            let row = list_top + i as u16;
            let selected = i == self.selected;
            let value = self.value(*kind);
            let line = match value {
                Some(v) => format!(" {label}  ·  {v}"),
                None => format!(" {label}  ·  (not set)"),
            };
            let line = truncate(&line, (cols.saturating_sub(4)) as usize);
            put(row, 2, &line, selected)?;
        }

        if let Some(err) = &self.error {
            let err = truncate(err, (cols.saturating_sub(4)) as usize);
            put(rows.saturating_sub(3), 2, &err, true)?;
        }

        put_centered(rows.saturating_sub(2), cols, MENU_FOOTER, false)?;
        flush()
    }
}

// --- Dialogs ----------------------------------------------------------------

/// Fullscreen list selection with incremental filtering.
fn select_dialog(
    title: &str,
    items: Vec<String>,
    current: Option<&str>,
) -> io::Result<Option<String>> {
    let mut filter = String::new();
    let mut selected = current
        .and_then(|c| items.iter().position(|i| i == c))
        .unwrap_or(0);

    loop {
        let (cols, rows) = size();
        let filtered: Vec<&str> = if filter.is_empty() {
            items.iter().map(String::as_str).collect()
        } else {
            items
                .iter()
                .filter(|i| i.contains(filter.as_str()))
                .map(String::as_str)
                .collect()
        };
        if selected >= filtered.len() {
            selected = filtered.len().saturating_sub(1);
        }

        draw_box(cols, rows)?;
        put_centered(1, cols, &truncate(title, (cols.saturating_sub(4)) as usize), true)?;
        put(3, 2, &truncate(&format!("Filter: {filter}"), (cols.saturating_sub(4)) as usize), false)?;

        let view_top = 5u16;
        let view_rows = rows.saturating_sub(7) as usize;
        let list_len = filtered.len();
        let offset = if list_len > view_rows {
            selected.saturating_sub(view_rows.saturating_div(2)).min(list_len.saturating_sub(view_rows))
        } else {
            0
        };
        for i in 0..view_rows {
            let idx = offset + i;
            if idx >= list_len {
                break;
            }
            let row = view_top + i as u16;
            let text = truncate(filtered[idx], (cols.saturating_sub(4)) as usize);
            put(row, 2, &text, idx == selected)?;
        }

        put_centered(rows.saturating_sub(2), cols, SELECT_FOOTER, false)?;
        flush()?;

        match read_key()? {
            Key::Up => selected = selected.saturating_sub(1),
            Key::Down => {
                if selected + 1 < filtered.len() {
                    selected += 1;
                }
            }
            Key::Enter => return Ok(filtered.get(selected).map(|s| s.to_string())),
            Key::Esc => return Ok(None),
            Key::Backspace => {
                filter.pop();
            }
            Key::Char(c) => filter.push(c),
            Key::CtrlC => return Err(interrupted()),
            _ => {}
        }
    }
}

struct EditBuf {
    chars: Vec<char>,
    cursor: usize,
}

impl EditBuf {
    fn from_str(s: &str) -> Self {
        let chars: Vec<char> = s.chars().collect();
        let cursor = chars.len();
        Self { chars, cursor }
    }

    fn insert(&mut self, c: char) {
        self.chars.insert(self.cursor, c);
        self.cursor += 1;
    }

    fn backspace(&mut self) {
        if self.cursor > 0 {
            self.cursor -= 1;
            self.chars.remove(self.cursor);
        }
    }

    fn left(&mut self) {
        self.cursor = self.cursor.saturating_sub(1);
    }

    fn right(&mut self) {
        if self.cursor < self.chars.len() {
            self.cursor += 1;
        }
    }

    fn as_str(&self) -> String {
        self.chars.iter().collect()
    }
}

/// Fullscreen single-line input, optionally masked (passwords).
fn input_dialog(
    title: &str,
    initial: &str,
    masked: bool,
    validate: &dyn Fn(&str) -> bool,
) -> io::Result<Option<String>> {
    let mut buf = EditBuf::from_str(initial);
    loop {
        let (cols, rows) = size();
        draw_box(cols, rows)?;
        put_centered(1, cols, &truncate(title, (cols.saturating_sub(4)) as usize), true)?;

        let display: String = if masked {
            "*".repeat(buf.chars.len())
        } else {
            buf.as_str()
        };
        let line = truncate(&display, (cols.saturating_sub(6)) as usize);
        let field_row = rows.saturating_div(2).saturating_sub(1);
        put(field_row, 2, "> ", false)?;
        put(field_row, 4, &line, false)?;
        queue!(io::stdout(), MoveTo(4 + buf.cursor.min(line.len()) as u16, field_row))?;

        put_centered(rows.saturating_sub(2), cols, INPUT_FOOTER, false)?;
        flush()?;

        match read_key()? {
            Key::Char(c) if !c.is_control() => buf.insert(c),
            Key::Backspace => buf.backspace(),
            Key::Left => buf.left(),
            Key::Right => buf.right(),
            Key::Enter => {
                let s = buf.as_str();
                if s.is_empty() || !validate(&s) {
                    continue;
                }
                return Ok(Some(s));
            }
            Key::Esc => return Ok(None),
            Key::CtrlC => return Err(interrupted()),
            _ => {}
        }
    }
}

/// Create-a-user form: username, password, confirmation (all fullscreen).
fn user_dialog(existing: Option<&str>) -> io::Result<Option<UserPlan>> {
    loop {
        let Some(username) = input_dialog(
            "Admin user — username",
            existing.unwrap_or(""),
            false,
            &settings::valid_username,
        )?
        else {
            return Ok(None);
        };

        let Some(password) =
            input_dialog("Admin user — password", "", true, &|p| !p.is_empty())?
        else {
            return Ok(None);
        };

        let Some(confirm) = input_dialog("Admin user — confirm password", "", true, &|_| true)?
        else {
            return Ok(None);
        };

        if password == confirm {
            return Ok(Some(UserPlan::Plain { username, password }));
        }

        // Passwords don't match: brief message, then retry the whole form.
        let (cols, rows) = size();
        draw_box(cols, rows)?;
        put_centered(rows.saturating_div(2).saturating_sub(1), cols, "Passwords do not match — try again", true)?;
        flush()?;
        std::thread::sleep(std::time::Duration::from_secs(1));
    }
}
