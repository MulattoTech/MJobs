import { useId } from 'react';
import { JobRouteProvenance, type JobRouteProvenanceProps } from './job-route-provenance';
import { BulkSelectCheckbox } from './bulk-actions';

export type SelectableCardFooterItem = {
  text: string;
  className?: string;
};

export type SelectableCardProps = {
  jobId?: string;
  company: string;
  title: string;
  badge: string;
  badgeClassName?: string;
  summary: string;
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
  const footerId = `${cardId}-footer`;
  const provenanceId = `${cardId}-provenance`;
  const descriptionIds = [badgeId, summaryId];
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
    <span className="job-card-summary" id={summaryId}>{summary}</span>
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
