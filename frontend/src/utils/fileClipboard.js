// Shared by the UI and regression tests; this clipboard contains app file IDs,
// not files copied from Windows Explorer or clipboard text.
export function fileClipboardShortcut(event, hasSelection, hasClipboard) {
  if (!(event.ctrlKey || event.metaKey) || event.altKey || event.shiftKey) return null;
  const key = event.key.toLowerCase();
  if (hasSelection && key === 'c') return 'copy';
  if (hasSelection && key === 'x') return 'cut';
  if (hasClipboard && key === 'v') return 'paste';
  return null;
}

export async function pasteFileClipboard(entries, targetFolderId, api, apiBase) {
  const isCopy = entries[0]?.operation === 'copy';
  const failures = [];
  let successCount = 0;
  let firstError = '';
  // Sequential requests avoid refreshing before the other items have settled.
  for (const entry of entries) {
    try {
      const kind = entry.type === 'file' ? 'files' : 'folders';
      if (isCopy) {
        await api.post(`${apiBase}/${kind}/${entry.item.id}/copy`, { new_folder_id: targetFolderId });
      } else {
        await api.put(`${apiBase}/${kind}/${entry.item.id}/move`, { new_folder_id: targetFolderId });
      }
      successCount++;
    } catch (error) {
      failures.push(entry);
      firstError ||= error.response?.data?.detail || 'Could not paste the item. Please try again.';
    }
  }
  return { successCount, failures, firstError };
}
