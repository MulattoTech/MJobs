export type CollectionIntent = {
  profile_id: string;
  search_profile_id: string;
  source_id: string;
  source_name: string;
  request_id: string;
  operation_id: string | null;
  phase: 'SUBMITTING' | 'UNCERTAIN' | 'TRACKING';
};

export type CollectionIntentStorage = Pick<Storage,
  'length' | 'key' | 'getItem' | 'setItem' | 'removeItem'>;

export type CollectionOperation = {
  id: string;
  kind: string;
  entity_id: string;
  state: string;
  params?: Record<string, unknown>;
};

const LEGACY_KEY = 'mjobs-jobs-collection-intent';
const PREFIX = LEGACY_KEY + ':';
const RESOLVED_PREFIX = PREFIX + 'resolved-legacy:';
export const COLLECTION_STORAGE_ERROR =
  'Saved collection status is unavailable. Restore access to browser storage before collecting.';
export const COLLECTION_SCOPE_ERROR =
  'The operation readback did not match the original collection. Reconcile its original request before collecting again.';

export function collectionStorageKey(intent: CollectionIntent): string {
  return PREFIX + encodeURIComponent(JSON.stringify([
    intent.profile_id, intent.search_profile_id, intent.source_id, intent.request_id,
  ]));
}

function resolvedKey(intent: CollectionIntent): string {
  return RESOLVED_PREFIX + collectionStorageKey(intent).slice(PREFIX.length);
}

export function isCollectionStorageKey(key: string | null): boolean {
  return key === null || key === LEGACY_KEY || key.startsWith(PREFIX);
}

export function validCollectionId(value: unknown): value is string {
  return typeof value === 'string' && value.length > 0 && value.length <= 128
    && value.trim() === value && !/[\u0000-\u001f\u007f]/.test(value);
}

// Match accepted history scope identities: 128 Unicode code points without rewriting them.
// Existing owner profiles retain DEL compatibility; saved-search identifiers stay stricter.
function validCollectionProfileId(value: unknown): value is string {
  return typeof value === 'string' && value.length <= 256
    && /[^\p{White_Space}]/u.test(value) && !/[\u0000-\u001f\ud800-\udfff]/u.test(value)
    && Array.from(value).length <= 128;
}

function validCollectionSearchId(value: unknown): value is string {
  return typeof value === 'string' && value.length <= 256
    && /[^\p{White_Space}]/u.test(value) && !/[\u0000-\u001f\u007f\ud800-\udfff]/u.test(value)
    && Array.from(value).length <= 128;
}

function parseIntent(raw: string | null): CollectionIntent | null {
  if (raw === null) return null;
  let value: CollectionIntent;
  try { value = JSON.parse(raw) as CollectionIntent; }
  catch { throw new Error(COLLECTION_STORAGE_ERROR); }
  if (!value || typeof value !== 'object'
    || !validCollectionProfileId(value.profile_id) || !validCollectionSearchId(value.search_profile_id)
    || ![value.source_id, value.request_id].every(validCollectionId)
    || typeof value.source_name !== 'string' || value.source_name.length > 500
    || !(value.operation_id === null || validCollectionId(value.operation_id))
    || !['SUBMITTING', 'UNCERTAIN', 'TRACKING'].includes(value.phase)
    || (value.phase === 'TRACKING' && value.operation_id === null)) {
    throw new Error(COLLECTION_STORAGE_ERROR);
  }
  return {
    profile_id: value.profile_id, search_profile_id: value.search_profile_id,
    source_id: value.source_id, source_name: value.source_name,
    request_id: value.request_id, operation_id: value.operation_id, phase: value.phase,
  };
}

export function sameCollectionRequest(left: CollectionIntent, right: CollectionIntent): boolean {
  return left.profile_id === right.profile_id && left.search_profile_id === right.search_profile_id
    && left.source_id === right.source_id && left.request_id === right.request_id;
}

function sameRevision(left: CollectionIntent | null, right: CollectionIntent): boolean {
  return !!left && sameCollectionRequest(left, right)
    && left.operation_id === right.operation_id && left.phase === right.phase;
}

function currentIntent(storage: CollectionIntentStorage, owner: CollectionIntent): CollectionIntent | null {
  if (storage.getItem(resolvedKey(owner)) === '1') return null;
  const current = parseIntent(storage.getItem(collectionStorageKey(owner)));
  if (current) {
    if (!sameCollectionRequest(current, owner)) throw new Error(COLLECTION_STORAGE_ERROR);
    return current;
  }
  const legacy = parseIntent(storage.getItem(LEGACY_KEY));
  // A paused fallback reader may resume after another tab promotes or resolves it.
  const promoted = parseIntent(storage.getItem(collectionStorageKey(owner)));
  if (storage.getItem(resolvedKey(owner)) === '1') return null;
  if (promoted) {
    if (!sameCollectionRequest(promoted, owner)) throw new Error(COLLECTION_STORAGE_ERROR);
    return promoted;
  }
  return legacy && sameCollectionRequest(legacy, owner) ? legacy : null;
}

/** Project both historical storage formats without copying or deleting any row. */
export function loadCollectionIntents(storage: CollectionIntentStorage): CollectionIntent[] {
  const keys = Array.from({ length: storage.length }, (_, index) => storage.key(index));
  const intents = new Map<string, CollectionIntent>();
  for (const key of keys) {
    if (!key?.startsWith(PREFIX) || key.startsWith(RESOLVED_PREFIX)) continue;
    const intent = parseIntent(storage.getItem(key));
    if (!intent) continue;
    if (collectionStorageKey(intent) !== key) throw new Error(COLLECTION_STORAGE_ERROR);
    if (storage.getItem(resolvedKey(intent)) !== '1') intents.set(key, intent);
  }
  const legacy = parseIntent(storage.getItem(LEGACY_KEY));
  if (legacy && !intents.has(collectionStorageKey(legacy))) {
    // A second read observes another tab's promotion or terminal tombstone.
    const latest = currentIntent(storage, legacy);
    if (latest && storage.getItem(resolvedKey(latest)) !== '1') {
      intents.set(collectionStorageKey(latest), latest);
    }
  }
  return [...intents.values()].filter(intent => storage.getItem(resolvedKey(intent)) !== '1');
}

/** Guard each update by the exact owner and prior phase/operation revision.
 * localStorage is not a cross-tab transaction; never overwrite or clear another request.
 */
export function storeCollectionIntent(
  storage: CollectionIntentStorage, intent: CollectionIntent, expected?: CollectionIntent,
): boolean {
  parseIntent(JSON.stringify(intent));
  const key = collectionStorageKey(intent);
  if (storage.getItem(resolvedKey(intent)) === '1') return false;
  if (expected) {
    if (!sameCollectionRequest(intent, expected) || !sameRevision(currentIntent(storage, expected), expected)) return false;
  } else if (loadCollectionIntents(storage).length) return false;
  const raw = JSON.stringify(intent);
  storage.setItem(key, raw);
  if (storage.getItem(resolvedKey(intent)) === '1') {
    if (storage.getItem(key) === raw) storage.removeItem(key);
    return false;
  }
  return storage.getItem(key) === raw;
}

/** Resolve only this exact revision; legacy projections need a durable terminal fence. */
export function removeCollectionIntent(storage: CollectionIntentStorage, owner: CollectionIntent): boolean {
  if (!sameRevision(currentIntent(storage, owner), owner)) return false;
  const key = collectionStorageKey(owner);
  const legacy = parseIntent(storage.getItem(LEGACY_KEY));
  if (legacy && sameCollectionRequest(legacy, owner)) {
    storage.setItem(resolvedKey(owner), '1');
    if (storage.getItem(resolvedKey(owner)) !== '1') return false;
  }
  const raw = storage.getItem(key);
  if (raw !== null) {
    if (!sameRevision(parseIntent(raw), owner)) return false;
    storage.removeItem(key);
    if (storage.getItem(key) !== null) return false;
  }
  return true;
}

export function collectionOperationMatches(intent: CollectionIntent, operation: CollectionOperation): boolean {
  return !!operation && validCollectionId(operation.id)
    && (!intent.operation_id || operation.id === intent.operation_id)
    && operation.kind === 'DISCOVER' && operation.entity_id === intent.profile_id
    && operation.params?.source_id === intent.source_id
    && operation.params?.search_profile_id === intent.search_profile_id
    && operation.params?.request_id === intent.request_id;
}

export function uniqueCollectionOperation(
  intent: CollectionIntent, operations: CollectionOperation[],
): CollectionOperation | null {
  if (!Array.isArray(operations)) throw new Error(COLLECTION_SCOPE_ERROR);
  const candidates = operations.filter(operation => operation?.params?.request_id === intent.request_id);
  if (candidates.length === 0) return null;
  if (candidates.length !== 1 || !collectionOperationMatches(intent, candidates[0])) {
    throw new Error(COLLECTION_SCOPE_ERROR);
  }
  return candidates[0];
}

/** This exact API response is issued before queueing, unlike timeouts or other errors. */
export function collectionDisabledBeforeAdmission(error: unknown): boolean {
  return error instanceof Error && 'status' in error && error.status === 409
    && error.message === 'Saved search is disabled';
}

export function sourceCollectionBackedOff(source: { backoff_until?: string | null }, now = Date.now()): boolean {
  if (!source.backoff_until) return false;
  const until = Date.parse(source.backoff_until);
  return Number.isFinite(until) && until > now;
}

export function waitForCollectionReadback(signal: AbortSignal): Promise<void> {
  signal.throwIfAborted();
  return new Promise((resolve, reject) => {
    const cancel = () => { clearTimeout(timer); signal.removeEventListener('abort', cancel); reject(signal.reason); };
    const timer = setTimeout(() => { signal.removeEventListener('abort', cancel); resolve(); }, 800);
    signal.addEventListener('abort', cancel, { once: true });
  });
}
