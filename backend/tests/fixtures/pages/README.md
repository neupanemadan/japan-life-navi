# Parser fixture pages

These pages are **synthetic**: written from scratch for tests, modelled on the layout of Japanese
government CMS pages (headers, breadcrumbs, side menus, footers, Shift_JIS, era dates). They
are not copies of any real page, and their wording is not an official source.

| File | Tests |
| --- | --- |
| `immigration_notification.html` | `#tmp_contents` main area, breadcrumbs, global nav, sidebar, share box, nested list, table with rowspan/colspan, `<br>`, full-width era date in the content |
| `employment_insurance_sjis.html` | Shift_JIS bytes declared in `<meta>`, `#contents`, definition list, update date only in the footer, an unlabelled date in the body |
| `pension_kanji_dates.html` | `<main>`, kanji-numeral era date, 掲載日 and 更新日 together, half-width katakana, `<header>` holding the `<h1>` |
| `tax_english.html` | English page, `[role=main]`, table without `<thead>`, "Last updated: December 1, 2026" |
| `no_update_date.html` | No main container (falls back to `<body>`), no update label, text split across source lines |

Real pages will be added once the official source list exists (issue #1). Each real fixture
must keep the agency's attribution text, as required by its terms of use (plan §7.1).
