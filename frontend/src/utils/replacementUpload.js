export function replacementPlan(files, destinationFolderId, kind, existingItems) {
  const manifest = files.map(file => ({ path: file.webkitRelativePath || file.name, size: file.size }));
  return {
    destination_folder_id: destinationFolderId ?? null,
    kind: kind === 'folder' ? 'folder' : 'files',
    name: kind === 'folder' ? manifest[0].path.split('/')[0] : null,
    files: manifest,
    replacements: existingItems.map(item => ({ type: kind, id: item.id })),
  };
}

// A lost response after commit must not turn a published replacement into failure.
export async function publishReplacement(api, base, stageId) {
  try {
    return (await api.post(`${base}/uploads/staged/${stageId}/publish`)).data;
  } catch (error) {
    let state;
    try {
      state = (await api.get(`${base}/uploads/staged/${stageId}`)).data;
    } catch {
      const uncertain = new Error('Could not confirm the replacement outcome. Reconnect and refresh before retrying.');
      uncertain.replacementOutcomeUnknown = true;
      throw uncertain;
    }
    if (state.status === 'published') return state.result;
    throw error;
  }
}

export async function discardReplacement(api, base, stageId) {
  return (await api.delete(`${base}/uploads/staged/${stageId}`)).data;
}
