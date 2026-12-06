import taxonomyJson from '../../../contracts/semantic_field_taxonomy.v1.json';

type TaxonomyField = {
  id: string;
  classification: 'standard' | 'sensitive';
  offline_allowed: boolean;
  aliases: string[];
};

type Taxonomy = {
  schema: string;
  version: number;
  offline_policy: {
    opt_in_required: boolean;
    verified_entries_only: boolean;
    max_cache_entries: number;
    max_cache_bytes: number;
    max_value_characters: number;
    max_age_seconds: number;
  };
  fields: TaxonomyField[];
};

const taxonomy = taxonomyJson as unknown as Taxonomy;
const TAXONOMY_SCHEMA = 'mjobs.semantic-field-taxonomy';
const TAXONOMY_VERSION = 1;
const METADATA_SOURCES = [
  'labels', 'label', 'name', 'id', 'placeholder', 'aria_label', 'ariaLabel',
  'nearby_text', 'nearbyText', 'section_heading', 'sectionHeading',
  'fieldset_legend', 'fieldsetLegend',
] as const;

export type SemanticFieldMatch = {
  field_id: string;
  contract_version: number;
  classification: 'standard' | 'sensitive';
  offline_eligible: boolean;
  online_suggestion_requires_review: boolean;
};

export type OfflineCacheEntry = {
  field_id: string;
  value: string;
  verified: true;
  captured_at_ms: number;
};

function normalize(value: string): string {
  return value.normalize('NFKD').replace(/[\u0300-\u036f]/g, '')
    .toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim();
}

function taxonomyFields(): TaxonomyField[] {
  if (taxonomy.schema !== TAXONOMY_SCHEMA || taxonomy.version !== TAXONOMY_VERSION
    || !Array.isArray(taxonomy.fields) || !taxonomy.offline_policy
    || taxonomy.offline_policy.opt_in_required !== true
    || taxonomy.offline_policy.verified_entries_only !== true
    || !Number.isInteger(taxonomy.offline_policy.max_cache_entries)
    || !Number.isInteger(taxonomy.offline_policy.max_cache_bytes)
    || !Number.isInteger(taxonomy.offline_policy.max_value_characters)
    || !Number.isInteger(taxonomy.offline_policy.max_age_seconds)
    || Object.values(taxonomy.offline_policy).some(value => typeof value === 'number' && value < 1)) return [];
  return taxonomy.fields.filter(field => typeof field?.id === 'string'
    && (field.classification === 'standard' || field.classification === 'sensitive')
    && typeof field.offline_allowed === 'boolean'
    && Array.isArray(field.aliases)
    && (!field.offline_allowed || field.classification === 'standard'));
}

function matchMetadata(metadata: unknown): TaxonomyField | null {
  if (!metadata || typeof metadata !== 'object' || Array.isArray(metadata)) return null;
  const record = metadata as Record<string, unknown>;
  const values: string[] = [];
  for (const source of METADATA_SOURCES) {
    const value = record[source];
    if (typeof value === 'string') values.push(value);
    else if (Array.isArray(value)) values.push(...value.filter((item): item is string => typeof item === 'string'));
  }

  const matchedIds = new Set<string>();
  const fields = taxonomyFields();
  for (const value of values) {
    const text = normalize(value);
    if (!text) continue;
    const padded = ` ${text} `;
    const bestById = new Map<string, number>();
    for (const field of fields) {
      let bestLength = 0;
      for (const alias of field.aliases) {
        const normalizedAlias = normalize(alias);
        if (normalizedAlias && padded.includes(` ${normalizedAlias} `)) {
          bestLength = Math.max(bestLength, normalizedAlias.split(' ').length);
        }
      }
      if (bestLength > 0) bestById.set(field.id, bestLength);
    }
    const longest = Math.max(0, ...bestById.values());
    for (const [id, length] of bestById) if (length === longest && length > 0) matchedIds.add(id);
  }

  if (matchedIds.size !== 1) return null;
  return fields.find(field => field.id === [...matchedIds][0]) || null;
}

export function mapSemanticFormFields(metadata: unknown): Array<SemanticFieldMatch | null> {
  if (!Array.isArray(metadata) || metadata.length > 100) return [];
  const fields = taxonomyFields();
  return metadata.map(item => {
    const field = matchMetadata(item);
    if (!field || !fields.includes(field)) return null;
    return {
      field_id: field.id,
      contract_version: TAXONOMY_VERSION,
      classification: field.classification,
      offline_eligible: field.offline_allowed && field.classification === 'standard',
      online_suggestion_requires_review: field.classification === 'sensitive',
    };
  });
}

export function resolveOfflineCachedFields(
  cache: unknown,
  optedIn: boolean,
  nowMs: number = Date.now(),
): Array<{ field_id: string; value: string }> {
  if ((taxonomy.offline_policy.opt_in_required && optedIn !== true)
    || !Number.isFinite(nowMs) || nowMs < 0
    || !cache || typeof cache !== 'object' || Array.isArray(cache)) return [];

  let cacheBytes: number;
  try {
    cacheBytes = new TextEncoder().encode(JSON.stringify(cache)).byteLength;
  } catch {
    return [];
  }
  if (cacheBytes > taxonomy.offline_policy.max_cache_bytes) return [];

  const record = cache as { contract?: unknown; contract_version?: unknown; entries?: unknown };
  if (record.contract !== TAXONOMY_SCHEMA || record.contract_version !== TAXONOMY_VERSION
    || !Array.isArray(record.entries)
    || record.entries.length > taxonomy.offline_policy.max_cache_entries) return [];

  const fields = taxonomyFields();
  const knownFields = new Map(fields.map(field => [field.id, field]));
  const counts = new Map<string, number>();
  for (const candidate of record.entries) {
    if (candidate && typeof candidate === 'object' && !Array.isArray(candidate)) {
      const fieldId = (candidate as Record<string, unknown>).field_id;
      if (typeof fieldId === 'string') counts.set(fieldId, (counts.get(fieldId) || 0) + 1);
    }
  }

  const selected: Array<{ field_id: string; value: string }> = [];
  for (const candidate of record.entries) {
    if (!candidate || typeof candidate !== 'object' || Array.isArray(candidate)) continue;
    const entry = candidate as Record<string, unknown>;
    if (typeof entry.field_id !== 'string' || counts.get(entry.field_id) !== 1
      || typeof entry.value !== 'string' || !entry.value.trim()
      || entry.value.length > taxonomy.offline_policy.max_value_characters
      || (taxonomy.offline_policy.verified_entries_only && entry.verified !== true)
      || typeof entry.captured_at_ms !== 'number' || !Number.isFinite(entry.captured_at_ms)
      || entry.captured_at_ms < 0 || entry.captured_at_ms > nowMs
      || nowMs - entry.captured_at_ms > taxonomy.offline_policy.max_age_seconds * 1_000) continue;
    const field = knownFields.get(entry.field_id);
    if (!field?.offline_allowed || field.classification !== 'standard') continue;
    selected.push({ field_id: field.id, value: entry.value.trim() });
  }
  return selected;
}
