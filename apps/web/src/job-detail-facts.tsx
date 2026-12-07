import React from 'react';

type ExperienceRequirement = {
  raw?: string;
  requirement_strength?: string;
  minimum_years?: number | null;
  maximum_years?: number | null;
  preferred_years?: number | null;
};

export type JobDetailFactsData = {
  skills?: string[];
  remote_type?: string | null;
  attributes?: {
    required_skills?: string[];
    preferred_skills?: string[];
    nice_to_have_skills?: string[];
    experience_requirements?: {
      requirements?: ExperienceRequirement[];
      minimum_years?: number | null;
      maximum_years?: number | null;
      preferred_years?: number | null;
    };
    education_requirement?: string;
    education_requirement_raw?: string;
    certifications?: { id: string; name: string; strength: string }[];
    clearance?: { level?: string; raw?: string | null; clause?: string | null };
    work_authorization?: {
      flags?: string[];
      statements?: { flag?: string; raw?: string; clause?: string }[];
    };
    remote_regions?: string[];
  };
};

function label(value: string): string {
  return value.replaceAll('_', ' ').toLowerCase().replace(/\b\w/g, letter => letter.toUpperCase());
}

function workAuthorizationFlagLabel(flag: string): string {
  const labels: Record<string, string> = {
    US_CITIZENSHIP_REQUIRED: 'U.S. citizenship required',
    SPONSORSHIP_AVAILABLE: 'Visa sponsorship available',
    NO_SPONSORSHIP: 'Visa sponsorship not available',
    ALREADY_AUTHORIZED_REQUIRED: 'Must already be authorized to work',
  };
  return labels[flag] || label(flag);
}

export function JobDetailFacts({ job }: { job: JobDetailFactsData }) {
  const attributes = job.attributes || {};
  const required = attributes.required_skills || [];
  const preferred = attributes.preferred_skills || [];
  const niceToHave = attributes.nice_to_have_skills || [];
  const skills = job.skills || [];
  const experience = attributes.experience_requirements?.requirements || [];
  const educationRequirement = attributes.education_requirement_raw
    || (attributes.education_requirement && !['NONE_SPECIFIED', 'UNKNOWN'].includes(attributes.education_requirement)
      ? `Education requirement: ${label(attributes.education_requirement)}` : '');
  const certifications = attributes.certifications || [];
  const clearance = attributes.clearance;
  const clearanceIsKnown = !!clearance?.raw || (!!clearance?.level && clearance.level !== 'NONE_STATED');
  const authorizationStatements = attributes.work_authorization?.statements || [];
  const authorizationFlags = attributes.work_authorization?.flags || [];
  const authorizationFlagsWithoutStatements = authorizationFlags.filter(flag =>
    !authorizationStatements.some(statement => statement.flag === flag && !!statement.raw));
  const hasRequirements = required.length > 0 || preferred.length > 0 || niceToHave.length > 0
    || experience.length > 0 || !!educationRequirement || certifications.length > 0 || clearanceIsKnown
    || authorizationStatements.some(statement => !!statement.raw) || authorizationFlags.length > 0;
  const remoteRegions = attributes.remote_regions || [];

  return <>
    <section className="panel" aria-label="Job skills">
      <h3>Skills</h3>
      {skills.length ? <ul>{skills.map((skill, index) => {
        const strength = required.includes(skill) ? 'Required'
          : preferred.includes(skill) ? 'Preferred'
            : niceToHave.includes(skill) ? 'Nice to have' : 'Requirement strength not recorded';
        return <li key={`${skill}-${index}`}><strong>{skill}</strong> — {strength}</li>;
      })}</ul> : <p className="muted">No skills were extracted from the saved job data.</p>}
    </section>

    <section className="panel" aria-label="Job requirements">
      <h3>Requirements</h3>
      {hasRequirements ? <ul>
        {experience.map((item, index) => item.raw
          ? <li key={`experience-${index}`}>{item.raw}{item.requirement_strength
            ? ` — ${label(item.requirement_strength)}` : ''}</li> : null)}
        {educationRequirement && <li>{educationRequirement}</li>}
        {certifications.map((item, index) => <li key={`certification-${item.id}-${index}`}>
          {item.name} — {label(item.strength)}
        </li>)}
        {clearanceIsKnown && <li>{clearance?.raw || clearance?.clause || `Security clearance: ${label(clearance?.level || 'UNKNOWN')}`}</li>}
        {authorizationStatements.map((statement, index) => statement.raw
          ? <li key={`authorization-${index}`}>{statement.raw}</li> : null)}
        {authorizationFlagsWithoutStatements.map((flag, index) => <li key={`authorization-flag-${flag}-${index}`}>
          {workAuthorizationFlagLabel(flag)}
        </li>)}
        {required.map((skill, index) => <li key={`required-${index}`}>{skill} — Required</li>)}
        {preferred.map((skill, index) => <li key={`preferred-${index}`}>{skill} — Preferred</li>)}
        {niceToHave.map((skill, index) => <li key={`nice-${index}`}>{skill} — Nice to have</li>)}
      </ul> : <p className="muted">No structured requirements were extracted from the saved job data.</p>}
    </section>

    <section className="panel" aria-label="Remote restrictions">
      <h3>Remote restrictions</h3>
      <p>Work arrangement: {job.remote_type || 'Not specified in the saved job data.'}</p>
      <p>{remoteRegions.length
        ? `Remote work regions recorded by the source: ${remoteRegions.join(', ')}`
        : 'Remote work regions are not specified in the saved job data.'}</p>
    </section>
  </>;
}
