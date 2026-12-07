import { useId } from 'react';
import { JobRouteProvenance, type JobRouteProvenanceProps } from './job-route-provenance';
import { BulkSelectCheckbox } from './bulk-actions';

export type SelectableCardFooterItem = {
  text: string;
  className?: string;
};

export type SelectableCardMetadataField = {
  label: string;
  value: string;
};

export type SelectableCardProps = {
  jobId?: string;
  company: string;
  title: string;
  badge: string;
  badgeClassName?: string;
  summary: string;
  metadataFields?: readonly SelectableCardMetadataField[];
  badges?: readonly string[];
  footerItems?: readonly SelectableCardFooterItem[];
  provenance?: JobRouteProvenanceProps;
  selected?: boolean;
  bulkSelection?: {
    id: string;
    selected: boolean;
    disabled: boolean;
    onChange: (selected: boolean) => void;
  };
  onActivate: () => void;
};

export function SelectableCard({
  jobId,
  company,
  title,
  badge,
  badgeClassName,
  summary,
  metadataFields = [],
  badges = [],
  footerItems = [],
  provenance,
  selected = false,
  bulkSelection,
  onActivate,
}: SelectableCardProps) {
  const cardId = useId();
  const companyId = `${cardId}-company`;
  const titleId = `${cardId}-title`;
  const badgeId = `${cardId}-badge`;
  const summaryId = `${cardId}-summary`;
  const metadataId = `${cardId}-metadata`;
  const badgesId = `${cardId}-badges`;
  const footerId = `${cardId}-footer`;
  const provenanceId = `${cardId}-provenance`;
  const descriptionIds = [badgeId];
  if (summary) descriptionIds.push(summaryId);
  if (metadataFields.length > 0) descriptionIds.push(metadataId);
  if (badges.length > 0) descriptionIds.push(badgesId);
  if (footerItems.length > 0) descriptionIds.push(footerId);
  if (provenance) descriptionIds.push(provenanceId);

  const card = <button
    type="button"
    data-job-id={jobId}
    className={`job-card${selected ? ' selected' : ''}`}
    aria-labelledby={`${companyId} ${titleId}`}
    aria-describedby={descriptionIds.join(' ')}
    onClick={onActivate}
  >
    <span className="card-top">
      <span className="eyebrow" id={companyId}>{company}</span>
      <span className={badgeClassName} id={badgeId}>{badge}</span>
    </span>
    <span className="job-card-title" id={titleId}>{title}</span>
    {summary && <span className="job-card-summary" id={summaryId}>{summary}</span>}
    {metadataFields.length > 0 && <span className="job-card-fields" id={metadataId}>
      {metadataFields.map(({label, value}) => <span className="job-card-field" key={label}>
        <span className="job-card-field-label">{label}</span>
        <span className="job-card-field-value">{value}</span>
      </span>)}
    </span>}
    {badges.length > 0 && <span className="job-card-badges" id={badgesId}>
      {badges.map(badge => <span className="tag job-card-badge" key={badge}>{badge}</span>)}
    </span>}
    {footerItems.length > 0 && <span className="card-foot" id={footerId}>
      {footerItems.map((item, index) => <span className={item.className} key={`${item.text}-${index}`}>{item.text}</span>)}
    </span>}
    {provenance && <span id={provenanceId}><JobRouteProvenance {...provenance} /></span>}
  </button>;

  if (!bulkSelection) return card;
  return <div className="bulk-selectable-card">
    <BulkSelectCheckbox
      id={bulkSelection.id}
      label={`${company} ${title}`}
      selected={bulkSelection.selected}
      disabled={bulkSelection.disabled}
      onChange={(_, next) => bulkSelection.onChange(next)}
    />
    {card}
  </div>;
}
