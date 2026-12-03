# Offline Markdown renderer

`marked.umd.js` is the unmodified UMD distribution of **Marked 12.0.2**, retrieved from the official npm package via https://cdn.jsdelivr.net/npm/marked@12.0.2/lib/marked.umd.js.

Upstream: https://github.com/markedjs/marked. The accompanying `MARKED-LICENSE.md` contains the upstream license. No CDN is used at runtime. `app.js` disables raw HTML, validates link protocols, replaces images with explicit links, and sanitizes the parsed HTML with an element and attribute allowlist before displaying it.
