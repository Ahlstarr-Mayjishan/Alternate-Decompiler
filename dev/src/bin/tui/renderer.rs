//! Prepare a complete update before writing it. Cache only successfully presented frames.
use std::{fmt::Write as _, io};
use unicode_segmentation::UnicodeSegmentation;
use unicode_width::UnicodeWidthStr;

#[derive(Clone, Debug, Default, PartialEq, Eq)]
struct Cell {
    text: String,
    style: String,
    continuation: bool,
}

#[derive(Default)]
pub(super) struct ScreenBuffer {
    width: usize,
    height: usize,
    rows: Vec<String>,
    cells: Vec<Vec<Cell>>,
}

/// Only internally generated SGR styles are accepted. Other terminal controls are removed.
fn spans(text: &str) -> Vec<(&str, String)> {
    let mut result = Vec::new();
    let mut style = String::new();
    let mut position = 0;
    while position < text.len() {
        let tail = &text[position..];
        if let Some(parameters) = tail.strip_prefix("\x1b[") {
            if let Some(end) = parameters.find(|c: char| ('@'..='~').contains(&c)) {
                let end = end + 2;
                if tail.as_bytes()[end] == b'm' {
                    let parameters = &tail[2..end];
                    if parameters.is_empty() || parameters == "0" {
                        style.clear();
                    } else if parameters.chars().all(|c| c.is_ascii_digit() || c == ';') {
                        style.push_str(&tail[..=end]);
                    }
                }
                position += end + 1;
                continue;
            }
            break;
        }
        let end = tail.find('\x1b').unwrap_or(tail.len());
        if end == 0 {
            position += 1;
        } else {
            result.push((&tail[..end], style.clone()));
            position += end;
        }
    }
    result
}

#[cfg(test)]
pub(super) fn strip_ansi(text: &str) -> String {
    spans(text)
        .into_iter()
        .flat_map(|(s, _)| s.chars().filter(|c| !c.is_control()))
        .collect()
}

pub(super) fn display_width(text: &str) -> usize {
    UnicodeWidthStr::width(text)
}

/// Preserve styles, clip whole graphemes, and always return exactly `width` columns.
pub(super) fn fit(text: &str, width: usize) -> String {
    if width == 0 {
        return String::new();
    }
    let segments = spans(text);
    let plain: String = segments
        .iter()
        .flat_map(|(s, _)| s.chars().filter(|c| !c.is_control()))
        .collect();
    let clipped = display_width(&plain) > width;
    let limit = width - usize::from(clipped);
    let mut result = String::new();
    let mut columns = 0;
    let mut active_style = String::new();
    'segments: for (segment, style) in segments {
        if active_style != style {
            result.push_str("\x1b[0m");
            result.push_str(&style);
            active_style = style;
        }
        for grapheme in segment.graphemes(true) {
            if grapheme.chars().any(char::is_control) {
                continue;
            }
            let cells = display_width(grapheme);
            if columns + cells > limit {
                break 'segments;
            }
            result.push_str(grapheme);
            columns += cells;
        }
    }
    if clipped {
        result.push('…');
        columns += 1;
    }
    if !active_style.is_empty() {
        result.push_str("\x1b[0m");
    }
    result.push_str(&" ".repeat(width - columns));
    result
}

fn row_cells(text: &str, width: usize) -> Vec<Cell> {
    let mut result = Vec::with_capacity(width);
    for (segment, style) in spans(text) {
        for grapheme in segment.graphemes(true) {
            if grapheme.chars().any(char::is_control) {
                continue;
            }
            let count = display_width(grapheme);
            if count == 0 {
                if let Some(cell) = result
                    .iter_mut()
                    .rev()
                    .find(|c: &&mut Cell| !c.continuation)
                {
                    cell.text.push_str(grapheme);
                }
                continue;
            }
            if result.len() + count > width {
                break;
            }
            result.push(Cell {
                text: grapheme.to_owned(),
                style: style.clone(),
                continuation: false,
            });
            for _ in 1..count {
                result.push(Cell {
                    text: String::new(),
                    style: style.clone(),
                    continuation: true,
                });
            }
        }
    }
    result.resize_with(width, || Cell {
        text: " ".to_owned(),
        ..Cell::default()
    });
    result
}

impl ScreenBuffer {
    pub(super) fn present_to(
        &mut self,
        mut rows: Vec<String>,
        width: usize,
        height: usize,
        mut write: impl FnMut(&str) -> io::Result<()>,
    ) -> io::Result<usize> {
        let width = width.max(1);
        let height = height.max(1);
        rows.resize(height, String::new());
        rows.truncate(height);
        let resized = self.width != width || self.height != height;
        let mut changed_cells = Vec::new();
        let mut output = String::from("\x1b[?2026h\x1b[?7l\x1b[0m");
        if resized {
            output.push_str("\x1b[2J");
        }
        let mut changed = false;
        for (y, row) in rows.iter_mut().enumerate() {
            // Reserve the last column; no write can scroll the bottom-right cell.
            *row = fit(row, width.saturating_sub(1));
            if !resized && self.rows[y] == *row {
                continue;
            }
            let cells = row_cells(row, width.saturating_sub(1));
            let previous = self.cells.get(y);
            let mut first = if resized {
                0
            } else {
                (0..cells.len())
                    .find(|&x| previous.and_then(|r| r.get(x)) != Some(&cells[x]))
                    .unwrap_or(cells.len())
            };
            let mut end = if resized {
                cells.len()
            } else {
                (0..cells.len())
                    .rfind(|&x| previous.and_then(|r| r.get(x)) != Some(&cells[x]))
                    .map_or(first, |x| x + 1)
            };
            if first < end || resized {
                while first > 0
                    && (cells[first].continuation
                        || previous
                            .and_then(|r| r.get(first))
                            .is_some_and(|c| c.continuation))
                {
                    first -= 1;
                }
                while end < cells.len()
                    && (cells[end].continuation
                        || previous
                            .and_then(|r| r.get(end))
                            .is_some_and(|c| c.continuation))
                {
                    end += 1;
                }
                let _ = write!(output, "\x1b[{};{}H\x1b[0m", y + 1, first + 1);
                let mut style = String::new();
                for cell in &cells[first..end] {
                    if cell.continuation {
                        continue;
                    }
                    if style != cell.style {
                        output.push_str("\x1b[0m");
                        output.push_str(&cell.style);
                        style.clone_from(&cell.style);
                    }
                    output.push_str(&cell.text);
                }
                output.push_str("\x1b[0m");
                if resized {
                    output.push_str("\x1b[K");
                }
                changed = true;
            }
            changed_cells.push((y, cells));
        }
        if !changed {
            self.rows = rows;
            return Ok(0);
        }
        output.push_str("\x1b[H\x1b[?7h\x1b[?2026l");
        if let Err(error) = write(&output) {
            // A partial write invalidates the cache; the next attempt repairs the whole screen.
            self.width = 0;
            self.height = 0;
            return Err(error);
        }
        self.width = width;
        self.height = height;
        self.rows = rows;
        if resized {
            self.cells = vec![Vec::new(); height];
        }
        for (y, cells) in changed_cells {
            self.cells[y] = cells;
        }
        Ok(output.len())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn one_complete_write_and_no_write_for_identical_frame() {
        let mut screen = ScreenBuffer::default();
        let mut writes = Vec::new();
        screen
            .present_to(vec!["old".into()], 100, 4, |s| {
                writes.push(s.to_owned());
                Ok(())
            })
            .unwrap();
        assert_eq!(writes.len(), 1);
        assert!(writes[0].starts_with("\x1b[?2026h"));
        assert!(writes[0].ends_with("\x1b[?2026l"));
        assert_eq!(
            screen
                .present_to(vec!["old".into()], 100, 4, |_| panic!(
                    "idle frame was written"
                ))
                .unwrap(),
            0
        );
    }

    #[test]
    fn selection_transition_clears_old_background_in_same_frame() {
        let mut screen = ScreenBuffer::default();
        screen
            .present_to(
                vec!["\x1b[30;46m› one\x1b[0m".into(), "  two".into()],
                60,
                2,
                |_| Ok(()),
            )
            .unwrap();
        let mut delta = String::new();
        screen
            .present_to(
                vec!["  one".into(), "\x1b[30;46m› two\x1b[0m".into()],
                60,
                2,
                |s| {
                    delta.push_str(s);
                    Ok(())
                },
            )
            .unwrap();
        assert!(delta.contains("\x1b[1;1H\x1b[0m  one"));
        assert!(delta.contains("\x1b[2;1H\x1b[0m"));
        assert!(!delta.contains("\x1b[2J"));
        assert!(delta.len() < 160, "selection repainted unrelated columns");
    }

    #[test]
    fn failed_write_does_not_commit_cache() {
        let mut screen = ScreenBuffer::default();
        assert!(
            screen
                .present_to(vec!["row".into()], 20, 1, |_| Err(io::Error::other(
                    "failure"
                )))
                .is_err()
        );
        screen
            .present_to(vec!["row".into()], 20, 1, |s| {
                assert!(s.contains("\x1b[2J"));
                Ok(())
            })
            .unwrap();
    }

    #[test]
    fn clipping_preserves_selection_and_exact_width_for_unicode() {
        for text in [
            "📁 abc",
            "👨‍👩‍👧‍👦 folder",
            "Việt",
            "漢字",
            "\x1b[30;46m📁 long folder\x1b[0m",
        ] {
            for width in 0..24 {
                assert_eq!(display_width(&strip_ansi(&fit(text, width))), width);
            }
        }
        assert!(fit("\x1b[30;46mlong name\x1b[0m", 4).contains("\x1b[30;46m"));
        assert!(!fit("bad\x1b[2Jname\r\n", 20).contains("\x1b[2J"));
    }

    #[test]
    fn wide_glyph_replacement_updates_both_cells() {
        let mut screen = ScreenBuffer::default();
        screen
            .present_to(vec!["📁 z".into()], 8, 1, |_| Ok(()))
            .unwrap();
        screen
            .present_to(vec!["a  z".into()], 8, 1, |s| {
                assert!(s.contains("\x1b[1;1H\x1b[0ma "));
                Ok(())
            })
            .unwrap();
    }
}
