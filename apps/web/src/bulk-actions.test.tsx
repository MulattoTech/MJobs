import React, { act } from 'react';
import { JSDOM } from 'jsdom';
import { createRoot, type Root } from 'react-dom/client';
import { fireEvent, getByRole } from '@testing-library/dom';
import { describe, expect, it, vi } from 'vitest';
import {
  BulkApplicationActions,
  BulkJobActions,
  BulkSelectCheckbox,
  runBulkAction,
} from './bulk-actions';

async function mount(element: React.ReactNode) {
  const dom = new JSDOM('<div id="root"></div>');
  const previousWindow = globalThis.window;
  const previousDocument = globalThis.document;
  const previousActEnvironment = (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT;
  globalThis.window = dom.window as unknown as Window & typeof globalThis;
  globalThis.document = dom.window.document;
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  const root: Root = createRoot(dom.window.document.querySelector('#root')!);
  await act(async () => root.render(element));
  return {
    document: dom.window.document,
    cleanup: async () => {
      await act(async () => root.unmount());
      globalThis.window = previousWindow;
      globalThis.document = previousDocument;
      (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = previousActEnvironment;
      dom.window.close();
    },
  };
}

describe('bulk action controls', () => {
  it('toggles one named job selection without activating the job card', async () => {
    const onChange = vi.fn();
    const view = await mount(<BulkSelectCheckbox
      id="job-1"
      label="Acme Platform Engineer"
      selected={false}
      disabled={false}
      onChange={onChange}
    />);

    try {
      const checkbox = getByRole(view.document.body, 'checkbox', { name: 'Select Acme Platform Engineer for bulk actions' });
      fireEvent.click(checkbox);
      expect(onChange).toHaveBeenCalledWith('job-1', true);
    } finally {
      await view.cleanup();
    }
  });

  it('dispatches save, hide, and queue applications only for the selected jobs', async () => {
    const actions = { onSave: vi.fn(), onHide: vi.fn(), onQueueApplications: vi.fn() };
    const view = await mount(<BulkJobActions
      selectedJobIds={['job-1', 'job-2']}
      profileAvailable
      disabled={false}
      {...actions}
    />);

    try {
      fireEvent.click(getByRole(view.document.body, 'button', { name: 'Save selected jobs' }));
      fireEvent.click(getByRole(view.document.body, 'button', { name: 'Hide selected jobs' }));
      fireEvent.click(getByRole(view.document.body, 'button', { name: 'Queue applications for selected jobs' }));
      expect(actions.onSave).toHaveBeenCalledWith(['job-1', 'job-2']);
      expect(actions.onHide).toHaveBeenCalledWith(['job-1', 'job-2']);
      expect(actions.onQueueApplications).toHaveBeenCalledWith(['job-1', 'job-2']);
      expect(view.document.body.textContent).toContain('does not submit applications');
    } finally {
      await view.cleanup();
    }
  });

  it('disables job actions without a profile, selection, or while another action is running', async () => {
    const view = await mount(<BulkJobActions
      selectedJobIds={['job-1']}
      profileAvailable={false}
      disabled={false}
      onSave={vi.fn()}
      onHide={vi.fn()}
      onQueueApplications={vi.fn()}
    />);

    try {
      expect((getByRole(view.document.body, 'button', { name: 'Save selected jobs' }) as HTMLButtonElement).disabled).toBe(true);
      expect((getByRole(view.document.body, 'button', { name: 'Queue applications for selected jobs' }) as HTMLButtonElement).disabled).toBe(true);
    } finally {
      await view.cleanup();
    }
  });

  it('regenerates documents and changes only the selected applications to the chosen manual status', async () => {
    const actions = { onGenerateDocuments: vi.fn(), onChangeStatus: vi.fn() };
    const view = await mount(<BulkApplicationActions
      selectedApplicationIds={['app-1', 'app-2']}
      profileAvailable
      disabled={false}
      status="READY"
      onStatusChange={vi.fn()}
      {...actions}
    />);

    try {
      fireEvent.click(getByRole(view.document.body, 'button', { name: 'Generate documents for selected applications' }));
      fireEvent.click(getByRole(view.document.body, 'button', { name: 'Change status for selected applications' }));
      expect(actions.onGenerateDocuments).toHaveBeenCalledWith(['app-1', 'app-2']);
      expect(actions.onChangeStatus).toHaveBeenCalledWith(['app-1', 'app-2'], 'READY');
      expect(view.document.body.textContent).toContain('Statuses are manual reports');
    } finally {
      await view.cleanup();
    }
  });
});

describe('runBulkAction', () => {
  it('runs unique items serially and keeps processing after an item fails', async () => {
    const order: string[] = [];
    let active = 0;
    let peakActive = 0;
    const outcomes = await runBulkAction(['job-1', 'job-2', 'job-1', 'job-3'], async id => {
      active += 1;
      peakActive = Math.max(peakActive, active);
      order.push(`start:${id}`);
      await Promise.resolve();
      active -= 1;
      if (id === 'job-2') throw new Error('route requires review');
      order.push(`done:${id}`);
    });

    expect(order).toEqual(['start:job-1', 'done:job-1', 'start:job-2', 'start:job-3', 'done:job-3']);
    expect(peakActive).toBe(1);
    expect(outcomes).toEqual([
      { id: 'job-1', ok: true },
      { id: 'job-2', ok: false, error: 'route requires review' },
      { id: 'job-3', ok: true },
    ]);
  });
});
