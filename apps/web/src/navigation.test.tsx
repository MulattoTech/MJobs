// @vitest-environment jsdom
import { act } from 'react';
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
      ['Automation', 'Sources', 'automation'],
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
