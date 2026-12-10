// @vitest-environment jsdom
import React, {act, type ReactElement, type ReactNode} from 'react';
import type {Root} from 'react-dom/client';
import {fireEvent, getByRole} from '@testing-library/dom';
import {afterEach, beforeAll, beforeEach, describe, expect, it, vi} from 'vitest';
import {webcrypto} from 'node:crypto';
import {TextEncoder} from 'node:util';

// Capture only the entrypoint. The test mounts the real App and the real letter
// panel, including the root's actual showApp/setTab/readback functions.
const entrypoint = vi.hoisted(() => ({element: undefined as ReactElement<{children: ReactNode}>|undefined}));
vi.mock('react-dom/client', async original => ({
  ...await original<typeof import('react-dom/client')>(),
  createRoot: () => ({render(element: ReactElement<{children: ReactNode}>) {entrypoint.element = element;}}),
}));

const profileId = 'profile-a', profileVersion = 'c'.repeat(64);
const profile = {id: profileId, name: 'Synthetic letter profile', email: 'synthetic@example.invalid',
  version: profileVersion, facts: [], answers: [], contact: {}, preferences: {}};
const applications = [
  {id: 'a'.repeat(64), job_id: 'job-a', title: 'Role A', company: 'Employer A'},
  {id: 'b'.repeat(64), job_id: 'job-b', title: 'Role B', company: 'Employer B'},
].map(row => ({...row, profile_id: profileId, state: 'PREPARED', target: 'UNKNOWN',
  document_version: 1, profile_version: profileVersion, fact_ids: [], trace: [], confirmation: null,
  question_preflight: {result: 'PASS', is_current: true, missing: []}}));
const detailPath = (index: number) => `/profiles/${profileId}/applications/${applications[index].id}`;
function pathname(input: RequestInfo|URL) {
  return new URL(input instanceof Request ? input.url : String(input), 'http://localhost').pathname;
}
function fixtureResponse(input: RequestInfo|URL) {
  const bodies: Record<string, unknown> = {
    '/profiles': {profiles: [profile]}, '/applications': {applications},
    '/sources': {sources: []}, '/operations': {operations: []},
    '/company-sources/view': {company_sources: []}, '/company-discovery/requests': {requests: []},
    '/search-skills': {skills: []}, '/settings': {operation_mode: 'PERSONAL'},
    '/jobs': {jobs: []}, '/search-profiles': {search_profiles: []}, '/source-candidates': {candidates: []},
    '/readiness': {status: 'ready', checks: {api: true}},
    [`/profiles/${profileId}`]: profile,
    [`/profiles/${profileId}/resumes`]: {resumes: []},
    [`/profiles/${profileId}/ai-task-settings`]: {tasks: {}, fallback_capabilities: {}},
    [`/profiles/${profileId}/ai-cost-plan/evaluations`]: {runs: []},
  };
  applications.forEach((application, index) => {
    const path = detailPath(index);
    bodies[path] = application;
    bodies[`${path}/documents`] = {documents: []};
    bodies[`${path}/answers`] = {answers: []};
    bodies[`${path}/tracking`] = {status: null, history: [], notes: [], external_reports: []};
    bodies[`${path}/attempt-history`] = {profile_id: profileId, application_id: application.id, attempts: [], has_more: false};
    bodies[`${path}/email-status`] = {items: []};
    bodies[`/jobs/${application.job_id}`] = {id: application.job_id, title: application.title,
      company: application.company, cover_letter_preview_fingerprint: 'd'.repeat(64)};
  });
  const path = pathname(input);
  return Object.hasOwn(bodies, path) ? Response.json(bodies[path]) :
    Response.json({detail: 'Synthetic optional data unavailable.'}, {status: 404});
}

let container: HTMLDivElement, root: Root;
let activeFetch: typeof fetch = async () => {throw new Error('Test transport is not configured.');};
const dispatchFetch: typeof fetch = (input, init) => activeFetch(input, init);
beforeAll(async () => {
  vi.stubGlobal('fetch', dispatchFetch);
  vi.stubGlobal('matchMedia', vi.fn(() => ({matches: false, addEventListener() {}, removeEventListener() {}})));
  await import('./main');
}, 30_000);
beforeEach(async () => {
  vi.useFakeTimers();
  vi.stubGlobal('fetch', dispatchFetch);
  vi.stubGlobal('crypto', webcrypto);
  vi.stubGlobal('TextEncoder', TextEncoder);
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  vi.stubGlobal('matchMedia', vi.fn(() => ({matches: false, addEventListener() {}, removeEventListener() {}})));
  localStorage.clear();
  container = document.createElement('div'); document.body.append(container);
  const actual = await vi.importActual<typeof import('react-dom/client')>('react-dom/client');
  root = actual.createRoot(container);
});
afterEach(async () => {
  await act(async () => root.unmount());
  container.remove(); vi.clearAllTimers(); vi.useRealTimers(); vi.unstubAllGlobals(); vi.restoreAllMocks();
});
async function click(element: HTMLElement) {await act(async () => fireEvent.click(element));}
const panel = () => getByRole(container, 'region', {name: 'Review cover letter for existing application'});
const card = (index: number) => getByRole(getByRole(container, 'region', {name: 'Application pipeline'}),
  'button', {name: `${applications[index].company} ${applications[index].title}`});

describe('root application selection admission for cover-letter review', () => {
  it('rejects an old action that starts after another application request begins but before disabled props render', async () => {
    let finishB!: (response: Response) => void;
    const pendingB = new Promise<Response>(resolve => {finishB = resolve;});
    let oldAction: HTMLButtonElement|null = null, intercepted = false;
    const observation = {ran: false, oldControlEnabled: false, readsBefore: 0, readsAfter: 0};
    const requests: {method: string; path: string}[] = [];
    const readsA = () => requests.filter(row => row.method === 'GET' && row.path === detailPath(0)).length;
    activeFetch = vi.fn<typeof fetch>(async (input, init) => {
      const path = pathname(input);
      requests.push({method: init?.method || 'GET', path});
      if (path === detailPath(1) && !intercepted && oldAction) {
        intercepted = true;
        // showApp(B) has already incremented appSequence and admitted B here.
        // React has not yet committed B's requested readback or disabled props.
        const before = readsA(), enabled = !!oldAction && !oldAction.disabled;
        oldAction?.click();
        Object.assign(observation, {ran: true, oldControlEnabled: enabled, readsBefore: before, readsAfter: readsA()});
        return pendingB;
      }
      return fixtureResponse(input);
    });
    localStorage.setItem('mjobs-profile', profileId);
    await act(async () => root.render(entrypoint.element!.props.children));
    await click(getByRole(getByRole(container, 'navigation', {name: 'Main navigation'}),
      'button', {name: /^Applications/}));
    await click(card(0));
    expect(getByRole(container, 'region', {name: 'Application review'}).textContent).toContain('Role A');
    oldAction = getByRole(panel(), 'button', {name: 'Load cover letter review'}) as HTMLButtonElement;
    expect(oldAction.disabled).toBe(false);

    await click(card(1));

    expect(intercepted).toBe(true);
    expect(observation.ran).toBe(true);
    expect(observation.oldControlEnabled).toBe(true);
    // This admission assertion runs before B is resolved. A later child failure,
    // unmount or disabled-state render must not be mistaken for correct admission.
    expect(observation.readsAfter).toBe(observation.readsBefore);
    expect(oldAction.disabled).toBe(true);
    expect(requests.every(request => request.method === 'GET')).toBe(true);

    await act(async () => {finishB(fixtureResponse(detailPath(1)));});
    expect(getByRole(container, 'region', {name: 'Application review'}).textContent).toContain('Role B');
    const currentAction = getByRole(panel(), 'button', {name: 'Load cover letter review'}) as HTMLButtonElement;
    expect(currentAction.disabled).toBe(false);
    const bReadsBefore = requests.filter(request => request.path === detailPath(1)).length;
    await click(currentAction);
    expect(requests.filter(request => request.path === detailPath(1))).toHaveLength(bReadsBefore + 1);
    expect(getByRole(panel(), 'button', {name: 'Preview letter for this application'})).toBeTruthy();
    expect(requests.every(request => request.method === 'GET')).toBe(true);
  });
});
