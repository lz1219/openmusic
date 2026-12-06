import { Suspense, useEffect, useState } from 'react';
import { Routes, Route, useLocation } from 'react-router-dom';
import AppUpdateGate from './components/AppUpdateGate';
import AppErrorBoundary from './components/AppErrorBoundary';
import NotFoundPage from './components/NotFoundPage';
import { rememberAdminEntryPath } from './lib/adminEntryShortcut';
import { lazyWithRetry } from './lib/lazyWithRetry';
import { useProductThemeStore } from './stores/productThemeStore';
import MusicLoading from './components/MusicLoading';
import { prefetchRooms } from './api/meting';
const AccountGate = lazyWithRetry(() => import('./components/AccountGate'), 'AccountGate');

const Home = lazyWithRetry(() => import('./pages/Home'), 'Home');
const Room = lazyWithRetry(() => import('./pages/Room'), 'Room');
const TvDisplay = lazyWithRetry(() => import('./pages/TvDisplay'), 'TvDisplay');
const Admin = lazyWithRetry(() => import('./pages/Admin'), 'Admin');
const StationWorkspace = lazyWithRetry(() => import('./pages/admin/StationWorkspace'), 'StationWorkspace');
const Setup = lazyWithRetry(() => import('./pages/Setup'), 'Setup');

let adminBundlePreload: Promise<unknown> | null = null;
function preloadAdminBundle() {
  if (!adminBundlePreload) {
    adminBundlePreload = import('./pages/Admin').catch(() => {
      adminBundlePreload = null;
    });
  }
  return adminBundlePreload;
}

let initialRouteBundleReady = false;
let initialRoutePreloadPromise: Promise<unknown> = Promise.resolve();
let initialSetupStatusPromise: Promise<boolean> | null = null;

function getInitialSetupStatusPromise(): Promise<boolean> {
  if (!initialSetupStatusPromise) {
    const controller = new AbortController();
    const timer = window.setTimeout(() => controller.abort(), 10000);
    initialSetupStatusPromise = fetch('/api/setup/status', {
      credentials: 'same-origin',
      cache: 'no-store',
      signal: controller.signal,
    })
      .then((response) => response.json())
      .then((data) => Boolean(data.setupRequired))
      .catch(() => false)
      .finally(() => window.clearTimeout(timer));
  }
  return initialSetupStatusPromise;
}

if (typeof window !== 'undefined') {
  const initialPath = window.location.pathname;
  void getInitialSetupStatusPromise();
  const tasks: Promise<unknown>[] = [import('./components/AccountGate').catch(() => undefined)];
  if (initialPath === '/') {
    void prefetchRooms().catch(() => undefined);
    tasks.push(import('./pages/Home').catch(() => undefined));
  } else if (initialPath.startsWith('/room/')) {
    tasks.push(import('./pages/Room').then((m) => m.preloadRoomShell()).catch(() => undefined));
  } else if (initialPath.startsWith('/tv/')) {
    tasks.push(import('./pages/TvDisplay').catch(() => undefined));
  }
  initialRoutePreloadPromise = Promise.all(tasks).finally(() => {
    initialRouteBundleReady = true;
  });
}

function RouteFallback() {
  const location = useLocation();
  const label = location.pathname.startsWith('/room/') || location.pathname.startsWith('/tv/')
    ? '正在连接房间'
    : '正在连接音乐空间';
  return <MusicLoading label={label} />;
}

function NotFound() {
  return <NotFoundPage />;
}

/** 与服务端 sanitizeAdminEntryPath 对齐：仅合法形态才打 gate，避免 * 通配放大探测 */
function looksLikeAdminEntryPath(pathname: string): boolean {
  if (pathname === '/admin') return true;
  return /^\/[A-Za-z0-9_-]{8,64}$/.test(pathname);
}

/** 仅当当前 pathname 匹配服务端配置的管理入口时渲染后台 */
function AdminGate() {
  const location = useLocation();
  const [workspace, setWorkspace] = useState<'legacy' | 'station' | false | null>(null);

  useEffect(() => {
    let cancelled = false;
    const path = location.pathname;

    if (
      path.includes('.')
      || path.startsWith('/assets')
      || path.startsWith('/qface')
      || path.startsWith('/vendor')
      || !looksLikeAdminEntryPath(path)
    ) {
      setWorkspace(false);
      return;
    }

    setWorkspace(null);
    (async () => {
      try {
        const res = await fetch('/api/admin/gate', {
          method: 'POST',
          credentials: 'same-origin',
          cache: 'no-store',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ path }),
        });
        const data = await res.json().catch(() => ({}));
        const matched = Boolean(data.match);
        const station = matched && data.workspace === 'station';
        if (matched && !station && !cancelled) {
          await preloadAdminBundle();
        }
        if (!cancelled) {
          setWorkspace(matched ? (station ? 'station' : 'legacy') : false);
          // 只在真正命中管理入口的这台设备本地记住路径，方便下次从首页快捷进入
          if (matched && !station) rememberAdminEntryPath(path);
        }
      } catch {
        if (!cancelled) setWorkspace(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [location.pathname]);

  if (workspace === null) return <RouteFallback />;
  if (!workspace) return <NotFound />;
  return workspace === 'station' ? <StationWorkspace /> : <Admin />;
}

export default function App() {
  const location = useLocation();
  const productTheme = useProductThemeStore((state) => state.theme);
  const [setupRequired, setSetupRequired] = useState<boolean | null>(null);

  useEffect(() => {
    let cancelled = false;
    Promise.all([
      getInitialSetupStatusPromise(),
      initialRouteBundleReady ? Promise.resolve() : initialRoutePreloadPromise,
    ]).then(([required]) => {
      if (!cancelled) setSetupRequired(required);
    });
    return () => {
      cancelled = true;
    };
  }, []);

  return (
    <div className="h-full" data-product-theme={productTheme}>
      {setupRequired === false && <AppUpdateGate />}
      <AppErrorBoundary key={location.pathname}>
        <Suspense fallback={<RouteFallback />}>
          {setupRequired === null ? <RouteFallback /> : setupRequired ? (
            <Setup />
          ) : (
            <Routes>
              <Route path="/" element={<AccountGate allowPreview><Home /></AccountGate>} />
              <Route path="/room/:roomId" element={<AccountGate><Room /></AccountGate>} />
              <Route path="/tv/:roomId" element={<AccountGate><TvDisplay /></AccountGate>} />
              <Route path="*" element={<AdminGate />} />
            </Routes>
          )}
        </Suspense>
      </AppErrorBoundary>
    </div>
  );
}
