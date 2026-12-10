// @vitest-environment jsdom
import React, {act, type ReactElement, type ReactNode} from 'react';
import type {Root} from 'react-dom/client';
import {fireEvent, getByRole, getByLabelText, queryByRole} from '@testing-library/dom';
import {afterEach, beforeAll, beforeEach, describe, expect, it, vi} from 'vitest';
import {webcrypto} from 'node:crypto';
import {TextEncoder} from 'node:util';

// Capture only the entrypoint. Both production answer lookup callers and their
// real panels remain mounted; all transport is an isolated synthetic fixture.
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
    [`/profiles/${profileId}/application-answer-confidence-thresholds`]: {policy:{minimum_saved_answer_confidence:80,minimum_question_match_confidence:0.75}},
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
const answerPanel = () => getByRole(container, 'region', {name: 'Saved answer matches'});
const storyPanel = () => getByRole(container, 'region', {name: 'Application story references'});
const card = (index: number) => getByRole(getByRole(container, 'region', {name: 'Application pipeline'}),
  'button', {name: `${applications[index].company} ${applications[index].title}`});

const question='Describe your Linux administration experience.';
const answer={answer_id:'saved-a',question,text:'Reviewed synthetic Linux experience.',source:'Synthetic approved profile',
  confidence:96,verified:true,user_approved:true,method:'EXACT_NORMALIZATION',score:1,explanation:'Exact saved question.'};
const story={story_id:'story-a',revision:2,current_revision:2,is_current:true,title:'Synthetic service recovery',
  text:'Source text remains separate.',allowed_use:'APPLICATION_ANSWER',review_status:'APPROVED',
  fact_provenance:[{fact_id:'fact-a',fingerprint:'a'.repeat(64)}]};
const matchResponse={profile_id:profileId,application_id:applications[0].id,question,candidates:[answer],story_references:[story]};

async function openQuestion(){
  localStorage.setItem('mjobs-profile',profileId);
  await act(async()=>root.render(entrypoint.element!.props.children));
  await click(getByRole(getByRole(container,'navigation',{name:'Main navigation'}),'button',{name:/^Applications/}));
  await click(card(0));
  await click(getByRole(container,'button',{name:'Add question'}));
  await act(async()=>fireEvent.change(getByLabelText(container,'Employer question'),{target:{value:question}}));
}

describe('mounted answer and story lookup retry behavior',()=>{
  it.each([400,401,403,404,409,422])('does not offer retry for HTTP %i in either caller',async status=>{
    const lookups:RequestInit[]=[];
    activeFetch=vi.fn<typeof fetch>(async(input,init)=>{
      if(pathname(input).endsWith('/answers/match')){
        lookups.push(init||{});
        return Response.json({detail:'private diagnostic',candidate:{text:'private answer'}},{status});
      }
      return fixtureResponse(input);
    });
    await openQuestion();
    await click(getByRole(answerPanel(),'button',{name:'Find saved answer matches'}));
    expect(queryByRole(answerPanel(),'button',{name:'Retry saved answer matches'})).toBeNull();
    expect(getByRole(answerPanel(),'alert').textContent).not.toContain('private');
    if(status===409)expect(getByRole(answerPanel(),'alert').textContent).toContain('Reload the application');
    await click(getByRole(storyPanel(),'button',{name:'Load approved story references'}));
    expect(queryByRole(storyPanel(),'button',{name:'Retry loading approved story references'})).toBeNull();
    expect(getByRole(storyPanel(),'alert').textContent).not.toContain('private');
    expect(lookups).toHaveLength(2);
    expect(lookups.every(init=>init.method==='POST'&&init.body===JSON.stringify({question}))).toBe(true);
  });

  it.each(['503','network','deadline'])('offers deliberate recovery for %s in both callers without selecting or writing',async mode=>{
    const requests:{method:string;path:string}[]=[];
    let recovered=false;
    activeFetch=vi.fn<typeof fetch>(async(input,init)=>{
      const path=pathname(input);requests.push({method:init?.method||'GET',path});
      if(path.endsWith('/answers/match')){
        if(recovered)return Response.json(matchResponse);
        if(mode==='network')throw new TypeError('private transport detail');
        if(mode==='deadline')return new Promise<Response>(()=>undefined);
        return new Response('private non-JSON error',{status:503});
      }
      return fixtureResponse(input);
    });
    await openQuestion();
    await click(getByRole(answerPanel(),'button',{name:'Find saved answer matches'}));
    if(mode==='deadline')await act(async()=>vi.advanceTimersByTimeAsync(30_000));
    expect(getByRole(answerPanel(),'button',{name:'Retry saved answer matches'})).toBeTruthy();
    await click(getByRole(storyPanel(),'button',{name:'Load approved story references'}));
    if(mode==='deadline')await act(async()=>vi.advanceTimersByTimeAsync(30_000));
    expect(getByRole(storyPanel(),'button',{name:'Retry loading approved story references'})).toBeTruthy();
    expect(requests.filter(row=>row.path.endsWith('/answers/match'))).toHaveLength(2);
    recovered=true;
    await click(getByRole(answerPanel(),'button',{name:'Retry saved answer matches'}));
    await click(getByRole(storyPanel(),'button',{name:'Retry loading approved story references'}));
    expect(answerPanel().textContent).toContain(answer.text);
    expect(storyPanel().textContent).toContain(story.title);
    expect(queryByRole(answerPanel(),'button',{name:'Retry saved answer matches'})).toBeNull();
    expect(queryByRole(storyPanel(),'button',{name:'Retry loading approved story references'})).toBeNull();
    expect(requests.filter(row=>row.path.endsWith('/answers/match'))).toHaveLength(4);
    expect(requests.filter(row=>row.method!=='GET').every(row=>row.path.endsWith('/answers/match')&&row.method==='POST')).toBe(true);
    expect((getByRole(container,'button',{name:'Save reviewed answers and export TXT'}) as HTMLButtonElement).disabled).toBe(true);
    expect(storyPanel().textContent).not.toContain('Selected story citation');
  });

  it('does not offer retry after a malformed successful response in either caller',async()=>{
    let lookups=0;
    activeFetch=vi.fn<typeof fetch>(async(input)=>{
      if(pathname(input).endsWith('/answers/match')){lookups++;return Response.json({...matchResponse,story_references:undefined});}
      return fixtureResponse(input);
    });
    await openQuestion();
    await click(getByRole(answerPanel(),'button',{name:'Find saved answer matches'}));
    expect(queryByRole(answerPanel(),'button',{name:'Retry saved answer matches'})).toBeNull();
    await click(getByRole(storyPanel(),'button',{name:'Load approved story references'}));
    expect(queryByRole(storyPanel(),'button',{name:'Retry loading approved story references'})).toBeNull();
    expect(getByRole(storyPanel(),'alert').textContent).toContain('incomplete or ineligible provenance');
    expect(lookups).toBe(2);
  });
});
