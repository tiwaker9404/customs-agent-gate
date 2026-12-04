# Customs design system: the inspection gate

The product is customs at a container port. Each agent action is a container; nine lamps on a gate rule on it; whatever a person reads closely (manifests, records, rules) is paper laid on the yard. Built Nov 30, 2026, replacing the earlier pleading-paper look.

## Scene
Judges at a bright demo table on a laptop, and attendees on phones. The yard is dark so the lamps and containers carry the page; reading surfaces are light paper for long text.

## Colour (roles, not decoration)
| Token | Value | Job |
| --- | --- | --- |
| `--desk` | #1c2124 | asphalt ground |
| `--yard-2` / `--yard-3` / `--yard-4` | #242b2f / #2d363b / #39444a | panels, unlit lamps, raised controls |
| `--ink` / `--ink-2` / `--ink-3` | #eef1f0 / #b9c2c6 / #8f9a9f | text on the yard |
| `--paper` / `--paper-2` | #f3f4f1 / #e8eae6 | documents; inside `.paper` containers the same `--ink*`, `--line*` and ruling names switch to ink-on-paper values |
| `--lane` | #f2c230 | the one primary action, active nav, lane paint, focus. Nothing else is yellow |
| `--clear` `--amend` `--hold` `--deny` | #3fbf78 #6fb1ff #ffb02e #ff5444 (on paper: #1d7a4a #1f5fb8 #9a5b00 #c0271b) | lamp and ruling colours; always paired with a word or letter |
| agents | sales #2f6a9f, support #3d7a57, payables #9c3f2c, content #a15c16, operations #6f7a80 | container and tag colour only |

## Type
Self-hosted in `customs/static/fonts` (`fonts.css`). Barlow Condensed 500 to 800 for headings, labels, lamps and ruling words; Barlow 400 to 700 for text and controls; Big Shoulders Stencil Text only for container IDs (`SLS 0004`). A monospace face is used only for code, the rules YAML and hashes.

## Components
- **Container**: corrugated (repeating ribs), corner castings, stencil ID and one line of what it is. Coloured by agent. `.container`, `.tag`, `.box` (front door).
- **Gate**: two posts, a beam and nine lamps spelling CLEARANCE (Consent, Lineage, Evidence, Addressee, Records, Approval, Numbers, Confidential, Exposure). A lamp is unlit, green, blue (sent back), amber (held) or red (denied). A barrier drops only on a denial.
- **Ruling word**: Cleared, Sent back, Held, Denied, in condensed 800 in the ruling colour, with the reason in plain text under it.
- **Manifest**: paper document with an agent-coloured top band, numbered lines, struck lines in deny ink with the reason under them, footnoted sources, and a side column of findings.
- **Places**: three top tabs (Gate, Desk, Record) with a sub-tab row for Desk and Record.
- **Buttons**: primary is lane yellow with dark ink; secondary is an outline. Approve and block stay outlined in clear and deny ink on paper.

## Motion
One moment: a container rolls to the gate, the lamps light left to right (70 ms apart), and the ruling rises. The barrier drops on a denial. A held action slides to the bay, a sent-back one backs off, and a cleared one leaves. Everything else is still. `prefers-reduced-motion` removes the motion and keeps every state.

## Rules
- A ruling is never colour alone: a letter on every lamp, a word for every ruling.
- No glow halos, gradient text, eyebrow labels or rounded cards. The only repeating stripes are the materials themselves (container ribs, lane paint).
- Copy names things the way the yard does: send through, the gate, held for you, manifest.
