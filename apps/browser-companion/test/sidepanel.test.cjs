const test = require('node:test');
const assert = require('node:assert/strict');
const { webcrypto } = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const core = require('../core.js');

const script = fs.readFileSync(path.join(__dirname, '..', 'sidepanel.js'), 'utf8');

function createHarness({ fetchResponse, description = '<p>Build durable services</p><script>hidden token</script>', pageInputs = [] } = {}) {
  const elements = new Map();
  for (const id of [
    'backend-origin', 'connect-button', 'profile-select', 'capture-fields', 'match-button',
    'save-button', 'resolution-result', 'status', 'materials-summary', 'capture-button',
    'source-note', 'job-title', 'job-company', 'job-location', 'job-description', 'application-url',
    'load-contact-button', 'autofill-fields', 'fill-contact-button', 'autofill-status',
    'profile-name', 'profile-given-name', 'profile-additional-name', 'profile-family-name',
    'profile-email', 'profile-tel', 'profile-address-line1', 'profile-address-line2',
    'profile-address-level2', 'profile-address-level1', 'profile-postal-code', 'profile-country-name',
    'use-name', 'use-given-name', 'use-additional-name', 'use-family-name', 'use-email', 'use-tel',
    'use-address-line1', 'use-address-line2', 'use-address-level2', 'use-address-level1',
    'use-postal-code', 'use-country-name',
  ]) {
    elements.set(id, {
      id,
      value: id === 'backend-origin' ? 'http://127.0.0.1:8000' : '',
      checked: false,
      textContent: '',
      disabled: false,
      hidden: id === 'capture-fields',
      children: [],
      listeners: {},
      addEventListener(type, callback) { this.listeners[type] = callback; },
      append(child) { this.children.push(child); },
      replaceChildren() { this.children = []; },
    });
  }
  const calls = { fetch: [], permission: [], injection: [] };
  const sessionData = {};
  const pageJson = JSON.stringify({
    '@type': 'JobPosting',
    title: 'Systems Engineer',
    description,
    hiringOrganization: { name: 'Example Employer' },
    jobLocation: { address: { addressLocality: 'Remote' } },
  });
  const pageContext = {
    document: {
      title: 'Example job',
      querySelectorAll: selector => selector === 'input[autocomplete]'
        ? pageInputs
        : [{ textContent: pageJson }],
      querySelector: () => null,
    },
    window: { location: { href: 'https://jobs.example.test/role?job=42' }, getSelection: () => '' },
    Event: class { constructor(type, options) { this.type = type; this.bubbles = options.bubbles; } },
  };
  const context = {
    window: { MJobsCompanionCore: core },
    document: { getElementById: id => elements.get(id) },
    chrome: {
      permissions: { request: async value => { calls.permission.push(value); return true; } },
      tabs: { query: async () => [{ id: 7, url: 'https://jobs.example.test/role?job=42' }] },
      scripting: { executeScript: async value => {
        calls.injection.push(value);
        const args = JSON.stringify(value.args || []);
        return [{ result: vm.runInNewContext(`(${value.func.toString()})(...${args})`, pageContext) }];
      } },
      storage: {
        local: { get: async () => ({}), set: async () => {} },
        session: {
          get: async key => ({ [key]: sessionData[key] }),
          set: async values => Object.assign(sessionData, values),
          remove: async key => { delete sessionData[key]; },
        },
      },
    },
    fetch: async (...args) => {
      calls.fetch.push(args);
      if (fetchResponse) return fetchResponse(...args);
      return { ok: true, status: 200, json: async () => ({ profiles: [] }) };
    },
    crypto: webcrypto,
    URL,
    URLSearchParams,
    AbortSignal,
    TextEncoder,
    Uint8Array,
    Promise,
    JSON,
    Error,
    Object,
    Array,
    String,
    Set,
  };
  vm.runInNewContext(script, context);
  return { elements, calls };
}

async function activate(harness, id) {
  harness.elements.get(id).listeners.click();
  await new Promise(resolve => setImmediate(resolve));
  await new Promise(resolve => setImmediate(resolve));
}

async function waitUntil(condition) {
  for (let attempt = 0; attempt < 50; attempt += 1) {
    if (condition()) return;
    await new Promise(resolve => setImmediate(resolve));
  }
  throw new Error('Timed out waiting for the observable side-panel state.');
}

test('side panel does not scan a tab or contact MJobs until the user acts', async () => {
  const harness = createHarness();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(harness.calls.injection.length, 0);
  assert.equal(harness.calls.fetch.length, 0);
  assert.equal(harness.calls.permission.length, 0);

  await activate(harness, 'capture-button');
  assert.equal(harness.calls.injection.length, 1);
  assert.equal(harness.calls.fetch.length, 0);
});

test('explicit capture returns bounded structured fields without markup or script text', async () => {
  const harness = createHarness();
  await activate(harness, 'capture-button');
  assert.equal(harness.elements.get('job-title').value, 'Systems Engineer');
  assert.equal(harness.elements.get('job-company').value, 'Example Employer');
  assert.equal(harness.elements.get('job-location').value, 'Remote');
  assert.equal(harness.elements.get('job-description').value, 'Build durable services');
  assert.equal(harness.elements.get('capture-fields').hidden, false);
});

test('capture decodes nested HTML entities only once', async () => {
  const harness = createHarness({
    description: '<p>Literal &amp;lt;script&amp;gt; text</p>',
  });
  await activate(harness, 'capture-button');
  assert.equal(harness.elements.get('job-description').value, 'Literal &lt;script&gt; text');
});

test('profile contact fills only selected blank standard fields and never sensitive prompts', async () => {
  const makeInput = ({ type = 'text', autocomplete, value = '', label = '', name = '' }) => ({
    tagName: 'INPUT', type, value, disabled: false, readOnly: false,
    labels: label ? [{ textContent: label }] : [],
    getAttribute(attribute) { return attribute === 'autocomplete' ? autocomplete : attribute === 'name' ? name : null; },
    getClientRects() { return [{}]; },
    events: [],
    dispatchEvent(event) { this.events.push(event.type); },
  });
  const email = makeInput({ type: 'email', autocomplete: 'email', label: 'Email address' });
  const sensitiveEmail = makeInput({ type: 'email', autocomplete: 'email', label: 'Work authorization email' });
  const existingName = makeInput({ autocomplete: 'name', value: 'Already entered' });
  const sensitiveName = makeInput({ autocomplete: 'given-name', label: 'Citizenship first name' });
  const sensitiveFamilyName = makeInput({ autocomplete: 'family-name', label: 'Sexual orientation and veteran status' });
  const questionLabel = makeInput({ autocomplete: 'given-name', label: 'Are you legally eligible to work?' });
  const unsupported = makeInput({ autocomplete: 'cc-name' });
  const hidden = makeInput({ type: 'hidden', autocomplete: 'email' });
  const savedProfile = {
    id: 'profile-1',
    name: 'Example Applicant',
    email: 'applicant@example.test',
    contact: { first_name: 'Example', last_name: 'Applicant', phones: ['555-0100'] },
    answers: [{ question: 'Work authorization?', text: 'Yes' }],
    facts: [{ text: 'Private career fact' }],
  };
  const harness = createHarness({
    pageInputs: [email, sensitiveEmail, existingName, sensitiveName, sensitiveFamilyName, questionLabel, unsupported, hidden],
    fetchResponse: async url => {
      const requestUrl = String(url);
      if (requestUrl.endsWith('/profiles')) return { ok: true, status: 200, json: async () => ({ profiles: [{ id: 'profile-1', name: 'Example Applicant' }] }) };
      if (requestUrl.endsWith('/document-library')) return { ok: true, status: 200, json: async () => ({ uploaded: [], generated: [] }) };
      if (requestUrl.endsWith('/profiles/profile-1')) return { ok: true, status: 200, json: async () => savedProfile };
      throw new Error(`Unexpected request: ${requestUrl}`);
    },
  });

  await activate(harness, 'connect-button');
  harness.elements.get('profile-select').value = 'profile-1';
  harness.elements.get('profile-select').listeners.change();
  await activate(harness, 'load-contact-button');
  assert.equal(harness.elements.get('profile-email').value, 'applicant@example.test');
  assert.equal(harness.elements.get('profile-given-name').value, 'Example');
  assert.equal(harness.elements.get('use-email').checked, false);
  assert.equal(harness.calls.injection.length, 0);
  assert.equal(JSON.stringify(harness.calls.fetch).includes('Private career fact'), false);

  await activate(harness, 'fill-contact-button');
  assert.equal(harness.calls.injection.length, 0);
  harness.elements.get('use-email').checked = true;
  harness.elements.get('use-name').checked = true;
  harness.elements.get('use-given-name').checked = true;
  await activate(harness, 'fill-contact-button');

  assert.equal(harness.calls.injection.length, 1);
  assert.equal(JSON.stringify(harness.calls.injection[0].args), JSON.stringify([{
    name: 'Example Applicant', 'given-name': 'Example', email: 'applicant@example.test',
  }]));
  assert.equal(email.value, 'applicant@example.test');
  assert.deepEqual(email.events, ['input', 'change']);
  assert.equal(sensitiveEmail.value, '');
  assert.equal(existingName.value, 'Already entered');
  assert.equal(sensitiveName.value, '');
  assert.equal(sensitiveFamilyName.value, '');
  assert.equal(questionLabel.value, '');
  assert.equal(unsupported.value, '');
  assert.equal(hidden.value, '');
  assert.equal(String(harness.calls.injection[0].func).toLowerCase().includes('submit'), false);
  assert.equal(harness.calls.fetch.some(([url, options]) => /application|submit/i.test(String(url))
    || (options && options.method && options.method !== 'GET')), false);
});

test('saving a capture retries with the same request key after an uncertain response', async () => {
  const saveBodies = [];
  let failedFirstSave = false;
  const harness = createHarness({
    fetchResponse: async (url, options = {}) => {
      const path = String(url);
      if (path.endsWith('/profiles')) {
        return { ok: true, status: 200, json: async () => ({ profiles: [{ id: 'profile-1', name: 'Profile' }] }) };
      }
      if (path.endsWith('/document-library')) {
        return { ok: true, status: 200, json: async () => ({ uploaded: [], generated: [] }) };
      }
      if (path.includes('/jobs?')) {
        return { ok: true, status: 200, json: async () => ({ jobs: [] }) };
      }
      if (path.endsWith('/jobs/manual')) {
        saveBodies.push(JSON.parse(options.body));
        if (!failedFirstSave) {
          failedFirstSave = true;
          return { ok: false, status: 503, json: async () => ({}) };
        }
        return { ok: true, status: 201, json: async () => ({
          created: true,
          job: { id: 'canonical-1', title: 'Systems Engineer', company: 'Example Employer' },
        }) };
      }
      throw new Error(`Unexpected request: ${path}`);
    },
  });

  await activate(harness, 'connect-button');
  assert.equal(harness.calls.permission.length, 1);
  assert.equal(harness.calls.permission[0].origins[0], 'http://127.0.0.1/*');
  assert.equal(harness.calls.fetch[0][1].credentials, 'omit');
  harness.elements.get('profile-select').value = 'profile-1';
  harness.elements.get('profile-select').listeners.change();
  await activate(harness, 'capture-button');
  await activate(harness, 'match-button');
  await activate(harness, 'save-button');
  await waitUntil(() => saveBodies.length === 1 && !harness.elements.get('save-button').disabled);
  await activate(harness, 'save-button');
  await waitUntil(() => saveBodies.length === 2 && harness.elements.get('save-button').textContent === 'Capture saved');

  assert.equal(saveBodies.length, 2);
  assert.equal(saveBodies[0].request_id, saveBodies[1].request_id);
  assert.equal(saveBodies[1].reference_url, 'https://jobs.example.test/role?job=42');
  assert.equal(saveBodies[1].source_details.capture_method, 'BROWSER_COMPANION');
  assert.equal(harness.elements.get('save-button').textContent, 'Capture saved');
});
