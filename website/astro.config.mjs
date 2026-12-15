// @ts-check
import { defineConfig } from 'astro/config';

// The public marketing website. It builds to plain HTML in dist/, served by
// Caddy at the root domain (the app lives on the app. subdomain).
// SITE_URL is the website's own address, used for canonical links and the sitemap.
export default defineConfig({
  site: process.env.SITE_URL || 'http://localhost:4321',
  trailingSlash: 'never',
  // Every script and stylesheet ships as its own file, so the site can use a
  // strict Content-Security-Policy (no inline code; see nginx.conf).
  build: { format: 'file', inlineStylesheets: 'never' },
  vite: { build: { assetsInlineLimit: 0 } },
});
