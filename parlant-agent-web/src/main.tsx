/** AgentStudio 路由：AuthBootstrap 启动分流（dev 直进 / gateway 跳 IAM hub），首页无侧栏；其余在 AppLayout 内。 */
import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { BrowserRouter, Route, Routes } from 'react-router-dom'
import './index.css'
import AppLayout from './components/AppLayout'
import AuthBootstrap from './components/AuthBootstrap'
import Build from './pages/Build'
import Console from './pages/Console'
import Deploy from './pages/Deploy'
import Home from './pages/Home'
import Observability from './pages/Observability'
import Placeholder from './pages/Placeholder'
import Settings from './pages/Settings'
import Skills from './pages/Skills'
import Simulate from './pages/Simulate'
import Versions from './pages/Versions'

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <BrowserRouter>
      <AuthBootstrap>
        <Routes>
          {/* Agent 首页：无侧栏 */}
          <Route path="/" element={<Home />} />
          {/* 人工坐席台：平台级（跨 Agent 队列），独立布局、不挂 AgentStudio 侧栏 */}
          <Route path="/console" element={<Console />} />
          {/* 带侧栏 */}
          <Route element={<AppLayout />}>
            <Route path="/build" element={<Build />} />
            <Route path="/build/versions" element={<Versions />} />
            <Route path="/skills" element={<Skills />} />
            <Route path="/deploy" element={<Deploy />} />
            <Route path="/simulate" element={<Simulate />} />
            <Route
              path="/auto-sim"
              element={<Placeholder title="自动仿真" desc="仿真脚本 + 执行记录（阶段6）" backTo="/simulate" />}
            />
            <Route
              path="/obs"
              element={<Observability />}
            />
            <Route path="/settings" element={<Settings />} />
          </Route>
          {/* 未知路径兜底（IAM hub 回跳落在 '/' 由 AuthBootstrap 收 token） */}
          <Route path="*" element={<Home />} />
        </Routes>
      </AuthBootstrap>
    </BrowserRouter>
  </StrictMode>,
)