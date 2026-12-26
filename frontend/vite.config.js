import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// In development, everything under /api goes to the edge nginx of the compose stack.
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: { '/api': { target: process.env.TRIALRUN_API ?? 'http://localhost:8080', changeOrigin: true } },
  },
})
