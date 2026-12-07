'use strict';

const core = window.MJobsCompanionCore;
const byId = id => document.getElementById(id);
const originInput = byId('backend-origin');
const connectButton = byId('connect-button');
const profileSelect = byId('profile-select');
const captureFields = byId('capture-fields');
const matchButton = byId('match-button');
const saveButton = byId('save-button');
const resolution = byId('resolution-result');
const status = byId('status');
const loadContactButton = byId('load-contact-button');
const autofillFields = byId('autofill-fields');
const fillContactButton = byId('fill-contact-button');
const autofillStatus = byId('autofill-status');

const CONTACT_FIELD_CONTROLS = [
  { token: 'name', input: 'profile-name', check: 'use-name', limit: 200 },
  { token: 'given-name', input: 'profile-given-name', check: 'use-given-name', limit: 200 },
  { token: 'additional-name', input: 'profile-additional-name', check: 'use-additional-name', limit: 200 },
  { token: 'family-name', input: 'profile-family-name', check: 'use-family-name', limit: 200 },
  { token: 'email', input: 'profile-email', check: 'use-email', limit: 320 },
  { token: 'tel', input: 'profile-tel', check: 'use-tel', limit: 64 },
  { token: 'address-line1', input: 'profile-address-line1', check: 'use-address-line1', limit: 250 },
  { token: 'address-line2', input: 'profile-address-line2', check: 'use-address-line2', limit: 250 },
  { token: 'address-level2', input: 'profile-address-level2', check: 'use-address-level2', limit: 100 },
  { token: 'address-level1', input: 'profile-address-level1', check: 'use-address-level1', limit: 100 },
  { token: 'postal-code', input: 'profile-postal-code', check: 'use-postal-code', limit: 32 },
  { token: 'country-name', input: 'profile-country-name', check: 'use-country-name', limit: 100 },
];

let backendOrigin = '';
let profiles = [];
let capture = null;
let captureRequestId = '';
let matchState = 'NOT_CHECKED';

function setStatus(message) {
  status.textContent = message;
}

function selectedProfileId() {
  return profileSelect.value || '';
}

function resetContactReview() {
  autofillFields.hidden = true;
  for (const field of CONTACT_FIELD_CONTROLS) {
    byId(field.input).value = '';
    byId(field.check).checked = false;
  }
  autofillStatus.textContent = 'Review each value and choose which fields to fill.';
}

function hostPattern(origin) {
  return `${new URL(origin).protocol}//${new URL(origin).hostname}/*`;
}

async function apiRequest(path, options = {}) {
  if (!backendOrigin) throw new Error('Connect to your local MJobs workspace first.');
  const response = await fetch(`${backendOrigin}${path}`, {
    ...options,
    credentials: 'omit',
    cache: 'no-store',
    redirect: 'error',
    headers: { ...(options.headers || {}) },
    signal: AbortSignal.timeout(8000),
  });
  if (!response.ok) throw new Error(`MJobs returned HTTP ${response.status}.`);
  return response.json();
}

async function loadProfiles(preferredProfileId = '') {
  const result = await apiRequest('/profiles');
  profiles = Array.isArray(result.profiles) ? result.profiles : [];
  profileSelect.replaceChildren();
  const prompt = document.createElement('option');
  prompt.value = '';
  prompt.textContent = profiles.length ? 'Choose a career profile' : 'No profiles found';
  profileSelect.append(prompt);
  for (const profile of profiles) {
    if (!profile || typeof profile.id !== 'string') continue;
    const option = document.createElement('option');
    option.value = profile.id;
    option.textContent = typeof profile.name === 'string' ? profile.name : 'Career profile';
    profileSelect.append(option);
  }
  profileSelect.disabled = profiles.length === 0;
  loadContactButton.disabled = !profileSelect.value;
  if (profiles.some(profile => profile && profile.id === preferredProfileId)) {
    profileSelect.value = preferredProfileId;
  }
  loadContactButton.disabled = !profileSelect.value;
  if (profileSelect.value) await loadMaterials();
}

async function loadMaterials() {
  const profileId = selectedProfileId();
  const summary = byId('materials-summary');
  summary.textContent = 'Loading the profile material summary…';
  if (!profileId) {
    summary.textContent = 'Choose a profile to check whether it has current materials.';
    return;
  }
  try {
    const result = await apiRequest(`/profiles/${encodeURIComponent(profileId)}/document-library`);
    const uploaded = Array.isArray(result.uploaded) ? result.uploaded.length : 0;
    const generated = Array.isArray(result.generated) ? result.generated.length : 0;
    summary.textContent = `${uploaded} uploaded profile material${uploaded === 1 ? '' : 's'} and ${generated} generated application material${generated === 1 ? '' : 's'} available in MJobs. File contents stay in MJobs.`;
  } catch {
    summary.textContent = 'Could not read the profile material summary. Open MJobs to review materials.';
  }
}

function pageCaptureFunction() {
  const maxText = 50000;
  const scripts = [...document.querySelectorAll('script[type="application/ld+json"]')].slice(0, 20);
  const queue = [];
  for (const script of scripts) {
    if (script.textContent && script.textContent.length <= 300000) {
      try { queue.push(JSON.parse(script.textContent)); } catch { /* Ignore invalid page metadata. */ }
    }
  }
  let posting = null;
  let visited = 0;
  while (queue.length && visited < 500 && !posting) {
    const item = queue.shift();
    visited += 1;
    if (Array.isArray(item)) {
      queue.push(...item.slice(0, 50));
      continue;
    }
    if (!item || typeof item !== 'object') continue;
    const types = Array.isArray(item['@type']) ? item['@type'] : [item['@type']];
    if (types.some(type => typeof type === 'string' && type.toLowerCase() === 'jobposting')) {
      posting = item;
      break;
    }
    if (item['@graph'] && typeof item['@graph'] === 'object') queue.push(item['@graph']);
  }
  const htmlEntityCharacters = { nbsp: ' ', amp: '&', lt: '<', gt: '>', quot: '"', '#39': "'" };
  const text = value => {
    if (typeof value !== 'string') return '';
    return value
      .replace(/<(script|style|noscript|template)\b[^>]*>[\s\S]*?<\/\1\s*>/gi, ' ')
      .replace(/<[^>]{0,1000}>/g, ' ')
      .replace(/&(nbsp|amp|lt|gt|quot|#39);/gi, (_, entity) => htmlEntityCharacters[entity.toLowerCase()])
      .replace(/\s+/g, ' ')
      .trim()
      .slice(0, maxText);
  };
  const organization = posting && posting.hiringOrganization;
  const address = posting && posting.jobLocation && (Array.isArray(posting.jobLocation)
    ? posting.jobLocation[0] : posting.jobLocation);
  const postal = address && address.address;
  const locationText = postal && typeof postal === 'object'
    ? [postal.addressLocality, postal.addressRegion, postal.addressCountry]
      .filter(value => typeof value === 'string' && value.trim()).join(', ')
    : (typeof postal === 'string' ? postal : '');
  const selection = window.getSelection ? String(window.getSelection()).trim().slice(0, maxText) : '';
  const description = text(posting && posting.description) || selection;
  return {
    title: text(posting && posting.title) || text(document.querySelector('meta[property="og:title"]')?.content) || text(document.title),
    company: text(organization && organization.name),
    location: text(locationText),
    description,
    pageUrl: window.location.href,
    applicationUrl: '',
    extractionSource: posting ? 'JOBPOSTING_SCHEMA' : selection ? 'USER_SELECTED_TEXT' : 'PAGE_TITLE',
  };
}

function readCaptureForm() {
  return {
    ...capture,
    title: byId('job-title').value,
    company: byId('job-company').value,
    location: byId('job-location').value,
    description: byId('job-description').value,
    applicationUrl: byId('application-url').value,
  };
}

function invalidateMatch() {
  matchState = 'NOT_CHECKED';
  matchButton.disabled = false;
  saveButton.disabled = true;
  saveButton.textContent = 'Save reviewed capture to MJobs';
  resolution.textContent = 'Review the captured fields, then check MJobs for an existing canonical job.';
}

function installCapture(captured) {
  capture = { ...captured, pageUrl: core.cleanPageUrl(captured.pageUrl) };
  captureRequestId = crypto.randomUUID();
  byId('job-title').value = capture.title;
  byId('job-company').value = capture.company;
  byId('job-location').value = capture.location;
  byId('job-description').value = capture.description;
  byId('application-url').value = capture.applicationUrl;
  byId('source-note').textContent = capture.extractionSource === 'JOBPOSTING_SCHEMA'
    ? 'Source: page JobPosting structured data. Review these untrusted values before saving.'
    : capture.extractionSource === 'USER_SELECTED_TEXT'
      ? 'Source: text you selected on the page. Review these untrusted values before saving.'
      : 'Only the page title was available. Enter the missing details yourself before saving.';
  captureFields.hidden = false;
  matchButton.disabled = false;
  invalidateMatch();
}

async function loadContactProfile() {
  const profileId = selectedProfileId();
  if (!profileId || !backendOrigin) {
    setStatus('Connect to MJobs and select a profile first.');
    return;
  }
  loadContactButton.disabled = true;
  autofillStatus.textContent = 'Loading profile contact values for review…';
  try {
    const profile = await apiRequest(`/profiles/${encodeURIComponent(profileId)}`);
    if (selectedProfileId() !== profileId) return;
    const values = core.createSafeAutofillValues(profile);
    resetContactReview();
    for (const field of CONTACT_FIELD_CONTROLS) {
      byId(field.input).value = values[field.token] || '';
    }
    autofillFields.hidden = false;
    autofillStatus.textContent = 'Profile contact values loaded for review. Saved answers, career facts, and documents are ignored and are never filled.';
  } catch {
    if (selectedProfileId() === profileId) {
      resetContactReview();
      autofillStatus.textContent = 'Could not load this profile contact summary. No page fields were changed.';
    }
  } finally {
    loadContactButton.disabled = !selectedProfileId();
  }
}

function pageFillFunction(values) {
  const allowedTokens = new Set([
    'name', 'given-name', 'additional-name', 'family-name', 'email', 'tel',
    'address-line1', 'address-line2', 'address-level2', 'address-level1',
    'postal-code', 'country-name',
  ]);
  const expectedTypes = { email: ['email', 'text'], tel: ['tel', 'text'] };
  const sensitivePrompt = /\b(?:race|racial|ethnic(?:ity| origin| background)?|religion|religious affiliation|faith tradition|sex|gender(?: identity)?|sexual orientation|disabilit\w*|disabled|veteran|military service|citizenship|citizen|national origin|age|date of birth|birth date|marital status|voluntary demographics?|demographic information|visa|sponsorship|sponsor|criminal|conviction|attestation|attest|certification|certify|salary|compensation|non.?comp(?:ete|etition)|conflicts? of interest|drug test|background check|minimum age|age requirement|self-identification|captcha|one.?time code|security code|mfa|consent)\b|work authorization|authorized to work|legally eligible to work|legally able to work|served in the armed forces/i;
  const filled = [];
  const skipped = [];
  for (const input of document.querySelectorAll('input[autocomplete]')) {
    const autocomplete = input.getAttribute('autocomplete');
    const tokens = typeof autocomplete === 'string' ? autocomplete.trim().toLowerCase().split(/\s+/) : [];
    const token = tokens[tokens.length - 1];
    if (!allowedTokens.has(token) || !Object.hasOwn(values, token) || typeof values[token] !== 'string') continue;
    const value = values[token].trim();
    if (!value) continue;
    if (input.tagName !== 'INPUT' || input.disabled || input.readOnly || String(input.type).toLowerCase() === 'hidden'
        || String(input.value || '').trim() || (typeof input.getClientRects === 'function' && input.getClientRects().length === 0)) {
      skipped.push(token);
      continue;
    }
    const inputType = String(input.type || 'text').toLowerCase();
    const supportedTypes = expectedTypes[token] || ['text'];
    if (!supportedTypes.includes(inputType)) {
      skipped.push(token);
      continue;
    }
    const promptParts = [input.id, input.getAttribute('name'), input.getAttribute('aria-label')];
    for (const label of Array.from(input.labels || [])) promptParts.push(label.textContent);
    const labelledBy = input.getAttribute('aria-labelledby');
    if (labelledBy) {
      for (const id of labelledBy.split(/\s+/)) promptParts.push(document.getElementById(id)?.textContent);
    }
    const describedBy = input.getAttribute('aria-describedby');
    if (describedBy) {
      for (const id of describedBy.split(/\s+/)) promptParts.push(document.getElementById(id)?.textContent);
    }
    const fieldset = input.closest && input.closest('fieldset');
    promptParts.push(fieldset && fieldset.querySelector('legend')?.textContent);
    const prompt = promptParts.filter(part => typeof part === 'string').join(' ').slice(0, 4000);
    if (!prompt.trim() || sensitivePrompt.test(prompt)
        || /\?|\b(?:are you|do you|have you|will you|would you|please indicate whether)\b/i.test(prompt)) {
      skipped.push(token);
      continue;
    }
    const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(input), 'value')?.set;
    if (setter) setter.call(input, value);
    else input.value = value;
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.dispatchEvent(new Event('change', { bubbles: true }));
    filled.push(token);
  }
  return { filled, skipped };
}

async function fillSelectedContactFields() {
  if (autofillFields.hidden) return;
  const values = {};
  for (const field of CONTACT_FIELD_CONTROLS) {
    if (!byId(field.check).checked) continue;
    const value = byId(field.input).value.trim().slice(0, field.limit);
    if (value) values[field.token] = value;
  }
  if (!Object.keys(values).length) {
    autofillStatus.textContent = 'Choose at least one non-empty contact value to fill.';
    return;
  }
  fillContactButton.disabled = true;
  autofillStatus.textContent = 'Filling selected values into blank standard contact fields…';
  try {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    if (!tab || !Number.isInteger(tab.id) || !tab.url || !/^https?:\/\//i.test(tab.url)) {
      throw new Error('This browser page does not allow assisted fill.');
    }
    const result = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      func: pageFillFunction,
      args: [values],
    });
    const outcome = result && result[0] && result[0].result;
    if (!outcome || !Array.isArray(outcome.filled)) throw new Error('The page did not return fill results.');
    const count = outcome.filled.length;
    autofillStatus.textContent = count
      ? `Filled ${count} blank contact field${count === 1 ? '' : 's'}. Review them on the employer page; nothing was submitted.`
      : 'No eligible blank fields were filled. Existing, unsupported, hidden, unlabeled, and sensitive fields stay unchanged.';
  } catch {
    autofillStatus.textContent = 'Assisted fill was unavailable. No application was submitted.';
  } finally {
    fillContactButton.disabled = false;
  }
}

async function connect() {
  let candidate;
  try {
    candidate = core.validateBackendOrigin(originInput.value);
  } catch (error) {
    setStatus(error.message);
    return;
  }
  setStatus('Requesting local backend access…');
  const granted = await chrome.permissions.request({ origins: [hostPattern(candidate)] });
  if (!granted) {
    setStatus('Local backend access was not granted. No request was sent.');
    return;
  }
  backendOrigin = candidate;
  await chrome.storage.local.set({ backendOrigin });
  try {
    const saved = await chrome.storage.local.get('profileId');
    await loadProfiles(saved.profileId || '');
    setStatus('Connected to the local MJobs API.');
  } catch {
    setStatus('The local MJobs API could not be reached. Check the origin and server status.');
  }
}

async function captureCurrentPage() {
  setStatus('Reading the active page after your request…');
  try {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    if (!tab || !Number.isInteger(tab.id) || !tab.url || !/^https?:\/\//i.test(tab.url)) {
      throw new Error('This browser page does not allow capture.');
    }
    const result = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      func: pageCaptureFunction,
    });
    if (!result || !result[0] || !result[0].result) throw new Error('The page did not return capture fields.');
    installCapture(result[0].result);
    setStatus('Captured locally. Nothing has been sent to MJobs yet.');
  } catch (error) {
    setStatus(error && error.message === 'This browser page does not allow capture.'
      ? error.message
      : 'Page capture was unavailable. Click the companion toolbar action for this page, then try capture again.');
  }
}

async function findExistingJob() {
  if (!capture || !backendOrigin) {
    setStatus('Connect to MJobs and capture a page first.');
    return;
  }
  matchButton.disabled = true;
  saveButton.disabled = true;
  matchState = 'CHECKING';
  resolution.textContent = 'Checking saved MJobs jobs for one exact title and company match…';
  try {
    const current = readCaptureForm();
    const query = new URLSearchParams({ title: current.title.trim(), company: current.company.trim(), limit: '500' });
    const result = await apiRequest(`/jobs?${query.toString()}`);
    const resolved = core.resolveCanonicalJob(current, result.jobs);
    matchState = resolved.status;
    if (resolved.status === 'MATCH') {
      resolution.textContent = `Exact canonical match: ${resolved.job.title} · ${resolved.job.company || resolved.job.company_name} · ID ${resolved.job.id}. Use this existing MJobs job; no duplicate was saved.`;
    } else if (resolved.status === 'AMBIGUOUS') {
      resolution.textContent = 'More than one exact canonical match exists. Review the jobs in MJobs; this companion will not choose or save a duplicate.';
    } else if (resolved.status === 'INCOMPLETE') {
      resolution.textContent = 'MJobs returned the maximum lookup results. Review the jobs in MJobs; this companion will not assume a unique match or save a duplicate.';
    } else {
      resolution.textContent = 'No exact saved title and company match was found. You can save this reviewed page as a manual capture.';
    }
    saveButton.disabled = resolved.status !== 'NONE';
    matchButton.disabled = false;
    setStatus('Canonical job check complete.');
  } catch {
    matchState = 'ERROR';
    matchButton.disabled = false;
    saveButton.disabled = true;
    resolution.textContent = 'Could not check for an existing job. The capture was not saved.';
    setStatus('MJobs job lookup failed.');
  }
}

async function saveCapture() {
  if (!capture || !backendOrigin || matchState !== 'NONE') return;
  saveButton.disabled = true;
  try {
    let payload = core.createManualCapturePayload(readCaptureForm(), selectedProfileId(), captureRequestId);
    const fingerprintData = { ...payload };
    delete fingerprintData.request_id;
    const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(JSON.stringify(fingerprintData)));
    const fingerprint = [...new Uint8Array(digest)].map(byte => byte.toString(16).padStart(2, '0')).join('');
    const pending = (await chrome.storage.session.get('pendingCapture')).pendingCapture;
    if (pending && pending.fingerprint === fingerprint && typeof pending.requestId === 'string') {
      captureRequestId = pending.requestId;
    } else {
      captureRequestId = crypto.randomUUID();
      await chrome.storage.session.set({ pendingCapture: { fingerprint, requestId: captureRequestId } });
    }
    payload = core.createManualCapturePayload(readCaptureForm(), selectedProfileId(), captureRequestId);
    const result = await apiRequest('/jobs/manual', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const job = result.job;
    if (!job || typeof job.id !== 'string') throw new Error('The MJobs capture response was invalid.');
    await chrome.storage.session.remove('pendingCapture');
    resolution.textContent = `${result.created ? 'Saved' : 'Already saved'} as canonical MJobs job ${job.id}: ${job.title} · ${job.company || 'Company unverified'}. Page content remains untrusted and no employer page was fetched.`;
    setStatus('Capture saved to MJobs. No application was prepared or submitted.');
    saveButton.textContent = 'Capture saved';
  } catch (error) {
    saveButton.disabled = false;
    setStatus(error && error.message.startsWith('Review a title')
      ? error.message
      : 'MJobs could not save this capture. You can retry with the same request key.');
  }
}

connectButton.addEventListener('click', () => { void connect(); });
loadContactButton.addEventListener('click', () => { void loadContactProfile(); });
fillContactButton.addEventListener('click', () => { void fillSelectedContactFields(); });
byId('capture-button').addEventListener('click', () => { void captureCurrentPage(); });
matchButton.addEventListener('click', () => { void findExistingJob(); });
saveButton.addEventListener('click', () => { void saveCapture(); });
profileSelect.addEventListener('change', () => {
  void chrome.storage.local.set({ profileId: selectedProfileId() });
  resetContactReview();
  loadContactButton.disabled = !selectedProfileId();
  void loadMaterials();
});
for (const id of ['job-title', 'job-company', 'job-location', 'job-description', 'application-url']) {
  byId(id).addEventListener('input', invalidateMatch);
}

void chrome.storage.local.get('backendOrigin').then(saved => {
  if (typeof saved.backendOrigin === 'string') originInput.value = saved.backendOrigin;
});
