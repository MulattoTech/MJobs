(function attachCompanionCore(root) {
  'use strict';

  const MAX_CAPTURE_TEXT = 50_000;
  const SECRET_QUERY_KEY = /(?:token|session|auth|password|secret|credential|access[_-]?key|api[_-]?key|authorization|cookie|jwt|csrf|xsrf|signature|(?:^|[_-])sig(?:$|[_-]))/i;
  const SECRET_PATH_SEGMENTS = new Set(['token', 'session', 'auth', 'password', 'secret', 'credential', 'access_key']);

  function validateBackendOrigin(value) {
    if (typeof value !== 'string' || !value.trim()) {
      throw new Error('Enter a loopback MJobs API origin.');
    }
    let parsed;
    try {
      parsed = new URL(value.trim());
    } catch {
      throw new Error('Enter a valid loopback MJobs API origin.');
    }
    if (parsed.protocol !== 'http:' || !['localhost', '127.0.0.1'].includes(parsed.hostname)
        || parsed.username || parsed.password || parsed.pathname !== '/' || parsed.search || parsed.hash) {
      throw new Error('Only an HTTP localhost or 127.0.0.1 origin is allowed.');
    }
    return parsed.origin;
  }

  function cleanPageUrl(value) {
    let parsed;
    try {
      parsed = new URL(value);
    } catch {
      throw new Error('The captured page URL is invalid.');
    }
    if (!['http:', 'https:'].includes(parsed.protocol) || !parsed.hostname || parsed.username || parsed.password) {
      throw new Error('Only public HTTP or HTTPS job pages can be captured.');
    }
    for (const key of [...parsed.searchParams.keys()]) {
      if (SECRET_QUERY_KEY.test(key)) parsed.searchParams.delete(key);
    }
    const segments = parsed.pathname.split('/');
    for (let index = 0; index < segments.length - 1; index += 1) {
      let segment;
      try { segment = decodeURIComponent(segments[index]).toLowerCase(); } catch { segment = ''; }
      if (SECRET_PATH_SEGMENTS.has(segment)) segments[index + 1] = '[REDACTED]';
    }
    parsed.pathname = segments.join('/');
    parsed.hash = '';
    return parsed.toString();
  }

  function normalized(value) {
    return typeof value === 'string'
      ? value.normalize('NFKC').trim().replace(/\s+/g, ' ').toLocaleLowerCase()
      : '';
  }

  function resolveCanonicalJob(capture, jobs) {
    const title = normalized(capture && capture.title);
    const company = normalized(capture && capture.company);
    if (!title || !company || !Array.isArray(jobs)) return { status: 'INCOMPLETE' };
    if (jobs.length >= 500) return { status: 'INCOMPLETE' };
    if (jobs.some(job => !job || typeof job.id !== 'string' || typeof job.title !== 'string'
        || typeof (job.company || job.company_name) !== 'string')) {
      return { status: 'INCOMPLETE' };
    }
    const matches = jobs.filter(job => normalized(job && job.title) === title
      && normalized(job && (job.company || job.company_name)) === company);
    if (matches.length === 1) return { status: 'MATCH', job: matches[0] };
    if (matches.length > 1) return { status: 'AMBIGUOUS' };
    return { status: 'NONE' };
  }

  function createManualCapturePayload(capture, profileId, requestId) {
    const title = typeof capture.title === 'string' ? capture.title.trim() : '';
    const company = typeof capture.company === 'string' ? capture.company.trim() : '';
    const description = typeof capture.description === 'string' ? capture.description.trim() : '';
    const location = typeof capture.location === 'string' && capture.location.trim()
      ? capture.location.trim()
      : 'Unknown';
    if (!requestId || requestId.trim() !== requestId || requestId.length > 64) {
      throw new Error('The capture request key is invalid.');
    }
    if (!title || title.length > 500 || !company || company.length > 200
        || !description || description.length > MAX_CAPTURE_TEXT || location.length > 1000) {
      throw new Error('Review a title, company, and description within the MJobs field limits.');
    }
    const pageUrl = cleanPageUrl(capture.pageUrl);
    const applicationUrl = typeof capture.applicationUrl === 'string' && capture.applicationUrl.trim()
      ? cleanPageUrl(capture.applicationUrl.trim())
      : null;
    const pageHostname = new URL(pageUrl).hostname;
    const extractionSource = ['JOBPOSTING_SCHEMA', 'USER_SELECTED_TEXT', 'PAGE_TITLE'].includes(capture.extractionSource)
      ? capture.extractionSource
      : 'UNKNOWN';
    return {
      request_id: requestId,
      title,
      company,
      description,
      location,
      remote_type: 'UNKNOWN',
      reference_url: pageUrl,
      application_url: applicationUrl,
      profile_id: profileId || null,
      discovery_origin: pageHostname,
      source_details: {
        capture_method: 'BROWSER_COMPANION',
        extraction_source: extractionSource,
      },
    };
  }

  const api = { cleanPageUrl, createManualCapturePayload, resolveCanonicalJob, validateBackendOrigin };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  root.MJobsCompanionCore = api;
})(globalThis);
