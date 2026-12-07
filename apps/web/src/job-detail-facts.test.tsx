import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import { JobDetailFacts, type JobDetailFactsData } from './job-detail-facts';

describe('job detail requirements and restrictions', () => {
  it('shows detected skills, structured requirements, and source-reported remote regions', () => {
    const job: JobDetailFactsData = {
      skills: ['Python', 'PostgreSQL'],
      remote_type: 'REMOTE',
      attributes: {
        required_skills: ['Python'], preferred_skills: ['PostgreSQL'], nice_to_have_skills: [],
        experience_requirements: { requirements: [{ raw: '5+ years of backend experience',
          requirement_strength: 'REQUIRED', minimum_years: 5, maximum_years: null, preferred_years: null }] },
        education_requirement: 'BACHELORS_REQUIRED',
        education_requirement_raw: "Bachelor's degree required",
        certifications: [{ id: 'aws', name: 'AWS Certification', strength: 'PREFERRED' }],
        clearance: { level: 'NONE_STATED', raw: null, clause: null },
        work_authorization: { flags: ['NO_SPONSORSHIP'],
          statements: [{ flag: 'NO_SPONSORSHIP', raw: 'No visa sponsorship is available', clause: 'No visa sponsorship is available.' }] },
        remote_regions: ['US', 'CA'],
      },
    };

    const html = renderToStaticMarkup(<JobDetailFacts job={job}/>);

    expect(html).toContain('aria-label="Job skills"');
    expect(html).toContain('Python — Required');
    expect(html).toContain('PostgreSQL — Preferred');
    expect(html).toContain('5+ years of backend experience');
    expect(html).toContain('Bachelor&#x27;s degree required');
    expect(html).toContain('AWS Certification — Preferred');
    expect(html).toContain('No visa sponsorship is available');
    expect(html).toContain('aria-label="Remote restrictions"');
    expect(html).toContain('US, CA');
  });

  it('reports missing parsed restrictions as unknown rather than claiming none exist', () => {
    const html = renderToStaticMarkup(<JobDetailFacts job={{ skills: ['Go'], remote_type: 'REMOTE', attributes: {} }}/>);

    expect(html).toContain('Requirement strength not recorded');
    expect(html).toContain('No structured requirements were extracted from the saved job data.');
    expect(html).toContain('Remote work regions are not specified in the saved job data.');
  });

  it('shows known work authorization flags when parsed statements are unavailable', () => {
    const html = renderToStaticMarkup(<JobDetailFacts job={{
      attributes: { work_authorization: { flags: ['NO_SPONSORSHIP'], statements: [] } },
    }}/>);

    expect(html).toContain('Visa sponsorship not available');
    expect(html).not.toContain('No structured requirements were extracted from the saved job data.');
  });
});
