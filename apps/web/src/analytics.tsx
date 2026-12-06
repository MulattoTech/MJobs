import React, { useEffect, useState } from 'react';
import { api } from './api';

type TimelinePoint = {date: string; count: number};
type Rate = {value: number | null; numerator: number; denominator: number};
type SourceMetric = {
  source_id: string;
  source: string;
  jobs: number;
  jobs_with_applications: number;
  application_rate: number | null;
};
export type AnalyticsReport = {
  profile_id: string;
  window_days: number;
  window_start: string;
  window_end: string;
  jobs: {total: number; timeline: TimelinePoint[]};
  applications: {total: number; timeline: TimelinePoint[]};
  source_effectiveness: SourceMetric[];
  company_source_effectiveness: SourceMetric[];
  source_attribution_coverage: {
    jobs_with_global_source: number;
    jobs_without_global_source: number;
    jobs_with_company_source: number;
    jobs_without_company_source: number;
  };
  average_match: {value: number | null; sample_size: number};
  interview_rate: Rate;
  rejection_rate: Rate;
  salary_distribution: {
    currency: string;
    period: string;
    sample_size: number;
    minimum: number;
    median: number;
    maximum: number;
  }[];
  ats_success_rate: Rate;
  manual_intervention_rate: Rate;
  attribution_note: string;
};

type Status = 'loading' | 'ready' | 'error';
type AnalyticsRequest = (path: string) => Promise<AnalyticsReport>;
const defaultAnalyticsRequest: AnalyticsRequest = path => api<AnalyticsReport>(path);

function percent(value: number | null): string {
  return value === null ? 'Not enough recorded data' : `${value.toFixed(1)}%`;
}

function amount(value: number, currency: string): string {
  if (!/^[A-Z]{3}$/.test(currency)) return `${Math.round(value).toLocaleString()} ${currency}`;
  try {
    return new Intl.NumberFormat(undefined, {
      style: 'currency', currency, maximumFractionDigits: 0,
    }).format(value);
  } catch {
    return `${Math.round(value).toLocaleString()} ${currency}`;
  }
}

function RateCard({title, rate, basis}: {title: string; rate: Rate; basis: string}) {
  return <article className="fact" aria-label={title}>
    <h3>{title}</h3>
    <strong>{percent(rate.value)}</strong>
    <p>{rate.numerator} of {rate.denominator} · {basis}</p>
  </article>;
}

function Timeline({title, points}: {title: string; points: TimelinePoint[]}) {
  const active = points.filter(point => point.count > 0);
  return <section className="fact" aria-label={title}>
    <h3>{title}</h3>
    {!active.length ? <p className="muted">No recorded activity in this window.</p> :
      <ol aria-label={`${title} daily counts`}>
        {active.map(point => <li key={point.date}><time dateTime={point.date}>{point.date}</time> · {point.count}</li>)}
      </ol>}
  </section>;
}

function SourceTable({title, rows, unattributedJobs}: {
  title: string;
  rows: SourceMetric[];
  unattributedJobs: number;
}) {
  return <section className="fact" aria-label={title}>
    <h3>{title}</h3>
    {!rows.length && unattributedJobs === 0 ? <p className="muted">No jobs are recorded in this window.</p> :
      !rows.length ? <p className="muted">Source attribution is unavailable for {unattributedJobs} job{unattributedJobs === 1 ? '' : 's'}; effectiveness is unknown.</p> :
      <div className="table-scroll"><table>
        <thead><tr><th scope="col">Source</th><th scope="col">Jobs</th><th scope="col">Jobs with applications</th><th scope="col">Application rate</th></tr></thead>
        <tbody>{rows.map(row => <tr key={row.source_id}>
          <th scope="row">{row.source}</th><td>{row.jobs}</td><td>{row.jobs_with_applications}</td><td>{percent(row.application_rate)}</td>
        </tr>)}</tbody>
      </table></div>}
    {rows.length > 0 && unattributedJobs > 0 &&
      <p className="muted">Source attribution is unavailable for {unattributedJobs} job{unattributedJobs === 1 ? '' : 's'}; effectiveness for those jobs is unknown.</p>}
    <p className="muted">Application rate is jobs with applications divided by attributed jobs in this window. A job can appear under more than one source.</p>
  </section>;
}

export function AnalyticsDashboard({status, report, error, onRetry}: {
  status: Status;
  report?: AnalyticsReport | null;
  error?: string;
  onRetry?: () => void;
}) {
  if (status === 'loading') return <section className="panel" aria-busy="true" aria-label="Analytics">
    <h2>Analytics</h2><p role="status">Loading profile analytics…</p>
  </section>;
  if (status === 'error') return <section className="panel" aria-label="Analytics">
    <h2>Analytics</h2><div role="alert"><p>{error || 'Analytics could not be loaded. Try again.'}</p>
      {onRetry && <button type="button" className="quiet" onClick={onRetry}>Retry analytics</button>}</div>
  </section>;
  if (!report) return <section className="panel" aria-label="Analytics">
    <h2>Analytics</h2><p>Select a profile to view its analytics.</p>
  </section>;
  return <section className="panel" aria-labelledby="analytics-heading">
    <div className="toolbar"><div><h2 id="analytics-heading">Analytics</h2>
      <p>Profile activity over the last {report.window_days} days.</p></div></div>
    <div className="two-col">
      <article className="fact"><h3>Jobs discovered</h3><strong>{report.jobs.total}</strong><p>Recorded for this profile.</p></article>
      <article className="fact"><h3>Applications created</h3><strong>{report.applications.total}</strong><p>Preparation records created in this window.</p></article>
      <article className="fact"><h3>Average match</h3><strong>{report.average_match.value === null ? 'Not enough recorded data' : `${report.average_match.value.toFixed(1)} / 100`}</strong><p>{report.average_match.sample_size} current-profile-version scores.</p></article>
      <RateCard title="Interview rate" rate={report.interview_rate} basis="user-reported pipeline outcomes"/>
      <RateCard title="Rejection rate" rate={report.rejection_rate} basis="user-reported pipeline outcomes"/>
      <RateCard title="ATS success rate" rate={report.ats_success_rate} basis="confirmed or unconfirmed submission outcomes"/>
      <RateCard title="Manual-intervention rate" rate={report.manual_intervention_rate} basis="applications with recorded attempts"/>
    </div>
    <div className="two-col">
      <Timeline title="Jobs over time" points={report.jobs.timeline}/>
      <Timeline title="Applications over time" points={report.applications.timeline}/>
    </div>
    <div className="two-col">
      <SourceTable title="Source effectiveness" rows={report.source_effectiveness}
        unattributedJobs={report.source_attribution_coverage.jobs_without_global_source}/>
      <SourceTable title="Company-source effectiveness" rows={report.company_source_effectiveness}
        unattributedJobs={report.source_attribution_coverage.jobs_without_company_source}/>
    </div>
    <section className="fact" aria-label="Salary distribution">
      <h3>Salary distribution</h3>
      {!report.salary_distribution.length ? <p className="muted">No jobs with a parseable salary are recorded in this window.</p> :
        <div className="table-scroll"><table>
          <thead><tr><th scope="col">Currency</th><th scope="col">Pay period</th><th scope="col">Jobs with salary</th><th scope="col">Observed range</th><th scope="col">Median midpoint</th></tr></thead>
          <tbody>{report.salary_distribution.map(row => <tr key={`${row.currency}:${row.period}`}>
            <th scope="row">{row.currency}</th><td>{row.period}</td><td>{row.sample_size}</td>
            <td>{amount(row.minimum, row.currency)} – {amount(row.maximum, row.currency)}</td>
            <td>{amount(row.median, row.currency)}</td>
          </tr>)}</tbody>
        </table></div>}
      <p className="muted">Salary values remain grouped by reported currency and pay period; values are not converted.</p>
    </section>
    <p className="muted">{report.attribution_note}</p>
  </section>;
}

export function AnalyticsConnected({profileId, request = defaultAnalyticsRequest}: {
  profileId: string;
  request?: AnalyticsRequest;
}) {
  const [status, setStatus] = useState<Status>('loading');
  const [report, setReport] = useState<AnalyticsReport | null>(null);
  const [error, setError] = useState('');
  const [retry, setRetry] = useState(0);

  useEffect(() => {
    let current = true;
    if (!profileId) {
      setReport(null);
      setStatus('ready');
      setError('');
      return () => { current = false; };
    }
    setStatus('loading');
    setError('');
    void request(`/profiles/${encodeURIComponent(profileId)}/analytics?days=90`)
      .then(value => {
        if (current) {
          setReport(value);
          setStatus('ready');
        }
      })
      .catch(reason => {
        if (current) {
          setReport(null);
          setError(reason instanceof Error ? reason.message : 'Analytics could not be loaded. Try again.');
          setStatus('error');
        }
      });
    return () => { current = false; };
  }, [profileId, request, retry]);

  return <AnalyticsDashboard status={status} report={report} error={error} onRetry={() => setRetry(value => value + 1)}/>;
}
