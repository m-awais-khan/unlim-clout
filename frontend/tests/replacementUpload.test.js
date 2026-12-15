import test from 'node:test';
import assert from 'node:assert/strict';
import { replacementPlan, publishReplacement, discardReplacement } from '../src/utils/replacementUpload.js';

test('replacement plan freezes the destination, original IDs and entire folder manifest', () => {
  const files = [{ name: 'a.txt', webkitRelativePath: 'Project/a.txt', size: 3 },
    { name: 'b.txt', webkitRelativePath: 'Project/nested/b.txt', size: 4 }];
  assert.deepEqual(replacementPlan(files, 8, 'folder', [{ id: 7 }]), {
    destination_folder_id: 8, kind: 'folder', name: 'Project',
    files: [{ path: 'Project/a.txt', size: 3 }, { path: 'Project/nested/b.txt', size: 4 }],
    replacements: [{ type: 'folder', id: 7 }],
  });
});

test('file replacement includes nonconflicting files without retiring originals first', () => {
  const plan = replacementPlan([{ name: 'a.txt', size: 3 }, { name: 'b.txt', size: 4 }], null, 'file', [{ id: 7 }]);
  assert.equal(plan.destination_folder_id, null);
  assert.equal(plan.files.length, 2);
  assert.deepEqual(plan.replacements, [{ type: 'file', id: 7 }]);
});

test('a lost publish response reconciles a committed replacement', async () => {
  const api = { post: async () => { throw new Error('response lost'); },
    get: async () => ({ data: { status: 'published', result: { folder_id: 9 } } }) };
  assert.deepEqual(await publishReplacement(api, '/api', 'stage'), { folder_id: 9 });
});

test('a rejected publication remains failed when the stage is still pending', async () => {
  const error = new Error('original changed');
  const api = { post: async () => { throw error; }, get: async () => ({ data: { status: 'pending' } }) };
  await assert.rejects(publishReplacement(api, '/api', 'stage'), error);
});

test('discard calls only the staged-upload endpoint and recognizes publication winning a cancel race', async () => {
  const calls = [];
  const api = { delete: async url => { calls.push(url); return { data: { status: 'published', result: { file_ids: [12] } } }; } };
  assert.equal((await discardReplacement(api, '/api', 'stage')).status, 'published');
  assert.deepEqual(calls, ['/api/uploads/staged/stage']);
});

test('an outage during reconciliation reports an unknown outcome instead of claiming rollback', async () => {
  const api = { post: async () => { throw new Error('network'); }, get: async () => { throw new Error('still offline'); } };
  await assert.rejects(publishReplacement(api, '/api', 'stage'), error =>
    error.replacementOutcomeUnknown && error.message.includes('Reconnect and refresh'));
});
