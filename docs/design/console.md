---
version: 1
slug: "apps-console"
primary_target: "apps/console"
related_targets: []
---

## Direction contract
THESIS: The console is an auditor's passbook. Every committed financial fact is entered in ink on a ruled leaf; anything provisional or ambiguous is visibly pencilled until evidence inks it.
OWN-WORLD: Indian bank passbooks and double-entry ledger books: pale security-print paper, bottle-green cloth binding, hairline green rulings, madder-red money-column rules, double rules under totals, auditors' highlighter for selection.
STORY: An operator opens a record, reads facts before narrative, and can tell at a glance which entries are inked (committed), pencilled (ambiguous/pending) or struck (failed).
FIRST VIEWPORT: Binding rail with grouped navigation and an open-record-by-ID field; a compact folio header (no eyebrow, 1.5rem title, scope picker); the ruled ledger table or proof starts above the fold.
FORM: seed:c2e96919997974b6 / Passbook pick. Archivo (variable width) for UI, IBM Plex Mono for identifiers, digests and figures; fixed rem scale 1.2; sections divided by rules, not cards; tabular numerals; ink/pencil/strike state marks drawn in CSS.
FINISH: One authored motion: assertion entries ink in left-to-right when a proof lands (clip-path, 200ms, 40ms stagger), disabled under reduced motion. Everything else 150-200ms state transitions. Selection, focus, caret and scrollbars themed from the palette.
