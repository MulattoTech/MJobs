import React from 'react';
import { formatJobSalarySummary, type JobSalaryData } from './job-salary';
import { SelectableCard, type SelectableCardFooterItem, type SelectableCardProps } from './selectable-card';
import type { JobRouteProvenanceProps } from './job-route-provenance';
import { matchCategory } from './match-category';
import './job-card.css';

type JobCardRoute = {
  id?: string;
  provider?: string;
  authority?: string;
  adapter_knowledge?: {
    provider?: string | null;
    adapter_status?: string;
    external_submission_enabled?: boolean;
  };
};

export type JobCardData = JobSalaryData & {
  id: string;
  title: string;
  company: string;
  location?: string | null;
  remote_type?: string | null;
  match_score?: number | null;
  posting_count?: number | null;
  posting_sources?: string[];
  routes?: JobCardRoute[];
  attributes?: JobSalaryData['attributes'] & {reported_posted_at?: string | null};
};

export type JobCardProps = {
  job: JobCardData;
  applicationStatus?: string | null;
  now?: Date;
  footerItems?: readonly SelectableCardFooterItem[];
  provenance?: JobRouteProvenanceProps;
  selected?: boolean;
  bulkSelection?: SelectableCardProps["bulkSelection"];
  onActivate: () => void;
};

type Capability = 'FIXTURE_ONLY' | 'UNSUPPORTED' | 'REVIEW_REQUIRED' | 'UNKNOWN';

function displayRemote(value: string | null | undefined): string {
  const labels: Record<string, string> = {
    REMOTE: 'Remote',
    REMOTE_US: 'Remote (US)',
    REMOTE_WORLDWIDE: 'Remote (worldwide)',
    REMOTE_COUNTRY: 'Remote (country restricted)',
    REMOTE_SPECIFIC_STATES: 'Remote (state restricted)',
    HYBRID: 'Hybrid',
    ONSITE: 'On-site',
  };
  return value ? labels[value.toUpperCase()] || 'Unknown' : 'Unknown';
}

export function formatPostedAge(value: string | null | undefined, now = new Date()): string {
  if (!value) return 'Unknown';
  const postedAt = Date.parse(value);
  const elapsedMs = now.getTime() - postedAt;
  if (!Number.isFinite(postedAt) || elapsedMs < 0) return 'Unknown';
  if (elapsedMs < 60_000) return 'Just now';
  const minutes = Math.floor(elapsedMs / 60_000);
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  return `${Math.floor(hours / 24)}d ago`;
}

function isNewPosting(value: string | null | undefined, now = new Date()): boolean {
  if (!value) return false;
  const postedAt = Date.parse(value);
  const elapsedMs = now.getTime() - postedAt;
  return Number.isFinite(postedAt) && elapsedMs >= 0 && elapsedMs <= 24 * 60 * 60 * 1000;
}

function sourceCount(job: JobCardData): number {
  if (Array.isArray(job.posting_sources)) {
    return new Set(job.posting_sources.map(source => source.trim().toLowerCase()).filter(Boolean)).size;
  }
  return typeof job.posting_count === 'number' && Number.isFinite(job.posting_count)
    ? Math.max(0, Math.floor(job.posting_count)) : 0;
}

function applicationCapability(routes: JobCardRoute[] = []): {label: string; statuses: Capability[]} {
  const known = new Set<Capability>(['FIXTURE_ONLY', 'UNSUPPORTED', 'REVIEW_REQUIRED', 'UNKNOWN']);
  const statuses = [...new Set(routes.map(route => route.adapter_knowledge?.adapter_status)
    .filter((value): value is Capability => typeof value === 'string' && known.has(value as Capability)))];
  if (!statuses.length) return {label: 'Unknown', statuses: ['UNKNOWN']};
  const labels: Record<Capability, string> = {
    FIXTURE_ONLY: 'Fixture only',
    UNSUPPORTED: 'Unsupported',
    REVIEW_REQUIRED: 'Review required',
    UNKNOWN: 'Unknown',
  };
  return {label: statuses.map(status => labels[status]).join('; '), statuses};
}

function applicationStatusLabel(status: string | null | undefined): string {
  if (!status) return 'Not tracked';
  const label = status === 'APPLIED'
    ? 'Applied'
    : status.split('_').map(word => word[0] + word.slice(1).toLowerCase()).join(' ');
  return `${label} — reported by you`;
}

function verifiedATS(routes: JobCardRoute[] = []): string {
  const providers = [...new Set(routes.filter(route => route.authority === 'VERIFIED_ATS')
    .map(route => route.adapter_knowledge?.provider || route.provider)
    .filter((provider): provider is string => typeof provider === 'string' && !!provider.trim()))];
  if (!providers.length) return 'Not identified';
  return `${providers.map(provider => provider.split(/[-_]/).map(part =>
    part ? part[0].toUpperCase() + part.slice(1) : part).join(' ')).join(', ')} (verified)`;
}

export function JobCard({
  job,
  applicationStatus,
  now,
  footerItems = [],
  provenance,
  selected = false,
  bulkSelection,
  onActivate,
}: JobCardProps) {
  const postedAge = formatPostedAge(job.attributes?.reported_posted_at, now);
  const recentPosting = isNewPosting(job.attributes?.reported_posted_at, now);
  const remote = displayRemote(job.remote_type);
  const sourceTotal = sourceCount(job);
  const validScore = typeof job.match_score === 'number' && Number.isFinite(job.match_score)
    && job.match_score >= 0 && job.match_score <= 100;
  const category = validScore ? matchCategory(job.match_score!) : null;
  const score = validScore
    ? `${Math.round(job.match_score!)}%${category ? ` · ${category} Match` : ''}`
    : 'Unscored';
  const capability = applicationCapability(job.routes);
  const hasDirectEmployer = (job.routes || []).some(route =>
    route.authority === 'VERIFIED_EMPLOYER' || route.authority === 'DIRECT_EMPLOYER');
  const status = applicationStatusLabel(applicationStatus);
  const badges = [
    ...(recentPosting ? ['NEW'] : []),
    ...(remote.startsWith('Remote') ? ['REMOTE'] : []),
    ...(category === 'Excellent' || category === 'Exceptional' ? ['EXCELLENT MATCH'] : []),
    ...(hasDirectEmployer ? ['DIRECT EMPLOYER'] : []),
    ...(sourceTotal > 1 ? [`${sourceTotal} SOURCES`] : []),
    ...(capability.statuses.includes('REVIEW_REQUIRED') ? ['REVIEW REQUIRED'] : []),
    ...(applicationStatus ? [applicationStatus.replaceAll('_', ' ')] : []),
  ];
  const metadata = [
    {label: 'Location', value: job.location?.trim() || 'Unknown'},
    {label: 'Remote', value: remote},
    {label: 'Salary', value: formatJobSalarySummary(job) || 'Not reported'},
    {label: 'Posted Age', value: postedAge},
    {label: 'Match Score', value: score},
    {label: 'Source Count', value: String(sourceTotal)},
    {label: 'ATS', value: verifiedATS(job.routes)},
    {label: 'Application Capability', value: capability.label},
    {label: 'Application Status', value: status},
  ];

  return <SelectableCard
    jobId={job.id}
    company={job.company}
    title={job.title}
    badge={score}
    badgeClassName="score"
    summary=""
    metadataFields={metadata}
    badges={badges}
    footerItems={footerItems}
    provenance={provenance}
    selected={selected}
    bulkSelection={bulkSelection}
    onActivate={onActivate}
  />;
}
