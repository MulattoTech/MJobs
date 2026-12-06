import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import * as navigation from './navigation';

describe('automation navigation and overview', () => {
  it('makes the Automation screen reachable and gives it a direct title', () => {
    expect(navigation.MAIN_TABS).toContain('Automation');
    expect(navigation.tabTitle('Automation' as navigation.Tab)).toBe('See automation at a glance.');
  });

  it('shows current automation state, schedules, counts, limits, and safety rules', () => {
    const screen = (navigation as unknown as Record<string, unknown>).AutomationScreen;
    expect(screen).toBeTypeOf('function');
    if (typeof screen !== 'function') return;

    const html = renderToStaticMarkup(React.createElement(
      screen as React.ComponentType<Record<string, unknown>>,
      {
        schedulerReady: true,
        queueDepth: {queued: 2, running: 1, total: 3},
        pendingApplications: 4,
        countScope: 'selected profile',
        externalSubmissionEnabled: false,
        limits: {hourly: 3, daily: 10, company: 1},
        sourceSchedules: [{id: 'source-1', name: 'Greenhouse Feed', enabled: true, intervalSeconds: 1800, status: 'HEALTHY'}],
        savedSearchSchedules: [{id: 'search-1', name: 'Remote roles', enabled: true, intervalSeconds: 3600}],
        companySchedules: [{
          id: 'company-1', companyName: 'Example Co', enabled: true,
          intervalSeconds: 7200, status: 'SCHEDULED', nextDue: '2026-12-06T18:00:00Z',
        }],
        onRefresh: () => undefined,
      },
    ));

    for (const text of [
      'Global automation state', 'Scheduler ready', 'Durable queue depth', '3',
      'Pending applications', '4', 'Source schedule', 'Greenhouse Feed', 'Remote roles',
      'counts cover the selected profile',
      'Company discovery schedule', 'Example Co', 'Daily submission count',
      '0', 'External submission is disabled', 'Hourly limit', '3',
      'Daily limit', '10', 'Per-company limit', '1', 'Automation rules',
      'does not submit applications',
    ]) expect(html).toContain(text);
  });

  it('does not invent a daily submission count when external submission is enabled', () => {
    const screen = (navigation as unknown as Record<string, unknown>).AutomationScreen;
    expect(screen).toBeTypeOf('function');
    if (typeof screen !== 'function') return;

    const html = renderToStaticMarkup(React.createElement(
      screen as React.ComponentType<Record<string, unknown>>,
      {
        schedulerReady: null,
        queueDepth: null,
        pendingApplications: null,
        countScope: 'whole workspace',
        externalSubmissionEnabled: true,
        limits: null,
        sourceSchedules: [],
        savedSearchSchedules: [],
        companySchedules: [],
      },
    ));

    expect(html).toContain('Daily submission count');
    expect(html).toContain('>Unavailable</dd>');
    expect(html).not.toContain('daily submission count is 0');
  });
});
