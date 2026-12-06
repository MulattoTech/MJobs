const test = require('node:test');
const assert = require('node:assert/strict');
const { webcrypto } = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const core = require('../core.js');

const script = fs.readFileSync(path.join(__dirname, '..', 'sidepanel.js'), 'utf8');

function createHarness({ fetchResponse, description = '<p>Build durable services</p><script>hidden token</script>' } = {}) {
  const elements = new Map();
  for (const id of [
    'backend-origin', 'connect-button', 'profile-select', 'capture-fields', 'match-button',
    'save-button', 'resolution-result', 'status', 'materials-summary', 'capture-button',
    'source-note', 'job-title', 'job-company', 'job-location', 'job-description', 'application-url',
  ]) {
    elements.set(id, {
      id,
      value: id === 'backend-origin' ? 'http://127.0.0.1:8000' : '',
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
      querySelectorAll: () => [{ textContent: pageJson }],
      querySelector: () => null,
    },
    window: { location: { href: 'https://jobs.example.test/role?job=42' }, getSelection: () => '' },
  };
  const context = {
    window: { MJobsCompanionCore: core },
    document: { getElementById: id => elements.get(id) },
    chrome: {
      permissions: { request: async value => { calls.permission.push(value); return true; } },
      tabs: { query: async () => [{ id: 7, url: 'https://jobs.example.test/role?job=42' }] },
      scripting: { executeScript: async value => {
        calls.injection.push(value);
        return [{ result: vm.runInNewContext(`(${value.func.toString()})()`, pageContext) }];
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
