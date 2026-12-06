import { useEffect, useState } from 'react';
import { api } from './api';

type FirstDiscovery = {
  source: string | null;
  sources: string[];
  observed_at: string;
  tied: boolean;
};

type AuthoritativePosting = { source: string | null; authority: string };
type ApplicationSource = { source: string | null; application_state: string };
type JobAttribution = {
  job_id: string;
  title: string;
  company: string;
  first_discovered: FirstDiscovery | null;
  authoritative_posting: AuthoritativePosting | null;
  application_source: ApplicationSource | null;
};
type SourceSpeed = {
  source: string;
  observed_jobs: number;
  first_discoveries: number;
  tied_first_discoveries: number;
  compared_jobs: number;
  median_lag_seconds: number | null;
};
type SourceAttributionData = {
  profile_id: string;
  total_jobs: number;
  sampled_jobs: number;
  truncated: boolean;
  coverage: {
    total_jobs: number;
    sampled_jobs: number;
    first_discovered: number;
    authoritative_posting: number;
    application_source: number;
  };
  fastest_discovery: {
    compared_jobs: number;
    tied_jobs: number;
    leader: string | null;
    sources: SourceSpeed[];
  };
  jobs: JobAttribution[];
};

function timeLabel(value: string): string {
  const date = new Date(value);
  return Number.isNaN(date.valueOf()) ? 'Time unavailable' : date.toLocaleString();
}

export function SourceAttributionAnalytics({ profileId }: { profileId: string }) {
  const [data, setData] = useState<SourceAttributionData | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    if (!profileId) {
      setData(null);
      setLoading(false);
      setError('');
      return;
    }
    const controller = new AbortController();
    setData(null);
    setError('');
    setLoading(true);
    void api<SourceAttributionData>(
      `/analytics/source-attribution?profile_id=${encodeURIComponent(profileId)}`,
      { signal: controller.signal },
    ).then(result => {
      if (result.profile_id !== profileId) throw new Error('Analytics did not match the selected profile.');
      setData(result);
    }).catch(reason => {
      if (!controller.signal.aborted) {
        setError(reason instanceof Error ? reason.message : 'Source attribution analytics could not be loaded.');
      }
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [profileId]);

  return <section className="panel" aria-label="Source attribution analytics">
    <div className="toolbar"><div><h2>Source attribution</h2>
      <p>See where jobs were first observed, which saved posting was selected as authoritative, and which source matches the application route.</p>
    </div></div>
    {!profileId&&<p>Select a profile to view its application route attribution.</p>}
    {loading&&<p role="status">Loading source attribution…</p>}
    {error&&<p role="alert">{error}</p>}
    {data&&<>
      <p className="muted">Application attribution follows the selected saved route and state. A saved state does not confirm external submission. Discovery speed compares saved observations only for jobs seen by multiple named sources; equal observation times remain ties.</p>
      {data.truncated&&<p role="status">Showing a bounded sample of {data.sampled_jobs.toLocaleString()} of {data.total_jobs.toLocaleString()} jobs.</p>}
      <section aria-label="Discovery speed" className="panel">
        <h3>Discovery speed</h3>
        {data.fastest_discovery.compared_jobs===0
          ? <p>No jobs have observations from multiple named sources yet.</p>
          : <p>{data.fastest_discovery.leader
            ? `${data.fastest_discovery.leader} had the most first observations across ${data.fastest_discovery.compared_jobs} comparable jobs.`
            : `No single source leads across ${data.fastest_discovery.compared_jobs} comparable jobs.`}
            {' '}{data.fastest_discovery.tied_jobs} job(s) had tied first observations.</p>}
        {data.fastest_discovery.sources.length>0&&<div className="table-wrap"><table>
          <thead><tr><th>Source</th><th>Observed jobs</th><th>First observations</th><th>Tied first</th><th>Compared jobs</th><th>Median delay (minutes)</th></tr></thead>
          <tbody>{data.fastest_discovery.sources.map((source,index)=><tr key={`${source.source}-${index}`}>
            <th scope="row">{source.source}</th>
            <td>{source.observed_jobs}</td>
            <td>{source.first_discoveries}</td>
            <td>{source.tied_first_discoveries}</td>
            <td>{source.compared_jobs}</td>
            <td>{source.median_lag_seconds===null?'Unknown':Math.round(source.median_lag_seconds/60)}</td>
          </tr>)}</tbody>
        </table></div>}
      </section>
      <h3>Per-job attribution</h3>
      <p className="muted">Attribution coverage in this sample: first observed {data.coverage.first_discovered}, authoritative posting {data.coverage.authoritative_posting}, application route source {data.coverage.application_source}.</p>
      <div className="table-wrap"><table>
        <thead><tr><th>Job</th><th>First discovered</th><th>Authoritative posting</th><th>Selected application route source</th></tr></thead>
        <tbody>{data.jobs.map(job=><tr key={job.job_id}>
          <th scope="row">{job.title}<span className="muted"> · {job.company}</span></th>
          <td>{job.first_discovered
            ? <>{job.first_discovered.tied?'Tied: ':''}{job.first_discovered.source||job.first_discovered.sources.join(', ')}<span className="muted"> · {timeLabel(job.first_discovered.observed_at)}</span></>
            : 'Unknown'}</td>
          <td>{job.authoritative_posting
            ? `${job.authoritative_posting.source||'Unknown source'} · ${job.authoritative_posting.authority}`
            : 'Unknown'}</td>
          <td>{job.application_source
            ? `${job.application_source.source||'Unknown source'} · saved state ${job.application_source.application_state}`
            : 'No saved application route'}</td>
        </tr>)}</tbody>
      </table></div>
      {data.jobs.length===0&&<p>No saved jobs are available for attribution.</p>}
    </>}
  </section>;
}
