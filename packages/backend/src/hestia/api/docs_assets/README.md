# Vendored API docs assets

Served under `/_docs/` for `/docs` (Swagger UI) and `/redoc` (ReDoc), so the
management origin never runs third-party CDN code (audit PR-1). Both pages are
sent with a nonce-based Content-Security-Policy (`api/docs.py`).

| Directory | Source | npm `dist.integrity` |
|---|---|---|
| `swagger-ui-5.32.14/` | `npm pack swagger-ui-dist@5.32.14` | `sha512-nOA2pSQhcmODMUQZpJHYKNuwniDUqcOWGNaSCOoZv12FdOSJ9JxV95HtyRGNMqEBj6h6lCNTy20TgZDYTSuUIg==` |
| `redoc-2.5.4/` | `npm pack redoc@2.5.4` (`bundles/`) | `sha512-M6jWhG1qoBnH6TFmzJnstyCZ87HmOY/UzDm78mHiYihEdlV/YcS9ogOo1NlElnJMeLsyxHFe2yFc4sNjHTrABQ==` |

The Swagger UI JavaScript, the `LICENSE`/`NOTICE` files and all `*.LICENSE.txt`
files are byte-identical to the packages. Two files lose their trailing
`sourceMappingURL` comment (no `.map` files ship, so it only causes 404s):
`swagger-ui.css` and `redoc.standalone.js`. Re-apply that on upgrade
(`tests/test_docs_integration.py` checks it). `api/docs.py` serves the assets with
`X-Content-Type-Options: nosniff` and the extensionless `LICENSE`/`NOTICE` as
`text/plain`.

## ReDoc patch

`redoc.standalone.js` carries two changes, both noted in its header comment.
`tests/test_docs_integration.py` checks they are present.

1. **Style nonce.** In the style-loader module, the nonce lookup
   `var t=n.nc;` becomes
   `var t=n.nc||globalThis.document?.currentScript?.nonce;`. Without it, the
   styles ReDoc inserts while the bundle loads have no nonce, and the CSP's
   `style-src` blocks them.
2. **No remote logo.** The component that renders
   `https://cdn.redoc.ly/redoc/logo-mini.svg` (`img-src` would block it) is removed.
   The "API docs by Redocly" link stays.

## Upgrading

1. `npm pack swagger-ui-dist@<v>` / `npm pack redoc@<v>`. Check the
   integrity against `npm view <pkg>@<v> dist.integrity`.
2. Copy the same files into a new versioned directory. Delete the old one.
3. Re-apply both ReDoc changes by hand, and keep the header comment.
4. Update the version constants in `api/docs.py` and the table above.
5. `just test`, then open `/docs` and `/redoc` in a browser. The console must
   show no CSP violations.
