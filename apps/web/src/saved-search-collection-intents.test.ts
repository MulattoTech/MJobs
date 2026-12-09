import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  COLLECTION_SCOPE_ERROR, COLLECTION_STORAGE_ERROR,
  collectionDisabledBeforeAdmission, collectionOperationMatches, collectionStorageKey,
  isCollectionStorageKey, loadCollectionIntents, removeCollectionIntent,
  sourceCollectionBackedOff, storeCollectionIntent, uniqueCollectionOperation,
  validCollectionId, waitForCollectionReadback,
  type CollectionIntent, type CollectionIntentStorage,
} from './saved-search-collection-intents';

const intent: CollectionIntent = {
  profile_id: 'profile-a', search_profile_id: 'search-a', source_id: 'source-a',
  source_name: 'Synthetic source', request_id: 'request-a', operation_id: null, phase: 'UNCERTAIN',
};
const operation = {
  id: 'operation-a', kind: 'DISCOVER', entity_id: intent.profile_id, state: 'COMPLETED',
  params: { source_id: intent.source_id, search_profile_id: intent.search_profile_id,
    request_id: intent.request_id },
};
const legacyKey = 'mjobs-jobs-collection-intent';
function storage(onRead?: (key: string, value: string | null) => void): CollectionIntentStorage {
  const values = new Map<string, string>();
  return {
    get length() { return values.size; },
    key: index => [...values.keys()][index] ?? null,
    getItem: key => {
      const value = values.get(key) ?? null;
      onRead?.(key, value);
      return value;
    },
    setItem: (key, value) => { values.set(key, value); },
    removeItem: key => { values.delete(key); },
  };
}
afterEach(() => { vi.useRealTimers(); });

describe('durable saved-search collection identities', () => {
  it('requires the complete original scope and, once known, the exact operation', () => {
    expect(collectionOperationMatches(intent, operation)).toBe(true);
    expect(collectionOperationMatches({ ...intent, operation_id: operation.id }, operation)).toBe(true);
    for (const candidate of [
      { ...operation, id: '' }, { ...operation, kind: 'PREPARE' },
      { ...operation, entity_id: 'profile-b' },
      { ...operation, params: { ...operation.params, source_id: 'source-b' } },
      { ...operation, params: { ...operation.params, search_profile_id: 'search-b' } },
      { ...operation, params: { ...operation.params, request_id: 'request-b' } },
      { ...operation, params: undefined },
    ]) expect(collectionOperationMatches(intent, candidate)).toBe(false);
    expect(collectionOperationMatches({ ...intent, operation_id: 'operation-b' }, operation)).toBe(false);
  });

  it('recovers exactly one matching request and rejects ambiguous or foreign results', () => {
    expect(uniqueCollectionOperation(intent, [operation])).toBe(operation);
    expect(uniqueCollectionOperation(intent, [])).toBeNull();
    expect(uniqueCollectionOperation(intent, [{ ...operation, params: { request_id: 'other' } }])).toBeNull();
    for (const candidates of [
      [operation, { ...operation, id: 'duplicate-operation' }],
      [{ ...operation, entity_id: 'profile-b' }],
      [{ ...operation, params: { ...operation.params, source_id: 'source-b' } }],
    ]) expect(() => uniqueCollectionOperation(intent, candidates)).toThrow(COLLECTION_SCOPE_ERROR);
    expect(() => uniqueCollectionOperation(intent, null as never)).toThrow(COLLECTION_SCOPE_ERROR);
  });

  it('persists before admission, requires exact revision updates, and resolves only its owner', () => {
    const shared = storage();
    const submitting = { ...intent, phase: 'SUBMITTING' as const };
    expect(storeCollectionIntent(shared, submitting)).toBe(true);
    const tracking = { ...submitting, operation_id: operation.id, phase: 'TRACKING' as const };
    expect(storeCollectionIntent(shared, tracking, submitting)).toBe(true);
    expect(storeCollectionIntent(shared, intent, submitting)).toBe(false);
    expect(removeCollectionIntent(shared, submitting)).toBe(false);
    expect(loadCollectionIntents(shared)).toEqual([tracking]);
    expect(removeCollectionIntent(shared, tracking)).toBe(true);
    expect(loadCollectionIntents(shared)).toEqual([]);
  });

  it('blocks another new request while any unresolved profile has durable intent', () => {
    const shared = storage();
    expect(storeCollectionIntent(shared, intent)).toBe(true);
    expect(storeCollectionIntent(shared, { ...intent, profile_id: 'profile-b', request_id: 'request-b' })).toBe(false);
    expect(loadCollectionIntents(shared)).toEqual([intent]);
  });

  it('preserves separately admitted concurrent requests when one resolves', () => {
    const shared = storage();
    const other = { ...intent, profile_id: 'profile-b', search_profile_id: 'search-b',
      source_id: 'source-b', request_id: 'request-b', operation_id: 'operation-b', phase: 'TRACKING' as const };
    shared.setItem(collectionStorageKey(intent), JSON.stringify(intent));
    shared.setItem(collectionStorageKey(other), JSON.stringify(other));
    expect(removeCollectionIntent(shared, intent)).toBe(true);
    expect(loadCollectionIntents(shared)).toEqual([other]);
    expect(storeCollectionIntent(shared, intent, intent)).toBe(false);
  });

  it('requires durable write readback and propagates unavailable storage', () => {
    const shared = storage();
    const dropped = { ...shared, setItem: () => undefined };
    expect(storeCollectionIntent(dropped, intent)).toBe(false);
    expect(loadCollectionIntents(shared)).toEqual([]);
    const unavailable = { ...shared, setItem: () => { throw new Error('Synthetic storage quota'); } };
    expect(() => storeCollectionIntent(unavailable, intent)).toThrow('Synthetic storage quota');
  });

  it('projects the legacy singleton repeatedly without copying, deleting, or changing it', () => {
    const shared = storage();
    const raw = JSON.stringify(intent);
    shared.setItem(legacyKey, raw);
    expect(loadCollectionIntents(shared)).toEqual([intent]);
    expect(loadCollectionIntents(shared)).toEqual([intent]);
    expect(shared.length).toBe(1);
    expect(shared.getItem(legacyKey)).toBe(raw);
    expect(shared.getItem(collectionStorageKey(intent))).toBeNull();
  });

  it('uses a terminal fence to resolve a legacy projection without deleting the original', () => {
    const shared = storage();
    const raw = JSON.stringify(intent);
    shared.setItem(legacyKey, raw);
    expect(removeCollectionIntent(shared, intent)).toBe(true);
    expect(shared.getItem(legacyKey)).toBe(raw);
    expect(loadCollectionIntents(shared)).toEqual([]);
    expect(storeCollectionIntent(shared, intent, intent)).toBe(false);
  });

  it('does not resurrect a legacy fallback resolved while its reader was paused', () => {
    let paused: (() => void) | undefined;
    const shared = storage(key => {
      if (key === legacyKey && paused) {
        const resume = paused; paused = undefined; resume();
      }
    });
    shared.setItem(legacyKey, JSON.stringify(intent));
    paused = () => { expect(removeCollectionIntent(shared, loadCollectionIntents(shared)[0])).toBe(true); };
    expect(loadCollectionIntents(shared)).toEqual([]);
    expect(storeCollectionIntent(shared, intent, intent)).toBe(false);
  });

  it('observes a concurrent legacy promotion and rejects the stale fallback writer', () => {
    let paused: (() => void) | undefined;
    const key = collectionStorageKey(intent);
    const shared = storage((readKey, value) => {
      if (readKey === key && value === null && paused) {
        const resume = paused; paused = undefined; resume();
      }
    });
    shared.setItem(legacyKey, JSON.stringify(intent));
    const tracking = { ...intent, operation_id: operation.id, phase: 'TRACKING' as const };
    paused = () => { expect(storeCollectionIntent(shared, tracking, intent)).toBe(true); };
    expect(loadCollectionIntents(shared)).toEqual([tracking]);
    expect(storeCollectionIntent(shared, intent, intent)).toBe(false);
    expect(removeCollectionIntent(shared, intent)).toBe(false);
    expect(loadCollectionIntents(shared)).toEqual([tracking]);
  });

  it.each([
    'not-json', 'null', '{}',
    JSON.stringify({ ...intent, profile_id: '' }),
    JSON.stringify({ ...intent, request_id: ' request ' }),
    JSON.stringify({ ...intent, source_id: 'unsafe\nid' }),
    JSON.stringify({ ...intent, operation_id: {}, phase: 'TRACKING' }),
    JSON.stringify({ ...intent, operation_id: null, phase: 'TRACKING' }),
  ])('fails closed on unreadable pending state: %s', raw => {
    const shared = storage();
    shared.setItem(legacyKey, raw);
    expect(() => loadCollectionIntents(shared)).toThrow(COLLECTION_STORAGE_ERROR);
    expect(() => storeCollectionIntent(shared, intent)).toThrow(COLLECTION_STORAGE_ERROR);
    expect(shared.getItem(legacyKey)).toBe(raw);
  });

  it('rejects a canonical storage key whose embedded scope does not match its value', () => {
    const shared = storage();
    shared.setItem(collectionStorageKey(intent), JSON.stringify({ ...intent, request_id: 'different' }));
    expect(() => loadCollectionIntents(shared)).toThrow(COLLECTION_STORAGE_ERROR);
  });

  it('recognizes only collection storage notifications and safe bounded identifiers', () => {
    expect(isCollectionStorageKey(null)).toBe(true);
    expect(isCollectionStorageKey(legacyKey)).toBe(true);
    expect(isCollectionStorageKey(collectionStorageKey(intent))).toBe(true);
    expect(isCollectionStorageKey('unrelated')).toBe(false);
    for (const value of ['', ' padded ', '\n', 'x'.repeat(129), 1, null]) expect(validCollectionId(value)).toBe(false);
    expect(validCollectionId('scope-safe')).toBe(true);
  });

  it('recognizes only the documented pre-admission disabled-search response as definite rejection', () => {
    expect(collectionDisabledBeforeAdmission(Object.assign(new Error('Saved search is disabled'), { status: 409 }))).toBe(true);
    for (const error of [
      new Error('Request timed out'),
      Object.assign(new Error('Saved search is disabled'), { status: 500 }),
      Object.assign(new Error('Saved search belongs to another profile'), { status: 409 }),
      { message: 'Saved search is disabled', status: 409 },
    ]) expect(collectionDisabledBeforeAdmission(error)).toBe(false);
  });

  it('withholds active backoff and permits elapsed or absent source cooldowns', () => {
    const now = Date.parse('2026-12-08T00:00:00Z');
    expect(sourceCollectionBackedOff({ backoff_until: '2026-12-08T00:00:01Z' }, now)).toBe(true);
    expect(sourceCollectionBackedOff({ backoff_until: '2026-12-08T00:00:00Z' }, now)).toBe(false);
    expect(sourceCollectionBackedOff({ backoff_until: '2026-12-07T23:59:59Z' }, now)).toBe(false);
    expect(sourceCollectionBackedOff({}, now)).toBe(false);
  });

  it('bounds readback pacing and releases its timer on cancellation', async () => {
    vi.useFakeTimers();
    const controller = new AbortController();
    const waiting = waitForCollectionReadback(controller.signal);
    const result = waiting.catch(error => error);
    const reason = new Error('Synthetic profile changed');
    controller.abort(reason);
    expect(await result).toBe(reason);
    expect(vi.getTimerCount()).toBe(0);
    expect(() => waitForCollectionReadback(controller.signal)).toThrow(reason);
  });
});

describe('accepted collection scope identifiers', () => {
  it.each([
    ['65 supplementary search characters', { search_profile_id: '\u{1f680}'.repeat(65) }],
    ['128 supplementary search characters', { search_profile_id: '\u{1f680}'.repeat(128) }],
    ['65 supplementary owner characters', { profile_id: '\u{1f680}'.repeat(65) }],
    ['128 supplementary owner characters', { profile_id: '\u{1f680}'.repeat(128) }],
    ['legacy owner DEL', { profile_id: 'profile-\u007f-owner' }],
    ['unmodified surrounding scope whitespace', { profile_id: ' owner ', search_profile_id: ' search ' }],
  ])('preserves %s through admission, storage, identity readback and legacy recovery', (_name, scope) => {
    const exact = { ...intent, ...scope };
    const shared = storage();
    expect(storeCollectionIntent(shared, exact)).toBe(true);
    expect(loadCollectionIntents(shared)).toEqual([exact]);
    expect(shared.getItem(collectionStorageKey(exact))).toBe(JSON.stringify(exact));
    const receipt = { ...operation, entity_id: exact.profile_id,
      params: { ...operation.params, search_profile_id: exact.search_profile_id } };
    expect(collectionOperationMatches(exact, receipt)).toBe(true);
    expect(collectionOperationMatches(exact, { ...receipt, entity_id: exact.profile_id + 'x' })).toBe(false);
    expect(collectionOperationMatches(exact, { ...receipt,
      params: { ...receipt.params, search_profile_id: exact.search_profile_id + 'x' } })).toBe(false);
    const legacy = storage();
    legacy.setItem(legacyKey, JSON.stringify(exact));
    expect(loadCollectionIntents(legacy)).toEqual([exact]);
    expect(removeCollectionIntent(legacy, exact)).toBe(true);
    expect(legacy.getItem(legacyKey)).toBe(JSON.stringify(exact));
    expect(loadCollectionIntents(legacy)).toEqual([]);
  });

  it.each([
    { profile_id: '\u{1f680}'.repeat(129) }, { search_profile_id: '\u{1f680}'.repeat(129) },
    { profile_id: ' \t ' }, { search_profile_id: ' \t ' },
    { profile_id: 'owner\ud800' }, { search_profile_id: 'search\ud800' },
    { profile_id: 'owner\u001f' }, { search_profile_id: 'search\u001f' },
    { profile_id: 1 }, { search_profile_id: null }, { search_profile_id: 'search\u007f' },
  ])('rejects scope outside the accepted history contract: %j', scope => {
    const exact = { ...intent, ...scope } as CollectionIntent;
    const shared = storage();
    expect(() => storeCollectionIntent(shared, exact)).toThrow(COLLECTION_STORAGE_ERROR);
    expect(shared.length).toBe(0);
    shared.setItem(legacyKey, JSON.stringify(exact));
    expect(() => loadCollectionIntents(shared)).toThrow(COLLECTION_STORAGE_ERROR);
    expect(shared.getItem(legacyKey)).toBe(JSON.stringify(exact));
  });

  it('does not broaden request, source or operation identifier guards', () => {
    for (const field of ['request_id', 'source_id', 'operation_id'] as const) {
      for (const value of ['\u{1f680}'.repeat(65), 'with\u007fcontrol', ' padded ']) {
        const exact = { ...intent, [field]: value };
        expect(() => storeCollectionIntent(storage(), exact)).toThrow(COLLECTION_STORAGE_ERROR);
      }
    }
  });
});
