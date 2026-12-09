import React, { useState } from 'react';
import { COLLECTION_STORAGE_ERROR } from './saved-search-collection-intents';

export type JobsCollectionSearch = {
  id: string;
  profile_id: string;
  name: string;
  enabled: boolean;
  source_ids: string[];
  view_only?: boolean;
};

export type JobsCollectionSource = {
  id: string;
  name: string;
  enabled: boolean;
  backoff_until?: string | null;
};

export type JobsCollectionOperation = {
  id: string;
  kind: string;
  entity_id: string;
  state: string;
  error: string | null;
  updated_at: string;
  attempt_count: number;
  current_step: string | null;
  next_attempt_at: string | null;
  params: Record<string, unknown>;
};

export type JobsCollectionIntent = {
  profile_id: string;
  search_profile_id: string;
  source_id: string;
  source_name: string;
  request_id: string;
  operation_id: string | null;
  phase: 'SUBMITTING' | 'UNCERTAIN' | 'TRACKING';
};

export type JobsCollectionIntentStorage = Pick<Storage, 'length' | 'key' | 'getItem' | 'setItem' | 'removeItem'>;

const LEGACY_JOBS_COLLECTION_INTENT_KEY = 'mjobs-jobs-collection-intent';
const JOBS_COLLECTION_INTENT_PREFIX = 'mjobs-jobs-collection-intent:';
const JOBS_COLLECTION_INTENT_RESOLVED_LEGACY_PREFIX = 'mjobs-jobs-collection-intent:resolved-legacy:';

export function jobsCollectionIntentStorageKey(intent: JobsCollectionIntent): string {
  const scope = JSON.stringify([intent.profile_id, intent.search_profile_id, intent.source_id, intent.request_id]);
  return JOBS_COLLECTION_INTENT_PREFIX + encodeURIComponent(scope);
}

function resolvedLegacyIntentKey(intent: JobsCollectionIntent): string {
  const scope = JSON.stringify([intent.profile_id, intent.search_profile_id, intent.source_id, intent.request_id]);
  return JOBS_COLLECTION_INTENT_RESOLVED_LEGACY_PREFIX + encodeURIComponent(scope);
}

function legacyIntentMatches(storage: JobsCollectionIntentStorage, intent: JobsCollectionIntent): boolean {
  const legacy = parseStoredJobsCollectionIntent(storage.getItem(LEGACY_JOBS_COLLECTION_INTENT_KEY));
  return !!legacy && sameJobsCollectionIntentOwner(legacy, intent);
}

function parseStoredJobsCollectionIntent(value: string | null): JobsCollectionIntent | null {
  if (!value) return null;
  try {
    const intent = JSON.parse(value) as JobsCollectionIntent;
    return intent && typeof intent.profile_id === 'string' && typeof intent.search_profile_id === 'string'
      && typeof intent.source_id === 'string' && typeof intent.request_id === 'string'
      && typeof intent.source_name === 'string'
      && ['SUBMITTING', 'UNCERTAIN', 'TRACKING'].includes(intent.phase)
      ? intent : null;
  } catch { return null; }
}

function sameJobsCollectionIntentOwner(left: JobsCollectionIntent, right: JobsCollectionIntent): boolean {
  return left.profile_id === right.profile_id && left.search_profile_id === right.search_profile_id
    && left.source_id === right.source_id && left.request_id === right.request_id;
}

/** Read modern intents and project the legacy singleton without copying it into modern storage. */
export function loadJobsCollectionIntents(storage: JobsCollectionIntentStorage): JobsCollectionIntent[] {
  const intents: JobsCollectionIntent[] = [];
  // Removing a resolved copy shifts Storage indices; snapshot keys before cleanup.
  const keys = Array.from({ length: storage.length }, (_, index) => storage.key(index));
  for (const key of keys) {
    if (!key?.startsWith(JOBS_COLLECTION_INTENT_PREFIX)
      || key.startsWith(JOBS_COLLECTION_INTENT_RESOLVED_LEGACY_PREFIX)) continue;
    const intent = parseStoredJobsCollectionIntent(storage.getItem(key));
    if (intent && storage.getItem(resolvedLegacyIntentKey(intent)) === '1') {
      storage.removeItem(key);
      continue;
    }
    if (intent && jobsCollectionIntentStorageKey(intent) === key) intents.push(intent);
  }

  const legacy = parseStoredJobsCollectionIntent(storage.getItem(LEGACY_JOBS_COLLECTION_INTENT_KEY));
  if (legacy && storage.getItem(resolvedLegacyIntentKey(legacy)) !== '1') {
    const key = jobsCollectionIntentStorageKey(legacy);
    if (!intents.some(intent => jobsCollectionIntentStorageKey(intent) === key)) {
      // Recheck after reading the fallback: another tab may have promoted it meanwhile.
      const current = parseStoredJobsCollectionIntent(storage.getItem(key));
      if (current && storage.getItem(resolvedLegacyIntentKey(current)) !== '1') {
        intents.push(current);
      } else if (!current) {
        const latest = parseStoredJobsCollectionIntent(storage.getItem(key));
        if (latest && storage.getItem(resolvedLegacyIntentKey(latest)) !== '1') intents.push(latest);
        else if (!latest && storage.getItem(resolvedLegacyIntentKey(legacy)) !== '1') intents.push(legacy);
      }
    }
  }
  return intents;
}

export function storeJobsCollectionIntent(
  storage: JobsCollectionIntentStorage,
  intent: JobsCollectionIntent,
  expected?: JobsCollectionIntent,
): boolean {
  const key = jobsCollectionIntentStorageKey(intent);
  if (storage.getItem(resolvedLegacyIntentKey(intent)) === '1') return false;
  if (expected) {
    if (!sameJobsCollectionIntentOwner(intent, expected)) return false;
    const current = parseStoredJobsCollectionIntent(storage.getItem(key));
    const revisionMatches = (value: JobsCollectionIntent | null) => !!value
      && sameJobsCollectionIntentOwner(value, expected)
      && value.operation_id === expected.operation_id && value.phase === expected.phase;
    if (current ? !revisionMatches(current) : !revisionMatches(
      legacyIntentMatches(storage, expected) ? parseStoredJobsCollectionIntent(storage.getItem(LEGACY_JOBS_COLLECTION_INTENT_KEY)) : null,
    )) return false;
  }
  storage.setItem(key, JSON.stringify(intent));
  if (storage.getItem(resolvedLegacyIntentKey(intent)) === '1') {
    storage.removeItem(key);
    return false;
  }
  return true;
}

/** Delete only the key owned by this exact profile/search/source/request tuple. */
export function removeJobsCollectionIntent(
  storage: JobsCollectionIntentStorage,
  owner: JobsCollectionIntent,
): boolean {
  const key = jobsCollectionIntentStorageKey(owner);
  const stored = parseStoredJobsCollectionIntent(storage.getItem(key));
  const legacy = !stored && legacyIntentMatches(storage, owner)
    ? parseStoredJobsCollectionIntent(storage.getItem(LEGACY_JOBS_COLLECTION_INTENT_KEY)) : null;
  const current = stored || legacy;
  if (!current || !sameJobsCollectionIntentOwner(current, owner)
    || current.operation_id !== owner.operation_id || current.phase !== owner.phase) return false;
  if (legacyIntentMatches(storage, owner)) {
    try { storage.setItem(resolvedLegacyIntentKey(owner), '1'); }
    catch { return false; } // Keep the canonical pending receipt if its durable fence cannot be written.
  }
  if (stored) storage.removeItem(key);
  return true;
}

/** The API rejects a disabled saved search before creating any operation row. */
export function resolveJobsCollectionSubmissionFailure(
  error: unknown,
  attempted: JobsCollectionIntent,
  current: JobsCollectionIntent | null,
  operationId?: string,
): { intent: JobsCollectionIntent | null; reconcile: boolean; message?: string } {
  if (!current || current.request_id !== attempted.request_id
    || current.profile_id !== attempted.profile_id
    || current.search_profile_id !== attempted.search_profile_id
    || current.source_id !== attempted.source_id) return { intent: current, reconcile: false };
  if (!operationId && error instanceof Error && 'status' in error && error.status === 409
    && error.message === 'Saved search is disabled') {
    return { intent: null, reconcile: false,
      message: 'This saved search is disabled. Re-enable it before collecting jobs.' };
  }
  return { intent: operationId
    ? { ...current, operation_id: operationId, phase: 'TRACKING' }
    : { ...current, phase: 'UNCERTAIN' }, reconcile: true };
}

export type JobsCollectionReceipt = {
  profile_id: string;
  search_profile_id: string;
  source_id: string;
  operation_id: string;
  state: string;
  error: string | null;
  attempt_count: number;
  updated_at?: string;
  current_step: string | null;
  next_attempt_at: string | null;
};

export function enabledSourcesForJobsSearch<S extends JobsCollectionSource>(
  search: JobsCollectionSearch | null,
  sources: S[],
  profileId: string,
): S[] {
  if (!search || search.view_only || !search.enabled || search.profile_id !== profileId) return [];
  return sources.filter(source => source.enabled
    && (search.source_ids.length === 0 || search.source_ids.includes(source.id)));
}

export function sourceForJobsSearch<S extends JobsCollectionSource>(
  sources: S[],
  selectedSourceId: string,
): S | undefined {
  if (sources.length === 1) return sources[0];
  return sources.find(source => source.id === selectedSourceId);
}

export function isSourceBackedOff(source: JobsCollectionSource, now = Date.now()): boolean {
  if (!source.backoff_until) return false;
  const until = Date.parse(source.backoff_until);
  return Number.isFinite(until) && until > now;
}

export function matchesJobsCollectionOperation(
  operation: JobsCollectionOperation,
  profileId: string,
  searchProfileId: string,
  sourceId: string,
): boolean {
  return operation.kind === 'DISCOVER'
    && operation.entity_id === profileId
    && operation.params.source_id === sourceId
    && operation.params.search_profile_id === searchProfileId;
}

export function matchesJobsCollectionIntentOperation(
  intent: JobsCollectionIntent,
  operation: JobsCollectionOperation,
): boolean {
  return matchesJobsCollectionOperation(operation, intent.profile_id, intent.search_profile_id, intent.source_id)
    && operation.params.request_id === intent.request_id;
}

export function collectionReceiptForSelection(
  receipt: JobsCollectionReceipt | null,
  profileId: string,
  searchProfileId: string,
  sourceId: string,
): JobsCollectionReceipt | null {
  return receipt && receipt.profile_id === profileId
    && receipt.search_profile_id === searchProfileId && receipt.source_id === sourceId ? receipt : null;
}

export function jobsCollectionStateMessage(
  state: string,
  error: string | null,
  currentStep: string | null = null,
  nextAttemptAt: string | null = null,
): string {
  if (state === 'COMPLETED') return 'Collection completed successfully.';
  if (state === 'FAILED' || state === 'DEAD_LETTERED') {
    return `Collection ${state.toLowerCase().replaceAll('_', ' ')}${error ? `: ${error}` : '.'} Review Activity for details.`;
  }
  if (state === 'CANCELLED') return `Collection cancelled${error ? `: ${error}` : '.'} Complete results are not available yet.`;
  if (state === 'RETRY_WAIT' || state === 'RETRY_SCHEDULED' || currentStep === 'RETRY_WAIT') {
    return `Collection is waiting to retry${nextAttemptAt ? ` at ${nextAttemptAt}` : ''}${error ? `: ${error}` : '.'} Source cooldown and backoff still apply.`;
  }
  return `Collection operation is ${state.toLowerCase().replaceAll('_', ' ')}. Check Activity for progress.`;
}

export function JobsManualCollection({
  profileId,
  search,
  sources,
  busy,
  receipt,
  pendingIntents,
  storageUnavailable = false,
  onReceipt,
  onReconcile,
  onManageSources,
  onCollect,
}: {
  profileId: string;
  search: JobsCollectionSearch | null;
  sources: JobsCollectionSource[];
  busy: boolean;
  receipt: JobsCollectionReceipt | null;
  pendingIntents: JobsCollectionIntent[];
  storageUnavailable?: boolean;
  onReceipt: (receipt: JobsCollectionReceipt | null) => void;
  onReconcile: (intent: JobsCollectionIntent) => Promise<void>;
  onManageSources: () => void;
  onCollect: (
    search: JobsCollectionSearch,
    source: JobsCollectionSource,
    onQueued: (operationId: string) => void,
    onReadback: (operation: JobsCollectionOperation) => void,
  ) => Promise<void>;
}) {
  const [selectedSourceId, setSelectedSourceId] = useState('');
  const [requestError, setRequestError] = useState('');
  const eligibleSources = enabledSourcesForJobsSearch(search, sources, profileId);
  const source = sourceForJobsSearch(eligibleSources, selectedSourceId);
  const backedOff = source ? isSourceBackedOff(source) : false;
  const selectedReceipt = source && search
    ? collectionReceiptForSelection(receipt, profileId, search.id, source.id) : null;
  const intentPending = pendingIntents.length > 0;

  async function collect() {
    if (!search || !source || busy || backedOff || intentPending || storageUnavailable) return;
    setRequestError('');
    onReceipt(null);
    try {
      await onCollect(search, source,
        operationId => onReceipt({profile_id: profileId, search_profile_id: search.id,
          source_id: source.id, operation_id: operationId, state: 'QUEUED', error: null,
          attempt_count: 0, current_step: null, next_attempt_at: null}),
        operation => onReceipt({
          profile_id: profileId, search_profile_id: search.id, source_id: source.id,
          operation_id: operation.id, state: operation.state, error: operation.error,
          attempt_count: operation.attempt_count, updated_at: operation.updated_at,
          current_step: operation.current_step, next_attempt_at: operation.next_attempt_at,
        }));
    } catch (error) {
      setRequestError(error instanceof Error ? error.message : String(error));
    }
  }

  const unavailableMessage = !profileId
    ? 'Select a career profile before collecting jobs.'
    : !search
      ? 'Select a saved search profile above to collect jobs for that search.'
      : search.view_only
        ? 'This saved view filters jobs already in your workspace and cannot collect a source.'
        : !search.enabled
          ? 'Resume this saved search before collecting jobs.'
          : eligibleSources.length === 0
            ? 'No enabled source is allowed by this saved search. Enable a source in Sources or update the saved search source selection.'
            : null;

  return <section className="panel" aria-label="Collect jobs for saved search">
    <div className="toolbar"><div>
      <h3>Collect jobs for this search</h3>
      <p className="muted">MJobs applies saved-search filters after collection; this does not ask the source provider to run local filters. Source admission, cooldown, and backoff still apply.</p>
    </div></div>
    {unavailableMessage && <p role="status">{unavailableMessage}</p>}
    {storageUnavailable && <p role="alert">{COLLECTION_STORAGE_ERROR}</p>}
    {eligibleSources.length > 1 && <label>Source for {search?.name}
      <select aria-label="Source for saved search" value={selectedSourceId}
        onChange={event => setSelectedSourceId(event.currentTarget.value)}>
        <option value="">Choose an enabled source</option>
        {eligibleSources.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
      </select>
    </label>}
    {backedOff && source?.backoff_until && <p role="status">This source is in backoff until {source.backoff_until}.</p>}
    {eligibleSources.length === 0 && <button type="button" onClick={onManageSources}>Manage sources</button>}
    {eligibleSources.length > 0 && <button type="button" disabled={busy || intentPending || storageUnavailable || !source || backedOff}
      onClick={() => void collect()}>
      {source ? `Collect ${source.name} for ${search?.name}` : 'Choose a source to collect'}
    </button>}
    {selectedReceipt && <p role="status" aria-label="Saved-search collection operation">
      {jobsCollectionStateMessage(selectedReceipt.state, selectedReceipt.error,
        selectedReceipt.current_step, selectedReceipt.next_attempt_at)} Operation <code>{selectedReceipt.operation_id}</code>
      {selectedReceipt.attempt_count > 0 ? ` · ${selectedReceipt.attempt_count} attempt(s)` : ''}
    </p>}
    {pendingIntents.some(intent => intent.profile_id !== profileId) && <p role="status">Another profile has an unresolved collection. Select that profile to reconcile its original request before collecting again.</p>}
    {pendingIntents.filter(intent => intent.profile_id === profileId).map(intent => <div role="status" aria-label="Unresolved saved-search collection" key={jobsCollectionIntentStorageKey(intent)}>
      <p>A collection for {intent.source_name} / {intent.search_profile_id} is unresolved. Reconcile its original request before starting another collection. Request <code>{intent.request_id}</code></p>
      <button type="button" disabled={busy} onClick={() => void onReconcile(intent)}>Reconcile collection</button>
    </div>)}
    {requestError && <p role="alert">{requestError}</p>}
  </section>;
}
