import vue from "@vitejs/plugin-vue";
import { defineConfig } from "vite";

// The panel serves the result: / is portal.html, /admin is admin.html, everything else is under /static/.
export default defineConfig({
  plugins: [vue()],
  build: {
    outDir: "../backend/ixr/web",
    emptyOutDir: true,
    assetsDir: "static",
    assetsInlineLimit: 0, // the content security policy allows no inline code or data
    modulePreload: { polyfill: false },
    rollupOptions: { input: ["admin.html", "portal.html"] },
  },
});
