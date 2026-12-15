"""Validate archives before replacing the catalog and settings in one transaction."""
from collections import deque
from datetime import datetime, timezone
import hashlib
import json

from fastapi import HTTPException
from sqlalchemy import text

from .models import File, FilePart, Folder, TransferJob, UploadStage
from .settings_manager import stage_settings
from . import telegram_utils as tu


def _integer(value, field, minimum=1, nullable=False):
    if value is None and nullable:
        return None
    if type(value) is not int or value < minimum or value > 9223372036854775807:
        raise ValueError(f"{field} must be a valid integer.")
    return value


def _string(value, field, allow_empty=False):
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        raise ValueError(f"{field} must be text{' and cannot be empty' if not allow_empty else ''}.")
    return value


def _date(value, field):
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(_string(value, field).replace('Z', '+00:00'))
        return parsed.astimezone(timezone.utc).replace(tzinfo=None) if parsed.tzinfo else parsed
    except (ValueError, TypeError):
        raise ValueError(f"{field} must be a valid date.") from None


def _metadata(row, field):
    timestamp = _date(row.get('trashed_at'), f'{field}.trashed_at')
    batch = row.get('trash_batch_id')
    if timestamp is None:
        if batch is not None:
            raise ValueError(f'{field} has incomplete Bin metadata.')
    else:
        _string(batch, f'{field}.trash_batch_id')
    return dict(created_at=_date(row.get('created_at'), f'{field}.created_at') or datetime.now(timezone.utc).replace(tzinfo=None),
                trashed_at=timestamp, trash_batch_id=batch)


def prepare_backup(payload):
    """Return normalized rows/settings or a safe error without touching storage."""
    try:
        if payload.get('app') != 'unlim-clout':
            raise ValueError('Not an Unlim Clout backup archive.')
        if payload.get('version', '1.0') not in ('1.0', '1.1'):
            raise ValueError('Unsupported backup version.')
        data = payload.get('database')
        if not isinstance(data, dict):
            raise ValueError('Database records are missing.')
        if 'checksum' in payload:
            digest = hashlib.sha256(json.dumps(data, sort_keys=True).encode('utf-8')).hexdigest()
            if payload['checksum'] != digest:
                raise ValueError('Checksum mismatch: backup data is corrupted.')
        for key in ('folders', 'files', 'file_parts'):
            if not isinstance(data.get(key), list) or any(not isinstance(row, dict) for row in data[key]):
                raise ValueError(f'{key} must be a list of records.')

        folders, files, parts = {}, {}, []
        sibling_names = set()
        for index, row in enumerate(data['folders']):
            field = f'folders[{index}]'
            item = dict(id=_integer(row.get('id'), field + '.id'),
                        name=_string(row.get('name'), field + '.name'),
                        parent_id=_integer(row.get('parent_id'), field + '.parent_id', nullable=True),
                        **_metadata(row, field))
            if item['id'] in folders:
                raise ValueError('Duplicate folder ID.')
            if item['trashed_at'] is None:
                name_key = (item['parent_id'], item['name'])
                if name_key in sibling_names:
                    raise ValueError('Duplicate active folder name in the same location.')
                sibling_names.add(name_key)
            folders[item['id']] = item

        # Sort parent before child, validating links and cycles without recursion.
        children = {key: [] for key in folders}
        roots = deque()
        for item in folders.values():
            parent = item['parent_id']
            if parent is None:
                roots.append(item)
            elif parent not in folders:
                raise ValueError('A folder references a missing parent.')
            else:
                children[parent].append(item)
                if item['trashed_at'] is None and folders[parent]['trashed_at'] is not None:
                    raise ValueError('An active folder is inside a binned folder.')
        ordered_folders = []
        while roots:
            item = roots.popleft()
            ordered_folders.append(item)
            roots.extend(children[item['id']])
        if len(ordered_folders) != len(folders):
            raise ValueError('Folder hierarchy contains a cycle.')

        sibling_names.clear()
        for index, row in enumerate(data['files']):
            field = f'files[{index}]'
            item = dict(id=_integer(row.get('id'), field + '.id'),
                        folder_id=_integer(row.get('folder_id'), field + '.folder_id', nullable=True),
                        filename=_string(row.get('filename'), field + '.filename'),
                        file_size=_integer(row.get('file_size', 0), field + '.file_size', minimum=0),
                        **_metadata(row, field))
            if item['id'] in files:
                raise ValueError('Duplicate file ID.')
            parent = item['folder_id']
            if parent is not None and parent not in folders:
                raise ValueError('A file references a missing folder.')
            if item['trashed_at'] is None:
                if parent is not None and folders[parent]['trashed_at'] is not None:
                    raise ValueError('An active file is inside a binned folder.')
                name_key = (parent, item['filename'])
                if name_key in sibling_names:
                    raise ValueError('Duplicate active file name in the same location.')
                sibling_names.add(name_key)
            files[item['id']] = item

        part_ids, part_numbers = set(), {key: set() for key in files}
        for index, row in enumerate(data['file_parts']):
            field = f'file_parts[{index}]'
            item = dict(id=_integer(row.get('id'), field + '.id', nullable=True),
                        file_id=_integer(row.get('file_id'), field + '.file_id'),
                        telegram_message_id=_integer(row.get('telegram_message_id'), field + '.telegram_message_id'),
                        part_number=_integer(row.get('part_number'), field + '.part_number'))
            if item['id'] is not None:
                if item['id'] in part_ids:
                    raise ValueError('Duplicate file-part ID.')
                part_ids.add(item['id'])
            if item['file_id'] not in files:
                raise ValueError('A file part references a missing file.')
            numbers = part_numbers[item['file_id']]
            if item['part_number'] in numbers:
                raise ValueError('Duplicate part number for a file.')
            numbers.add(item['part_number'])
            parts.append(item)
        for file_id, numbers in part_numbers.items():
            if sorted(numbers) != list(range(1, len(numbers) + 1)) or (files[file_id]['file_size'] > 0 and not numbers):
                raise ValueError('A file has missing or out-of-order parts.')
        # Reserve explicit IDs before generating IDs for legacy parts without one.
        next_id = max(part_ids, default=0) + 1
        for item in parts:
            if item['id'] is None:
                item['id'] = _integer(next_id, 'Generated file-part ID')
                next_id += 1

        creds, options = payload.get('credentials', {}), payload.get('settings', {})
        if not isinstance(creds, dict) or not isinstance(options, dict):
            raise ValueError('Credentials and settings must be objects.')
        token = _string(creds.get('bot_token', ''), 'bot_token', allow_empty=True).strip()
        target = creds.get('target_chat_id')
        if target is not None and type(target) not in (str, int):
            raise ValueError('target_chat_id must be text or an integer.')
        api_id = creds.get('api_id', 6)
        if isinstance(api_id, str) and api_id.isdecimal():
            api_id = int(api_id)
        settings = dict(bot_token=token, target_chat_id=str(target).strip() if target else '',
                        api_id=_integer(api_id, 'api_id'),
                        api_hash=_string(creds.get('api_hash', 'eb06d4abfb49dc3eeb1aeb98ae0f581e'), 'api_hash'))
        for key in ('drive_enabled', 'auto_cleanup_parts'):
            if key in options:
                if type(options[key]) is not bool:
                    raise ValueError(f'{key} must be true or false.')
                settings[key] = options[key]
        return dict(folders=ordered_folders, files=list(files.values()), file_parts=parts, settings=settings)
    except (ValueError, TypeError, OverflowError) as exc:
        raise HTTPException(400, f'Invalid backup: {exc} No data was changed.') from None


def restore_catalog(db, prepared):
    """Caller holds bin_lock. All persistent changes share one SQLite commit."""
    try:
        db.execute(text('BEGIN IMMEDIATE'))
        if (tu.active_uploads or any(not task.done() for task in tu.active_upload_tasks.values())
                or any(item.get('status') not in ('ready', 'failed', 'cancelled') for item in tu.active_downloads.values())
                or db.query(TransferJob).filter(TransferJob.status.notin_(('completed', 'failed', 'cancelled'))).first()
                or db.query(UploadStage).filter(UploadStage.status.in_(('pending', 'cleanup_required'))).first()):
            raise HTTPException(409, 'Finish or cancel active transfers before restoring a backup. No data was changed.')
        # Defer self-referencing folder constraints until the complete new tree exists.
        db.execute(text('PRAGMA defer_foreign_keys = ON'))
        for model in (TransferJob, FilePart, File, Folder):
            db.query(model).delete(synchronize_session=False)
        db.expunge_all()
        for row in prepared['folders']:
            db.add(Folder(**row))
            db.flush()
        db.add_all([File(**row) for row in prepared['files']])
        db.flush()
        db.add_all([FilePart(**row) for row in prepared['file_parts']])
        settings = stage_settings(db, prepared['settings'])
        db.flush()
        db.commit()
        return settings
    except BaseException:
        db.rollback()
        raise
