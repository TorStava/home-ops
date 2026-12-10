# Design file: the tools zone's public screens

The tools zone's public pages are the landing page (`index.html`, the apex), the links page (`tools.html`) and the
not-found page (`404.html`). They are rendered by `scripts/render-tools-site.py` from `kubernetes/apps/tools/tools.yaml`;
edit the script, not the HTML. This file wins over general taste, never over the WCAG 2.2 AA floor.

## PACT

- **Who:** anyone with the link, on a phone or a laptop, often arriving from a message. No account, no sign-in.
- **Task:** find the tool they were told about and open it.
- **Where:** a public web page, any width from 320 px.
- **On what:** static HTML and one stylesheet. No script, no web fonts, no images, no third-party requests
  (the Content-Security-Policy in `site/app/resources/nginx.conf` forbids them).

Kind of surface: utility. It informs and links; it does not sell.

## Screens and states

| Screen | Holds | States |
| --- | --- | --- |
| Landing (`/`) | heading, one line of purpose, one card per tool | empty ("No tools are published yet. Check back soon."), one tool, many tools |
| Links (`/tools.html`) | same list, with a link back to the start page | same as landing |
| Not found (`/404.html`, any unknown path on the apex) | heading, one sentence, a link to the start page | one state |

Loading and error states do not apply: the pages are static. A tool's own subdomain is that tool's screen, not this
file's.

## Rules

- One column, `max-width` 46rem, at least 1.25rem side padding, so 320 px reflows with no sideways scroll.
- Colours are the six tokens at the top of `STYLE` in the script (`--bg --fg --muted --card --line --accent`), in a
  light and a dark set that follow `prefers-color-scheme`. Add a token there; no colour literal elsewhere.
- Type: the system font stack, 1rem body, 1.75rem heading; sizes in rem so text resizes.
- Each card is one link (icon, name, description). The whole card is the target, well over 24 px high. Every link
  has a visible 2 px focus outline; hover only adds a border colour.
- The icon is decoration (`aria-hidden`); the name carries the meaning. Never colour alone: links are underlined
  outside cards.
- Each page has a unique `<title>`, one `h1`, a `main` landmark and `lang="en"`.
- Copy: plain English, short, no jargon, no blame in the error page.

## Checking a change

Render with a sample list, serve the folder and run
`ui-check <url> --path /index.html --path /tools.html --path /404.html --theme light,dark,forced --widths 320,360,768,1280`.
It must exit 0. Do the keyboard pass by hand. Last run Wed 9 Dec 2026 (#1387): 0 axe violations, 0 contrast failures,
every focus stop visible, no targets under 24 px.
