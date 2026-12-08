import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import { readFileSync } from 'node:fs';

export default defineConfig({
  plugins: [react()],
  server: {
    host: '127.0.0.1', port: Number(process.env.SHOPSYNC_FRONTEND_PORT || 5173), strictPort: true,
    ...(process.env.SHOPSYNC_HTTPS_CERT && process.env.SHOPSYNC_HTTPS_KEY ? {
      https: { cert: readFileSync(process.env.SHOPSYNC_HTTPS_CERT), key: readFileSync(process.env.SHOPSYNC_HTTPS_KEY) },
    } : {}),
    proxy: { '/api': { target: 'http://127.0.0.1:8000' } },
  },
});
