export async function performBinBatch(action, targets, { api, apiBase, controller, isOnline }) {
  let succeeded = 0;
  let restoredToRoot = 0;
  const failures = [];
  for (const item of targets) {
    if (controller.signal.aborted || (action === 'delete' && !isOnline())) {
      controller.abort();
      failures.push('Deletion stopped. No automatic retry will run; refresh Bin before confirming again.');
      break;
    }
    try {
      const url = `${apiBase}/bin/${item.type}/${item.id}`;
      const config = { signal: controller.signal, timeout: 20000 };
      const response = action === 'restore'
        ? await api.post(`${url}/restore`, undefined, config)
        : await api.delete(url, config);
      succeeded++;
      if (response.data.restored_to_root) restoredToRoot++;
    } catch (err) {
      // A previously purged parent includes its independently binned children.
      if (action === 'delete' && err.response?.status === 404) continue;
      const stopped = controller.signal.aborted || err.code === 'ECONNABORTED';
      failures.push(stopped
        ? 'Deletion stopped or timed out. No automatic retry will run; refresh Bin before confirming again.'
        : `${item.name}: ${err.response?.data?.detail || 'Could not complete the action. Check your connection and try again.'}`);
      if (action === 'delete' && (stopped || !err.response || err.response.status >= 500)) {
        controller.abort();
        break;
      }
    }
  }
  return { succeeded, restoredToRoot, failures };
}
