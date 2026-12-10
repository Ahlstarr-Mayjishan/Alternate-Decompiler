use super::browser::{BackgroundReader, DirectoryBrowser, Entry};
use super::console::{
    Coord, Key, SmallRect, VK_RETURN, VK_UP, accept_key_repeat, push_coalesced, viewport_position,
};
use super::reference;
use super::renderer::{ScreenBuffer, display_width, fit, strip_ansi};
use super::state::{App, Layout, Panel, SavedConfig};
use super::view::{ExportStats, job_panel, lower_panel_widths, moved_index, pane_lines};
use super::workers::{
    JobUpdate, PreviewRequest, PreviewUpdate, SettingsRequest, SettingsUpdate, preview_reader,
    settings_reader,
};
use std::{
    fs,
    path::{Path, PathBuf},
    sync::mpsc,
};

fn test_app() -> App {
    let entries = |prefix: &str| {
        (0..12)
            .map(|index| Entry {
                path: PathBuf::from(format!("{prefix}{index}")),
                label: format!("{prefix}{index}/"),
                is_dir: true,
                bytes: None,
                shortcut: None,
            })
            .collect()
    };
    App {
        workspace: PathBuf::from("workspace"),
        config_path: PathBuf::from("config.json"),
        config: SavedConfig::default(),
        source_dir: PathBuf::from("source"),
        destination_dir: PathBuf::from("destination"),
        source_entries: entries("source"),
        destination_entries: entries("destination"),
        source_index: 5,
        destination_index: 8,
        source_offset: 0,
        destination_offset: 0,
        wheel_remainder: [0; 2],
        last_pointer: None,
        destination_empty: None,
        listed_source: None,
        listed_destination: None,
        browsers: [DirectoryBrowser::new(true), DirectoryBrowser::new(false)],
        settings_worker: settings_reader(),
        settings_generation: 0,
        settings_pending: false,
        export_updates: None,
        export_cancel: None,
        tovek_update_rx: None,
        tovek_update_cancel: None,
        live: None,
        live_checked: std::time::Instant::now(),
        tovek_enabled: true,
        tovek_auto_update: false,
        last_log: None,
        preview_worker: preview_reader(),
        preview_pending: false,
        preview_generation: 0,
        preview_cancel: None,
        dirty: true,
        sidebar_index: 0,
        manifest_info: Vec::new(),
        browser_panel: Panel::Source,
        drives: vec![PathBuf::from(r"C:\"), PathBuf::from(r"D:\")],
        drive_picker: None,
        last_output: None,
        reference_details: Vec::new(),
        shortcut_returns: Default::default(),
        stats: None,
        panel: Panel::Source,
        confirm_open: false,
        details_open: false,
        details_scroll: 0,
        status: String::new(),
        loading_since: None,
        should_quit: false,
        run_requested: false,
    }
}

#[test]
fn drive_picker_targets_the_active_browser_and_escape_changes_nothing() {
    let mut app = test_app();
    let source = app.source_dir.clone();
    let output = app.config.output_dir.clone();
    app.panel = Panel::Destination;
    app.handle_key(Key::Character('d'), 50, 18);
    assert!(
        app.drive_picker.is_some(),
        "small terminals need the drive picker too"
    );
    app.drives = vec![PathBuf::from(r"C:\"), PathBuf::from(r"D:\")];
    app.drive_picker = Some(1);
    app.handle_key(
        Key::MouseWheel {
            x: 2,
            y: 7,
            delta: -120,
        },
        50,
        18,
    );
    assert_eq!(app.drive_picker, Some(1));
    app.handle_key(Key::Enter, 50, 18);
    assert_eq!(app.destination_dir, PathBuf::from(r"D:\"));
    assert_eq!(app.source_dir, source);
    assert_eq!(
        app.config.output_dir, output,
        "drive navigation must not confirm an export target"
    );
    app.handle_key(Key::Character('d'), 50, 18);
    app.handle_key(Key::Escape, 50, 18);
    assert_eq!(app.destination_dir, PathBuf::from(r"D:\"));
    assert!(!app.should_quit);
}

#[test]
fn each_browser_has_an_explicit_drive_button_and_target_shortcut() {
    let mut app = test_app();
    let layout = Layout::new(160, 40);
    for panel in [Panel::Source, Panel::Destination] {
        app.panel = if panel == Panel::Source {
            Panel::Destination
        } else {
            Panel::Source
        };
        let left = if panel == Panel::Source {
            layout.source_x
        } else {
            layout.destination_x
        };
        let x = left + layout.browser_width - 4;
        app.handle_key(
            Key::MouseClick {
                x,
                y: layout.body_top,
                double: false,
            },
            160,
            40,
        );
        assert_eq!(app.browser_panel, panel);
        assert!(app.drive_picker.is_some());
        app.handle_key(Key::Escape, 160, 40);
    }
    app.handle_key(Key::Character('1'), 50, 18);
    assert_eq!(app.browser_panel, Panel::Source);
    app.handle_key(Key::Escape, 50, 18);
    app.handle_key(Key::Character('2'), 50, 18);
    assert_eq!(app.browser_panel, Panel::Destination);
    app.handle_key(Key::Escape, 50, 18);
    app.panel = Panel::Source;
    app.next_panel(160, 40);
    assert_eq!(
        app.browser_panel,
        Panel::Destination,
        "Tab must update the newly focused browser"
    );
}

#[test]
fn folder_shortcut_back_returns_to_its_origin_in_both_columns() {
    let mut app = test_app();
    for panel in [Panel::Source, Panel::Destination] {
        app.panel = panel;
        let old = if panel == Panel::Source {
            app.source_dir.clone()
        } else {
            app.destination_dir.clone()
        };
        let target = PathBuf::from(r"C:\ShortcutTarget");
        app.enter_directory(Entry {
            path: target.clone(),
            label: "alias ↗/".to_owned(),
            is_dir: true,
            bytes: None,
            shortcut: Some(old.join("alias.lnk")),
        });
        assert_eq!(
            if panel == Panel::Source {
                &app.source_dir
            } else {
                &app.destination_dir
            },
            &target
        );
        app.go_parent();
        assert_eq!(
            if panel == Panel::Source {
                &app.source_dir
            } else {
                &app.destination_dir
            },
            &old
        );
    }
}

#[test]
fn unsupported_files_are_visible_but_do_not_replace_selected_input() {
    let mut app = test_app();
    let original = PathBuf::from("input.ahl");
    app.config.manifest_path = Some(original.clone());
    app.source_entries = std::sync::Arc::from([Entry {
        path: PathBuf::from("application.exe"),
        label: "application.exe".to_owned(),
        is_dir: false,
        bytes: Some(42),
        shortcut: None,
    }]);
    app.source_index = 0;
    app.activate();
    assert_eq!(app.config.manifest_path, Some(original));
    assert!(!app.preview_pending);
    assert!(app.status.contains("browsing only"));
}

#[test]
fn sidebar_drive_hit_uses_last_browser_and_ignores_its_section_headings() {
    let mut app = test_app();
    app.panel = Panel::Destination;
    let layout = Layout::new(160, 40);
    assert!(!app.hover(2, layout.body_top + 6, 160, 40));
    assert_eq!(app.browser_panel, Panel::Destination);
    assert!(app.hover(2, layout.body_top + 8, 160, 40));
    assert_eq!(app.sidebar_index, 4);
    app.activate();
    assert_eq!(app.destination_dir, PathBuf::from(r"D:\"));
    assert_eq!(app.source_dir, PathBuf::from("source"));
    assert_eq!(
        layout.sidebar_index(layout.body_top + layout.upper_height - 1, 26, 28),
        None
    );
}

#[test]
fn drive_modal_keeps_exactly_one_active_row_and_fits_resized_windows() {
    let mut app = test_app();
    app.drives = (b'A'..=b'Z')
        .map(|ch| PathBuf::from(format!("{}:\\", ch as char)))
        .collect();
    for selected in [0, 12, 25] {
        app.drive_picker = Some(selected);
        for width in [24, 50, 80, 160, 240] {
            for height in [10, 18, 40] {
                let rows = app.render_rows(width, height);
                assert_eq!(rows.len(), height);
                let active = rows
                    .iter()
                    .filter(|row| row.contains("\x1b[30;46m"))
                    .count();
                assert_eq!(active, 1, "modal must hide the browser's active selection");
                let mut screen = ScreenBuffer::default();
                screen.present_to(rows, width, height, |_| Ok(())).unwrap();
            }
        }
    }
}

#[test]
fn selecting_a_parent_previews_child_and_migrates_nonempty_legacy_target() {
    let mut app = test_app();
    app.config.manifest_path = Some(PathBuf::from(r"C:\export\Nightbound.ahl"));
    app.config.output_dir = Some(app.destination_dir.clone());
    app.destination_empty = Some(false);
    app.open_confirmation();
    assert!(app.confirm_open);
    assert!(app.config.output_is_parent);
    assert_eq!(
        app.planned_output(),
        Some(app.destination_dir.join("Nightbound-rojo"))
    );
    let old: SavedConfig = serde_json::from_str(r#"{"outputDir":"D:\\previous"}"#).unwrap();
    assert!(
        !old.output_is_parent,
        "old exact-output settings remain readable"
    );
}

#[test]
fn missing_output_defaults_beside_input_without_persisting_an_implicit_choice() {
    let mut app = test_app();
    let input = PathBuf::from(r"D:\My Exports\Đêm tối.ahl");
    app.config.manifest_path = Some(input);
    app.destination_dir = PathBuf::from(r"C:\unrelated-browser");
    assert_eq!(
        app.planned_output(),
        Some(PathBuf::from(r"D:\My Exports\Đêm tối-rojo"))
    );
    app.open_confirmation();
    assert!(app.confirm_open);
    assert!(app.config.output_dir.is_none());
    assert!(!app.settings_pending);
    let confirmation = app.confirmation_lines(76).join("\n");
    assert!(confirmation.contains("Đêm tối-rojo"));
    assert!(confirmation.contains("Auto-creates"));
    app.config.output_dir = Some(PathBuf::from(r"C:\chosen"));
    app.config.output_is_parent = true;
    assert_eq!(
        app.planned_output(),
        Some(PathBuf::from(r"C:\chosen\Đêm tối-rojo"))
    );
}

#[test]
fn selection_stays_inside_list_bounds() {
    assert_eq!(moved_index(0, 3, -1), 0);
    assert_eq!(moved_index(2, 3, 1), 2);
    assert_eq!(moved_index(1, 3, 1), 2);
    assert_eq!(moved_index(0, 0, 1), 0);
}

#[test]
fn layout_uses_actual_terminal_size_and_collapses_narrow_browsers() {
    let layout = Layout::new(50, 18);
    assert_eq!(layout.width, 50);
    assert_eq!(layout.height, 18);
    assert!(layout.single_browser);
    assert_eq!(layout.browser_width, 49);
    assert_eq!(layout.lower_height, 5);
}

#[test]
fn removing_the_inner_rule_gives_each_pane_one_more_row() {
    let layout = Layout::new(160, 40);
    assert_eq!(layout.list_top, layout.body_top + 2);
    assert_eq!(layout.visible_entries, layout.upper_height - 3);
    assert_eq!(layout.visible_entries, 22);
}

#[test]
fn wide_layout_matches_sidebar_four_columns_and_full_width_lower_row() {
    let layout = Layout::new(240, 40);
    assert_eq!(layout.sidebar_width, 22);
    assert_eq!(layout.browser_width, 52);
    assert_eq!(layout.manifest_width, layout.browser_width);
    assert_eq!(layout.detail_width, layout.browser_width);
    assert_eq!(
        layout.upper_height + layout.lower_height + 1,
        layout.body_height
    );
    assert!(layout.three_lower_panels);

    let lower = lower_panel_widths(layout.width, layout.three_lower_panels);
    assert_eq!(lower.iter().sum::<usize>() + 4, layout.width - 1);
    assert_eq!(lower, [78, 78, 79]);

    let lower_y = layout.body_top + layout.upper_height;
    assert_eq!(layout.panel_at(1, lower_y, Panel::Source), None);
}

#[test]
fn narrow_layout_keeps_one_full_width_lower_panel() {
    let lower = lower_panel_widths(80, false);
    assert_eq!(lower, [79, 0, 0]);
}

#[test]
fn navigation_uses_os_repeat_and_actions_do_not_repeat() {
    assert!(accept_key_repeat(None, VK_UP));
    assert!(accept_key_repeat(Some(VK_UP), VK_UP));
    assert!(!accept_key_repeat(Some(VK_RETURN), VK_RETURN));
}

#[test]
fn mouse_coordinates_respect_the_current_viewport_origin_and_edges() {
    let window = SmallRect {
        left: 10,
        top: 20,
        right: 169,
        bottom: 59,
    };
    assert_eq!(
        viewport_position(Coord { x: 10, y: 20 }, window),
        Some((0, 0))
    );
    assert_eq!(
        viewport_position(Coord { x: 169, y: 59 }, window),
        Some((159, 39))
    );
    for position in [
        Coord { x: 9, y: 20 },
        Coord { x: 170, y: 20 },
        Coord { x: 10, y: 19 },
        Coord { x: 10, y: 60 },
    ] {
        assert_eq!(viewport_position(position, window), None);
    }
}

#[test]
fn wheel_scrolls_only_the_pane_under_the_pointer() {
    let mut app = test_app();
    let layout = Layout::new(160, 18);
    app.handle_key(
        Key::MouseWheel {
            x: layout.source_x + 1,
            y: layout.list_top,
            delta: -120,
        },
        160,
        18,
    );
    assert_eq!(app.panel, Panel::Source);
    assert_eq!(app.source_offset, 3);
    assert_eq!(app.source_index, 5);
    assert_eq!(app.destination_offset, 0);
    app.handle_key(
        Key::MouseWheel {
            x: layout.destination_x + 1,
            y: layout.list_top,
            delta: -120,
        },
        160,
        18,
    );
    assert_eq!(app.panel, Panel::Source);
    assert_eq!(app.destination_offset, 3);
    assert_eq!(app.destination_index, 8);
    assert_eq!(app.source_offset, 3);
}

#[test]
fn hover_focuses_and_selects_the_row_under_the_pointer() {
    let mut app = test_app();
    let layout = Layout::new(160, 40);
    app.hover(layout.destination_x + 1, layout.list_top + 2, 160, 40);
    assert_eq!(app.panel, Panel::Destination);
    assert_eq!(app.destination_index, 2);
    assert_eq!(app.source_index, 5);
}

#[test]
fn hover_keeps_the_chosen_export_and_single_click_confirms_an_input_file() {
    let mut app = test_app();
    let source = PathBuf::from("source/manifest.json");
    app.config_path = std::env::temp_dir()
        .join(format!(
            "potassium-absent-click-parent-{}",
            std::process::id()
        ))
        .join("settings.json");
    app.source_entries = std::sync::Arc::from([Entry {
        path: source.clone(),
        label: "manifest.json".to_owned(),
        is_dir: false,
        bytes: None,
        shortcut: None,
    }]);
    app.source_index = 0;
    let layout = Layout::new(160, 40);
    let (x, y) = (layout.source_x + 1, layout.list_top);
    app.handle_key(Key::MouseMove { x, y }, 160, 40);
    assert!(app.config.manifest_path.is_none());
    assert!(!app.preview_pending);
    app.handle_key(
        Key::MouseClick {
            x,
            y,
            double: false,
        },
        160,
        40,
    );
    assert_eq!(app.config.manifest_path, Some(source));
    assert!(app.preview_pending);
    assert!(app.settings_pending);
}

#[test]
fn only_the_focused_pane_shows_an_active_selection_marker() {
    let entries = vec![Entry {
        path: PathBuf::from("folder"),
        label: "folder/".to_owned(),
        is_dir: true,
        bytes: None,
        shortcut: None,
    }];
    let inactive = pane_lines(
        "SOURCE",
        Path::new("workspace"),
        &entries,
        (0, 0),
        8,
        false,
        30,
    );
    let active = pane_lines(
        "SOURCE",
        Path::new("workspace"),
        &entries,
        (0, 0),
        8,
        true,
        30,
    );
    assert!(!strip_ansi(&inactive[2]).contains('›'));
    assert!(strip_ansi(&active[2]).contains('›'));
    assert!(strip_ansi(&active[2]).contains("📁 folder/"));
}

#[test]
fn config_round_trips_windows_paths() {
    let config = SavedConfig {
        manifest_path: Some(PathBuf::from(r"C:\Potassium\workspace\place\manifest.json")),
        output_dir: Some(PathBuf::from(r"D:\Scripting\output")),
        output_is_parent: false,
        source_browser_dir: Some(PathBuf::from(r"C:\Potassium\workspace\place")),
        ..SavedConfig::default()
    };
    let encoded = serde_json::to_vec(&config).unwrap();
    let decoded: SavedConfig = serde_json::from_slice(&encoded).unwrap();
    assert_eq!(decoded.manifest_path, config.manifest_path);
    assert_eq!(decoded.output_dir, config.output_dir);
}

#[test]
fn fit_removes_ansi_before_clipping() {
    let clipped = fit("\x1b[31mabcdef\x1b[0m", 4);
    assert_eq!(strip_ansi(&clipped), "abc…");
}

#[test]
fn fit_counts_folder_emoji_as_two_terminal_cells() {
    let fitted = fit("📁 Folder", 12);
    assert_eq!(display_width(&strip_ansi(&fitted)), 12);
}

#[test]
fn stationary_pointer_does_not_pull_back_scrolled_viewport() {
    let mut app = test_app();
    let layout = Layout::new(160, 18);
    let (x, y) = (layout.source_x + 1, layout.list_top + 1);
    app.handle_key(Key::MouseMove { x, y }, 160, 18);
    let selected = app.source_index;
    for _ in 0..100 {
        app.handle_key(Key::MouseWheel { x, y, delta: -120 }, 160, 18);
        app.handle_key(Key::MouseMove { x, y }, 160, 18);
    }
    assert_eq!(
        app.source_offset,
        app.source_entries.len() - layout.visible_entries
    );
    assert_eq!(app.source_index, selected);
    let offset = app.source_offset;
    app.handle_key(Key::MouseMove { x, y: y + 1 }, 160, 18);
    assert_eq!(app.source_offset, offset);
    assert_eq!(app.source_index, offset + 2);
    app.dirty = false;
    app.handle_key(Key::MouseMove { x, y: y + 1 }, 160, 18);
    assert!(!app.dirty);
}

#[test]
fn fractional_wheel_accumulates_independently_for_each_pane() {
    let mut app = test_app();
    let layout = Layout::new(160, 18);
    app.mouse_wheel(layout.source_x + 1, layout.list_top, -60, 160, 18);
    app.mouse_wheel(layout.destination_x + 1, layout.list_top, -60, 160, 18);
    assert_eq!((app.source_offset, app.destination_offset), (0, 0));
    app.mouse_wheel(layout.source_x + 1, layout.list_top, -60, 160, 18);
    assert_eq!((app.source_offset, app.destination_offset), (3, 0));
}

#[test]
fn coalescing_preserves_clicks_and_wheel_direction_changes() {
    let mut keys = Vec::new();
    push_coalesced(&mut keys, Key::MouseMove { x: 1, y: 2 });
    push_coalesced(&mut keys, Key::MouseMove { x: 3, y: 4 });
    let click = Key::MouseClick {
        x: 3,
        y: 4,
        double: false,
    };
    push_coalesced(&mut keys, click);
    push_coalesced(
        &mut keys,
        Key::MouseWheel {
            x: 3,
            y: 4,
            delta: -120,
        },
    );
    push_coalesced(
        &mut keys,
        Key::MouseWheel {
            x: 3,
            y: 4,
            delta: -240,
        },
    );
    push_coalesced(
        &mut keys,
        Key::MouseWheel {
            x: 3,
            y: 4,
            delta: 120,
        },
    );
    assert_eq!(
        keys,
        vec![
            Key::MouseMove { x: 3, y: 4 },
            click,
            Key::MouseWheel {
                x: 3,
                y: 4,
                delta: -360
            },
            Key::MouseWheel {
                x: 3,
                y: 4,
                delta: 120
            }
        ]
    );
}

#[test]
fn rapid_navigation_has_at_most_one_highlight_across_all_panes() {
    let mut app = test_app();
    let layout = Layout::new(160, 18);
    for i in 0..600 {
        match i % 4 {
            0 => app.handle_key(Key::Down, 160, 18),
            1 => app.handle_key(
                Key::MouseMove {
                    x: layout.destination_x + 1,
                    y: layout.list_top + 1,
                },
                160,
                18,
            ),
            2 => app.handle_key(
                Key::MouseWheel {
                    x: layout.source_x + 1,
                    y: layout.list_top,
                    delta: -120,
                },
                160,
                18,
            ),
            _ => app.handle_key(Key::Tab, 160, 18),
        }
        let rows = app.render_rows(160, 18);
        assert!(
            rows.iter()
                .filter(|row| row.contains("\x1b[30;46m"))
                .count()
                <= 1
        );
    }
}

#[test]
fn ten_thousand_mixed_mouse_resize_and_focus_events_remain_consistent() {
    let mut app = test_app();
    let entries = |prefix: &str| {
        (0..10_000)
            .map(|i| Entry {
                path: PathBuf::from(format!("{prefix}/{i}")),
                label: format!("folder{i}/"),
                is_dir: true,
                bytes: None,
                shortcut: None,
            })
            .collect()
    };
    app.source_entries = entries("source");
    app.destination_entries = entries("destination");
    let sizes = [
        (240, 40),
        (160, 18),
        (50, 18),
        (104, 10),
        (80, 40),
        (220, 32),
    ];
    let mut screen = ScreenBuffer::default();
    for i in 0..10_000 {
        let (width, height) = sizes[(i / 97) % sizes.len()];
        let layout = Layout::new(width, height);
        let x = if i % 2 == 0 {
            layout.source_x + 1
        } else {
            layout.destination_x + 1
        };
        let y = layout.list_top + i % layout.visible_entries.max(1);
        let event = match i % 11 {
            0 => Key::MouseWheel { x, y, delta: -360 },
            1 => Key::MouseMove { x, y },
            2 => Key::MouseClick {
                x,
                y,
                double: false,
            },
            3 => Key::Tab,
            4 => Key::MouseWheel { x, y, delta: 60 },
            5 => Key::Resize,
            6 => Key::FocusLost,
            7 => Key::Down,
            8 => Key::PageUp,
            9 => Key::MouseWheel { x, y, delta: 120 },
            _ => Key::Home,
        };
        let selected = (app.source_index, app.destination_index);
        app.handle_key(event, width, height);
        if matches!(event, Key::MouseWheel { .. } | Key::Resize | Key::FocusLost) {
            assert_eq!(
                (app.source_index, app.destination_index),
                selected,
                "viewport/focus event changed committed row at event {i}"
            );
        }
        app.clamp_viewports(layout.visible_entries);
        assert!(app.source_index < app.source_entries.len());
        assert!(app.destination_index < app.destination_entries.len());
        assert!(
            app.source_offset
                <= app
                    .source_entries
                    .len()
                    .saturating_sub(layout.visible_entries)
        );
        assert!(
            app.destination_offset
                <= app
                    .destination_entries
                    .len()
                    .saturating_sub(layout.visible_entries)
        );
        let rows = app.render_rows(width, height);
        assert!(
            rows.iter()
                .filter(|row| row.contains("\x1b[30;46m"))
                .count()
                <= 1,
            "duplicate active selection at event {i}"
        );
        if i % 17 == 0 {
            screen.present_to(rows, width, height, |_| Ok(())).unwrap();
        }
    }
}

#[test]
fn stalled_settings_worker_does_not_block_mouse_or_resize() {
    let mut app = test_app();
    let (started, starting) = mpsc::channel();
    let (resume, blocked) = mpsc::channel();
    app.settings_worker = BackgroundReader::new(move |request: SettingsRequest| {
        started.send(()).unwrap();
        blocked.recv().unwrap();
        SettingsUpdate {
            generation: request.generation,
            result: Ok(()),
        }
    });
    app.request_persist();
    starting
        .recv_timeout(std::time::Duration::from_secs(2))
        .unwrap();
    for i in 0..1_000 {
        let layout = Layout::new(160, 18);
        app.handle_key(
            Key::MouseWheel {
                x: layout.source_x + 1,
                y: layout.list_top,
                delta: if i % 2 == 0 { -120 } else { 120 },
            },
            160,
            18,
        );
        app.handle_key(Key::Resize, 160, 18);
        app.poll_settings();
        assert!(app.settings_pending);
    }
    resume.send(()).unwrap();
    let deadline = std::time::Instant::now() + std::time::Duration::from_secs(2);
    while app.settings_pending && std::time::Instant::now() < deadline {
        app.poll_settings();
        std::thread::yield_now();
    }
    assert!(!app.settings_pending);
}

#[test]
fn asynchronous_settings_failure_keeps_the_session_selection_and_shows_the_error() {
    let mut app = test_app();
    app.config_path = std::env::temp_dir()
        .join(format!(
            "potassium-absent-settings-parent-{}",
            std::process::id()
        ))
        .join("settings.json");
    app.panel = Panel::Destination;
    app.handle_key(Key::Character('s'), 160, 40);
    assert_eq!(app.config.output_dir.as_ref(), Some(&app.destination_dir));
    let deadline = std::time::Instant::now() + std::time::Duration::from_secs(2);
    while app.settings_pending && std::time::Instant::now() < deadline {
        app.poll_settings();
        std::thread::yield_now();
    }
    assert!(!app.settings_pending);
    assert!(app.status.contains("settings could not be saved"));
    assert!(app.status.contains("session"));
}

#[test]
fn overview_counts_instance_classes_without_double_counting_compatibility_arrays() {
    let value = serde_json::json!({"schemaVersion":2,"nodes":[
        {"className":"Script","name":"same"},{"className":"Script","name":"same"},
        {"className":"LocalScript"},{"className":"ModuleScript"},
        {"className":"RemoteEvent"},{"className":"RemoteFunction"},
        {"className":"UnreliableRemoteEvent"},{"className":"Folder"}],
        "scripts":[{"className":"Script"}],"remotes":[{"className":"RemoteEvent"}]});
    let stats = ExportStats::from_manifest(&value).unwrap();
    assert_eq!(
        (stats.scripts, stats.local_scripts, stats.module_scripts),
        (2, 1, 1)
    );
    assert_eq!((stats.all_scripts(), stats.all_remotes()), (4, 3));
    let mut app = test_app();
    app.stats = Some(stats.clone());
    app.manifest_info = stats.lines();
    app.config.manifest_path = Some(PathBuf::from("manifest.json"));
    let rows = app.render_rows(160, 40);
    let plain = rows
        .iter()
        .map(|r| strip_ansi(r))
        .collect::<Vec<_>>()
        .join("\n");
    for label in [
        "EXPORT OVERVIEW",
        "LocalScript",
        "ModuleScript",
        "All remotes",
    ] {
        assert!(plain.contains(label), "{label} was hidden");
    }
}

#[test]
fn overview_supports_legacy_and_rejects_unknown_or_malformed_data() {
    let value = serde_json::json!({"scripts":[{"className":"LocalScript"}],"remotes":[{"className":"RemoteFunction"}]});
    let stats = ExportStats::from_manifest(&value).unwrap();
    assert_eq!((stats.all_scripts(), stats.all_remotes()), (1, 1));
    assert!(
        ExportStats::from_manifest(&serde_json::json!({"schemaVersion":99,"nodes":[]})).is_none()
    );
    assert!(
        ExportStats::from_manifest(&serde_json::json!({"schemaVersion":2,"nodes":[{}]})).is_none()
    );
}

#[test]
fn selected_export_counts_remain_visible_in_smaller_terminal_windows() {
    let mut app = test_app();
    let stats = ExportStats {
        scripts: 2,
        local_scripts: 57,
        module_scripts: 110,
        remote_events: 117,
        remote_functions: 22,
        unreliable_events: 0,
    };
    app.manifest_info = stats.lines();
    app.stats = Some(stats);
    app.config.manifest_path = Some(PathBuf::from("selected-export.ahl"));
    for width in [96, 110, 131, 160, 240] {
        for height in [30, 34, 40] {
            let text = app
                .render_rows(width, height)
                .iter()
                .map(|row| strip_ansi(row))
                .collect::<Vec<_>>()
                .join("\n");
            for label in [
                "selected-export.ahl",
                "EXPORT OVERVIEW",
                "LocalScript",
                "ModuleScript",
                "RemoteEvent",
                "RemoteFunction",
                "UnreliableRemoteEvent",
            ] {
                assert!(text.contains(label), "{label} hidden at {width}x{height}");
            }
        }
    }
}

#[test]
fn long_status_does_not_hide_the_loading_bar() {
    let panel = job_panel(
        &"A long status message. ".repeat(20),
        Some(std::time::Instant::now()),
        8,
        38,
    );
    assert!(panel.iter().any(|row| row.contains('━')));
}

#[test]
fn details_keep_full_paths_errors_and_do_not_quit_or_move_browsers() {
    let mut app = test_app();
    let message = "Write failed: ".to_owned() + &"permission details ".repeat(300);
    app.status = message.clone();
    let path = "exports/".to_owned() + &"a-long-directory/".repeat(12) + "選択.ahl";
    app.config.manifest_path = Some(PathBuf::from(&path));
    let before = (
        app.source_index,
        app.source_offset,
        app.destination_index,
        app.destination_offset,
    );
    app.handle_key(Key::Character('i'), 131, 40);
    assert!(app.details_open);
    let lines = app.details_lines(84).concat();
    assert!(lines.contains(&message));
    assert!(lines.contains(&path));
    app.handle_key(Key::End, 131, 40);
    assert!(app.details_scroll > 0);
    app.handle_key(Key::Escape, 131, 40);
    assert!(!app.details_open && !app.should_quit);
    assert_eq!(
        before,
        (
            app.source_index,
            app.source_offset,
            app.destination_index,
            app.destination_offset
        )
    );
}

#[test]
fn page_and_boundary_navigation_keep_cursor_visible() {
    let mut app = test_app();
    let layout = Layout::new(160, 18);
    app.handle_key(Key::End, 160, 18);
    assert_eq!(app.source_index, 11);
    assert!(app.source_index < app.source_offset + layout.visible_entries);
    app.handle_key(Key::Home, 160, 18);
    assert_eq!((app.source_index, app.source_offset), (0, 0));
    app.handle_key(Key::PageDown, 160, 18);
    assert_eq!(app.source_index, layout.visible_entries);
}

#[test]
fn malformed_binary_preview_does_not_stop_the_worker_or_block_the_next_input() {
    fn wait(reader: &BackgroundReader<PreviewRequest, PreviewUpdate>) -> PreviewUpdate {
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(3);
        loop {
            match reader.poll() {
                Ok(update) => return update,
                Err(mpsc::TryRecvError::Empty) => {}
                Err(mpsc::TryRecvError::Disconnected) => {
                    panic!("Preview worker stopped after malformed input")
                }
            }
            assert!(
                std::time::Instant::now() < deadline,
                "Preview did not complete"
            );
            std::thread::sleep(std::time::Duration::from_millis(5));
        }
    }
    let input = std::env::temp_dir().join(format!(
        "potassium-preview-binary-{}.rbxm",
        std::process::id()
    ));
    let valid = input.with_extension("ahl");
    fs::write(&valid,serde_json::to_vec(&serde_json::json!({"format":"potassium-ahl","formatVersion":1,"schemaVersion":2,"hierarchyFormat":"potassium-nodes-v2","nodes":[{"id":"s","name":"QA","className":"ModuleScript","sourceId":"code"}],"sources":[{"id":"code","source":"return 42"}]})).unwrap()).unwrap();
    let reader = preview_reader();
    let mut malformed = Vec::new();
    for (decoded, body) in [
        (4_u32, vec![0]),
        (8, vec![0x40, 0, 0, 0, 0]),
        (
            8,
            vec![0x28, 0xb5, 0x2f, 0xfd, 0x20, 4, 0x21, 0, 0, 0, 0, 0, 0],
        ),
    ] {
        let mut packet = b"<roblox!\x89\xff\r\n\x1a\n".to_vec();
        packet.extend([0; 18]);
        packet.extend(b"META");
        packet.extend((body.len() as u32).to_le_bytes());
        packet.extend(decoded.to_le_bytes());
        packet.extend([0; 4]);
        packet.extend(body);
        malformed.push(packet);
    }
    mod binary_strings {
        include!(concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/tests/support/binary_strings.rs"
        ));
    }
    for metadata in [false, true] {
        malformed.push(binary_strings::packet(
            metadata,
            Some(80),
            b"QA",
            b"return 42",
        ));
    }
    mod binary_content {
        include!(concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/tests/support/binary_content.rs"
        ));
    }
    for body in binary_content::malformed() {
        malformed.push(binary_content::packet(
            &body,
            binary_strings::packet(false, None, b"Content QA", b"return 42"),
        ));
    }
    mod binary_parents {
        include!(concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/tests/support/binary_parents.rs"
        ));
    }
    malformed.extend(binary_parents::malformed());
    let next_generation = malformed.len() as u64 + 1;
    for (index, packet) in malformed.into_iter().enumerate() {
        fs::write(&input, packet).unwrap();
        let generation = index as u64 + 1;
        assert!(reader.request(PreviewRequest {
            path: input.clone(),
            generation,
            cancel: std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false)),
        }));
        let result = wait(&reader);
        assert_eq!(result.generation, generation);
        assert!(result.result.is_err());
    }
    assert!(reader.request(PreviewRequest {
        path: valid.clone(),
        generation: next_generation,
        cancel: std::sync::Arc::new(std::sync::atomic::AtomicBool::new(false))
    }));
    let next = wait(&reader);
    assert_eq!(next.generation, next_generation);
    assert_eq!(next.result.unwrap().1.unwrap().module_scripts, 1);
    fs::remove_file(input).unwrap();
    fs::remove_file(valid).unwrap();
}

#[test]
fn stopped_worker_does_not_leave_infinite_loading() {
    let mut app = test_app();
    let (tx, rx) = mpsc::channel();
    drop(tx);
    app.export_updates = Some(rx);
    app.loading_since = Some(std::time::Instant::now());
    app.poll_export();
    app.poll_preview();
    assert!(app.loading_since.is_none());
    assert!(app.export_updates.is_none());
    assert!(app.status.contains("stopped unexpectedly"));
}

#[test]
fn escape_cancels_the_task_without_quitting_and_allows_retry_after_cleanup() {
    let mut app = test_app();
    let token = rbxl_script_extractor::control::CancelToken::default();
    app.export_cancel = Some(token.clone());
    app.loading_since = Some(std::time::Instant::now());
    let (tx, rx) = mpsc::channel();
    app.export_updates = Some(rx);
    app.handle_key(Key::Escape, 160, 40);
    assert!(token.is_cancelled());
    assert!(!app.should_quit);
    assert!(app.loading_since.is_some());
    tx.send(JobUpdate::Finished(Err(
        "Cancelled safely. Press C to retry.".to_owned(),
    )))
    .unwrap();
    app.poll_export();
    assert!(app.loading_since.is_none());
    assert!(app.export_cancel.is_none());
    assert!(app.status.starts_with("Cancelled safely"));
    app.config.manifest_path = Some(PathBuf::from("input.ahl"));
    app.config.output_dir = Some(PathBuf::from("output"));
    app.open_confirmation();
    assert!(app.confirm_open);
}

#[test]
fn dropping_app_after_terminal_error_requests_worker_cancellation() {
    let token = rbxl_script_extractor::control::CancelToken::default();
    {
        let mut app = test_app();
        app.export_cancel = Some(token.clone());
    }
    assert!(token.is_cancelled());
}

#[test]
fn background_links_are_part_of_the_active_export_and_show_in_details() {
    let mut app = test_app();
    let (send, receive) = mpsc::channel();
    app.export_updates = Some(receive);
    app.loading_since = Some(std::time::Instant::now());
    send.send(JobUpdate::Stage(
        "Mapping script links · Esc cancels".to_owned(),
    ))
    .unwrap();
    app.poll_export();
    assert!(app.loading_since.is_some());
    assert!(app.status.contains("Mapping script links"));
    send.send(JobUpdate::Reference(vec![
        "Source map: output/_ref/INDEX.md".to_owned(),
    ]))
    .unwrap();
    send.send(JobUpdate::Finished(Ok(
        "Created workspace; links ready".to_owned()
    )))
    .unwrap();
    app.poll_export();
    assert!(app.loading_since.is_none());
    assert!(
        app.details_lines(160)
            .iter()
            .any(|line| line.contains("_ref/INDEX.md"))
    );
}

#[test]
fn cancelled_analysis_keeps_the_successfully_created_workspace_status() {
    let mut app = test_app();
    let token = rbxl_script_extractor::control::CancelToken::default();
    token.cancel();
    app.export_cancel = Some(token);
    app.loading_since = Some(std::time::Instant::now());
    let (send, receive) = mpsc::channel();
    app.export_updates = Some(receive);
    send.send(JobUpdate::Finished(Ok(reference::incomplete(true))))
        .unwrap();
    app.poll_export();
    assert!(app.status.contains("preserved"));
    assert!(!app.status.contains("not published"));
    assert!(!app.status.contains("Export failed"));
}

#[test]
fn optional_snapshot_and_watch_settings_preserve_old_config_compatibility() {
    let old: SavedConfig = serde_json::from_str(r#"{"outputDir":"out"}"#).unwrap();
    assert!(old.reference_previous.is_none());
    assert!(old.reference_watch.is_none());
    let configured: SavedConfig = serde_json::from_str(
        r#"{"referencePrevious":"older-export","referenceWatch":"watch.txt"}"#,
    )
    .unwrap();
    let bytes = serde_json::to_vec(&configured).unwrap();
    let restored: SavedConfig = serde_json::from_slice(&bytes).unwrap();
    assert_eq!(
        restored.reference_watch.unwrap(),
        PathBuf::from("watch.txt")
    );
    assert_eq!(
        restored.reference_previous.unwrap(),
        PathBuf::from("older-export")
    );
}

#[test]
fn confirmation_mouse_buttons_and_hover_do_not_trigger_extra_draws() {
    let mut app = test_app();
    app.confirm_open = true;
    app.dirty = false;
    app.handle_key(Key::MouseMove { x: 46, y: 21 }, 160, 40);
    assert!(!app.dirty);
    assert!(!app.run_requested);
    app.handle_key(
        Key::MouseClick {
            x: 60,
            y: 21,
            double: false,
        },
        160,
        40,
    );
    assert!(!app.confirm_open);
    assert!(!app.run_requested);
    app.confirm_open = true;
    app.handle_key(
        Key::MouseClick {
            x: 46,
            y: 21,
            double: false,
        },
        160,
        40,
    );
    assert!(app.run_requested);
    assert!(!app.confirm_open);
}

#[test]
fn atomic_settings_replacement_preserves_old_content_on_failure() {
    let mut app = test_app();
    let temporary =
        std::env::temp_dir().join(format!("potassium-config-test-{}", std::process::id()));
    fs::create_dir_all(&temporary).unwrap();
    app.config_path = temporary.join("settings.json");
    app.persist().unwrap();
    let before = fs::read(&app.config_path).unwrap();
    let mut permissions = fs::metadata(&app.config_path).unwrap().permissions();
    permissions.set_readonly(true);
    fs::set_permissions(&app.config_path, permissions).unwrap();
    app.config.output_dir = Some(PathBuf::from("new destination"));
    assert!(app.persist().is_err());
    assert_eq!(fs::read(&app.config_path).unwrap(), before);
    // Clear only the readonly attribute of the exact test file before cleaning up.
    let mut permissions = fs::metadata(&app.config_path).unwrap().permissions();
    // This test module is Windows-only; this clears FILE_ATTRIBUTE_READONLY,
    // and cannot change Unix write permission bits.
    #[allow(clippy::permissions_set_readonly_false)]
    permissions.set_readonly(false);
    fs::set_permissions(&app.config_path, permissions).unwrap();
    fs::remove_file(&app.config_path).unwrap();
    fs::remove_dir(&temporary).unwrap();
}

#[test]
fn layout_and_modal_never_write_beyond_small_or_resized_terminal() {
    let mut app = test_app();
    app.confirm_open = true;
    for width in [1, 8, 23, 24, 50, 80, 103, 104, 141, 142, 219, 220, 240] {
        for height in [1, 5, 9, 10, 18, 40] {
            let mut screen = ScreenBuffer::default();
            screen
                .present_to(app.render_rows(width, height), width, height, |s| {
                    assert!(s.starts_with("\x1b[?2026h"));
                    Ok(())
                })
                .unwrap();
        }
    }
}

#[test]
#[ignore = "explicit release performance audit"]
fn render_performance_report() {
    let mut app = test_app();
    app.source_entries = (0..10000)
        .map(|i| Entry {
            path: PathBuf::from(format!("source/{i}")),
            label: format!("folder{i}/"),
            is_dir: true,
            bytes: None,
            shortcut: None,
        })
        .collect();
    let mut screen = ScreenBuffer::default();
    let mut bytes = 0;
    let start = std::time::Instant::now();
    for _ in 0..1000 {
        app.handle_key(Key::Down, 160, 40);
        bytes += screen
            .present_to(app.render_rows(160, 40), 160, 40, |_| Ok(()))
            .unwrap();
    }
    println!(
        "1000 frames / 10000 cached entries: {:.3} ms/frame, {} output bytes",
        start.elapsed().as_secs_f64() * 1000.0 / 1000.0,
        bytes
    );
}

#[test]
fn t_shortcut_toggles_tovek_and_updates_header_badge() {
    let mut app = test_app();
    assert!(app.tovek_enabled);
    assert!(app.render_rows(120, 30)[0].contains("TOVEK ON"));
    app.handle_key(Key::Character('t'), 120, 30);
    assert!(!app.tovek_enabled);
    assert!(app.render_rows(120, 30)[0].contains("TOVEK OFF"));
    assert_eq!(app.config.tovek_enabled, Some(false));
}
