/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** The product's name as people see it (src/lib/product.ts). */
  readonly VITE_PRODUCT_NAME?: string;
  /** The public website's address (src/lib/product.ts). */
  readonly VITE_WEBSITE_URL?: string;
}
