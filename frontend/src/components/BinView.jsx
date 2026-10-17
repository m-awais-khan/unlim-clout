import { useCallback, useEffect, useRef, useState } from 'react';
import axios from 'axios';
import { Folder, File, RotateCcw, Trash2, RefreshCw } from 'lucide-react';
import { API_BASE } from '../constants';
import { formatSize } from '../utils/formatters';
import DeleteModal from './modals/DeleteModal';

export default function BinView({ refreshKey, onChanged }) {
  const [items, setItems] = useState([]);
  const [selected, setSelected] = useState(new Set());
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [confirmItems, setConfirmItems] = useState(null);
  const requestId = useRef(0);
  const keyOf = item => `${item.type}-${item.id}`;

  const load = useCallback(async () => {
    const id = ++requestId.current;
    setLoading(true);
    try {
      const { data } = await axios.get(`${API_BASE}/bin`);
      if (id !== requestId.current) return;
      setItems(data.items);
      setSelected(new Set());
    } catch (err) {
      if (id === requestId.current) setError(err.response?.data?.detail || 'Could not load the Bin. Please retry.');
    } finally {
      if (id === requestId.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    const id = ++requestId.current;
    axios.get(`${API_BASE}/bin`, { signal: controller.signal }).then(({ data }) => {
      if (controller.signal.aborted || id !== requestId.current) return;
      setItems(data.items);
      setSelected(new Set());
    }).catch(err => {
      if (!controller.signal.aborted && id === requestId.current) {
        setError(err.response?.data?.detail || 'Could not load the Bin. Please retry.');
      }
    }).finally(() => {
      if (!controller.signal.aborted && id === requestId.current) setLoading(false);
    });
    return () => controller.abort();
  }, [refreshKey]);

  const run = async (action, targets) => {
    if (busy) return;
    setBusy(true);
    setError('');
    setNotice('');
    let succeeded = 0;
    let restoredToRoot = 0;
    const failures = [];
    // Sequential requests let the backend protect nested folders and shared chunks.
    for (const item of targets) {
      try {
        const url = `${API_BASE}/bin/${item.type}/${item.id}`;
        const response = action === 'restore'
          ? await axios.post(`${url}/restore`)
          : await axios.delete(url);
        succeeded++;
        if (response.data.restored_to_root) restoredToRoot++;
      } catch (err) {
        // A parent permanently deleted earlier in this batch includes its children.
        if (action === 'delete' && err.response?.status === 404) continue;
        failures.push(`${item.name}: ${err.response?.data?.detail || 'Could not complete the action.'}`);
      }
    }
    if (failures.length) setError(failures.join('\n'));
    if (succeeded) setNotice(`${succeeded} ${succeeded === 1 ? 'item' : 'items'} ${action === 'restore' ? 'restored' : 'permanently deleted'}.${restoredToRoot ? ` ${restoredToRoot} restored to My Clout because the original folder is unavailable.` : ''}`);
    await load();
    onChanged();
    setBusy(false);
  };

  const selectedItems = items.filter(item => selected.has(keyOf(item)));
  const disabled = loading || busy;

  return (
    <section aria-label="Bin" className="min-w-0 flex-1 overflow-y-auto px-6 py-5 text-[#E8EAED]">
      <div className="flex flex-wrap items-center justify-between gap-4 mb-3">
        <h1 className="text-2xl">Bin</h1>
        <div className="flex flex-wrap gap-2">
          <button disabled={disabled} onClick={() => { setError(''); load(); }} className="px-3 py-2 rounded-full hover:bg-[#282A2C] disabled:opacity-40" aria-label="Refresh Bin"><RefreshCw size={18} /></button>
          <button disabled={disabled || !selectedItems.length} onClick={() => run('restore', selectedItems)} className="px-4 py-2 rounded-full border border-[#747775] disabled:opacity-40">Restore selected</button>
          <button disabled={disabled || !selectedItems.length} onClick={() => setConfirmItems(selectedItems)} className="px-4 py-2 rounded-full border border-[#747775] text-[#F28B82] disabled:opacity-40">Delete selected</button>
          <button disabled={disabled || !items.length} onClick={() => setConfirmItems(items)} className="px-4 py-2 rounded-full border border-[#747775] text-[#F28B82] disabled:opacity-40">Empty Bin</button>
        </div>
      </div>
      <p className="text-sm text-[#C4C7C5] mb-5">Items stay here until you restore or permanently delete them. They still use storage. If the original folder is unavailable, items restore to My Clout.</p>
      {error && <p role="alert" className="whitespace-pre-line text-sm text-[#F28B82] bg-[#3E2723] rounded-xl p-3 mb-4">{error}</p>}
      {notice && <p role="status" className="text-sm text-[#A8C7FA] mb-4">{notice}</p>}
      {loading ? <p role="status" className="py-12 text-center text-[#C4C7C5]">Loading Bin...</p> : !items.length ? (
        <div className="py-16 text-center text-[#C4C7C5]"><Trash2 size={40} className="mx-auto mb-4" /><p>Your Bin is empty.</p></div>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[720px] text-sm text-left">
            <thead><tr className="border-b border-[#444746] text-[#C4C7C5]">
              <th className="p-3"><input type="checkbox" aria-label="Select all Bin items" disabled={disabled} checked={selected.size === items.length} onChange={e => setSelected(e.target.checked ? new Set(items.map(keyOf)) : new Set())} /></th>
              <th className="p-3">Name</th><th className="p-3">Original location</th><th className="p-3">Binned</th><th className="p-3">Size</th><th className="p-3">Actions</th>
            </tr></thead>
            <tbody>{items.map(item => (
              <tr key={keyOf(item)} className="border-b border-[#444746]/50 hover:bg-[#282A2C]">
                <td className="p-3"><input type="checkbox" aria-label={`Select ${item.name}`} disabled={disabled} checked={selected.has(keyOf(item))} onChange={e => setSelected(prev => { const next = new Set(prev); if (e.target.checked) next.add(keyOf(item)); else next.delete(keyOf(item)); return next; })} /></td>
                <td className="p-3 min-w-[180px]"><span className="flex items-center gap-3">{item.type === 'folder' ? <Folder size={20} className="shrink-0" /> : <File size={20} className="shrink-0" />}<span className="break-words">{item.name}</span></span></td>
                <td className="p-3">{item.original_location}{item.restore_to_root && <span className="block text-xs text-[#C4C7C5]">Restores to My Clout</span>}</td>
                <td className="p-3 whitespace-nowrap">{new Date(item.trashed_at).toLocaleString()}</td>
                <td className="p-3 whitespace-nowrap">{item.type === 'folder' ? '—' : formatSize(item.file_size)}</td>
                <td className="p-3"><div className="flex gap-2">
                  <button disabled={disabled} onClick={() => run('restore', [item])} aria-label={`Restore ${item.name}`} title="Restore" className="p-2 rounded-full hover:bg-[#444746] disabled:opacity-40"><RotateCcw size={18} /></button>
                  <button disabled={disabled} onClick={() => setConfirmItems([item])} aria-label={`Delete ${item.name} permanently`} title="Delete permanently" className="p-2 rounded-full text-[#F28B82] hover:bg-[#444746] disabled:opacity-40"><Trash2 size={18} /></button>
                </div></td>
              </tr>
            ))}</tbody>
          </table>
        </div>
      )}
      <DeleteModal isOpen={Boolean(confirmItems)} permanent title="Delete permanently?" message={`Permanently delete ${confirmItems?.length || 0} selected items and all contents of selected folders, including items binned earlier inside them? This removes unshared file data from Telegram and cannot be undone.`} onClose={() => setConfirmItems(null)} onConfirm={() => run('delete', confirmItems)} />
    </section>
  );
}
