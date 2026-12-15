# Public website

The marketing and legal pages (home, features, pricing, about, contact,
security, privacy, terms, cookies, data deletion). Plain static HTML built
with [Astro](https://astro.build); no JavaScript framework, two tiny scripts
(the contact form and the data-deletion code).

In production it is served at the root domain (`example.com`) and the app
runs on `app.example.com` — see `deploy/README.md`.

## Run it

```sh
npm install
npm run dev        # http://127.0.0.1:4321
npm run build      # plain HTML in dist/
```

## Settings

Copy `.env.example` to `.env`. Everything starting with `PUBLIC_` is built
into the pages and visible to anyone: never put secrets there.

| Setting | What it does |
|---|---|
| `SITE_URL` | This website's own address (canonical links, sitemap) |
| `PUBLIC_APP_URL` | The app; the Log in / Start free buttons go there |
| `PUBLIC_API_URL` | The API; the contact form posts to `/public/contact` |
| `PUBLIC_PRODUCT_NAME`, `PUBLIC_COMPANY_*` | Names and address in pages and legal text |
| `PUBLIC_GRIEVANCE_*` | Grievance Officer named in the Privacy Policy (DPDP Act) |
| `PUBLIC_LEGAL_DRAFT` | `true` shows a "draft, under legal review" note on legal pages |

The legal pages are a starting draft. Have them reviewed by a lawyer before
launch, then set `PUBLIC_LEGAL_DRAFT=false` and update `legalUpdated` in
`src/site.ts` (and `TERMS_VERSION` in the backend when the terms change).

## Layout

- `src/site.ts` — settings, navigation and footer links
- `src/styles/global.css` — colours (light and dark follow the visitor's device)
- `src/components/` — header, footer, the city scene, page hero, call-to-action band
- `src/pages/` — one file per page
