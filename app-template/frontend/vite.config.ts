import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

const proxy = { "/api": "http://127.0.0.1:8000" }; // the page and the API share one address

export default defineConfig({ plugins: [react()], server: { proxy }, preview: { proxy } });
