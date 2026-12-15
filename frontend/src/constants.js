import axios from 'axios';
import { verifyBackend, authenticatedDownloadUrl } from './utils/backendRuntime';

export let API_BASE;
let launchToken = '';
let interceptor;

export async function initializeBackend() {
  let runtime;
  if (window.__TAURI__?.core) runtime = await window.__TAURI__.core.invoke('backend_runtime');
  if (!runtime) {
    const response = await fetch('/__unlim_runtime', { cache: 'no-store', signal: AbortSignal.timeout(5000) });
    if (response.ok && response.headers.get('content-type')?.includes('application/json')) {
      runtime = await response.json();
    } else if (import.meta.env.VITE_API_BASE && !window.__TAURI__) {
      // Explicit override is for separately managed browser previews only.
      // A stale .env must not override the owning launcher's actual address.
      runtime = { apiBase: import.meta.env.VITE_API_BASE, token: '' };
    } else {
      throw new Error('Start Unlim Clout with npm run dev.');
    }
  }
  const config = await verifyBackend(runtime);
  API_BASE = config.apiBase;
  launchToken = config.token;
  if (interceptor !== undefined) axios.interceptors.request.eject(interceptor);
  interceptor = axios.interceptors.request.use(request => {
    if (launchToken && request.url?.startsWith(`${API_BASE}/`)) {
      request.headers.set('X-Unlim-Clout-Token', launchToken);
    }
    return request;
  });
}

export const downloadUrl = id => authenticatedDownloadUrl(API_BASE, launchToken, id);
