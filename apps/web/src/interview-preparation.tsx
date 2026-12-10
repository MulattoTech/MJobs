import { withRequestDeadline } from './api';
import React, {useEffect, useRef, useState} from 'react';

export type InterviewPrepSource = string;

export type InterviewPrepQuestion = {
  id: string;
  prompt: string;
  source_refs: InterviewPrepSource[];
};

export type InterviewPrepTalkingPoint = {
  text: string;
  source_refs: InterviewPrepSource[];
};

export type InterviewPrepStarPrompt = {
  question: string;
  situation_prompt: string;
  task_prompt: string;
  action_prompt: string;
  result_prompt: string;
  source_refs: InterviewPrepSource[];
};

export type InterviewPrepPack = {
  schema_version: 1;
  pack_id: string;
  pack_version: number;
  profile_id: string;
  profile_version: string;
  job_id: string;
  job_fingerprint: string;
  created_at: string;
  questions: InterviewPrepQuestion[];
  talking_points: InterviewPrepTalkingPoint[];
  star_prompts: InterviewPrepStarPrompt[];
  missing_evidence: Array<{topic: string; reason: string}>;
  selected_story_revision_ids: string[];
  export_text: string;
};

/** Story revisions the caller has already verified for this profile and job use. */
export type InterviewPrepStoryOption = {
  revision_id: string;
  title: string;
  revision: number;
  source_refs: InterviewPrepSource[];
};

export type InterviewPreparationProps = {
  profileId: string;
  jobId: string;
  jobTitle?: string;
  companyName?: string;
  availableStories?: readonly InterviewPrepStoryOption[];
  /** Optional preloaded values for a containing view or deterministic rendering. */
  packs?: readonly InterviewPrepPack[];
  fetcher?: typeof fetch;
};

type PackCollection = {schema_version: 1; profile_id: string; job_id: string; packs: InterviewPrepPack[]};
type JsonFetcher = (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>;

function collectionPath(profileId: string, jobId: string) {
  return `/profiles/${encodeURIComponent(profileId)}/jobs/${encodeURIComponent(jobId)}/interview-prep-packs`;
}

async function requestJson<T>(url: string, init: RequestInit, fetcher: JsonFetcher): Promise<T> {
  return withRequestDeadline(async fetcher => {
    const response = await fetcher(url, {
      ...init,
      headers: {'Content-Type': 'application/json', ...init.headers},
    });
    const data = await response.json();
    if (!response.ok) {
      throw new Error(typeof data.detail === 'string' ? data.detail : `Interview prep request rejected (${response.status}).`);
    }
    return data as T;
  }, fetcher, { signal: init.signal });
}

function validId(value: unknown): value is string {
  return typeof value === 'string' && Array.from(value).length <= 128 && value.trim().length > 0;
}

function textList(value: unknown) {
  return Array.isArray(value) && value.every(item => typeof item === 'string');
}

function validRows(rows: unknown, fields: string[], withRefs = true) {
  return Array.isArray(rows) && rows.every(row => row && fields.every(field => typeof row[field] === 'string')
    && (!withRefs || textList(row.source_refs)));
}

function checkedPack(pack: InterviewPrepPack, profileId: string, jobId: string, packId?: string) {
  if (pack?.schema_version !== 1 || !validId(pack.pack_id) || !validId(pack.profile_id) || !validId(pack.job_id)) {
    throw new Error('Invalid interview prep pack identity.');
  }
  if (pack.profile_id !== profileId || pack.job_id !== jobId || (packId !== undefined && pack.pack_id !== packId)) {
    throw new Error('Interview prep pack scope or ID did not match the request.');
  }
  if (!Number.isSafeInteger(pack.pack_version) || pack.pack_version < 1) {
    throw new Error('Interview prep pack has an invalid version.');
  }
  if (!validId(pack.profile_version) || !validId(pack.job_fingerprint) || typeof pack.created_at !== 'string'
      || typeof pack.export_text !== 'string' || !textList(pack.selected_story_revision_ids)
      || !validRows(pack.questions, ['id', 'prompt']) || !validRows(pack.talking_points, ['text'])
      || !validRows(pack.star_prompts, ['question', 'situation_prompt', 'task_prompt', 'action_prompt', 'result_prompt'])
      || !validRows(pack.missing_evidence, ['topic', 'reason'], false)) {
    throw new Error('Invalid interview prep pack response.');
  }
  return pack;
}

// History may arrive in either order. Keep the original ordering of the version buttons.
export function selectLatestInterviewPrepPack(
  history: readonly InterviewPrepPack[], profileId = history?.[0]?.profile_id, jobId = history?.[0]?.job_id,
): InterviewPrepPack | null {
  if (!Array.isArray(history)) throw new Error('Invalid interview prep history.');
  const ids = new Set<string>();
  const versions = new Set<number>();
  let latest: InterviewPrepPack | null = null;
  for (const pack of history) {
    checkedPack(pack, profileId, jobId);
    if (versions.has(pack.pack_version)) throw new Error('Interview prep history contained duplicate versions.');
    if (ids.has(pack.pack_id)) throw new Error('Interview prep history contained duplicate pack IDs.');
    versions.add(pack.pack_version);
    ids.add(pack.pack_id);
    if (!latest || pack.pack_version > latest.pack_version) latest = pack;
  }
  return latest;
}

function snapshot(pack: InterviewPrepPack) {
  // Compare immutable JSON content independently of object key order.
  return JSON.stringify(pack, (_, value: unknown) =>
    value && typeof value === 'object' && !Array.isArray(value)
      ? Object.fromEntries(Object.entries(value).sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0))
      : value);
}

function confirmReadback(expected: InterviewPrepPack, actual?: InterviewPrepPack) {
  if (!actual || actual.pack_version !== expected.pack_version || snapshot(actual) !== snapshot(expected)) {
    throw new Error('Interview prep pack version or content did not match the saved readback.');
  }
  return actual;
}

async function loadHistory(profileId: string, jobId: string, fetcher: JsonFetcher) {
  const result = await requestJson<PackCollection>(collectionPath(profileId, jobId), {}, fetcher);
  if (result?.schema_version !== 1) throw new Error('Invalid interview prep history response.');
  if (result.profile_id !== profileId || result.job_id !== jobId) {
    throw new Error('Interview prep history scope did not match the selected profile and job.');
  }
  return {history: result.packs, latest: selectLatestInterviewPrepPack(result.packs, profileId, jobId)};
}

export async function loadInterviewPrepPacks(
  profileId: string,
  jobId: string,
  fetcher: JsonFetcher = fetch,
): Promise<InterviewPrepPack[]> {
  return (await loadHistory(profileId, jobId, fetcher)).history;
}

export async function loadInterviewPrepPack(
  profileId: string,
  jobId: string,
  packId: string,
  fetcher: JsonFetcher = fetch,
): Promise<InterviewPrepPack> {
  const pack = await requestJson<InterviewPrepPack>(`${collectionPath(profileId, jobId)}/${encodeURIComponent(packId)}`, {}, fetcher);
  return checkedPack(pack, profileId, jobId, packId);
}

export async function createInterviewPrepPack(
  profileId: string,
  jobId: string,
  selectedStoryRevisionIds: readonly string[],
  fetcher: JsonFetcher = fetch,
): Promise<InterviewPrepPack> {
  const pack = await requestJson<InterviewPrepPack>(collectionPath(profileId, jobId), {
    method: 'POST',
    body: JSON.stringify({selected_story_revision_ids: [...new Set(selectedStoryRevisionIds)]}),
  }, fetcher);
  return checkedPack(pack, profileId, jobId);
}

export function interviewPrepExportFilename(pack: InterviewPrepPack): string {
  return `interview-preparation-v${pack.pack_version}.txt`;
}

export function downloadInterviewPrepExport(pack: InterviewPrepPack): void {
  const blob = new Blob([pack.export_text], {type: 'text/plain;charset=utf-8'});
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = interviewPrepExportFilename(pack);
  link.click();
  URL.revokeObjectURL(url);
}

function SourceRefs({refs}: {refs: readonly string[]}) {
  return <p><strong>Sources:</strong> {refs.length ? refs.join(' · ') : 'No source references supplied.'}</p>;
}

function shortDate(value: string) {
  const date = new Date(value);
  return Number.isNaN(date.valueOf()) ? value : date.toLocaleString();
}

export function InterviewPreparation(props: InterviewPreparationProps) {
  return <ScopedInterviewPreparation key={JSON.stringify([props.profileId, props.jobId])} {...props} />;
}

function ScopedInterviewPreparation({profileId, jobId, jobTitle, companyName, availableStories = [], packs: initialPacks, fetcher = fetch}: InterviewPreparationProps) {
  const [initial] = useState(() => {
    const history = initialPacks === undefined ? [] : initialPacks;
    try {
      return {latest: selectLatestInterviewPrepPack(history, profileId, jobId), history, error: ''};
    } catch {
      return {latest: null, history: [], error: 'Invalid saved interview prep history.'};
    }
  });
  const [packs, setPacks] = useState<readonly InterviewPrepPack[]>(initial.history);
  const [activePack, setActivePack] = useState<InterviewPrepPack | null>(initial.latest);
  const [selectedStoryIds, setSelectedStoryIds] = useState<string[]>([]);
  const [loading, setLoading] = useState(!initialPacks);
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState(initial.error);
  const scope = useRef<AbortController | null>(null);
  const action = useRef<AbortController | null>(null);

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();
    scope.current = controller;
    setCreating(false);
    setSelectedStoryIds([]);
    setActivePack(null);
    setPacks([]);
    setLoading(true);
    setError('');
    void withRequestDeadline(async request => {
      const {history, latest} = await loadHistory(profileId, jobId, request);
      const exact = latest ? confirmReadback(latest,
        await loadInterviewPrepPack(profileId, jobId, latest.pack_id, request)) : null;
      return { history, exact };
    }, fetcher, { signal: controller.signal }).then(({ history, exact }) => {
      if (cancelled) return;
      setPacks(history); setActivePack(exact);
    }).catch(failure => {
      if (!cancelled) setError(failure instanceof Error ? failure.message : String(failure));
    }).finally(() => {
      if (!cancelled) setLoading(false);
    });
    return () => { cancelled = true; controller.abort(); action.current?.abort(); action.current = null; };
  }, [profileId, jobId, fetcher]);

  async function openVersion(expected: InterviewPrepPack) {
    if (scope.current?.signal.aborted || creating) return;
    action.current?.abort();
    const controller = new AbortController(); action.current = controller;
    setError('');
    try {
      const pack = await withRequestDeadline(request => loadInterviewPrepPack(profileId, jobId, expected.pack_id, request),
        fetcher, { signal: controller.signal });
      if (!controller.signal.aborted && action.current === controller) setActivePack(confirmReadback(expected, pack));
    } catch (failure) {
      if (!controller.signal.aborted && action.current === controller) setError(failure instanceof Error ? failure.message : String(failure));
    }
  }

  async function createPack() {
    if (scope.current?.signal.aborted || creating) return;
    action.current?.abort();
    const controller = new AbortController(); action.current = controller;
    setCreating(true);
    setError('');
    try {
      const { saved, history } = await withRequestDeadline(async request => {
        const created = await createInterviewPrepPack(profileId, jobId, selectedStoryIds, request);
        // Confirm the immutable row through its exact-readback route before showing it as saved.
        const saved = confirmReadback(created, await loadInterviewPrepPack(profileId, jobId, created.pack_id, request));
        const history = await loadInterviewPrepPacks(profileId, jobId, request);
        confirmReadback(saved, history.find(row => row.pack_id === saved.pack_id));
        return { saved, history };
      }, fetcher, { signal: controller.signal });
      if (controller.signal.aborted || action.current !== controller) return;
      setActivePack(saved);
      setPacks(history);
      setSelectedStoryIds([]);
    } catch (failure) {
      if (!controller.signal.aborted && action.current === controller) setError(failure instanceof Error ? failure.message : String(failure));
    } finally {
      if (!controller.signal.aborted && action.current === controller) setCreating(false);
    }
  }

  function toggleStory(revisionId: string, checked: boolean) {
    setSelectedStoryIds(current => checked
      ? [...new Set([...current, revisionId])]
      : current.filter(id => id !== revisionId));
  }

  return <section aria-label="Interview preparation">
    <h2>Interview preparation</h2>
    <p>Review a saved prep pack grounded in approved career evidence. Prompts help you prepare; they do not write answers for you.</p>
    <section aria-label="Selected interview target">
      <h3>Selected job</h3>
      <p><strong>{jobTitle || 'Selected job'}</strong>{companyName ? ` · ${companyName}` : ''}</p>
      <p>Job ID: {jobId}</p>
    </section>

    <section aria-label="Create an interview prep pack">
      <h3>Create a version</h3>
      <p>No stories are selected automatically. Choose current approved story revisions to include; the pack will keep their source references.</p>
      {availableStories.length
        ? <fieldset disabled={creating || loading}>
          <legend>Approved story revisions</legend>
          {availableStories.map(story => <label key={story.revision_id}>
            <input type="checkbox" checked={selectedStoryIds.includes(story.revision_id)}
              onChange={event => toggleStory(story.revision_id, event.target.checked)} />
            {story.title} · revision {story.revision}
            <SourceRefs refs={story.source_refs} />
          </label>)}
        </fieldset>
        : <p>No approved interview-preparation story revisions are available. You can still create a pack from verified career facts.</p>}
      <button type="button" disabled={creating || loading} onClick={() => void createPack()}>
        {creating ? 'Saving prep pack…' : 'Create interview prep pack'}
      </button>
    </section>

    <section aria-label="Saved interview prep versions">
      <h3>Saved versions</h3>
      {loading && <p role="status">Loading saved prep packs…</p>}
      {!loading && !error && packs.length === 0 && <p>No interview prep packs have been saved for this job.</p>}
      {packs.length > 0 && <ul>{packs.map(pack => <li key={pack.pack_id}>
        <button type="button" aria-pressed={activePack?.pack_id === pack.pack_id}
          onClick={() => void openVersion(pack)}>
          Version {pack.pack_version} · {shortDate(pack.created_at)}
        </button>
      </li>)}</ul>}
    </section>

    {error && <p role="alert">Could not load or save the interview prep pack: {error}</p>}
    {activePack && <article aria-label={`Interview prep pack version ${activePack.pack_version}`}>
      <h3>Interview prep pack · Version {activePack.pack_version}</h3>
      <dl>
        <dt>Pack ID</dt><dd>{activePack.pack_id}</dd>
        <dt>Profile version</dt><dd>{activePack.profile_version}</dd>
        <dt>Job</dt><dd>{activePack.job_id} · fingerprint {activePack.job_fingerprint}</dd>
        <dt>Saved</dt><dd>{shortDate(activePack.created_at)}</dd>
      </dl>
      <section aria-label="Likely interview questions">
        <h4>Likely questions</h4>
        {activePack.questions.length
          ? <ol>{activePack.questions.map(question => <li key={question.id}>
            <p>{question.prompt}</p><SourceRefs refs={question.source_refs} />
          </li>)}</ol>
          : <p>No likely questions were produced from the current evidence.</p>}
      </section>
      <section aria-label="Fact-linked talking points">
        <h4>Fact-linked talking points</h4>
        {activePack.talking_points.length
          ? <ul>{activePack.talking_points.map((point, index) => <li key={`${index}-${point.text}`}>
            <p>{point.text}</p><SourceRefs refs={point.source_refs} />
          </li>)}</ul>
          : <p>No supported talking points are available.</p>}
      </section>
      <section aria-label="STAR prompts">
        <h4>STAR prompts</h4>
        {activePack.star_prompts.length
          ? <ol>{activePack.star_prompts.map((prompt, index) => <li key={`${index}-${prompt.question}`}>
            <p><strong>{prompt.question}</strong></p>
            <dl>
              <dt>Situation</dt><dd>{prompt.situation_prompt}</dd>
              <dt>Task</dt><dd>{prompt.task_prompt}</dd>
              <dt>Action</dt><dd>{prompt.action_prompt}</dd>
              <dt>Result</dt><dd>{prompt.result_prompt}</dd>
            </dl>
            <SourceRefs refs={prompt.source_refs} />
          </li>)}</ol>
          : <p>No story-based STAR prompts are available.</p>}
      </section>
      <section aria-label="Missing evidence">
        <h4>Missing evidence</h4>
        {activePack.missing_evidence.length
          ? <ul>{activePack.missing_evidence.map((item, index) => <li key={`${index}-${item.topic}`}>
            <strong>{item.topic}:</strong> {item.reason}
          </li>)}</ul>
          : <p>No missing evidence was reported for this pack.</p>}
      </section>
      <section aria-label="Deterministic export preview">
        <h4>Deterministic export preview</h4>
        <p>The export is the saved structured pack text. It contains no generated answers.</p>
        <pre>{activePack.export_text}</pre>
        <button type="button" onClick={() => downloadInterviewPrepExport(activePack)}>Download deterministic export</button>
      </section>
    </article>}
  </section>;
}
