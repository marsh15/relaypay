# Design: the passbook

The RelayPay console is designed as an auditor's passbook. Every committed financial fact is
entered in ink on a ruled leaf. Anything provisional or ambiguous is visibly pencilled until
evidence inks it. Terminal failures are struck in madder. The direction contract lives in
`docs/design/console.md`; product intent lives in `PRODUCT.md`.

## Principles

1. **Facts before narrative.** Pages open on the record (table, proof, postings), not on a pitch.
   No eyebrows or kickers above headings; a note under a heading appears only when it carries
   information (sort order, a constraint, a unit).
2. **Ink, pencil, struck.** State is one vocabulary everywhere (`StateBadge` → `stateTone()` in
   `components/evidence/shared.tsx`):
   - *ink* (solid settled-green wash, filled dot): succeeded, captured, delivered, recovered…
   - *pencil* (dashed graphite border, hollow ring): pending, processing, requires review,
     ambiguous, scheduled; also empty states, which are dashed "nothing inked yet" leaves.
   - *struck* (madder wash, short bar): failed, dead letter, expired, terminated.
3. **Rules, not cards.** Sections are divided by a 1px ink rule under the page or section
   heading. Only records (a table, an operation, an event, the proof sheet) sit on a leaf.
4. **Money reads like a ledger.** Amount columns use `.numeric`: right-aligned tabular
   IBM Plex Mono with a madder column rule. Totals and balanced footings carry a double rule
   (`3px double`).

## Tokens (`apps/console/app/globals.css`)

| Role | Token | Value |
| --- | --- | --- |
| Ground | `--paper` | `#f2f4ee` |
| Record leaf | `--leaf` / `--leaf-2` | `#fbfcf8` / `#eaefe6` |
| Rulings | `--rule` / `--rule-strong` | `#d3ddd4` / `#9eb1a3` |
| Ink | `--ink` / `--ink-2` | `#14202b` / `#3c4a55` |
| Pencil | `--pencil` | `#5c6369` |
| Binding (nav rail) | `--binding` / `--binding-2` | `#163a2e` / `#21503f` |
| Primary action | `--accent` | `#1c5a44` |
| Ink state | `--settled` / `--settled-wash` | `#1b6542` / `#e4f0e8` |
| Struck state, money rule | `--madder` / `--madder-wash` / `--madder-rule` | `#a3352a` / `#fbece9` / `#e1b1a8` |
| Selection, row hover | `--highlight` / `--highlight-wash` | `#f6e27a` / `#fbf5d6` |

Light only: the console is used at a desk under office light, and the paper metaphor depends on it.

## Type

- **Archivo** (variable width, self-hosted through `next/font`) for all UI. Headings are set at
  `font-stretch: 92%`.
- **IBM Plex Mono** for identifiers, digests, money and counts, which is where passbook
  entries are machine-printed.
- Fixed rem scale (ratio about 1.2): `--step--1` 0.8125rem, `--step-0` 0.9375rem (body),
  `--step-1` 1.125rem (h2), `--step-2` 1.35rem, `--step-3` 1.625rem (h1).
- Table heads and nav group labels: 0.6875rem uppercase, 0.06–0.08em tracking.

## Shell

`ConsoleShell` renders the binding: a bottle-green rail at 64rem and wider, and a top bar with a
Menu disclosure below that. It contains:
- grouped navigation (Proof, Records, Money movement, Casework, Automation) with
  `aria-current`;
- **Find a record**, which opens the page of an ID (its own, or its payment's) or of a merchant reference;
- the sandbox note, the organisation, person and role that are signed in, and Sign out.

## Actions

- An action that moves money, sends an answer to the network, ends a recovery, changes a fee or a key, or asks
  the provider about an operation again opens a dialog that says what will happen (`ConfirmedAction`, or
  `ConfirmDialog` behind a form). A message that is due, and asking how a submission or a recovery action
  ended, start at the first press. Then the page says in place how it ended.
- A lost answer is never called a failure. The message says that the command may have been recorded, and
  a repeat uses the same key (`lib/console-command.ts`).
- Actions a role cannot use are not shown, or shown disabled. One line says which role can.
- An empty list says why it is empty: nothing yet, nothing for this filter, or not known.

## Motion

- State transitions run for 160ms (`--quick`).
- There is one authored moment: when a lost-response proof lands, its assertion entries ink in
  from left to right (clip-path, 240ms, 45ms stagger).
- Loading placeholders pulse like pencil lines.
- Under `prefers-reduced-motion: reduce` all motion is disabled.

## Browser surfaces

- Selection uses the highlighter yellow; the caret uses the accent.
- The focus ring is a 2px ink outline, cream on the binding.
- Scrollbars take `--rule-strong`.
- Selects use a drawn chevron.
- Icons are drawn SVG (`CheckMark`, wordmark), never Unicode glyphs.

## Contracts to keep

The Playwright and axe journeys in `apps/console/e2e` pin these elements:
- heading names and levels ("Payments" h1, "Payment evidence", "Capture finalized",
  "Questions", "Findings" …);
- link names ("Settlement" and "Payments" must stay unique);
- form labels;
- the `.state-badge` and `.assertion-mismatch` classes.

Run them before changing copy.
