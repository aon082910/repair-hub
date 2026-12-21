# Repair-Hub design rules

Read this before changing any page. The rules come from one real reference, not from taste.

## Reference

Tekmetric, a shop management program for auto repair shops. Taken from its public site and help pages (read 2026-12-20):

- A **Job Board** with three columns, left to right: Estimates, Work in Progress, Completed. Each card shows the customer, the vehicle, the total and the status.
- A repair order page where the jobs fill the wide side and the facts and actions sit beside them.
- Charcoal menu, white panels, small 6px corners. Our main color is the blue of our own icon, not the reference's orange.

Not taken: its name, logo, main color, pictures and marketing pages.

## Colors

All colors are variables at the top of `static/css/style.css`. Never write a color in a template.

| Variable | Light | Dark | Use |
|---|---|---|---|
| `--bg` / `--panel` | `#f3f3f1` / `#ffffff` | `#1b1b1b` / `#262626` | page / panels |
| `--rail` | `#2b2b2b` | `#121212` | menu on the left |
| `--brand` | `#3d8bfd` | same | bars and marks only, never small text |
| `--cta` | `#1f62b8` | same | main buttons, white text |
| `--accent` | `#1d5cab` | `#8fbcff` | links, current tab |
| `--text` / `--text-dim` | `#2b2b2b` / `#5c5d5f` | `#ededeb` / `#b0b0ac` | text / labels |
| `--control` | `#868682` | `#8c8c8c` | borders of fields and buttons |

White text on `--brand` is too weak to read, so buttons use the darker `--cta`.
Text needs 4.5:1 against its background and field borders need 3:1. Light is the default; the switch is in the menu.

## Fonts

Inter if it is installed, then the system font. Nothing is downloaded. Page title 1.55rem, section title 1.05rem bold, body 0.95rem. Sentence or title case, never all capitals. Money lines up on the right with even-width digits (`class="num"`).

## Spacing and shape

- Panels and buttons have 6px corners, fields and tags 4px.
- One thin border per panel. Only job cards have a shadow.
- The menu is 216px wide. Below 800px it becomes a row you can swipe at the top.
- The search box is in the bar at the top of every staff page.

## Panels

- **Job Board** (`.board.stages`): three columns. A card has the number and status on top, then customer (bold), vehicle, the complaint, and a bottom line with technician and total. The left edge has the status color.
- **Work order and estimate** (`.two-col`): complaint, labor, parts and total on the left; status, technician, links, invoice, inspections and warranty on the right. On a phone the right side comes first.
- **Total** (`.total-card`): labor, parts, tax, then the total in large type.
- **Customer pages** (`.sheet`): one narrow sheet with a blue top edge. A customer sees no shop tools.

## Tables

Plain rows with a thin line between them and a light row on hover. Headings are small, bold and gray. The first column is the link. Wide tables scroll inside their panel, not the page.

## Forms and buttons

- One blue button per panel at most. Every other button is white with a gray border.
- Labels are above the field. Rows that add a labor or part line use `.line-form`.
- Buttons say what they do: "Add Labor", "Create Invoice".

## Tags

`.badge` plus `status-<value>`. The word is always there; color only helps.

| Color | Statuses |
|---|---|
| Amber | Open, Sent, Scheduled, Monitor |
| Blue | In Progress, Confirmed |
| Red | Waiting on Parts, Declined, No-Show, Needs Attention |
| Green | Completed, Closed, Approved, Converted, Good |
| Gray | Draft, Invoiced, Cancelled |

## Words in the UI

Short, plain shop words. "Job Board" is the board, "work order" is the job. No symbols or emoji as icons.

## Do not

- Do not put `--brand` behind white text or use it for small text.
- Do not add a font, icon set or CSS framework.
- Do not show a status by color alone.
- Do not style the PDF pages (`templates/shop/pdf/`) with this file; they print in black on white.
