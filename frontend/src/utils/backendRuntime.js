export function validateRuntime(runtime) {
  const url = new URL(runtime?.apiBase);
  if (url.protocol !== 'http:' || !['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname) ||
      url.pathname !== '/api' || url.search || url.hash || url.username || url.password) {
    throw new Error('Invalid local backend address.');
  }
  if (typeof runtime.token !== 'string') throw new Error('Invalid backend session.');
  return { apiBase: url.href, token: runtime.token };
}

export async function verifyBackend(runtime, fetcher = fetch) {
  const config = validateRuntime(runtime);
  const response = await fetcher(`${config.apiBase}/health`, {
    headers: config.token ? { 'X-Unlim-Clout-Token': config.token } : {},
    cache: 'no-store', signal: AbortSignal.timeout(5000),
  });
  if (!response.ok || (await response.json()).app !== 'unlim-clout') {
    throw new Error('The selected backend is not this Unlim Clout session.');
  }
  return config;
}

export function authenticatedDownloadUrl(apiBase, token, downloadId) {
  const url = new URL(`${apiBase}/download/file/${encodeURIComponent(downloadId)}`);
  if (token) url.searchParams.set('launch_token', token);
  return url.href;
}
