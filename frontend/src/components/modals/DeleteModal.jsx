import React from 'react';
import { X, Trash2 } from 'lucide-react';

export default function DeleteModal({
  isOpen,
  title,
  message,
  itemName,
  itemCount,
  permanent = false,
  onClose,
  onConfirm
}) {
  if (!isOpen) return null;

  const displayTitle = title || (permanent ? 'Delete permanently?' : 'Move to Bin?');

  return (
    <div className="fixed inset-0 z-[100] flex items-center justify-center bg-black/60 backdrop-blur-[2px] animate-in fade-in duration-150">
      <div
        role="dialog"
        aria-modal="true"
        aria-label={displayTitle}
        className="bg-[#282A2C] border border-[#444746] rounded-[28px] p-6 max-w-[440px] w-full mx-4 shadow-2xl relative text-[#E8EAED] select-none"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <div className="p-2 rounded-full bg-[#3E2723] text-[#F28B82]">
              <Trash2 size={18} />
            </div>
            <h2 className="text-xl font-normal text-[#E8EAED]">
              {displayTitle}
            </h2>
          </div>
          <button
            onClick={onClose}
            className="cursor-pointer p-1.5 hover:bg-[#3C4043] rounded-full text-[#C4C7C5] transition-colors"
            title="Close"
          >
            <X size={20} />
          </button>
        </div>

        {/* Body */}
        <p className="mt-4 text-sm text-[#C4C7C5] leading-relaxed">
          {message ? (
            message
          ) : itemCount && itemCount > 1 ? (
            permanent ? `Permanently delete ${itemCount} items? This cannot be undone.` : `Move ${itemCount} items to the Bin? You can restore them later.`
          ) : itemName ? (
            <>
              {permanent ? 'Permanently delete ' : 'Move '}<span className="text-[#E8EAED] font-medium">"{itemName}"</span>{permanent ? '? This cannot be undone.' : ' to the Bin? You can restore it later.'}
            </>
          ) : (
            permanent ? 'Permanently delete this item? This cannot be undone.' : 'Move this item to the Bin? You can restore it later.'
          )}
        </p>

        {/* Actions */}
        <div className="mt-7 flex items-center justify-end gap-3">
          <button
            type="button"
            onClick={onClose}
            className="cursor-pointer px-4 py-2.5 hover:bg-[#A8C7FA]/10 text-[#A8C7FA] rounded-full text-sm font-medium transition-colors"
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={() => {
              onConfirm();
              onClose();
            }}
            className="cursor-pointer px-6 py-2.5 bg-[#F28B82] hover:bg-[#EE675C] text-[#601410] rounded-full text-sm font-semibold transition-colors shadow-md"
          >
            {permanent ? 'Delete permanently' : 'Move to Bin'}
          </button>
        </div>
      </div>
    </div>
  );
}
