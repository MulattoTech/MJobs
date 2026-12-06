const test = require('node:test');
const assert = require('node:assert/strict');
const {
  cleanPageUrl,
  createManualCapturePayload,
  resolveCanonicalJob,
  validateBackendOrigin,
} = require('../core.js');

test('backend origins are restricted to plain loopback origins', () => {
  assert.equal(validateBackendOrigin('http://localhost:8000/'), 'http://localhost:8000');
  assert.equal(validateBackendOrigin('http://127.0.0.1'), 'http://127.0.0.1');
  for (const origin of [
    'https://localhost:8000',
    'http://localhost.evil.test:8000',
    'http://192.168.1.8:8000',
    'http://user@localhost:8000',
    'http://localhost:8000/api',
    'file:///tmp/mjobs',
  ]) {
    assert.throws(() => validateBackendOrigin(origin));
  }
});

test('canonical resolution requires one exact title and company match', () => {
  const jobs = [
    { id: 'job-1', title: 'Senior Engineer', company: 'Northstar Labs' },
    { id: 'job-2', title: 'Engineer', company: 'Northstar Labs' },
  ];
  assert.deepEqual(
    resolveCanonicalJob({ title: ' senior ENGINEER ', company: 'NORTHSTAR LABS' }, jobs),
    { status: 'MATCH', job: jobs[0] },
  );
  assert.deepEqual(
    resolveCanonicalJob({ title: 'Senior Engineer', company: 'Northstar Labs' }, [...jobs, jobs[0]]),
    { status: 'AMBIGUOUS' },
  );
  assert.deepEqual(
    resolveCanonicalJob({ title: 'Staff Engineer', company: 'Northstar Labs' }, jobs),
    { status: 'NONE' },
  );
  assert.deepEqual(
    resolveCanonicalJob({ title: 'Staff Engineer', company: 'Northstar Labs' }, Array(500).fill(jobs[1])),
    { status: 'INCOMPLETE' },
  );
  assert.deepEqual(
    resolveCanonicalJob({ title: 'Senior Engineer', company: 'Northstar Labs' }, undefined),
    { status: 'INCOMPLETE' },
  );
  assert.deepEqual(
    resolveCanonicalJob({ title: '', company: 'Northstar Labs' }, jobs),
    { status: 'INCOMPLETE' },
  );
  assert.deepEqual(
    resolveCanonicalJob({ title: 'Senior Engineer', company: 'Northstar Labs' }, [
      { title: 'Senior Engineer', company: 'Northstar Labs' },
    ]),
    { status: 'INCOMPLETE' },
  );
});

test('manual capture payload is allowlisted, bounded, and keeps its retry key', () => {
  const capture = {
    title: 'Role',
    company: 'Example Co',
    description: 'Role description',
    location: 'Remote',
    pageUrl: 'https://jobs.example/session/path-secret/role?job=123&token=private#details',
    extractionSource: 'JOBPOSTING_SCHEMA',
    rawHtml: '<script>private</script>',
  };
  const payload = createManualCapturePayload(capture, 'profile-1', 'request-1');
  assert.equal(payload.request_id, 'request-1');
  assert.equal(payload.reference_url, 'https://jobs.example/session/[REDACTED]/role?job=123');
  assert.equal(payload.application_url, null);
  assert.equal(payload.source_details.capture_method, 'BROWSER_COMPANION');
  assert.equal(Object.hasOwn(payload, 'rawHtml'), false);
  assert.equal(JSON.stringify(payload).includes('private'), false);
  assert.throws(() => createManualCapturePayload({ ...capture, description: 'x'.repeat(50_001) }, 'profile-1', 'request-1'));
});
