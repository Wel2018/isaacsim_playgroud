import { fileURLToPath, URL } from 'node:url'

import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

const backendPort = process.env.ISAACSIM_SERVICE_PORT ?? '18100'
const frontendPort = Number(process.env.ISAACSIM_WEB_PORT ?? '18110')
const backendTarget = `http://127.0.0.1:${backendPort}`
const wsTarget = `ws://127.0.0.1:${backendPort}`

// https://vite.dev/config/
export default defineConfig({
  plugins: [vue()],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  server: {
    host: '127.0.0.1',
    port: frontendPort,
    strictPort: true,
    proxy: {
      '/api': { target: backendTarget, changeOrigin: true },
      '/ws': { target: wsTarget, ws: true },
      '/sse': { target: backendTarget },
      '/health': { target: backendTarget },
    },
  },
  preview: {
    host: '127.0.0.1',
    port: frontendPort,
    strictPort: true,
  },
  build: {
    outDir: fileURLToPath(new URL('../src/isaacsim_playgroud_service/web', import.meta.url)),
    emptyOutDir: true,
    target: 'es2022',
    sourcemap: false,
    chunkSizeWarningLimit: 2000,
    rollupOptions: {
      output: {
        // 内建服务端按 /app.js 与 /app.css 命名约定挂载静态资源（契约测试依赖固定文件名）。
        entryFileNames: 'app.js',
        chunkFileNames: 'assets/[name]-[hash].js',
        assetFileNames: (assetInfo) => {
          const name = assetInfo.names?.[0] ?? assetInfo.name ?? ''
          if (name.endsWith('.css')) return 'app.css'
          return 'assets/[name]-[hash][extname]'
        },
      },
    },
  },
})
