import { describe, expect, it } from 'vitest';
import { MAIN_TABS, tabTitle } from './navigation';

describe('Diagnostics navigation', () => {
  it('provides a dedicated diagnostics destination', () => {
    expect(MAIN_TABS).toContain('Diagnostics');
    expect(tabTitle('Diagnostics')).toBe('Review recorded failures and recovery options.');
  });
});
