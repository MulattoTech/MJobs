import React from 'react';
import { describe, expect, it, vi } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import {
  JobApplicationActions,
  type JobApplicationActionsProps,
} from './job-application-actions';

const baseProps: JobApplicationActionsProps = {
  disabled: false,
  directRouteAvailable: true,
  distinctRouteCount: 2,
  routePreference: 'PREFER_VERIFIED',
  selectedRouteId: 'route-selected',
  routeReviewRequired: false,
  preservedRouteId: null,
  onPrepare: vi.fn(),
};

type TestElementProps = { children?: React.ReactNode; disabled?: boolean; onClick?: () => void };

function findButton(node: unknown, label: string): React.ReactElement<TestElementProps> | null {
  if (!React.isValidElement<TestElementProps>(node)) return null;
  const labelText = React.Children.toArray(node.props.children)
    .map(child => typeof child === 'string' || typeof child === 'number' ? child : '')
    .join('').trim();
  if (node.type === 'button' && labelText === label) return node;
  const children = React.Children.toArray(node.props.children);
  for (const child of children) {
    const match = findButton(child, label);
    if (match) return match;
  }
  return null;
}

function render(props: Partial<JobApplicationActionsProps> = {}) {
  return JobApplicationActions({ ...baseProps, ...props });
}

describe('JobApplicationActions', () => {
  it('queues default, direct, selected, and genuinely distinct route preparations', () => {
    const onPrepare = vi.fn();
    const tree = render({ onPrepare });
    const cases = [
      ['Prepare Application', 'DEFAULT', undefined],
      ['Apply Direct', 'EMPLOYER_SITE', undefined],
      ['Apply via Selected Route', 'THIS_ROUTE', 'route-selected'],
      ['Apply via Distinct Routes (2)', 'ALL_DISTINCT', undefined],
    ] as const;

    for (const [label] of cases) {
      const button = findButton(tree, label);
      expect(button, `${label} should be available`).not.toBeNull();
      expect(button?.props.onClick).toBeDefined();
      button?.props.onClick?.();
    }

    expect(onPrepare.mock.calls).toEqual([
      ['DEFAULT'],
      ['EMPLOYER_SITE'],
      ['THIS_ROUTE', 'route-selected'],
      ['ALL_DISTINCT'],
    ]);
    expect(renderToStaticMarkup(tree)).toContain('These actions never submit to an employer.');
  });

  it('disables route actions that conflict with user route choice or missing route evidence', () => {
    const tree = render({
      routePreference: 'USER_CHOICE',
      selectedRouteId: '',
      directRouteAvailable: false,
      distinctRouteCount: 0,
    });
    for (const label of [
      'Prepare Application', 'Apply Direct', 'Apply via Selected Route',
      'Apply via Distinct Routes (0)',
    ]) {
      expect(findButton(tree, label)?.props.disabled).toBe(true);
    }
  });

  it('prepares exactly the selected route after a user-choice selection', () => {
    const onPrepare = vi.fn();
    const tree = render({ routePreference: 'USER_CHOICE', onPrepare });
    const primary = findButton(tree, 'Prepare Application');

    expect(primary?.props.disabled).toBe(false);
    primary?.props.onClick?.();
    expect(onPrepare.mock.calls).toEqual([['THIS_ROUTE', 'route-selected']]);
    expect(findButton(tree, 'Apply Direct')?.props.disabled).toBe(true);
    expect(findButton(tree, 'Apply via Distinct Routes (2)')?.props.disabled).toBe(true);

    for (const context of [
      { selectedRouteId: '' },
      { disabled: true },
      { routeReviewRequired: true, preservedRouteId: 'route-selected' },
    ]) {
      const blocked = render({ routePreference: 'USER_CHOICE', ...context });
      expect(findButton(blocked, 'Prepare Application')?.props.disabled).toBe(true);
    }
  });

  it('keeps only the preserved route available while source route review is required', () => {
    const tree = render({ routeReviewRequired: true, preservedRouteId: 'route-selected' });
    expect(findButton(tree, 'Prepare Application')?.props.disabled).toBe(true);
    expect(findButton(tree, 'Apply Direct')?.props.disabled).toBe(true);
    expect(findButton(tree, 'Apply via Distinct Routes (2)')?.props.disabled).toBe(true);
    expect(findButton(tree, 'Apply via Selected Route')?.props.disabled).toBe(false);

    const otherRoute = render({ routeReviewRequired: true, preservedRouteId: 'another-route' });
    expect(findButton(otherRoute, 'Apply via Selected Route')?.props.disabled).toBe(true);
  });
});
