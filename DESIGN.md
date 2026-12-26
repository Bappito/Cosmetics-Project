# Design system: Cosmetics ERP

The look follows IBM's Carbon style as analysed in
the IBM `DESIGN.md` of the awesome-design-md collection (github.com/voltagent/awesome-design-md),
adapted for a dense Hebrew and English business app. It borrows the style only: no IBM logo, name or
imagery appears in the app. Where this file and the analysis differ, this file wins.

## Principles

- Flat and square. Depth comes from layers (white surfaces on a gray page) and 1px lines, not
  shadows. Floating week windows are the one exception.
- One accent, blue, for primary actions, links, focus and the selected tab. Green, yellow and red
  mean status only.
- Information stays dense. Never remove a figure to make a screen look calmer.
- Every screen works right to left and left to right, in light and dark, and on a phone.

## Tokens

All values live at the top of `erp/static/erp/app.css`. Use the variables, not literal colours.

| Role | Variable | Light | Dark |
| --- | --- | --- | --- |
| Page background | `--bg` | `#f4f4f4` | `#121212` |
| Surfaces: title band, tiles, cards, tables | `--surface` | `#ffffff` | `#1c1c1c` |
| Table headers, fields inside a surface | `--surface-2`, `--field` | `#f4f4f4` | `#262626` |
| Side menu (scoped to `.sidebar`) | `--side-bg` | `#161616` | the same |
| Text, secondary text | `--text`, `--muted` | `#161616`, `#525252` | `#f4f4f4`, `#c6c6c6` |
| Lines, control lines | `--border`, `--border-strong` | `#e0e0e0`, `#8d8d8d` | `#393939`, `#6f6f6f` |
| Primary action | `--solid` | `#0f62fe` | `#0f62fe` |
| Success, danger, warning text | `--success`, `--danger`, `--warning` | `#0e6027`, `#da1e28`, `#7a5700` | `#42be65`, `#ff8389`, `#f1c21b` |

The status text colours are darker than the analysis lists, so they stay readable on white.

### Status fills

Every status shown as a block (week tiles, their legend, totals, result rows, status and expiry
badges) uses a filled colour, never a thin line or a faint tint.

| Status | Variables | Light | Dark |
| --- | --- | --- | --- |
| Enough, done | `--ok-fill`, `--ok-ink` | `#a7f0ba` with `#022d0d` | `#198038` with white |
| Waiting on a delivery, expiring | `--warn-fill`, `--warn-ink` | `#f1c21b` with `#161616` | the same |
| Short, expired | `--bad-fill`, `--bad-ink` | `#da1e28` with white | the same |
| Open, in progress | `--info-fill`, `--info-ink` | `#d0e2ff` with `#002d9c` | `#0043ce` with white |
| No activity | `--none-fill`, dashed line | `#f4f4f4` | `#262626` |

Colour is never the only signal: short week tiles also carry a **!** mark.

## Type

IBM Plex Sans (Latin) and IBM Plex Sans Hebrew, served from `erp/static/erp/fonts/` so no internet
connection is needed; Segoe UI or Arial if a file fails to load. Weights 300 to 700. Page titles are
28px light, section titles 16px semibold, body 14px, large figures 32px light. Numbers use tabular
figures.

## Shape and spacing

- Corners: 0. Small tags 2px. Status badges are the only pills.
- Controls are 40px high (36px inside tables). Spacing follows a 4px grid.

## Components

- **Side menu:** dark column in both themes; the current screen has a lighter fill and a blue icon.
- **Page header:** title and description on a white band across the top of the page.
- **Figures:** one tile each, with a small gap between tiles.
- **Dashboard tabs:** each figure is a link with a coloured top line (red expired, yellow expiring,
  dark orders, blue packing, green profit). The chosen tile takes the surface colour (`--tab-idle` for
  the others) and a blue bottom line; its table sits underneath, also marked in blue.
- **Expiry rows:** batches that have expired or are about to are filled across the whole row
  (`--bad-row`, `--warn-row`), with the date as a badge.
- **Buttons:** blue solid for the main action; outlined for the rest, including actions repeated on
  every table row. A button shrinks slightly while pressed (menu rows and tabs do not).
- **Fields:** the opposite shade of what they sit on, with a line underneath; blue frame on focus.
- **Tabs:** blue line under the chosen tab. The data switch inverts the chosen part.
- **Tables:** gray header band, 1px row lines.
- **Week boards (PRR and master work):** one filled tile per week, coloured by status. Arrival
  markers sit on a plain chip so they read on any colour.

## The rose look (standard)

`erp/static/erp/glass.css` is laid over rose on every screen and wins over everything above and below:
full-screen frosted glass over a warm blurred room, one dark theme only, pastel colours with dark words on them (periwinkle `#c2ccff`, mint, butter, rose), rounded panes,
the areas in the top bar and the screens of an area in a bottom pill (900px and wider). Menus, pop-ups
and sticky table cells are solid, so text stays readable. `carbon.css` is the previous look, not loaded.

| Role | Light | Dark |
| --- | --- | --- |
| Page, surface, field | `#f7f7f5`, `#ffffff`, `#ebebe8` | `#111110`, `#1c1c1a`, `#2a2a27` |
| Text, secondary text | `#111111`, `#55554f` | `#f5f5f2`, `#bcbcb5` |
| Primary action | `#c00e66` | `#c00e66` |
| Expired and short (kept apart from the pink) | `#b3261e` | `#c4331f` |

Rubik (Hebrew and Latin, bundled). Corners: cards 20px, fields 12px, buttons fully round. Page titles are
40px light. The menu is across the top: areas as pills, the screens of the open area underneath. Dashboard
tiles carry a short colour mark, and the chosen tile is inverted.

`teal` (`looks/teal.css`) stays available through `ERP_LOOK`. Status colours keep their meaning in every look.
