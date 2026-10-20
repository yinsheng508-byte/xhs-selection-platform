import { defineConfig, loadEnv } from 'vite'
import vue from '@vitejs/plugin-vue'
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, '../..', 'XHS_')
  return { plugins: [vue()], server: { host: '127.0.0.1', port: 15173, strictPort: true,
    proxy: { '/api': { target: `http://127.0.0.1:${env.XHS_API_PORT || '18000'}` } },
  } }
})
