//! Responsive TUI panel geometry and hit-testing layout.

use crate::view::sidebar_drive_start;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Panel {
    Sidebar,
    Source,
    Destination,
}

#[derive(Clone, Copy)]
pub(crate) struct Layout {
    pub(crate) width: usize,
    pub(crate) height: usize,
    pub(crate) body_top: usize,
    pub(crate) body_height: usize,
    pub(crate) upper_height: usize,
    pub(crate) lower_height: usize,
    pub(crate) single_browser: bool,
    pub(crate) three_lower_panels: bool,
    pub(crate) sidebar_width: usize,
    pub(crate) manifest_width: usize,
    pub(crate) detail_width: usize,
    pub(crate) browser_width: usize,
    pub(crate) source_x: usize,
    pub(crate) destination_x: usize,
    pub(crate) list_top: usize,
    pub(crate) visible_entries: usize,
}

impl Layout {
    pub(crate) fn new(width: usize, height: usize) -> Self {
        let width = width.max(1);
        let height = height.max(1);
        let single_browser = width < 54;
        let content_width = width.saturating_sub(1);
        let sidebar_width = if width >= 104 {
            (width / 10).clamp(17, 22)
        } else {
            0
        };
        let four_top_columns = width >= 220;
        let detail_width = if !four_top_columns && width >= 142 {
            (width / 4).clamp(30, 42)
        } else {
            0
        };
        let browser_width = if single_browser {
            content_width.max(1)
        } else if four_top_columns {
            content_width
                .saturating_sub(sidebar_width + 8)
                .checked_div(4)
                .unwrap_or(0)
                .max(1)
        } else {
            let gaps = if detail_width > 0 { 6 } else { 4 };
            content_width.saturating_sub(sidebar_width + detail_width + gaps) / 2
        };
        let manifest_width = if four_top_columns { browser_width } else { 0 };
        let detail_width = if four_top_columns {
            browser_width
        } else {
            detail_width
        };
        let source_x = if sidebar_width > 0 {
            sidebar_width + 2
        } else {
            0
        };
        let destination_x = source_x + browser_width + 2;
        let body_top = 3;
        let footer_top = height.saturating_sub(3);
        let body_height = footer_top.saturating_sub(body_top);
        let can_show_lower = body_height >= 12;
        let upper_height = if can_show_lower {
            let lower_reserve = if width >= 96 && body_height >= 15 {
                9
            } else {
                6
            };
            (body_height * 3 / 4)
                .max(6)
                .min(body_height.saturating_sub(lower_reserve))
        } else {
            body_height
        };
        let lower_height = if can_show_lower {
            body_height.saturating_sub(upper_height + 1)
        } else {
            0
        };
        Self {
            width,
            height,
            body_top,
            body_height,
            upper_height,
            lower_height,
            single_browser,
            three_lower_panels: width >= 96,
            sidebar_width,
            manifest_width,
            detail_width,
            browser_width,
            source_x,
            destination_x,
            list_top: body_top + 2,
            visible_entries: upper_height.saturating_sub(3),
        }
    }

    pub(crate) fn panel_at(self, x: usize, y: usize, focused: Panel) -> Option<Panel> {
        if self.sidebar_width > 0
            && x < self.sidebar_width
            && (self.body_top..self.body_top + self.upper_height).contains(&y)
        {
            return Some(Panel::Sidebar);
        }
        if !(self.body_top..self.body_top + self.upper_height).contains(&y) {
            return None;
        }
        if self.single_browser {
            return (x < self.width).then_some(if focused == Panel::Destination {
                Panel::Destination
            } else {
                Panel::Source
            });
        }
        if (self.source_x..self.source_x + self.browser_width).contains(&x) {
            Some(Panel::Source)
        } else if (self.destination_x..self.destination_x + self.browser_width).contains(&x) {
            Some(Panel::Destination)
        } else {
            None
        }
    }

    pub(crate) fn entry_index(self, y: usize, start: usize, len: usize) -> Option<usize> {
        let row = y.checked_sub(self.list_top)?;
        if row >= self.visible_entries {
            return None;
        }
        let index = start + row;
        (index < len).then_some(index)
    }

    pub(crate) fn drive_button_at(self, x: usize, y: usize, focused: Panel) -> Option<Panel> {
        if y != self.body_top || self.browser_width < 12 {
            return None;
        }
        let panel = self.panel_at(x, y, focused)?;
        let left = match panel {
            Panel::Source => self.source_x,
            Panel::Destination if self.single_browser => 0,
            Panel::Destination => self.destination_x,
            Panel::Sidebar => return None,
        };
        (left + self.browser_width - 6..left + self.browser_width - 1)
            .contains(&x)
            .then_some(panel)
    }

    pub(crate) fn sidebar_index(
        self,
        y: usize,
        drive_count: usize,
        selected: usize,
    ) -> Option<usize> {
        if y >= self.body_top + self.upper_height.saturating_sub(1) {
            return None;
        }
        let row = y.checked_sub(self.body_top + 2)?;
        let start = sidebar_drive_start(selected, self.upper_height);
        if row < 3 {
            Some(row)
        } else if row >= 5 && start + row - 5 < drive_count {
            Some(3 + start + row - 5)
        } else {
            None
        }
    }
}
