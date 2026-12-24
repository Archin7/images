// SPDX-License-Identifier: GPL-3.0-or-later

use std::fmt::Display;
use std::io::{self, Write};

use crossterm::cursor::{Hide, MoveTo, Show};
use crossterm::event::{Event, KeyCode, KeyEventKind, KeyModifiers};
use crossterm::style::{Color, Print, PrintStyledContent, StyledContent, Stylize};
use crossterm::terminal::{disable_raw_mode, enable_raw_mode, Clear, ClearType};
use crossterm::{event, execute, queue, terminal};

use crate::recovery;
use crate::settings::{self, Settings};
use crate::user::UserPlan;

const HEADER: &str = "Operator First Boot";
const SUBTITLE: &str = "Configure your system";
const MENU_FOOTER: &str = "↑/↓ move · Enter edit";
const SELECT_FOOTER: &str = "↑/↓ move · type to filter · Enter pick · Esc back";
const INPUT_FOOTER: &str = "←/→ move cursor · Enter confirm · Esc back";
const FORM_FOOTER: &str = "↑/↓ move · type to edit · Enter next · Esc back";

/// Operator orange.
const ORANGE: Color = Color::Rgb {
    r: 0xFF,
    g: 0x8C,
    b: 0x00,
};
/// Full-width block used for the orange bars.
const BAR_CHAR: char = '█';

/// Raw-mode terminal guard: restores the console when dropped.
struct Term;

impl Term {
    fn enter() -> io::Result<Self> {
        enable_raw_mode()?;
        // Construct the guard before the fallible draw so a failure here
        // still runs Drop (and restores the terminal) instead of leaving the
        // console in raw mode.
        let term = Self;
        let mut stdout = io::stdout();
        execute!(stdout, Hide, Clear(ClearType::All), MoveTo(0, 0))?;
        Ok(term)
    }

    fn leave(&self) -> io::Result<()> {
        let mut stdout = io::stdout();
        execute!(stdout, Show, Clear(ClearType::All), MoveTo(0, 0))?;
        disable_raw_mode()
    }

    /// Drop raw mode (and restore the cursor) so a child process such as
    /// `systemd-ask-password` can prompt in cooked mode. Pair with
    /// [`Term::resume_raw`].
    fn suspend_raw() -> io::Result<()> {
        let mut stdout = io::stdout();
        execute!(stdout, Show)?;
        disable_raw_mode()
    }

    fn resume_raw() -> io::Result<()> {
        enable_raw_mode()?;
        let mut stdout = io::stdout();
        execute!(stdout, Hide, Clear(ClearType::All), MoveTo(0, 0))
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
    // Count characters, not bytes: these strings are rendered in a terminal
    // cell grid and may contain multibyte glyphs.
    if s.chars().count() <= max {
        s.to_owned()
    } else {
        let mut out: String = s.chars().take(max.saturating_sub(1)).collect();
        out.push('…');
        out
    }
}

// --- Drawing helpers ------------------------------------------------------

fn frame(cols: u16, rows: u16) -> io::Result<()> {
    let mut stdout = io::stdout();
    queue!(stdout, Clear(ClearType::All))?;
    bar(0, cols)?;
    bar(rows - 1, cols)?;
    Ok(())
}

/// A full-width solid orange bar.
fn bar(row: u16, cols: u16) -> io::Result<()> {
    let mut stdout = io::stdout();
    let bar: String = std::iter::repeat_n(BAR_CHAR, cols as usize).collect();
    queue!(stdout, MoveTo(0, row), PrintStyledContent(bar.with(ORANGE)))?;
    Ok(())
}

fn put_styled<D: Display>(row: u16, col: u16, text: StyledContent<D>) -> io::Result<()> {
    queue!(io::stdout(), MoveTo(col, row), PrintStyledContent(text))?;
    Ok(())
}

/// Center a piece of text on a row.
fn put_center<D: Display>(
    row: u16,
    cols: u16,
    text: StyledContent<D>,
    width: usize,
) -> io::Result<()> {
    let x = cols.saturating_sub(width as u16).saturating_div(2);
    put_styled(row, x, text)
}

/// Center a piece of text within a modal box whose left edge is `x`.
fn put_center_in<D: Display>(
    row: u16,
    x: u16,
    w: u16,
    text: StyledContent<D>,
    width: usize,
) -> io::Result<()> {
    put_styled(
        row,
        x + w.saturating_sub(width as u16).saturating_div(2),
        text,
    )
}

fn flush() -> io::Result<()> {
    io::stdout().flush()
}

/// Draw a centered modal box with the title on its top border.
fn modal(x: u16, y: u16, w: u16, h: u16, title: &str) -> io::Result<()> {
    let mut stdout = io::stdout();
    for i in 1..w.saturating_sub(1) {
        queue!(stdout, MoveTo(x + i, y), Print('─'))?;
        queue!(stdout, MoveTo(x + i, y + h - 1), Print('─'))?;
    }
    for j in 1..h.saturating_sub(1) {
        queue!(stdout, MoveTo(x, y + j), Print('│'))?;
        queue!(stdout, MoveTo(x + w - 1, y + j), Print('│'))?;
    }
    queue!(stdout, MoveTo(x, y), Print('┌'))?;
    queue!(stdout, MoveTo(x + w - 1, y), Print('┐'))?;
    queue!(stdout, MoveTo(x, y + h - 1), Print('└'))?;
    queue!(stdout, MoveTo(x + w - 1, y + h - 1), Print('┘'))?;
    let title = truncate(title, (w.saturating_sub(4)) as usize);
    let tx =
        (x + w.saturating_div(2)).saturating_sub((title.chars().count() as u16).saturating_div(2));
    queue!(
        stdout,
        MoveTo(tx, y),
        PrintStyledContent(title.with(ORANGE).bold())
    )?;
    Ok(())
}

// --- Wizard -----------------------------------------------------------------

#[derive(Clone, Copy)]
enum ItemKind {
    Locale,
    Keymap,
    Timezone,
    Hostname,
    User,
    Recovery,
    Done,
}

const ITEMS: [(ItemKind, &str); 7] = [
    (ItemKind::Locale, "Locale"),
    (ItemKind::Keymap, "Keyboard layout"),
    (ItemKind::Timezone, "Time zone"),
    (ItemKind::Hostname, "Host name"),
    (ItemKind::User, "Admin user"),
    (ItemKind::Recovery, "Recovery key"),
    (ItemKind::Done, "Done"),
];

pub struct Wizard<'a> {
    settings: &'a mut Settings,
    user: &'a mut Option<UserPlan>,
    /// Whether any Operator LUKS volume still needs a recovery key.
    recovery_needed: bool,
    /// How many volumes needed one when the wizard started.
    recovery_total: usize,
    /// The (volume, key) pairs enrolled this run.
    recovery: Vec<(String, String)>,
    selected: usize,
    error: Option<String>,
}

/// Run the interactive fullscreen wizard, collecting the settings and user
/// plan that weren't already provisioned by credentials.
pub fn run(settings: &mut Settings, user: &mut Option<UserPlan>) -> io::Result<()> {
    let mut wizard = Wizard {
        settings,
        user,
        recovery_needed: !recovery::missing().is_empty(),
        recovery_total: recovery::missing().len(),
        recovery: Vec::new(),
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
            ItemKind::Recovery => {
                if !self.recovery_needed {
                    Some("not needed".into())
                } else if self.recovery.len() >= self.recovery_total {
                    Some("enrolled".into())
                } else {
                    Some("enroll".into())
                }
            }
            ItemKind::Done => None,
        }
    }

    /// Is the user done? The wizard cannot be aborted: everything but 'Done'
    /// just edits values, so this is the only exit.
    fn done(&self) -> bool {
        self.user.is_some() && (!self.recovery_needed || self.recovery.len() >= self.recovery_total)
    }

    /// Enroll a recovery key per Operator volume and show each (with a QR code)
    /// on a fullscreen screen, requiring the user to acknowledge having stored
    /// it.
    ///
    /// Used both at wizard start (when a recovery key is needed, enrollment
    /// always runs: the key is the thing that saves your data if the TPM dies)
    /// and from the menu's "Recovery key" item. Never skippable: if enrollment
    /// fails for a volume, the dialog retries that volume.
    fn recovery_dialog(&mut self) -> io::Result<()> {
        if !self.recovery_needed {
            return self.status_dialog(
                "Recovery key",
                "This disk does not need a recovery key.\nPress Enter to continue.",
            );
        }
        if self.recovery.len() >= self.recovery_total {
            // Already enrolled this run: re-show every key so the user can
            // look at them again (QR + text screens).
            let keys = self.recovery.clone();
            for (part, key) in &keys {
                self.show_recovery_key(part, key)?;
            }
            return Ok(());
        }

        loop {
            // Show a short progress screen before the (potentially slow) TPM
            // unlock + enrollment runs.
            {
                let (cols, rows) = size();
                frame(cols, rows)?;
                put_center(
                    2,
                    cols,
                    "Recovery key".with(ORANGE).bold(),
                    "Recovery key".len(),
                )?;
                put_center(
                    rows.saturating_div(2),
                    cols,
                    "Generating and enrolling a recovery key…".white(),
                    "Generating and enrolling a recovery key…".len(),
                )?;
                flush()?;
            }

            // Enroll one volume at a time: a failure names the volume, and a
            // retry picks up where this attempt stopped instead of enrolling
            // a second key on a volume that already has one.
            let mut failure = None;
            // A passphrase-created volume prompts via systemd-ask-password
            // on the TTY; drop raw mode so it can prompt in cooked mode.
            Term::suspend_raw()?;
            for part in recovery::missing() {
                match recovery::enroll(part) {
                    Ok(key) => self.recovery.push((part.to_string(), key)),
                    Err(e) => {
                        failure = Some(format!("{part}: {e}"));
                        break;
                    }
                }
            }
            Term::resume_raw()?;
            match failure {
                None => break,
                Some(e) => {
                    let why = if recovery::has_tpm_device() {
                        "unrecoverable if the TPM ever fails."
                    } else {
                        "unrecoverable if you forget the disk passphrase."
                    };
                    self.status_dialog(
                        "Recovery key",
                        &format!(
                            "Enrollment failed for {e}\n\
                             The recovery key is required: without it the volume is\n\
                             {why}\n\
                             Press Enter to try again.",
                        ),
                    )?;
                }
            }
        }

        let keys = self.recovery.clone();
        for (part, key) in &keys {
            self.show_recovery_key(part, key)?;
        }
        Ok(())
    }

    /// Two fullscreen screens showing the recovery key: first a scannable QR code,
    /// then the key as text. Each requires pressing Enter to advance/continue.
    fn show_recovery_key(&self, part: &str, key: &str) -> io::Result<()> {
        let title = format!("Recovery key ({part})");
        // Split into groups of four for the text screen. The helper tolerates
        // unexpected tool output so the wizard can't panic (which would leave
        // the machine without an admin user).
        let (key_line1, key_line2) = recovery::split_for_display(key);

        let mut step = 0usize;
        loop {
            let (cols, rows) = size();
            frame(cols, rows)?;
            put_center(2, cols, title.clone().with(ORANGE).bold(), title.len())?;
            if step == 0 {
                // QR code screen.
                let qr = render_qr(key);
                // Leave room for the title (row 2) and the caption/footer rows.
                let qr_cap = rows.saturating_sub(8) as usize;
                let fits = !qr.is_empty()
                    && qr[0].chars().count() + 2 <= cols as usize
                    && qr.len() <= qr_cap;
                if fits {
                    // Center the QR block vertically between the title and the
                    // caption, so it looks like a printed QR on a white card.
                    let top = 4 + (rows.saturating_sub(8).saturating_sub(qr.len() as u16) / 2);
                    for (i, line) in qr.iter().enumerate() {
                        // Style each module cell black-on-white so a dark module
                        // is a black cell and a light one is white — scannable.
                        // Use the char count, not byte len: block glyphs are
                        // multi-byte UTF-8, so `.len()` would mis-center lines.
                        let width = line.chars().count();
                        let styled = line.clone().black().on(Color::White);
                        put_center(top + i as u16, cols, styled, width)?;
                    }
                } else {
                    put_center(
                        rows.saturating_div(2),
                        cols,
                        "(QR code needs a larger screen — seen on the next screen)".dark_grey(),
                        "(QR code needs a larger screen — seen on the next screen)".len(),
                    )?;
                }
                put_center(
                    rows.saturating_sub(3),
                    cols,
                    "Scan the QR to save the key to your phone".dark_grey(),
                    "Scan the QR to save the key to your phone".len(),
                )?;
            } else {
                // Key text screen.
                put_center(
                    rows.saturating_div(2).saturating_sub(2),
                    cols,
                    key_line1.clone().white().bold(),
                    key_line1.len(),
                )?;
                put_center(
                    rows.saturating_div(2).saturating_sub(1),
                    cols,
                    key_line2.clone().white().bold(),
                    key_line2.len(),
                )?;
                let caption = if recovery::has_tpm_device() {
                    "Store this key somewhere safe — it unlocks your disk if the TPM fails"
                } else {
                    "Store this key somewhere safe — it unlocks your disk if you forget the passphrase"
                };
                put_center(
                    rows.saturating_div(2).saturating_add(2),
                    cols,
                    caption.dark_grey(),
                    caption.len(),
                )?;
            }

            let footer = if step == 0 {
                "Press Enter to see the key"
            } else {
                "Press Enter once you have written it down"
            };
            put_center(
                rows.saturating_sub(2),
                cols,
                footer.dark_grey(),
                footer.len(),
            )?;
            flush()?;

            match read_key()? {
                Key::Enter if step == 0 => step = 1,
                Key::Enter => return Ok(()),
                _ => {}
            }
        }
    }

    /// Simple acknowledgement dialog.
    fn status_dialog(&self, title: &str, body: &str) -> io::Result<()> {
        loop {
            let (cols, rows) = size();
            frame(cols, rows)?;
            put_center(2, cols, title.with(ORANGE).bold(), title.len())?;
            let start = rows.saturating_div(2).saturating_sub(3);
            for (i, line) in body.lines().enumerate() {
                put_center(start + i as u16, cols, line.white(), line.len())?;
            }
            put_center(
                rows.saturating_sub(2),
                cols,
                "Press Enter to continue".dark_grey(),
                "Press Enter to continue".len(),
            )?;
            flush()?;
            if matches!(read_key()?, Key::Enter) {
                return Ok(());
            }
        }
    }

    fn loop_(&mut self) -> io::Result<()> {
        let _term = Term::enter()?;
        // Always enroll a missing recovery key on first boot — the recovery
        // key is the last line of defense if the TPM dies, so enrollment runs
        // before the menu. The user can re-open it from the menu item.
        if self.recovery_needed && self.recovery.len() < self.recovery_total {
            self.recovery_dialog()?;
        }
        loop {
            let (cols, rows) = size();
            self.draw_menu(cols, rows)?;
            match read_key()? {
                Key::Up => self.selected = self.selected.saturating_sub(1),
                Key::Down if self.selected + 1 < ITEMS.len() => self.selected += 1,
                Key::Down => {}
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
                            // Preselect the layout already in effect rather
                            // than the alphabetically-first entry.
                            let default = settings::default_keymap();
                            if let Some(v) = select_dialog(
                                "Select keyboard layout",
                                settings::list_keymaps(),
                                self.settings.keymap.as_deref().or(default.as_deref()),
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
                            // Prefill the machine's existing (wildcard-
                            // expanded) hostname; the user can edit it.
                            let default = settings::default_hostname();
                            if let Some(v) = input_dialog(
                                "Host name",
                                self.settings
                                    .hostname
                                    .as_deref()
                                    .or(default.as_deref())
                                    .unwrap_or(""),
                                false,
                                &settings::valid_hostname,
                            )? {
                                self.settings.hostname = Some(v);
                            }
                        }
                        ItemKind::User => {
                            if let Some(plan) =
                                user_dialog(self.user.as_ref().map(|u| u.username()))?
                            {
                                *self.user = Some(plan);
                            }
                        }
                        ItemKind::Recovery => {
                            self.recovery_dialog()?;
                        }
                        ItemKind::Done => {
                            if self.user.is_none() {
                                self.error = Some(
                                    "Admin user is required — set it before finishing.".into(),
                                );
                            } else if !self.done() {
                                self.error = Some(
                                    "Recovery key must be enrolled — set it before finishing."
                                        .into(),
                                );
                            } else {
                                return Ok(());
                            }
                        }
                    }
                }
                // The wizard cannot be aborted: Esc and Ctrl+C are ignored.
                Key::Esc | Key::CtrlC | Key::Ignore => {}
                _ => {}
            }
        }
    }

    fn draw_menu(&self, cols: u16, rows: u16) -> io::Result<()> {
        frame(cols, rows)?;
        put_center(2, cols, HEADER.with(Color::White).bold(), HEADER.len())?;
        put_center(3, cols, SUBTITLE.with(Color::DarkGrey), SUBTITLE.len())?;

        let list_top = 5u16;
        for (i, (kind, label)) in ITEMS.iter().enumerate() {
            let row = list_top + i as u16;
            if row + 3 >= rows {
                break;
            }
            let value = self.value(*kind);
            let line = match value {
                Some(v) => format!(" {label}  -  {v}"),
                None if matches!(kind, ItemKind::Done) => format!(" {label}"),
                None => format!(" {label}  -  (not set)"),
            };
            let line = truncate(&line, (cols.saturating_sub(4)) as usize);
            let selected = i == self.selected;
            let disabled = matches!(kind, ItemKind::Done) && !self.done();
            let width = line.len();
            let styled = if selected && !disabled {
                line.on(ORANGE).black().bold()
            } else if disabled {
                line.dark_grey()
            } else {
                line.white()
            };
            put_center(row, cols, styled, width)?;
        }

        if let Some(err) = &self.error {
            let err = truncate(err, (cols.saturating_sub(4)) as usize);
            put_center(
                rows.saturating_sub(4),
                cols,
                err.clone().red().bold(),
                err.len(),
            )?;
        }

        put_center(
            rows.saturating_sub(2),
            cols,
            MENU_FOOTER.dark_grey(),
            MENU_FOOTER.len(),
        )?;
        flush()
    }
}

// --- Dialogs ----------------------------------------------------------------

/// Render `data` as a QR code into lines of half-block characters. Every output
/// line is exactly one character per module, so the caller can style it
/// black-on-white for a scannable QR on the dark wizard background.
///
/// A 4-module quiet zone (the white border QR readers need) is included. This
/// also guarantees an even number of scanlines: QR versions are always odd
/// (21, 25, 29, 33, ...), and without the border the half-block renderer would
/// leave a partial, half-height last row that looks like a stray line on the
/// console.
fn render_qr(data: &str) -> Vec<String> {
    use qrcode::render::unicode::Dense1x2;
    use qrcode::{EcLevel, QrCode};

    let Ok(code) = QrCode::with_error_correction_level(data.as_bytes(), EcLevel::L) else {
        return vec![String::from("(qr unavailable)")];
    };
    code.render::<Dense1x2>()
        .quiet_zone(true)
        .module_dimensions(1, 1)
        .build()
        .lines()
        .map(str::to_owned)
        .collect()
}

/// Fullscreen list selection with incremental, case-insensitive filtering.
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
        let needle = filter.to_lowercase();
        let filtered: Vec<&str> = if filter.is_empty() {
            items.iter().map(String::as_str).collect()
        } else {
            items
                .iter()
                .filter(|i| i.to_lowercase().contains(&needle))
                .map(String::as_str)
                .collect()
        };
        if selected >= filtered.len() {
            selected = filtered.len().saturating_sub(1);
        }

        frame(cols, rows)?;
        put_center(2, cols, title.with(ORANGE).bold(), title.len())?;
        let fl = format!("Filter: {filter}");
        put_styled(4, 4, fl.dark_grey())?;

        let view_top = 6u16;
        let view_rows = rows.saturating_sub(9) as usize;
        let list_len = filtered.len();
        let offset = if list_len > view_rows {
            selected
                .saturating_sub(view_rows.saturating_div(2))
                .min(list_len.saturating_sub(view_rows))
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
            let width = text.len();
            let styled = if idx == selected {
                text.on(ORANGE).black().bold()
            } else {
                text.white()
            };
            put_center(row, cols, styled, width)?;
        }

        put_center(
            rows.saturating_sub(2),
            cols,
            SELECT_FOOTER.dark_grey(),
            SELECT_FOOTER.len(),
        )?;
        flush()?;

        match read_key()? {
            Key::Up => selected = selected.saturating_sub(1),
            Key::Down if selected + 1 < filtered.len() => selected += 1,
            Key::Down => {}
            Key::Enter => return Ok(filtered.get(selected).map(|s| s.to_string())),
            Key::Esc => return Ok(None),
            Key::Backspace => {
                filter.pop();
            }
            Key::Char(c) => filter.push(c),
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

    fn cursor(&self) -> usize {
        self.cursor
    }
}

/// Centered modal single-line input, optionally masked (passwords).
fn input_dialog(
    title: &str,
    initial: &str,
    masked: bool,
    validate: &dyn Fn(&str) -> bool,
) -> io::Result<Option<String>> {
    let mut buf = EditBuf::from_str(initial);
    loop {
        let (cols, rows) = size();
        frame(cols, rows)?;
        let w = (cols.saturating_sub(8)).min(56);
        let h = 9u16;
        let x = cols.saturating_sub(w).saturating_div(2);
        let y = rows.saturating_sub(h).saturating_div(2).max(1);
        modal(x, y, w, h, title)?;

        let display: String = if masked {
            "*".repeat(buf.chars.len())
        } else {
            buf.as_str()
        };
        let line = truncate(&display, (w.saturating_sub(6)) as usize);
        let field_row = y + 3;
        let field = format!("> {line}");
        put_styled(field_row, x + 2, field.white())?;
        // `line` is truncated by character and the cursor is a character
        // index, so clamp against the character count, not the byte length.
        queue!(
            io::stdout(),
            MoveTo(
                x + 4 + (buf.cursor().min(line.chars().count())) as u16,
                field_row
            )
        )?;

        put_center_in(y + 6, x, w, INPUT_FOOTER.dark_grey(), INPUT_FOOTER.len())?;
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
            _ => {}
        }
    }
}

const STRENGTH_LABELS: [&str; 5] = ["Very weak", "Weak", "Fair", "Strong", "Very strong"];

/// Draw one labeled, bracketed form field inside a modal.
#[allow(clippy::too_many_arguments)]
fn form_field(
    x: u16,
    y: u16,
    label: &str,
    value: &str,
    masked: bool,
    focused: bool,
    w: u16,
    cursor: usize,
) -> io::Result<()> {
    let mut stdout = io::stdout();
    let label = if focused {
        label.with(ORANGE).bold()
    } else {
        label.white()
    };
    queue!(stdout, MoveTo(x + 2, y), PrintStyledContent(label))?;

    let fw = (w.saturating_sub(16)) as usize;
    let display: String = if masked {
        "*".repeat(value.chars().count())
    } else {
        value.to_owned()
    };
    let line = truncate(&display, fw);
    let field = format!("[{:<fw$}]", line);
    queue!(stdout, MoveTo(x + 14, y), Print(field))?;
    if focused {
        // Character-index cursor into the (char-truncated) line.
        queue!(
            stdout,
            MoveTo(x + 15 + cursor.min(line.chars().count()) as u16, y)
        )?;
    }
    Ok(())
}

/// Create-a-user form: username, password, confirmation, live zxcvbn
/// feedback and a submit button that stays grayed out until everything
/// validates.
fn user_dialog(existing: Option<&str>) -> io::Result<Option<UserPlan>> {
    let mut username = EditBuf::from_str(existing.unwrap_or(""));
    let mut password = EditBuf::from_str("");
    let mut confirm = EditBuf::from_str("");
    let mut focus = 0usize;

    loop {
        let (cols, rows) = size();
        frame(cols, rows)?;
        let w = (cols.saturating_sub(8)).clamp(52, 72);
        let h = 17u16;
        let x = cols.saturating_sub(w).saturating_div(2);
        let y = rows.saturating_sub(h).saturating_div(2).max(1);
        modal(x, y, w, h, "Create admin user")?;

        let u = username.as_str();
        let p = password.as_str();
        let c = confirm.as_str();

        let user_ok = settings::username_available(&u);
        let pw = settings::password_info(&p, &[&u]);
        let confirm_ok = !p.is_empty() && c == p;
        let submit_ok = user_ok && pw.strong && confirm_ok;

        form_field(
            x,
            y + 3,
            "Username",
            &u,
            false,
            focus == 0,
            w,
            username.cursor(),
        )?;
        form_field(
            x,
            y + 4,
            "Password",
            &p,
            true,
            focus == 1,
            w,
            password.cursor(),
        )?;
        form_field(
            x,
            y + 5,
            "Confirm",
            &c,
            true,
            focus == 2,
            w,
            confirm.cursor(),
        )?;

        // Password strength: filled dots + label, colored by score.
        let filled = "●".repeat(pw.score as usize);
        let empty = "○".repeat(4usize.saturating_sub(pw.score as usize));
        let color = match pw.score {
            0 | 1 => Color::Red,
            2 => Color::DarkYellow,
            _ => ORANGE,
        };
        let line = format!(
            "Strength: {filled}{empty}  {}",
            STRENGTH_LABELS[pw.score as usize]
        );
        let line = truncate(&line, (w.saturating_sub(6)) as usize);
        put_styled(y + 7, x + 2, line.with(color).bold())?;

        let crack = format!("Estimated crack time: {}", pw.crack_time);
        let crack = truncate(&crack, (w.saturating_sub(6)) as usize);
        put_styled(y + 8, x + 2, crack.dark_grey())?;

        for (i, note) in pw.feedback.iter().take(2).enumerate() {
            let note = truncate(note, (w.saturating_sub(6)) as usize);
            put_styled(y + 9 + i as u16, x + 2, note.dark_grey())?;
        }

        // Status line: the first unmet requirement, or a green thumbs-up.
        let status = if !settings::valid_username(&u) {
            "Invalid username — lowercase letters, digits, '-' and '_', no leading digit"
        } else if settings::username_taken(&u) {
            "That username is already taken or reserved"
        } else if p.chars().count() < 8 {
            "Password must be at least 8 characters"
        } else if !pw.strong {
            "Password too weak — try a longer passphrase"
        } else if !confirm_ok {
            "Passwords do not match"
        } else {
            "Username and password look good"
        };
        let status = truncate(status, (w.saturating_sub(6)) as usize);
        let styled = if submit_ok {
            status.clone().green()
        } else {
            status.clone().red().bold()
        };
        put_styled(y + 12, x + 2, styled)?;

        // Submit button, grayed out until everything validates.
        let btn = "[ Create user ]";
        let bx = x + w.saturating_div(2) - (btn.len() as u16).saturating_div(2);
        let styled = if submit_ok {
            if focus == 3 {
                btn.on(ORANGE).black().bold()
            } else {
                btn.with(ORANGE).bold()
            }
        } else {
            btn.dark_grey()
        };
        put_styled(y + 14, bx, styled)?;

        put_center_in(y + 15, x, w, FORM_FOOTER.dark_grey(), FORM_FOOTER.len())?;
        flush()?;

        match read_key()? {
            Key::Up => focus = (focus + 3) % 4,
            Key::Down => focus = (focus + 1) % 4,
            Key::Enter => {
                if focus == 3 {
                    if submit_ok {
                        return Ok(Some(UserPlan::Plain {
                            username: u.to_owned(),
                            password: p.to_owned(),
                        }));
                    }
                } else {
                    focus += 1;
                }
            }
            Key::Char(c) if focus < 3 && !c.is_control() => {
                if focus == 0 {
                    username.insert(c);
                } else if focus == 1 {
                    password.insert(c);
                } else {
                    confirm.insert(c);
                }
            }
            Key::Backspace if focus < 3 => {
                if focus == 0 {
                    username.backspace();
                } else if focus == 1 {
                    password.backspace();
                } else {
                    confirm.backspace();
                }
            }
            Key::Left if focus < 3 => {
                if focus == 0 {
                    username.left();
                } else if focus == 1 {
                    password.left();
                } else {
                    confirm.left();
                }
            }
            Key::Right if focus < 3 => {
                if focus == 0 {
                    username.right();
                } else if focus == 1 {
                    password.right();
                } else {
                    confirm.right();
                }
            }
            Key::Esc => return Ok(None),
            _ => {}
        }
    }
}
