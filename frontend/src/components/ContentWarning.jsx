import { useState } from 'react';
import axios from 'axios';
import { AlertTriangle } from 'lucide-react';
import { API_BASE } from '../constants';

export default function ContentWarning({ file, onChecked }) {
  const [checking, setChecking] = useState(false);
  const [message, setMessage] = useState('');
  if (file.content_status !== 'missing') return null;
  if (file.type === 'folder') {
    return <p className="text-xs text-[#FDD663]">Contains files missing from Telegram. Restore the folder to check them.</p>;
  }

  const check = async event => {
    event.stopPropagation();
    if (checking) return;
    setChecking(true);
    setMessage('');
    try {
      const { data } = await axios.post(`${API_BASE}/files/${file.id}/check-content`);
      if (data.content_status === 'missing') setMessage(data.message);
      else onChecked?.();
    } catch (error) {
      const detail = error.response?.data?.detail;
      setMessage(typeof detail === 'string' ? detail : 'Cannot check this file. Check your connection and try again.');
    } finally {
      setChecking(false);
    }
  };

  return (
    <div className="min-w-0 text-xs text-[#FDD663]" title="Some file content is unavailable on Telegram. Clout keeps this entry, but Bin and catalog backups cannot recover the bytes. Upload your original file to replace it.">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <span className="inline-flex items-center gap-1"><AlertTriangle size={13} aria-hidden="true" />Missing from Telegram</span>
        <button type="button" onClick={check} disabled={checking} aria-label={`Check Telegram content for ${file.filename || file.name}`}
          className="cursor-pointer underline underline-offset-2 hover:text-[#FFE7A0] focus-visible:outline-2 focus-visible:outline-[#A8C7FA] disabled:cursor-default disabled:opacity-50">
          {checking ? 'Checking…' : 'Check again'}
        </button>
      </div>
      {message && <p role="status" className="mt-1 max-w-prose break-words">{message}</p>}
    </div>
  );
}
