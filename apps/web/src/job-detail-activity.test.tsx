// @vitest-environment jsdom
import React, { act } from 'react';
import type { Root } from 'react-dom/client';
import { createRoot } from 'react-dom/client';
import { getByRole, queryByRole } from '@testing-library/dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { JobDetailActivity, type JobDetailActivityClient } from './job-detail-activity';
import type { GeneratedDocument } from './document-history';

const application = {
  id: 'application-1', title: 'Platform Engineer', company: 'Example Co',
  state: 'PREPARED', target: 'MOCK', pipeline_status: 'READY', pipeline_attribution: 'USER_REPORTED',
};
const tracking = {
  status: 'READY', attribution: 'USER_REPORTED', notes: [], external_reports: [],
  history: [
    { type: 'status' as const, status: 'READY', attribution: 'USER_REPORTED', sequence: 1,
      timestamp: '2026-12-01T12:00:00Z' },
    { type: 'note' as const, text: 'Recruiter follow-up reported by user', sequence: 2,
      timestamp: '2026-12-02T12:00:00Z' },
  ],
};
const generatedDocument: GeneratedDocument = {
  id: 'document-1', application_id: application.id, profile_id: 'profile-1', kind: 'resume',
  version: 2, profile_version: 'profile-snapshot', fact_ids: ['fact-1'], files: { txt: 'resume.txt' },
  sha256: { txt: 'checksum' }, template: 'approved-facts-v1', created_at: '2026-12-01T12:00:00Z',
  generation_model: 'deterministic-test', facts_used: [], missing_fact_ids: [],
};

let container: HTMLDivElement;
let root: Root;
let client: JobDetailActivityClient;

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  container = document.createElement('div');
  window.document.body.append(container);
  root = createRoot(container);
  client = {
    readTracking: vi.fn().mockResolvedValue(tracking),
    readDocuments: vi.fn().mockResolvedValue({ documents: [generatedDocument] }),
  };
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
  vi.unstubAllGlobals();
});

async function renderActivity() {
  await act(async () => {
    root.render(<JobDetailActivity profileId="profile-1" jobId="job-1"
      applications={[application]} client={client} onOpenApplication={vi.fn()}/>);
  });
}

describe('job detail application activity', () => {
  it('shows profile-scoped application history and generated documents for the selected job', async () => {
    await renderActivity();

    expect(client.readTracking).toHaveBeenCalledWith('profile-1', 'application-1');
    expect(client.readDocuments).toHaveBeenCalledWith('profile-1', 'application-1');
    expect(getByRole(container, 'region', { name: 'Job applications' })).toBeTruthy();
    expect(container.textContent).toContain('Fictional mock application record');
    expect(container.textContent).toContain('Tracking status: Ready — reported by you');
    expect(getByRole(container, 'list', { name: 'Application history for Platform Engineer' }).textContent)
      .toContain('Recruiter follow-up reported by user');
    expect(getByRole(container, 'list', { name: 'Application history for Platform Engineer' }).textContent)
      .toContain('Status: Ready — reported by you');
    expect(container.textContent).toContain('reported by you');
    expect(getByRole(container, 'region', { name: 'Generated documents for Platform Engineer' }).textContent)
      .toContain('resume · v2');
  });

  it('keeps documents visible and reports unavailable history when the tracking read fails', async () => {
    client.readTracking = vi.fn().mockRejectedValue(new Error('private response body'));

    await renderActivity();

    expect(getByRole(container, 'alert').textContent).toContain('Application history is unavailable');
    expect(getByRole(container, 'region', { name: 'Generated documents for Platform Engineer' }).textContent)
      .toContain('resume · v2');
    expect(queryByRole(container, 'list', { name: 'Application history for Platform Engineer' })).toBeNull();
    expect(container.textContent).not.toContain('private response body');
  });
});
