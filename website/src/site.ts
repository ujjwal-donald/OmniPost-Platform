// One place for every name, address and link the website shows.
// Values come from PUBLIC_* environment variables at build time (see .env.example),
// so renaming the product or moving the app never means editing pages.
const env = import.meta.env;

const pick = (value: string | undefined, fallback: string) =>
  value && value.trim() ? value.trim() : fallback;

const appUrl = pick(env.PUBLIC_APP_URL, 'http://localhost:5173').replace(/\/+$/, '');

export const site = {
  name: pick(env.PUBLIC_PRODUCT_NAME, 'yourbrand'),
  company: pick(env.PUBLIC_COMPANY_NAME, '[Company name]'),
  address: pick(env.PUBLIC_COMPANY_ADDRESS, '[Registered address]'),
  email: pick(env.PUBLIC_CONTACT_EMAIL, 'hello@example.com'),
  grievanceOfficer: pick(env.PUBLIC_GRIEVANCE_OFFICER, '[Grievance officer name]'),
  grievanceEmail: pick(env.PUBLIC_GRIEVANCE_EMAIL, 'grievance@example.com'),
  city: pick(env.PUBLIC_JURISDICTION_CITY, '[City]'),
  pricingNote: pick(env.PUBLIC_PRICING_NOTE, 'Free during early access'),
  legalDraft: pick(env.PUBLIC_LEGAL_DRAFT, 'true') !== 'false',
  apiUrl: pick(env.PUBLIC_API_URL, 'http://localhost:8000/api/v1').replace(/\/+$/, ''),
  appUrl,
  loginUrl: `${appUrl}/login`,
  registerUrl: `${appUrl}/register`,
  verifyUrl: `${appUrl}/verify`,
  year: new Date().getFullYear(),
  legalUpdated: '25 December 2026',
};

export const nav = [
  { href: '/features', label: 'Features' },
  { href: '/#how', label: 'How it works' },
  { href: '/pricing', label: 'Pricing' },
  { href: '/about', label: 'About' },
];

export const footerLinks = [
  {
    title: 'Product',
    links: [
      { href: '/features', label: 'Features' },
      { href: '/pricing', label: 'Pricing' },
      { href: '/security', label: 'Security' },
      { href: site.verifyUrl, label: 'Verify a certificate' },
    ],
  },
  {
    title: 'Company',
    links: [
      { href: '/about', label: 'About' },
      { href: '/contact', label: 'Contact' },
    ],
  },
  {
    title: 'Legal',
    links: [
      { href: '/privacy', label: 'Privacy Policy' },
      { href: '/terms', label: 'Terms of Service' },
      { href: '/data-deletion', label: 'Data Deletion' },
      { href: '/cookies', label: 'Cookie Policy' },
    ],
  },
];
