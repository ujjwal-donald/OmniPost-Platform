import type { APIRoute } from 'astro';

const pages = ['', 'features', 'pricing', 'about', 'contact', 'security', 'privacy', 'terms', 'data-deletion', 'cookies'];

export const GET: APIRoute = ({ site }) => {
  const base = (site?.href || 'http://localhost:4321/').replace(/\/+$/, '');
  const urls = pages.map((p) => `<url><loc>${base}/${p}</loc></url>`).join('');
  return new Response(
    `<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">${urls}</urlset>`,
    { headers: { 'Content-Type': 'application/xml' } },
  );
};
