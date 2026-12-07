import React from 'react';
import { JSDOM } from 'jsdom';
import { renderToStaticMarkup } from 'react-dom/server';
import { getByRole } from '@testing-library/dom';
import { describe, expect, it } from 'vitest';
import { JobCard } from './job-card';

const exampleJob = {
  id: 'job-1',
  title: 'Platform Engineer',
  company: 'Acme Systems',
  location: 'Chicago, IL',
  remote_type: 'REMOTE_US',
  salary_min: 120000,
  salary_max: 150000,
  salary_currency: 'USD',
  salary_period: 'YEAR',
  salary_source: 'SOURCE_PROVIDED',
  match_score: 91,
  posting_count: 3,
  posting_sources: ['Greenhouse', 'Lever', 'Company Site'],
  attributes: {reported_posted_at: '2026-12-06T06:00:00Z'},
  routes: [
    {provider: 'greenhouse', authority: 'VERIFIED_ATS', adapter_knowledge: {
      provider: 'greenhouse', adapter_status: 'REVIEW_REQUIRED', external_submission_enabled: false,
    }},
    {provider: 'employer', authority: 'VERIFIED_EMPLOYER', adapter_knowledge: {
      provider: 'employer', adapter_status: 'REVIEW_REQUIRED', external_submission_enabled: false,
    }},
  ],
};

describe('Jobs result card', () => {
  it('shows every required field and only evidence-backed badges', () => {
    const html = renderToStaticMarkup(<JobCard
      job={exampleJob}
      applicationStatus="APPLIED"
      now={new Date('2026-12-06T12:00:00Z')}
      onActivate={() => undefined}
    />);
    const document = new JSDOM(html).window.document;
    const button = getByRole(document.body, 'button', {name: 'Acme Systems Platform Engineer'});

    expect(button.textContent).toContain('LocationChicago, IL');
    expect(button.textContent).toContain('RemoteRemote (US)');
    expect(button.textContent).toContain('SalarySource-reported salary range (not independently verified): USD 120,000–150,000 per year');
    expect(button.textContent).toContain('Posted Age6h ago');
    expect(button.textContent).toContain('Match Score91% · Excellent Match');
    expect(button.textContent).toContain('Source Count3');
    expect(button.textContent).toContain('ATSGreenhouse (verified)');
    expect(button.textContent).toContain('Application CapabilityReview required');
    expect(button.textContent).toContain('Application StatusApplied — reported by you');
    for (const badge of ['NEW', 'REMOTE', 'EXCELLENT MATCH', 'DIRECT EMPLOYER', '3 SOURCES', 'REVIEW REQUIRED']) {
      expect(button.textContent).toContain(badge);
    }
    expect(button.textContent).not.toContain('AUTO-APPLY');
    const describedBy = button.getAttribute('aria-describedby');
    expect(describedBy).toBeTruthy();
    expect(describedBy?.split(/\s+/).filter(id => !document.getElementById(id))).toEqual([]);
    expect(button.querySelector('div,p,h1,h2,h3,h4,h5,h6')).toBeNull();
  });

  it('keeps missing posting, salary, route, score, and application data explicitly unknown', () => {
    const html = renderToStaticMarkup(<JobCard
      job={{...exampleJob, salary_min: null, salary_max: null, salary_source: null,
        match_score: null, posting_sources: [], attributes: {reported_posted_at: null}, routes: []}}
      applicationStatus={null}
      now={new Date('2026-12-06T12:00:00Z')}
      onActivate={() => undefined}
    />);
    const button = new JSDOM(html).window.document.querySelector('button');

    expect(button?.textContent).toContain('SalaryNot reported');
    expect(button?.textContent).toContain('Posted AgeUnknown');
    expect(button?.textContent).toContain('Match ScoreUnscored');
    expect(button?.textContent).toContain('Source Count0');
    expect(button?.textContent).toContain('ATSNot identified');
    expect(button?.textContent).toContain('Application CapabilityUnknown');
    expect(button?.textContent).toContain('Application StatusNot tracked');
    expect(button?.textContent).not.toContain('NEW');
    expect(button?.textContent).not.toContain('DIRECT EMPLOYER');
  });

  it('does not mark a posting new once its source-reported age exceeds 24 hours', () => {
    const html = renderToStaticMarkup(<JobCard
      job={{...exampleJob, attributes: {reported_posted_at: '2026-12-05T06:00:00Z'}}}
      now={new Date('2026-12-06T12:00:00Z')}
      onActivate={() => undefined}
    />);
    const button = new JSDOM(html).window.document.querySelector('button');

    expect(button?.textContent).toContain('Posted Age1d ago');
    expect(button?.textContent).not.toContain('NEW');
  });

  it('counts distinct sources case-insensitively instead of counting repeated postings', () => {
    const html = renderToStaticMarkup(<JobCard
      job={{...exampleJob, posting_count: 9, posting_sources: ['Board A', 'board a', 'Partner Site']}}
      now={new Date('2026-12-06T12:00:00Z')}
      onActivate={() => undefined}
    />);
    const button = new JSDOM(html).window.document.querySelector('button');

    expect(button?.textContent).toContain('Source Count2');
    expect(button?.textContent).toContain('2 SOURCES');
    expect(button?.textContent).not.toContain('9 SOURCES');
  });
});

describe('JobCard bulk selection composition', () => {
  it.each([false, true])('retains metadata and forwards selection with disabled=%s', disabled => {
    const html = renderToStaticMarkup(<JobCard
      job={exampleJob}
      applicationStatus="INTERVIEW"
      onActivate={() => undefined}
      bulkSelection={{id: exampleJob.id, selected: true, disabled, onChange: () => undefined}}
    />);
    const document = new JSDOM(html).window.document;
    const checkbox = getByRole(document.body, 'checkbox', {
      name: 'Select Acme Systems Platform Engineer for bulk actions',
    }) as HTMLInputElement;
    const card = getByRole(document.body, 'button');
    expect(checkbox.checked).toBe(true);
    expect(checkbox.disabled).toBe(disabled);
    expect(card.contains(checkbox)).toBe(false);
    expect(card.textContent).toContain('Application StatusInterview');
    expect(card.textContent).toContain('Source Count3');
  });
});
