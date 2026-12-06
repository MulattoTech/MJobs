import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';
import { MAIN_TABS, MainNavigation } from './navigation';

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
