import { defineConfig } from 'vitest/config'
import react from '@vitejs/plugin-react'

// 前端单测/组件测试（验收标准 → 可执行测试用例；见 .claude/rules/testing.md）
export default defineConfig({
  plugins: [react()],
  test: {
    environment: 'jsdom',
    globals: true,
    setupFiles: ['./src/test/setup.ts'],
    include: ['src/**/*.{test,spec}.{ts,tsx}'],
    passWithNoTests: true,
  },
})
