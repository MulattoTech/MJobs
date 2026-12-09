import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';
import {
  enabledSourcesForJobsSearch,
  collectionReceiptForSelection,
  isSourceBackedOff,
  jobsCollectionStateMessage,
  JobsManualCollection,
  matchesJobsCollectionOperation,
  matchesJobsCollectionIntentOperation,
  loadJobsCollectionIntents,
  removeJobsCollectionIntent,
  resolveJobsCollectionSubmissionFailure,
  jobsCollectionIntentStorageKey,
  storeJobsCollectionIntent,
  sourceForJobsSearch,
  type JobsCollectionIntent,
  type JobsCollectionIntentStorage,
  type JobsCollectionOperation,
  type JobsCollectionSearch,
  type JobsCollectionSource,
} from './jobs-manual-collection';

const search: JobsCollectionSearch = {
  id: 'search-1', profile_id: 'profile-1', name: 'Remote IT', enabled: true,
  source_ids: ['greenhouse', 'lever'],
};

const sources: JobsCollectionSource[] = [
  { id: 'greenhouse', name: 'Greenhouse', enabled: true },
  { id: 'lever', name: 'Lever', enabled: true },
  { id: 'disabled', name: 'Disabled source', enabled: false },
  { id: 'unselected', name: 'Unselected source', enabled: true },
];

const operation: JobsCollectionOperation = {
  id: 'operation-1', kind: 'DISCOVER', entity_id: 'profile-1', state: 'COMPLETED',
  error: null, updated_at: '2026-11-24T20:00:00Z', attempt_count: 1,
  current_step: null, next_attempt_at: null,
  params: { source_id: 'greenhouse', search_profile_id: 'search-1', request_id: 'intent-1' },
};

const intent: JobsCollectionIntent = {
  profile_id: 'profile-1', search_profile_id: 'search-1', source_id: 'greenhouse',
  source_name: 'Greenhouse', request_id: 'intent-1', operation_id: null, phase: 'UNCERTAIN',
};

function sharedStorage(onRead?: (key: string, value: string | null) => void): JobsCollectionIntentStorage {
  const values = new Map<string, string>();
  return {
    get length() { return values.size; },
    key: index => [...values.keys()][index] ?? null,
    getItem: key => {
      const value = values.get(key) ?? null;
      onRead?.(key, value);
      return value;
    },
    setItem: (key, value) => { values.set(key, String(value)); },
    removeItem: key => { values.delete(key); },
  };
}

function intentController(storage: JobsCollectionIntentStorage) {
  return {
    reload: () => loadJobsCollectionIntents(storage),
    launch: (value: JobsCollectionIntent) => storeJobsCollectionIntent(storage, value),
    accept: (value: JobsCollectionIntent, operationId: string) => storeJobsCollectionIntent(storage,
      { ...value, operation_id: operationId, phase: 'TRACKING' }, value),
    reject: (value: JobsCollectionIntent) => {
      const current = loadJobsCollectionIntents(storage).find(item => item.request_id === value.request_id) ?? null;
      const resolution = resolveJobsCollectionSubmissionFailure(
        Object.assign(new Error('Saved search is disabled'), { status: 409 }), value, current,
      );
      if (resolution.message) removeJobsCollectionIntent(storage, value);
      else if (resolution.intent) storeJobsCollectionIntent(storage, resolution.intent);
      return resolution;
    },
  };
}

describe('Jobs manual saved-search collection', () => {
  it('allows only enabled sources enrolled by the selected search', () => {
    expect(enabledSourcesForJobsSearch(search, sources, 'profile-1').map(source => source.id))
      .toEqual(['greenhouse', 'lever']);
    expect(enabledSourcesForJobsSearch({ ...search, source_ids: [] }, sources, 'profile-1')
      .map(source => source.id)).toEqual(['greenhouse', 'lever', 'unselected']);
  });

  it('rejects disabled, view-only, foreign-profile, and stale searches', () => {
    expect(enabledSourcesForJobsSearch({ ...search, enabled: false }, sources, 'profile-1')).toEqual([]);
    expect(enabledSourcesForJobsSearch({ ...search, view_only: true }, sources, 'profile-1')).toEqual([]);
    expect(enabledSourcesForJobsSearch(search, sources, 'profile-2')).toEqual([]);
    expect(enabledSourcesForJobsSearch(null, sources, 'profile-1')).toEqual([]);
  });

  it('auto-selects one source and requires an explicit choice when several apply', () => {
    expect(sourceForJobsSearch([sources[0]], '')).toBe(sources[0]);
    expect(sourceForJobsSearch([sources[0], sources[1]], '')).toBeUndefined();
    expect(sourceForJobsSearch([sources[0], sources[1]], 'lever')).toBe(sources[1]);
  });

  it('disables a source while its reported backoff is active', () => {
    expect(isSourceBackedOff({ ...sources[0], backoff_until: '2030-01-01T00:00:00Z' },
      Date.parse('2029-12-31T23:59:59Z'))).toBe(true);
    expect(isSourceBackedOff({ ...sources[0], backoff_until: '2029-12-31T23:59:59Z' },
      Date.parse('2030-01-01T00:00:00Z'))).toBe(false);
  });

  it('accepts an operation receipt only for the exact profile, search, and source', () => {
    expect(matchesJobsCollectionOperation(operation, 'profile-1', 'search-1', 'greenhouse')).toBe(true);
    expect(matchesJobsCollectionOperation(operation, 'profile-2', 'search-1', 'greenhouse')).toBe(false);
    expect(matchesJobsCollectionOperation(operation, 'profile-1', 'search-2', 'greenhouse')).toBe(false);
    expect(matchesJobsCollectionOperation(operation, 'profile-1', 'search-1', 'lever')).toBe(false);
    expect(matchesJobsCollectionOperation({ ...operation, kind: 'PREPARE' }, 'profile-1', 'search-1', 'greenhouse'))
      .toBe(false);
  });

  it('matches recovered operations by the original request identity and exact scope', () => {
    expect(matchesJobsCollectionIntentOperation(intent, operation)).toBe(true);
    expect(matchesJobsCollectionIntentOperation(intent, {
      ...operation, params: { ...operation.params, request_id: 'another-intent' },
    })).toBe(false);
    expect(matchesJobsCollectionIntentOperation(intent, {
      ...operation, params: { ...operation.params, source_id: 'lever' },
    })).toBe(false);
    expect(matchesJobsCollectionIntentOperation(intent, { ...operation, entity_id: 'profile-2' })).toBe(false);
  });

  it('releases only the documented disabled-search pre-enqueue rejection for the same intent', () => {
    const current = { ...intent, phase: 'SUBMITTING' as const };
    const definiteRejection = resolveJobsCollectionSubmissionFailure(
      Object.assign(new Error('Saved search is disabled'), { status: 409 }), intent, current,
    );
    expect(definiteRejection).toMatchObject({ intent: null, reconcile: false,
      message: 'This saved search is disabled. Re-enable it before collecting jobs.' });
    expect(definiteRejection.intent).toBeNull(); // The Jobs launch guard can accept a deliberate retry.
    expect(resolveJobsCollectionSubmissionFailure(
      Object.assign(new Error('Saved search is disabled'), { status: 409 }), intent, current, 'operation-1',
    )).toMatchObject({ intent: { ...current, operation_id: 'operation-1', phase: 'TRACKING' }, reconcile: true });
    expect(resolveJobsCollectionSubmissionFailure(
      Object.assign(new Error('Saved search belongs to another profile'), { status: 409 }), intent, current,
    )).toMatchObject({ intent: { ...current, phase: 'UNCERTAIN' }, reconcile: true });
    expect(resolveJobsCollectionSubmissionFailure(
      Object.assign(new Error('Saved search is disabled'), { status: 500 }), intent, current,
    )).toMatchObject({ intent: { ...current, phase: 'UNCERTAIN' }, reconcile: true });
    expect(resolveJobsCollectionSubmissionFailure(new Error('Request timed out'), intent, current))
      .toMatchObject({ intent: { ...current, phase: 'UNCERTAIN', request_id: intent.request_id }, reconcile: true });
    expect(resolveJobsCollectionSubmissionFailure(
      Object.assign(new Error('Saved search is disabled'), { status: 409 }), intent,
      { ...current, request_id: 'newer-intent', source_id: 'lever' },
    )).toMatchObject({ intent: { ...current, request_id: 'newer-intent', source_id: 'lever' }, reconcile: false });
  });

  it('keeps a concurrently accepted B intent when A receives a delayed definite rejection', () => {
    const storage = sharedStorage();
    const controllerA = intentController(storage);
    const controllerB = intentController(storage);
    expect(controllerA.reload()).toEqual([]);
    expect(controllerB.reload()).toEqual([]);
    const intentA = { ...intent, request_id: 'request-A' };
    const intentB = { ...intent, profile_id: 'profile-2', search_profile_id: 'search-2',
      source_id: 'lever', source_name: 'Lever', request_id: 'request-B' };

    controllerA.launch(intentA);
    controllerB.launch(intentB);
    controllerB.accept(intentB, 'operation-B');
    expect(controllerA.reject(intentA)).toMatchObject({ intent: null, reconcile: false });

    const recoveredByB = controllerB.reload();
    expect(recoveredByB).toEqual([{ ...intentB, operation_id: 'operation-B', phase: 'TRACKING' }]);
    expect(loadJobsCollectionIntents(storage)).toEqual(recoveredByB);
    expect(controllerA.reload()).toEqual(recoveredByB);
  });

  it('rejects stale same-owner clears and saves after the receipt advances', () => {
    const storage = sharedStorage();
    const controller = intentController(storage);
    const stale = { ...intent, request_id: 'shared-request' };
    controller.launch(stale);
    expect(controller.accept(stale, 'accepted-operation')).toBe(true);

    expect(removeJobsCollectionIntent(storage, stale)).toBe(false);
    expect(storeJobsCollectionIntent(storage, { ...stale, phase: 'UNCERTAIN' }, stale)).toBe(false);
    expect(controller.reload()).toEqual([{ ...stale, operation_id: 'accepted-operation', phase: 'TRACKING' }]);
  });

  it('keeps ambiguous intent identity and clears only its own terminal receipt', () => {
    const storage = sharedStorage();
    const a = { ...intent, request_id: 'uncertain-A' };
    const b = { ...intent, profile_id: 'profile-2', search_profile_id: 'search-2',
      source_id: 'lever', source_name: 'Lever', request_id: 'tracking-B',
      operation_id: 'operation-B', phase: 'TRACKING' as const };
    storeJobsCollectionIntent(storage, a);
    storeJobsCollectionIntent(storage, b);
    const ambiguous = resolveJobsCollectionSubmissionFailure(new Error('Request timed out'), a, a);
    expect(ambiguous.intent).toEqual({ ...a, phase: 'UNCERTAIN' });
    expect(storeJobsCollectionIntent(storage, ambiguous.intent!, a)).toBe(true);
    expect(removeJobsCollectionIntent(storage, ambiguous.intent!)).toBe(true);
    expect(loadJobsCollectionIntents(storage)).toEqual([b]);
  });

  it('renders current-profile details and a generic foreign-profile block for concurrent receipts', () => {
    const otherIntent = { ...intent, profile_id: 'profile-2', search_profile_id: 'search-2',
      source_id: 'lever', source_name: 'Lever', request_id: 'intent-2' };
    const html = renderToStaticMarkup(<JobsManualCollection
      profileId="profile-1"
      search={search}
      sources={[sources[0]]}
      busy={false}
      receipt={null}
      pendingIntents={[intent, otherIntent]}
      onReceipt={vi.fn()}
      onReconcile={vi.fn()}
      onManageSources={vi.fn()}
      onCollect={vi.fn()}
    />);
    expect(html).toContain('intent-1');
    expect(html).toContain('Another profile has an unresolved collection.');
    expect(html).not.toContain('intent-2');
    expect(html).not.toContain('search-2');
    expect(html).not.toContain('Lever');
    expect(html.match(/Reconcile collection/g)).toHaveLength(1);
    expect(html).toMatch(/<button[^>]*disabled=""[^>]*>Collect Greenhouse for Remote IT<\/button>/);
  });

  it('does not skip an unresolved intent when removing an earlier resolved legacy copy', () => {
    const storage = sharedStorage();
    const resolved = { ...intent, request_id: 'resolved-request' };
    const pending = { ...intent, request_id: 'pending-request' };
    const resolvedKey = jobsCollectionIntentStorageKey(resolved);
    const pendingKey = jobsCollectionIntentStorageKey(pending);
    const fence = 'mjobs-jobs-collection-intent:resolved-legacy:'
      + encodeURIComponent(JSON.stringify([
        resolved.profile_id, resolved.search_profile_id, resolved.source_id, resolved.request_id,
      ]));
    // A late modern copy can coexist with its durable legacy-resolution fence.
    storage.setItem(resolvedKey, JSON.stringify(resolved));
    storage.setItem(pendingKey, JSON.stringify(pending));
    storage.setItem(fence, '1');

    expect(loadJobsCollectionIntents(storage)).toEqual([pending]);
    expect(storage.getItem(resolvedKey)).toBeNull();
    expect(storage.getItem(pendingKey)).toEqual(JSON.stringify(pending));
    expect(storage.getItem(fence)).toBe('1');
    expect(loadJobsCollectionIntents(storage)).toEqual([pending]);
  });

  it('projects the older singleton intent without losing its pending scope', () => {
    const storage = sharedStorage();
    storage.setItem('mjobs-jobs-collection-intent', JSON.stringify(intent));
    expect(loadJobsCollectionIntents(storage)).toEqual([intent]);
    expect(loadJobsCollectionIntents(storage)).toEqual([intent]);
    expect(storage.getItem(jobsCollectionIntentStorageKey(intent))).toBeNull();
  });

  it('fences a paused legacy reader after another tab resolves the legacy intent', () => {
    let pauseAfterLegacyRead: (() => void) | null = null;
    const storage = sharedStorage(key => {
      if (key === 'mjobs-jobs-collection-intent' && pauseAfterLegacyRead) {
        const resume = pauseAfterLegacyRead;
        pauseAfterLegacyRead = null;
        resume();
      }
    });
    storage.setItem('mjobs-jobs-collection-intent', JSON.stringify(intent));

    let tabBMigrated: JobsCollectionIntent[] = [];
    pauseAfterLegacyRead = () => {
      tabBMigrated = loadJobsCollectionIntents(storage);
      expect(tabBMigrated).toEqual([intent]);
      expect(removeJobsCollectionIntent(storage, tabBMigrated[0])).toBe(true);
    };

    expect(loadJobsCollectionIntents(storage)).toEqual([]);
    expect(loadJobsCollectionIntents(storage)).toEqual([]);
    expect(storeJobsCollectionIntent(storage, { ...intent, phase: 'UNCERTAIN' }, intent)).toBe(false);
  });

  it('projects legacy read-only and rejects a stale fallback save after B promotes it', () => {
    let interleave: (() => void) | null = null;
    let cachedByA: JobsCollectionIntent | null = null;
    const canonicalKey = jobsCollectionIntentStorageKey(intent);
    const storage = sharedStorage((key, value) => {
      if (key === 'mjobs-jobs-collection-intent' && value) cachedByA = JSON.parse(value) as JobsCollectionIntent;
      if (key === canonicalKey && value === null && interleave) {
        const resume = interleave;
        interleave = null;
        resume();
      }
    });
    storage.setItem('mjobs-jobs-collection-intent', JSON.stringify(intent));
    const tabB = intentController(storage);
    interleave = () => {
      const fallbackB = tabB.reload()[0];
      expect(fallbackB).toEqual(intent);
      expect(storeJobsCollectionIntent(storage,
        { ...fallbackB, operation_id: 'operation-B', phase: 'TRACKING' }, fallbackB)).toBe(true);
    };

    const observedByA = loadJobsCollectionIntents(storage)[0];
    expect(cachedByA).toEqual(intent);
    expect(observedByA).toEqual({ ...intent, operation_id: 'operation-B', phase: 'TRACKING' });
    expect(storage.getItem(canonicalKey)).toEqual(JSON.stringify({
      ...intent, operation_id: 'operation-B', phase: 'TRACKING',
    }));
    expect(storeJobsCollectionIntent(storage, { ...cachedByA!, phase: 'UNCERTAIN' }, cachedByA!)).toBe(false);
    expect(loadJobsCollectionIntents(storage)).toEqual([
      { ...intent, operation_id: 'operation-B', phase: 'TRACKING' },
    ]);
  });

  it('shows a receipt only for its selected profile, search, and source', () => {
    const receipt = {
      profile_id: 'profile-1', search_profile_id: 'search-1', source_id: 'greenhouse',
      operation_id: 'operation-1', state: 'QUEUED', error: null, attempt_count: 0,
      current_step: 'RETRY_WAIT', next_attempt_at: '2026-11-25T12:00:00Z',
    };
    expect(collectionReceiptForSelection(receipt, 'profile-1', 'search-1', 'greenhouse')).toBe(receipt);
    expect(collectionReceiptForSelection(receipt, 'profile-1', 'search-1', 'lever')).toBeNull();
    expect(collectionReceiptForSelection(receipt, 'profile-2', 'search-1', 'greenhouse')).toBeNull();
  });

  it('keeps an unresolved intent visible and blocks another collection', () => {
    const html = renderToStaticMarkup(<JobsManualCollection
      profileId="profile-1"
      search={search}
      sources={[sources[0]]}
      busy={false}
      receipt={null}
      pendingIntents={[intent]}
      onReceipt={vi.fn()}
      onReconcile={vi.fn()}
      onManageSources={vi.fn()}
      onCollect={vi.fn()}
    />);
    expect(html).toContain('Reconcile its original request before starting another collection');
    expect(html).toContain('Reconcile collection');
    expect(html).toMatch(/Collect Greenhouse for Remote IT<\/button>/);
    expect(html).toMatch(/<button type="button" disabled="">\s*Collect Greenhouse/);
  });

  it('explains completed, pending retry, and failed server operation states', () => {
    expect(jobsCollectionStateMessage('COMPLETED', null)).toContain('Collection completed');
    expect(jobsCollectionStateMessage('RETRY_WAIT', 'SOURCE_COOLDOWN')).toContain('waiting to retry');
    expect(jobsCollectionStateMessage('QUEUED', null, 'RETRY_WAIT', '2026-11-25T12:00:00Z'))
      .toContain('2026-11-25T12:00:00Z');
    expect(jobsCollectionStateMessage('FAILED', 'SOURCE_BACKOFF')).toContain('SOURCE_BACKOFF');
  });

  it('keeps the Jobs action honest when no allowed source is enabled', () => {
    const html = renderToStaticMarkup(<JobsManualCollection
      profileId="profile-1"
      search={search}
      sources={[sources[2], sources[3]]}
      busy={false}
      receipt={null}
      pendingIntents={[]}
      onReceipt={vi.fn()}
      onReconcile={vi.fn()}
      onManageSources={vi.fn()}
      onCollect={vi.fn()}
    />);
    expect(html).toContain('No enabled source is allowed by this saved search');
    expect(html).toContain('Manage sources');
    expect(html).toContain('does not ask the source provider to run local filters');
    expect(html).not.toContain('Collect Disabled source');
  });

  it('offers only allowed enabled choices when a saved search has several sources', () => {
    const html = renderToStaticMarkup(<JobsManualCollection
      profileId="profile-1"
      search={search}
      sources={sources}
      busy={false}
      receipt={null}
      pendingIntents={[]}
      onReceipt={vi.fn()}
      onReconcile={vi.fn()}
      onManageSources={vi.fn()}
      onCollect={vi.fn()}
    />);
    expect(html).toContain('Choose an enabled source');
    expect(html).toContain('Greenhouse');
    expect(html).toContain('Lever');
    expect(html).not.toContain('Disabled source');
    expect(html).not.toContain('Unselected source');
  });
});
