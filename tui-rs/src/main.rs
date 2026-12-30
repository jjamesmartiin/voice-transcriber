//! Ratatui frontend for Voice Transcriber.
//!
//! Two modes:
//!   * `--connect <socket>` — IPC client for the Python engine (the real app).
//!   * otherwise            — standalone demo / keyboard-driven prototype.
//!
//! Both render the "Style 1" inline REPL layout: a live status line pinned at the
//! bottom, with transcription/event blocks pushed into terminal scrollback via
//! `Terminal::insert_before`.

mod app;
mod bind_picker;
mod demo;
mod ipc;
mod mic_picker;
mod modal;
mod preset_picker;
mod settings_picker;
mod speaker_picker;
mod textfit;
mod theme_picker;
mod ui;

use std::io::{self, Write};
use std::time::{Duration, Instant};

use crossterm::event::{self, Event, KeyCode, KeyEvent, KeyEventKind, KeyModifiers};
use crossterm::tty::IsTty;
use ratatui::backend::CrosstermBackend;
use ratatui::layout::Rect;
use ratatui::widgets::{Clear, Paragraph, Widget, Wrap};
use ratatui::{DefaultTerminal, Terminal, TerminalOptions, Viewport};

use app::{Action, App, Level, OutStatus, RunState, Theme};
use demo::Script;
use ipc::{IpcEvent, Wire};

/// App version shown in the banner. Must match the Python default in
/// ``src/tui.py`` (pinned by tests/shared/test_version_consistency.py): this
/// used to be a stale 0.1.0, so the default frontend reported the wrong
/// version to users.
const VERSION: &str = "1.7.4";
const TICK: Duration = Duration::from_millis(100);

fn safe_restore() {
    let _ = std::panic::catch_unwind(|| {
        let _ = crossterm::execute!(
            io::stdout(),
            crossterm::terminal::Clear(crossterm::terminal::ClearType::CurrentLine),
            crossterm::cursor::MoveToColumn(0),
            crossterm::cursor::Show,
            crossterm::cursor::EnableBlinking,
        );
        let _ = io::stdout().flush();
        let _ = crossterm::terminal::disable_raw_mode();
    });
}

fn main() -> io::Result<()> {
    let args: Vec<String> = std::env::args().skip(1).collect();

    if args.iter().any(|a| a == "--help" || a == "-h") {
        print_help();
        return Ok(());
    }

    let demo_enabled = !args.iter().any(|a| a == "--no-demo");
    let theme = args
        .iter()
        .position(|a| a == "--theme")
        .and_then(|i| args.get(i + 1))
        .and_then(|s| Theme::from_name(s))
        .unwrap_or(Theme::Auto);
    let connect = args
        .iter()
        .position(|a| a == "--connect")
        .and_then(|i| args.get(i + 1))
        .cloned();

    if !io::stdout().is_tty() {
        eprintln!("vt-tui: stdout is not a TTY.");
        return Ok(());
    }

    let default_hook = std::panic::take_hook();
    std::panic::set_hook(Box::new(move |info| {
        safe_restore();
        default_hook(info);
    }));

    let result = match connect {
        Some(path) => run_ipc(&path, theme),
        None => run_local(demo_enabled, theme),
    };
    safe_restore();
    println!();
    result
}

/// Holds the terminal and the stateful bits of the render loop.
struct Runtime {
    terminal: DefaultTerminal,
    viewport_h: u16,
    suspended: bool,
    header_done: bool,
}

impl Runtime {
    fn create_terminal(viewport_h: u16) -> io::Result<DefaultTerminal> {
        crossterm::terminal::enable_raw_mode()?;
        let backend = CrosstermBackend::new(io::stdout());
        let mut terminal = Terminal::with_options(
            backend,
            TerminalOptions {
                viewport: Viewport::Inline(viewport_h),
            },
        )?;
        terminal.hide_cursor()?;
        Ok(terminal)
    }

    fn new(app: &App) -> io::Result<Self> {
        let (w, _) = crossterm::terminal::size().unwrap_or((80, 24));
        let viewport_h = ui::max_status_height(app, w).max(1);
        let terminal = Self::create_terminal(viewport_h)?;
        Ok(Self {
            terminal,
            viewport_h,
            suspended: false,
            header_done: false,
        })
    }

    fn width(&self) -> u16 {
        self.terminal.size().map(|s| s.width).unwrap_or(80)
    }

    /// Push the banner into scrollback (once).
    fn emit_header(&mut self, app: &App) -> io::Result<()> {
        if self.header_done || self.suspended {
            return Ok(());
        }
        let width = self.width();
        let header_h = Paragraph::new(ui::header_line(app))
            .wrap(Wrap { trim: false })
            .line_count(width)
            .max(1) as u16;
        self.terminal.insert_before(header_h + 1, |buf| {
            let area = buf.area;
            let header_area = Rect {
                height: area.height.saturating_sub(1),
                ..area
            };
            Paragraph::new(ui::header_line(app))
                .wrap(Wrap { trim: false })
                .render(header_area, buf);
            ui::drop_wide_tails(buf);
        })?;
        self.header_done = true;
        Ok(())
    }

    fn emit_block(&mut self, block: &ui::Block) -> io::Result<()> {
        if self.suspended {
            return Ok(());
        }
        let width = self.width();
        let height = ui::block_height(block, width);
        self.terminal.insert_before(height, |buf| {
            let area = buf.area;
            let top_area = Rect { height: 1, ..area };
            let bottom_area = Rect {
                x: area.x,
                y: area.y + area.height.saturating_sub(1),
                width: area.width,
                height: 1,
            };
            let body_area = Rect {
                x: area.x,
                y: area.y + 1,
                width: area.width,
                height: area.height.saturating_sub(2),
            };
            Paragraph::new(block.top.clone()).render(top_area, buf);
            Paragraph::new(block.body.clone())
                .wrap(Wrap { trim: false })
                .render(body_area, buf);
            Paragraph::new(block.bottom.clone()).render(bottom_area, buf);
            ui::drop_wide_tails(buf);
        })
    }

    fn handle_wire(&mut self, app: &mut App, wire: Wire) -> io::Result<()> {
        // While suspended we cannot render into scrollback. A `tx`/`ev` emitted
        // in the window between Python writing `suspend` and setting its own
        // queue flag is not queued on the Python side either, so buffer it here
        // instead of dropping it (and instead of counting it as delivered).
        if self.suspended && matches!(&wire, Wire::Tx { .. } | Wire::Ev { .. }) {
            app.pending_output.push(wire);
            return Ok(());
        }
        let width = self.width();
        match wire {
            Wire::Devices { devices } => app.update_devices(devices),
            Wire::State { state, sub, phase } => {
                app.update_wire_state(RunState::from_wire(&state), sub, phase)
            }
            Wire::MeetingText { text } => app.meeting_live_text = text,
            Wire::Vu { level, levels } => app.apply_vu_wire(level, levels.as_deref()),
            Wire::Cfg {
                mic,
                secondary,
                backend,
                muted,
                auto_type,
                output_mode,
                sound_theme,
                ui_theme,
                punctuation_mode,
                structure_mode,
                formatter,
                dictation_history,
                final_pass,
                live_preview,
                visualizer,
                vocabulary,
                formatter_model,
                formatter_style,
                formatter_context,
                cleanup_mode,
                meeting_mode,
                meeting_spill_minutes,
                trailing_space,
                auto_punctuate,
                number_digits,
                number_mode,
                serial_collapse,
                spell_command,
                middle_click_enabled,
                middle_click_latch,
                typing_wpm,
                hotkeys,
                diarization,
                diarization_speakers,
                diarization_model,
                meeting_output_dir,
                meeting_output_format,
                speakers,
            } => {
                if let Some(value) = middle_click_latch {
                    app.middle_click_latch = value;
                }
                if let Some(value) = dictation_history {
                    app.dictation_history = value;
                }
                if let Some(value) = live_preview {
                    app.live_preview = value;
                }
                if let Some(value) = vocabulary {
                    app.vocabulary = value;
                }
                if let Some(value) = visualizer {
                    app.visualizer = value;
                }
                if let Some(value) = final_pass {
                    app.final_pass = value;
                }
                app.apply_config(
                    mic,
                    backend,
                    muted,
                    auto_type,
                    output_mode,
                    ui_theme,
                    punctuation_mode,
                    structure_mode,
                    formatter,
                    formatter_model,
                    formatter_style,
                    formatter_context,
                    cleanup_mode,
                    meeting_mode,
                    meeting_spill_minutes,
                    trailing_space,
                    auto_punctuate,
                    number_digits,
                    number_mode,
                    serial_collapse,
                    spell_command,
                    middle_click_enabled,
                    typing_wpm,
                    hotkeys,
                    diarization,
                    diarization_speakers,
                    diarization_model,
                    meeting_output_dir,
                    meeting_output_format,
                    speakers,
                    secondary,
                    sound_theme,
                );
            }
            Wire::Tx {
                text,
                rec,
                proc,
                ready,
                status,
                time_saved,
                session_time_saved,
                lifetime_time_saved,
            } => {
                app.transcription_count += 1;
                let block = ui::transcription_block(
                    app,
                    width,
                    &text,
                    rec,
                    proc,
                    ready,
                    ipc::status_from_wire(status.as_deref()),
                    time_saved,
                    session_time_saved,
                    lifetime_time_saved,
                );
                self.emit_block(&block)?;
            }
            Wire::Ev {
                title,
                message,
                level,
            } => {
                let block = ui::event_block(
                    app,
                    width,
                    &title,
                    &message,
                    ipc::level_from_wire(level.as_deref()),
                );
                self.emit_block(&block)?;
            }
            Wire::Header => self.emit_header(app)?,
            Wire::Suspend => self.suspend()?,
            Wire::Resume => self.resume(app)?,
            Wire::Quit => app.should_quit = true,
        }
        Ok(())
    }

    /// Render transcription/event blocks that were buffered while the screen
    /// was suspended or a modal was open. No-op while still suspended.
    fn flush_pending(&mut self, app: &mut App) -> io::Result<()> {
        if self.suspended {
            return Ok(());
        }
        for wire in app.take_pending_output() {
            self.handle_wire(app, wire)?;
        }
        Ok(())
    }

    /// Hand the terminal back to Python (used while it runs the settings menu).
    fn suspend(&mut self) -> io::Result<()> {
        if self.suspended {
            return Ok(());
        }
        let _ = self.terminal.show_cursor();
        safe_restore();
        self.suspended = true;
        Ok(())
    }

    fn resume(&mut self, app: &App) -> io::Result<()> {
        if !self.suspended {
            return Ok(());
        }
        let (w, _) = crossterm::terminal::size().unwrap_or((80, 24));
        let h = ui::max_status_height(app, w).max(1);
        self.terminal = Self::create_terminal(h)?;
        self.viewport_h = h;
        self.suspended = false;
        self.header_done = false;
        self.emit_header(app)?;
        // Swallow any keystrokes still queued for the Python menu (e.g. the 'q'
        // that closed it) so they don't immediately act on the TUI.
        while event::poll(Duration::ZERO)? {
            let _ = event::read()?;
        }
        Ok(())
    }

    /// Re-create the viewport if the terminal resize changed the height we need.
    /// ratatui 0.29 cannot resize an inline viewport in place.
    fn on_resize(&mut self, app: &App) -> io::Result<()> {
        let (w, _) = crossterm::terminal::size().unwrap_or((80, 24));
        let want = ui::max_status_height(app, w).max(1);
        if want != self.viewport_h {
            self.terminal.clear()?;
            self.terminal = Self::create_terminal(want)?;
            self.viewport_h = want;
        }
        Ok(())
    }

    fn draw(&mut self, app: &App) -> io::Result<()> {
        if self.suspended {
            return Ok(());
        }
        let (w, _) = crossterm::terminal::size().unwrap_or((80, 24));
        let want = ui::max_status_height(app, w).max(1);
        if want != self.viewport_h {
            self.on_resize(app)?;
        }
        self.terminal.draw(|frame| {
            let area = frame.area();
            frame.render_widget(Clear, area);
            let text = ui::status_text(app, area.width);
            // Bottom-align within the viewport, and never draw outside it.
            let h = (Paragraph::new(text.clone())
                .wrap(Wrap { trim: false })
                .line_count(area.width) as u16)
                .clamp(1, area.height.max(1));
            let y = area.y + area.height.saturating_sub(h);
            let sub = Rect {
                x: area.x,
                y,
                width: area.width,
                height: h,
            };
            frame.render_widget(Paragraph::new(text).wrap(Wrap { trim: false }), sub);
        })?;
        Ok(())
    }
}

fn run_ipc(path: &str, theme: Theme) -> io::Result<()> {
    let (rx, writer) = ipc::connect(path)?;
    let mut app = App::new(VERSION, theme);
    let mut rt = Runtime::new(&app)?;

    while !app.should_quit {
        app.tick = app.tick.wrapping_add(1);
        app.spinner = app.spinner.wrapping_add(1);
        if app.state != RunState::Recording {
            app.synthetic_vu();
        }

        // Messages from Python.
        let mut incoming = Vec::new();
        while let Ok(ev) = rx.try_recv() {
            incoming.push(ev);
        }
        for ev in incoming {
            match ev {
                IpcEvent::Wire(w) => rt.handle_wire(&mut app, *w)?,
                IpcEvent::Closed => app.should_quit = true,
            }
        }

        // Local screen handling.

        if !rt.suspended {
            while event::poll(Duration::ZERO)? {
                match event::read()? {
                    Event::Key(key) if key.kind == KeyEventKind::Press => {
                        if let Some(intent) = key_intent(key, &app.state) {
                            match intent {
                                Intent::Quit => {
                                    // Best-effort: we are quitting regardless.
                                    let _ = ipc::send_cmd(&writer, "quit");
                                    app.should_quit = true;
                                }
                                Intent::ToggleRecord => {
                                    ipc::fire(Some(&writer), "toggle_record", &mut app);
                                }
                                Intent::ToggleMeeting => {
                                    ipc::fire(Some(&writer), "toggle_meeting", &mut app);
                                }
                                Intent::OpenSettingsPicker => {
                                    settings_picker::run_settings_picker(
                                        Some(&writer),
                                        Some(&rx),
                                        &mut app,
                                    )?;
                                    rt.flush_pending(&mut app)?;
                                }
                                Intent::OpenSpeakerEditor => {
                                    speaker_picker::run_speaker_picker(
                                        Some(&writer),
                                        Some(&rx),
                                        &mut app,
                                    )?;
                                    rt.flush_pending(&mut app)?;
                                }
                                Intent::ResetTerminal => {
                                    ipc::fire(Some(&writer), "reset_terminal", &mut app);
                                }
                            }
                        }
                    }
                    Event::Resize(_, _) => {
                        let app_snapshot = &app;
                        rt.on_resize(app_snapshot)?;
                    }
                    _ => {}
                }
            }
        }

        rt.flush_pending(&mut app)?;
        rt.draw(&app)?;
        std::thread::sleep(TICK);
    }

    Ok(())
}

fn run_local(demo_enabled: bool, theme: Theme) -> io::Result<()> {
    let mut app = App::new(VERSION, theme);
    let mut script = Script::new();
    if !demo_enabled {
        script.pause();
    }
    let mut rt = Runtime::new(&app)?;
    rt.emit_header(&app)?;
    let mut pending: Option<Pending> = None;
    let mut canned = 0usize;

    while !app.should_quit {
        app.tick = app.tick.wrapping_add(1);
        app.spinner = app.spinner.wrapping_add(1);
        app.synthetic_vu();

        if let Some(p) = &pending {
            if Instant::now() >= p.at {
                let action = pending.take().map(|p| p.action).unwrap();
                apply_local_action(&mut app, &mut rt, action)?;
            }
        }

        for action in script.tick() {
            apply_local_action(&mut app, &mut rt, action)?;
        }

        while event::poll(Duration::ZERO)? {
            match event::read()? {
                Event::Key(key) if key.kind == KeyEventKind::Press => {
                    if let Some(intent) = key_intent(key, &app.state) {
                        match intent {
                            Intent::Quit => app.should_quit = true,
                            Intent::ToggleMeeting => {}
                            Intent::OpenSpeakerEditor => {
                                speaker_picker::run_speaker_picker(None, None, &mut app)?;
                            }
                            Intent::ToggleRecord => {
                                if app.state == RunState::Ready {
                                    script.pause();
                                    app.update_state(RunState::Recording, String::new());
                                } else if app.state == RunState::Recording {
                                    app.update_state(
                                        RunState::Processing,
                                        format!(
                                            "Transcribing stream with {}...",
                                            titlecase(&app.model_backend)
                                        ),
                                    );
                                    canned = canned.wrapping_add(1);
                                    let text = match canned % 3 {
                                        0 => "Hold on, let me think about the ratatui layout for a second.",
                                        1 => "The inline viewport keeps the status line pinned while results scroll.",
                                        _ => "This prototype mirrors the Rich TUI without the Python engine.",
                                    };
                                    pending = Some(Pending {
                                        at: Instant::now() + Duration::from_millis(1100),
                                        action: Action::Transcribe {
                                            text: text.to_string(),
                                            rec: 1.8,
                                            proc: 1.1,
                                            ready: 0.42,
                                            status: OutStatus::Typed,
                                        },
                                    });
                                }
                            }
                            Intent::OpenSettingsPicker => {
                                settings_picker::run_settings_picker(None, None, &mut app)?;
                            }
                            Intent::ResetTerminal => {}
                        }
                    }
                }
                Event::Resize(_, _) => {
                    let app_snapshot = &app;
                    rt.on_resize(app_snapshot)?;
                }
                _ => {}
            }
        }

        rt.draw(&app)?;
        std::thread::sleep(TICK);
    }

    let block = ui::event_block(
        &app,
        rt.width(),
        "SESSION ENDED",
        "vt-tui exiting. Terminal restored.",
        Level::Info,
    );
    rt.emit_block(&block)?;
    rt.terminal.show_cursor()?;
    Ok(())
}

fn apply_local_action(app: &mut App, rt: &mut Runtime, action: Action) -> io::Result<()> {
    match action {
        Action::Transcribe {
            text,
            rec,
            proc,
            ready,
            status,
        } => {
            app.transcription_count += 1;
            let width = rt.width();
            let block = ui::transcription_block(
                app, width, &text, rec, proc, ready, status, None, None, None,
            );
            rt.emit_block(&block)?;
            app.update_state(RunState::Ready, String::new());
        }
        Action::Event {
            title,
            message,
            level,
        } => {
            let width = rt.width();
            let block = ui::event_block(app, width, &title, &message, level);
            rt.emit_block(&block)?;
        }
        other => app.apply(other),
    }
    Ok(())
}

struct Pending {
    at: Instant,
    action: Action,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Intent {
    ToggleRecord,
    ToggleMeeting,
    OpenSettingsPicker,
    OpenSpeakerEditor,
    ResetTerminal,
    Quit,
}

/// Map a keypress to an intent, aware of the one screen whose keys differ.
///
/// The *meeting screen* (`RunState::Meeting`) has its own map: Space/Enter
/// start or stop the meeting capture, `s`/`S` open the speaker-name editor, and
/// `Esc`/`q`/`Ctrl+C` quit. `,` and `r` are deliberately unbound there. Every
/// other screen keeps the global contract exactly as it was: `Space`/`Enter`
/// record, `s`/`S`/`,` open the settings modal, `r` resets, `q`/`Esc`/`Ctrl+C`
/// quit. See docs/meeting_mode.md.
fn key_intent(key: KeyEvent, state: &RunState) -> Option<Intent> {
    if key.modifiers.contains(KeyModifiers::CONTROL) && key.code == KeyCode::Char('c') {
        return Some(Intent::Quit);
    }
    if *state == RunState::Meeting {
        return match key.code {
            KeyCode::Esc | KeyCode::Char('q') => Some(Intent::Quit),
            KeyCode::Char(' ') | KeyCode::Enter => Some(Intent::ToggleMeeting),
            KeyCode::Char('s') | KeyCode::Char('S') => Some(Intent::OpenSpeakerEditor),
            _ => None,
        };
    }
    // The settings modal is the single configuration entry point. There is no
    // global hotkey for it and no one-off toggle shortcuts: `s`/`S`/`,` opens
    // the modal, and every other setting (microphone, theme, presets) is
    // changed from inside it.
    match key.code {
        KeyCode::Esc | KeyCode::Char('q') => Some(Intent::Quit),
        KeyCode::Char(' ') | KeyCode::Enter => Some(Intent::ToggleRecord),
        KeyCode::Char('s') | KeyCode::Char('S') | KeyCode::Char(',') => {
            Some(Intent::OpenSettingsPicker)
        }
        KeyCode::Char('r') => Some(Intent::ResetTerminal),
        _ => None,
    }
}

fn titlecase(s: &str) -> String {
    let mut c = s.chars();
    match c.next() {
        Some(first) => first.to_uppercase().collect::<String>() + c.as_str(),
        None => String::new(),
    }
}

fn print_help() {
    println!(
        "vt-tui {VERSION} — ratatui frontend for Voice Transcriber\n\
         \n\
         USAGE:\n    vt-tui [--connect <socket>] [--no-demo] [--theme <name>]\n\
         \n\
         OPTIONS:\n\
         \x20   --connect <path>  Connect to the Python engine over a Unix socket\n\
         \x20   --no-demo         Standalone mode: start idle, drive from the keyboard\n\
         \x20   --theme <name>    auto | green | cyan | blue | magenta | yellow | red | white\n\
         \x20   -h, --help        Print this help\n\
         \n\
         KEYS:\n\
         \x20   Space / Enter     Start / stop recording (tap again to stop — hands-free)\n\
         \x20   s, S, ,           Settings & configuration modal (the only config entry point)\n\
         \x20                     Microphone, theme and presets are sub-pickers inside it\n\
         \x20   r                 Reset terminal & clipboard bridge\n\
         \x20   q, Esc, Ctrl+C    Quit\n\
         \n\
         MEETING SCREEN (while a meeting capture is active):\n\
         \x20   Space / Enter     Start / stop the meeting capture\n\
         \x20   s, S              Edit the speaker names (ordered list)\n\
         \x20   q, Esc, Ctrl+C    Quit"
    );
}

#[cfg(test)]
mod tests {
    use super::*;

    fn key(code: KeyCode) -> KeyEvent {
        KeyEvent::new(code, KeyModifiers::NONE)
    }

    /// Outside the meeting screen the global terminal contract is exactly what
    /// it always was.
    #[test]
    fn test_global_keys_are_unchanged_outside_the_meeting_screen() {
        for state in [RunState::Ready, RunState::Recording, RunState::Processing] {
            assert_eq!(
                key_intent(key(KeyCode::Char(' ')), &state),
                Some(Intent::ToggleRecord)
            );
            assert_eq!(
                key_intent(key(KeyCode::Enter), &state),
                Some(Intent::ToggleRecord)
            );
            assert_eq!(
                key_intent(key(KeyCode::Char('s')), &state),
                Some(Intent::OpenSettingsPicker)
            );
            assert_eq!(
                key_intent(key(KeyCode::Char('S')), &state),
                Some(Intent::OpenSettingsPicker)
            );
            assert_eq!(
                key_intent(key(KeyCode::Char(',')), &state),
                Some(Intent::OpenSettingsPicker)
            );
            assert_eq!(
                key_intent(key(KeyCode::Char('r')), &state),
                Some(Intent::ResetTerminal)
            );
            assert_eq!(
                key_intent(key(KeyCode::Char('q')), &state),
                Some(Intent::Quit)
            );
            assert_eq!(key_intent(key(KeyCode::Esc), &state), Some(Intent::Quit));
        }
    }

    /// The meeting screen is the one place the keys differ (docs/meeting_mode.md).
    #[test]
    fn test_meeting_screen_keys_differ() {
        let meeting = RunState::Meeting;
        assert_eq!(
            key_intent(key(KeyCode::Char(' ')), &meeting),
            Some(Intent::ToggleMeeting)
        );
        assert_eq!(
            key_intent(key(KeyCode::Enter), &meeting),
            Some(Intent::ToggleMeeting)
        );
        assert_eq!(
            key_intent(key(KeyCode::Char('s')), &meeting),
            Some(Intent::OpenSpeakerEditor)
        );
        assert_eq!(
            key_intent(key(KeyCode::Char('S')), &meeting),
            Some(Intent::OpenSpeakerEditor)
        );
        assert_eq!(key_intent(key(KeyCode::Esc), &meeting), Some(Intent::Quit));
        assert_eq!(
            key_intent(key(KeyCode::Char('q')), &meeting),
            Some(Intent::Quit)
        );
        // `,` and `r` are deliberately unbound on the meeting screen.
        assert_eq!(key_intent(key(KeyCode::Char(',')), &meeting), None);
        assert_eq!(key_intent(key(KeyCode::Char('r')), &meeting), None);
    }
}
