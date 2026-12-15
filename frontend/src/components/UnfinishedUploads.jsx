import { useEffect, useState } from 'react';
import axios from 'axios';
import { API_BASE } from '../constants';

export default function UnfinishedUploads({ busy }) {
  const [items, setItems] = useState([]);
  const [error, setError] = useState('');
  const [cleaning, setCleaning] = useState(false);
  useEffect(() => {
    if (busy) return;
    let active = true;
    axios.get(`${API_BASE}/uploads/staged`).then(res => {
      if (active) setItems(res.data.filter(item => item.can_cleanup));
    }).catch(() => {});
    return () => { active = false; };
  }, [busy]);
  if (busy || !items.length) return null;
  const cleanup = async () => {
    setCleaning(true);
    setError('');
    try {
      for (const item of items) {
        await axios.delete(`${API_BASE}/uploads/staged/${item.stage_id}`);
        setItems(current => current.filter(row => row.stage_id !== item.stage_id));
      }
    } catch (err) {
      setError(err.response?.data?.detail || 'Cleanup could not finish. Connect to Telegram and retry.');
    } finally {
      setCleaning(false);
    }
  };
  return <div role="status" className="rounded-xl border border-[#5F552F] bg-[#332E1C] p-3 mb-4 text-sm text-[#FDD663]">
    <p>{items.length} unfinished upload(s) have staged data. Original items are unchanged.</p>
    <button disabled={cleaning} onClick={cleanup} className="mt-2 px-3 py-1 rounded-full border border-[#FDD663] disabled:opacity-40">
      {cleaning ? 'Cleaning up...' : 'Discard unfinished uploads and retry cleanup'}
    </button>
    {error && <p role="alert" className="mt-2">{error}</p>}
  </div>;
}
