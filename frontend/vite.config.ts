import { defineConfig } from "vite";
const proxy = {
  "/admin": "http://127.0.0.1:8100",
  "/v1": "http://127.0.0.1:8100",
};
export default defineConfig({ server: { proxy }, preview: { proxy } });
