import { useCallback, useEffect, useRef, useState } from 'react';
import axios from 'axios';
import { Folder, File, RotateCcw, Trash2, RefreshCw } from 'lucide-react';
import { API_BASE } from '../constants';
import ContentWarning from './ContentWarning';
import { formatSize } from '../utils/formatters';
import DeleteModal from './modals/DeleteModal';
import useMarqueeSelection from '../hooks/useMarqueeSelection';
import { binItemKey as keyOf, selectBinItem, moveBinSelection } from '../utils/binSelection';
import { performBinBatch } from '../utils/binOperations';

export default function BinView({ refreshKey, onChanged, connectionStatus, telegramConfigured, onConnectTelegram }) {
  const [items, setItems] = useState([]);
  const [selected, setSelected] = useState(new Set());
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [activeAction, setActiveAction] = useState(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [confirmItems, setConfirmItems] = useState(null);
  const [online, setOnline] = useState(() => navigator.onLine);
  const operation = useRef(null);
  const requestId = useRef(0);
  const containerRef = useRef(null);
  const selectionAnchor = useRef(null);
  const selectionFocus = useRef(null);
  const disabled = loading || busy;
  const selectionDisabled = disabled || Boolean(confirmItems);
  useEffect(() => {
    const offline = () => {
      setOnline(false);
      setConfirmItems(null);
      if (operation.current?.action === 'delete') {
        operation.current.controller.abort();
        setError('Connection lost. Deletion stopped; no automatic retry will run. Refresh Bin before confirming again.');
      }
    };
    const onlineAgain = () => setOnline(true);
    window.addEventListener('offline', offline);
    window.addEventListener('online', onlineAgain);
    return () => {
      window.removeEventListener('offline', offline);
      window.removeEventListener('online', onlineAgain);
      operation.current?.controller.abort();
    };
  }, []);
  const allItems = items.map(item => ({ type: item.type, item }));
  const selectedEntries = allItems.filter(({ item }) => selected.has(keyOf(item)));
  const setMarqueeSelection = useCallback(entries => {
    setSelected(new Set(entries.map(({ item }) => keyOf(item))));
    selectionAnchor.current = entries.length ? keyOf(entries[0].item) : null;
    selectionFocus.current = entries.length ? keyOf(entries[entries.length - 1].item) : null;
  }, []);
  const { dragBox, handleMouseDown } = useMarqueeSelection({
    containerRef, allItems, selectedItems: selectedEntries, setSelectedItems: setMarqueeSelection,
  });

  const selectItem = (event, item) => {
    event.stopPropagation();
    if (selectionDisabled) return;
    const result = selectBinItem(items.map(keyOf), selected, selectionAnchor.current, keyOf(item), {
      shiftKey: event.shiftKey || event.nativeEvent?.shiftKey,
      ctrlKey: event.ctrlKey || event.nativeEvent?.ctrlKey,
      metaKey: event.metaKey || event.nativeEvent?.metaKey,
    });
    selectionAnchor.current = result.anchor;
    selectionFocus.current = keyOf(item);
    setSelected(result.selected);
  };

  const handleSelectionKeyDown = event => {
    if (selectionDisabled || event.altKey) return;
    if (event.target.closest('button, a, textarea, select, input:not([type="checkbox"]), [contenteditable="true"], [role="dialog"]')) return;
    if (event.key === 'Delete') {
      if (event.repeat || event.ctrlKey || event.metaKey) return;
      const targets = items.filter(item => selected.has(keyOf(item)));
      if (targets.length) {
        event.preventDefault();
        event.stopPropagation();
        setConfirmItems(targets);
      }
      return;
    }
    if (!['ArrowUp', 'ArrowDown'].includes(event.key)) return;
    if ((event.ctrlKey || event.metaKey) && !event.shiftKey) return;
    const row = event.target.closest('[data-selectable="true"]');
    const focus = row ? `${row.dataset.itemType}-${row.dataset.itemId}` : selectionFocus.current;
    const result = moveBinSelection(items.map(keyOf), selected, selectionAnchor.current,
      focus, event.key === 'ArrowDown' ? 1 : -1, event);
    if (!result) return;
    event.preventDefault();
    event.stopPropagation();
    selectionAnchor.current = result.anchor;
    selectionFocus.current = result.focus;
    setSelected(result.selected);
    const nextRow = [...containerRef.current.querySelectorAll('[data-selectable="true"]')]
      .find(element => `${element.dataset.itemType}-${element.dataset.itemId}` === result.focus);
    nextRow?.focus({ preventScroll: true });
    nextRow?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  };

  const load = useCallback(async () => {
    const id = ++requestId.current;
    setLoading(true);
    try {
      const { data } = await axios.get(`${API_BASE}/bin`, { timeout: 5000 });
      if (id !== requestId.current) return;
      setItems(data.items);
      setSelected(new Set());
      selectionAnchor.current = null;
      selectionFocus.current = null;
    } catch (err) {
      if (id === requestId.current) setError(current => current || err.response?.data?.detail || 'Could not load the Bin. Please retry.');
    } finally {
      if (id === requestId.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    const id = ++requestId.current;
    axios.get(`${API_BASE}/bin`, { signal: controller.signal, timeout: 5000 }).then(({ data }) => {
      if (controller.signal.aborted || id !== requestId.current) return;
      setItems(data.items);
      setSelected(new Set());
      selectionAnchor.current = null;
      selectionFocus.current = null;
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
    if (busy || operation.current) return;
    if (action === 'delete' && !navigator.onLine) {
      setError("You're offline. Deletion was not started. Reconnect and confirm again; nothing will run automatically.");
      return;
    }
    const controller = new AbortController();
    operation.current = { action, controller };
    setActiveAction(action);
    setBusy(true);
    setError('');
    setNotice('');
    try {
      const { succeeded, restoredToRoot, failures } = await performBinBatch(action, targets, {
        api: axios, apiBase: API_BASE, controller, isOnline: () => navigator.onLine,
      });
      if (failures.length) setError(failures.join('\n'));
      if (succeeded) setNotice(`${succeeded} ${succeeded === 1 ? 'item' : 'items'} ${action === 'restore' ? 'restored' : 'permanently deleted'}.${restoredToRoot ? ` ${restoredToRoot} restored to My Clout because the original folder is unavailable.` : ''}`);
      await load();
      onChanged();
    } catch {
      setError('The Bin action stopped. Refresh Bin and confirm again; no automatic retry will run.');
    } finally {
      operation.current = null;
      setActiveAction(null);
      setBusy(false);
    }
  };

  const selectedItems = items.filter(item => selected.has(keyOf(item)));

  return (
    <section ref={containerRef} aria-label="Bin" tabIndex={-1} className="min-w-0 flex-1 overflow-y-auto px-6 py-5 text-[#E8EAED]"
      onKeyDown={handleSelectionKeyDown}
      onMouseDown={event => { if (!selectionDisabled) handleMouseDown(event); }}
      onClick={event => {
        if (selectionDisabled || event.target.closest('button, input, [data-no-drag="true"], [data-selectable="true"]')) return;
        setSelected(new Set());
        selectionAnchor.current = null;
        selectionFocus.current = null;
      }}>
      <div data-no-drag="true" className="flex flex-wrap items-center justify-between gap-4 mb-3">
        <h1 className="text-2xl">Bin</h1>
        <div className="flex flex-wrap gap-2">
          <button disabled={disabled} onClick={() => { setError(''); load(); }} className="cursor-pointer disabled:cursor-default px-3 py-2 rounded-full hover:bg-[#282A2C] disabled:opacity-40" aria-label="Refresh Bin"><RefreshCw size={18} /></button>
          <button disabled={disabled || !selectedItems.length} onClick={() => run('restore', selectedItems)} className="cursor-pointer disabled:cursor-default px-4 py-2 rounded-full border border-[#747775] disabled:opacity-40">Restore selected</button>
          <button disabled={disabled || !selectedItems.length} onClick={() => setConfirmItems(selectedItems)} className="cursor-pointer disabled:cursor-default px-4 py-2 rounded-full border border-[#747775] text-[#F28B82] disabled:opacity-40">Delete selected</button>
          <button disabled={disabled || !items.length} onClick={() => setConfirmItems(items)} className="cursor-pointer disabled:cursor-default px-4 py-2 rounded-full border border-[#747775] text-[#F28B82] disabled:opacity-40">Empty Bin</button>
        </div>
      </div>
      <p data-no-drag="true" className="text-sm text-[#C4C7C5] mb-5">Items stay here until you restore or permanently delete them. They still use storage. If the original folder is unavailable, items restore to My Clout.</p>
      <p className="sr-only" aria-live="polite">{selected.size} {selected.size === 1 ? 'item' : 'items'} selected</p>
      {!online && <p role="alert" className="text-sm text-[#FDD663] bg-[#332E1C] rounded-xl p-3 mb-4">You're offline. Permanent deletion is unavailable. Reconnect and confirm again; no deletion will run automatically. You can still restore Bin items.</p>}
      {online && connectionStatus !== 'connected' && (
        <div role="status" className="flex flex-wrap items-center justify-between gap-3 text-sm text-[#FDD663] bg-[#332E1C] rounded-xl p-3 mb-4">
          <p>Connect to Telegram before permanently deleting file data. Moving items to the Bin and restoring them work offline.</p>
          <button disabled={busy || connectionStatus === 'connecting'} onClick={onConnectTelegram} className="cursor-pointer disabled:cursor-default shrink-0 px-4 py-2 rounded-full border border-[#FDD663] hover:bg-[#443C22] disabled:opacity-40">
            {connectionStatus === 'connecting' ? 'Connecting to Telegram...' : telegramConfigured ? 'Connect to Telegram' : 'Set up Telegram'}
          </button>
        </div>
      )}
      {error && <p role="alert" className="whitespace-pre-line text-sm text-[#F28B82] bg-[#3E2723] rounded-xl p-3 mb-4">{error}</p>}
      {busy && <p role="status" className="text-sm text-[#A8C7FA] mb-4">{activeAction === 'delete' ? 'Checking the connection. Deletion will stop if Telegram is unavailable.' : 'Restoring selected items...'}</p>}
      {notice && <p role="status" className="text-sm text-[#A8C7FA] mb-4">{notice}</p>}
      {loading ? <p role="status" className="py-12 text-center text-[#C4C7C5]">Loading Bin...</p> : !items.length ? (
        <div className="py-16 text-center text-[#C4C7C5]"><Trash2 size={40} className="mx-auto mb-4" /><p>Your Bin is empty.</p></div>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[720px] text-sm text-left">
            <thead data-no-drag="true"><tr className="border-b border-[#444746] text-[#C4C7C5]">
              <th className="p-3"><div className="flex items-center gap-3"><input type="checkbox" aria-label="Select all Bin items" className="cursor-pointer disabled:cursor-default"
                ref={input => { if (input) input.indeterminate = selected.size > 0 && selected.size < items.length; }}
                disabled={selectionDisabled} checked={selected.size === items.length} onChange={e => { setSelected(e.target.checked ? new Set(items.map(keyOf)) : new Set()); selectionAnchor.current = null; selectionFocus.current = null; }} />Name</div></th>
              <th className="p-3">Original location</th><th className="p-3">Binned</th><th className="p-3">Size</th><th className="p-3">Actions</th>
            </tr></thead>
            <tbody>{items.map(item => (
              <tr key={keyOf(item)} data-selectable="true" data-item-type={item.type} data-item-id={item.id}
                aria-selected={selected.has(keyOf(item))} tabIndex={selectionDisabled ? -1 : 0}
                onClick={event => { if (!event.target.closest('button, input')) selectItem(event, item); }}
                onKeyDown={event => {
                  if (event.target !== event.currentTarget || ![' ', 'Enter'].includes(event.key)) return;
                  event.preventDefault();
                  selectItem(event, item);
                }}
                className={`border-b border-[#444746]/50 cursor-pointer select-none focus-visible:outline-2 focus-visible:outline-[#A8C7FA] focus-visible:outline-offset-[-2px] ${selected.has(keyOf(item)) ? 'bg-[#004A77] text-[#C2E7FF]' : 'hover:bg-[#282A2C]'}`}>
                <td className="p-3 min-w-[180px]"><div className="flex items-center gap-3">{item.type === 'folder' ? <Folder size={20} className="shrink-0" /> : <File size={20} className="shrink-0" />}<div className="min-w-0"><span className="break-words">{item.name}</span><ContentWarning file={item} onChecked={load} /></div></div></td>
                <td className="p-3">{item.original_location}{item.restore_to_root && <span className="block text-xs text-[#C4C7C5]">Restores to My Clout</span>}</td>
                <td className="p-3 whitespace-nowrap">{new Date(item.trashed_at).toLocaleString()}</td>
                <td className="p-3 whitespace-nowrap">{item.type === 'folder' ? '—' : formatSize(item.file_size)}</td>
                <td className="p-3"><div className="flex gap-2">
                  <button disabled={disabled} onClick={() => run('restore', [item])} aria-label={`Restore ${item.name}`} title="Restore" className="cursor-pointer disabled:cursor-default p-2 rounded-full hover:bg-[#444746] disabled:opacity-40"><RotateCcw size={18} /></button>
                  <button disabled={disabled} onClick={() => setConfirmItems([item])} aria-label={`Delete ${item.name} permanently`} title="Delete permanently" className="cursor-pointer disabled:cursor-default p-2 rounded-full text-[#F28B82] hover:bg-[#444746] disabled:opacity-40"><Trash2 size={18} /></button>
                </div></td>
              </tr>
            ))}</tbody>
          </table>
        </div>
      )}
      {dragBox && <div aria-hidden="true" className="fixed pointer-events-none z-[999] border border-white/60 bg-white/10 select-none rounded-[1px] shadow-sm"
        style={{ left: dragBox.left, top: dragBox.top, width: dragBox.width, height: dragBox.height }} />}
      <DeleteModal isOpen={Boolean(confirmItems)} permanent title="Delete permanently?" message={`Permanently delete ${confirmItems?.length || 0} selected items and all contents of selected folders, including items binned earlier inside them? This removes unshared file data from Telegram and cannot be undone.`} onClose={() => setConfirmItems(null)} onConfirm={() => run('delete', confirmItems)} />
    </section>
  );
}
