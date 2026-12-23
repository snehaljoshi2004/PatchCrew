import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// "npm run dev" shows changes at once. It passes questions on to server.py, which has to run too.
export default defineConfig({
  plugins: [react()],
  server: { proxy: { '/api': 'http://127.0.0.1:8000' } },
})
