// @vitest-environment jsdom
import React, { act } from 'react';
import * as navigation from './navigation';
import { createRoot } from 'react-dom/client';
import { fireEvent, within } from '@testing-library/dom';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';
import { MAIN_TABS, MainNavigation } from './navigation';

describe('primary navigation destinations', () => {
  it('shows the requested destinations first and routes them to working screens', () => {
    const html = renderToStaticMarkup(
      <MainNavigation
        tab="Jobs"
        jobsCount={3}
        applicationsCount={2}
        reviewQueueCount={1}
        onNavigate={() => {}}
      />,
    );
    const buttons = [...html.matchAll(/<button\b([^>]*)>(.*?)<\/button>/gs)];
    const destinations = buttons.slice(0, 12).map(([, attributes, content]) => {
      const label = content.replace(/<span>.*?<\/span>/s, '').trim();
      const target = attributes.match(/data-navigation-destination="([^"]+)"/)?.[1];
      const anchor = attributes.match(/data-navigation-anchor="([^"]+)"/)?.[1];
      return [label, target, anchor];
    });

    expect(destinations).toEqual([
      ['Dashboard', 'Dashboard', 'dashboard'],
      ['Jobs', 'Jobs', undefined],
      ['Saved Searches', 'Jobs', 'saved-searches'],
      ['Companies', 'Sources', 'companies'],
      ['Applications', 'Applications', undefined],
      ['Review Queue', 'Review Queue', undefined],
      ['Documents', 'Documents', 'documents'],
      ['Automation', 'Automation', 'automation'],
      ['Sources', 'Sources', 'sources'],
      ['Analytics', 'Analytics', 'analytics'],
      ['Settings', 'AI Settings', undefined],
      ['Diagnostics', 'Diagnostics', 'diagnostics'],
    ]);
    expect(html).toContain('<summary>Workspace tools</summary>');
    expect(buttons.slice(12).map(([, , content]) => content.replace(/<span>.*?<\/span>/s, '').trim())).toEqual([
      'Pipeline',
      'Profile',
      'Career Stories',
      'Learning',
      'AI Settings',
      'Activity',
    ]);
  });

  it('sends the selected destination and anchor to the app router', () => {
    const container = document.createElement('div');
    document.body.append(container);
    const root = createRoot(container);
    const onNavigate = vi.fn();
    act(() => root.render(
      <MainNavigation
        tab="Jobs"
        jobsCount={0}
        applicationsCount={0}
        reviewQueueCount={0}
        onNavigate={onNavigate}
      />,
    ));

    const buttons = within(within(container).getByRole('navigation', { name: 'Main navigation' }))
      .getAllByRole('button');
    buttons.forEach(button => fireEvent.click(button));

    expect(onNavigate.mock.calls).toEqual([
      ['Dashboard', 'dashboard'],
      ['Jobs', undefined],
      ['Saved Searches', 'saved-searches'],
      ['Companies', 'companies'],
      ['Applications', undefined],
      ['Review Queue', undefined],
      ['Documents', 'documents'],
      ['Automation', 'automation'],
      ['Sources', 'sources'],
      ['Analytics', 'analytics'],
      ['Settings', undefined],
      ['Diagnostics', 'diagnostics'],
    ]);

    act(() => root.unmount());
    container.remove();
  });
});

describe('dashboard navigation', () => {
  it('offers a Dashboard destination in the main navigation', () => {
    const html = renderToStaticMarkup(
      <MainNavigation
        tab="Dashboard"
        jobsCount={0}
        applicationsCount={0}
        reviewQueueCount={0}
        onNavigate={vi.fn()}
      />,
    );

    expect(MAIN_TABS).toContain('Dashboard');
    expect(html).toContain('>Dashboard<');
    expect(html).toContain('aria-current="page"');
  });
});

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
