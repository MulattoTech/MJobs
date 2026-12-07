export type BulkActionOutcome =
  | { id: string; ok: true }
  | { id: string; ok: false; error: string };

export type BulkApplicationStatus =
  | ''
  | 'SAVED'
  | 'READY'
  | 'APPLIED'
  | 'RECRUITER_CONTACT'
  | 'INTERVIEW'
  | 'TECHNICAL_INTERVIEW'
  | 'FINAL_INTERVIEW'
  | 'OFFER'
  | 'REJECTED'
  | 'WITHDRAWN'
  | '__CLEAR__';

type BulkSelectCheckboxProps = {
  id: string;
  label: string;
  selected: boolean;
  disabled: boolean;
  onChange: (id: string, selected: boolean) => void;
};

export function BulkSelectCheckbox({ id, label, selected, disabled, onChange }: BulkSelectCheckboxProps) {
  return <label className="bulk-select">
    <input
      type="checkbox"
      aria-label={`Select ${label} for bulk actions`}
      checked={selected}
      disabled={disabled}
      onChange={event => onChange(id, event.target.checked)}
    />
    <span>Select</span>
  </label>;
}

type BulkJobActionsProps = {
  selectedJobIds: readonly string[];
  profileAvailable: boolean;
  disabled: boolean;
  onSave: (jobIds: string[]) => void;
  onHide: (jobIds: string[]) => void;
  onQueueApplications: (jobIds: string[]) => void;
};

export function BulkJobActions({
  selectedJobIds,
  profileAvailable,
  disabled,
  onSave,
  onHide,
  onQueueApplications,
}: BulkJobActionsProps) {
  const actionable = selectedJobIds.length > 0 && profileAvailable && !disabled;
  const ids = [...selectedJobIds];

  return <section className="bulk-actions" aria-label="Bulk job actions">
    <div>
      <strong>{selectedJobIds.length} jobs selected</strong>
      <p>Queueing creates application drafts and prepares documents. It does not submit applications.</p>
    </div>
    <div className="bulk-action-buttons">
      <button type="button" disabled={!actionable} onClick={() => onSave(ids)}>Save selected jobs</button>
      <button type="button" disabled={!actionable} onClick={() => onHide(ids)}>Hide selected jobs</button>
      <button type="button" disabled={!actionable} onClick={() => onQueueApplications(ids)}>Queue applications for selected jobs</button>
    </div>
  </section>;
}

type BulkApplicationActionsProps = {
  selectedApplicationIds: readonly string[];
  profileAvailable: boolean;
  disabled: boolean;
  status: BulkApplicationStatus;
  onStatusChange: (status: BulkApplicationStatus) => void;
  onGenerateDocuments: (applicationIds: string[]) => void;
  onChangeStatus: (applicationIds: string[], status: Exclude<BulkApplicationStatus, ''>) => void;
};

const applicationStatusOptions: readonly { value: Exclude<BulkApplicationStatus, '' | '__CLEAR__'>; label: string }[] = [
  { value: 'SAVED', label: 'Saved' },
  { value: 'READY', label: 'Ready' },
  { value: 'APPLIED', label: 'Applied (reported by you)' },
  { value: 'RECRUITER_CONTACT', label: 'Recruiter contact' },
  { value: 'INTERVIEW', label: 'Interview' },
  { value: 'TECHNICAL_INTERVIEW', label: 'Technical interview' },
  { value: 'FINAL_INTERVIEW', label: 'Final interview' },
  { value: 'OFFER', label: 'Offer' },
  { value: 'REJECTED', label: 'Rejected' },
  { value: 'WITHDRAWN', label: 'Withdrawn' },
];

export function BulkApplicationActions({
  selectedApplicationIds,
  profileAvailable,
  disabled,
  status,
  onStatusChange,
  onGenerateDocuments,
  onChangeStatus,
}: BulkApplicationActionsProps) {
  const hasSelection = selectedApplicationIds.length > 0 && profileAvailable && !disabled;
  const ids = [...selectedApplicationIds];
  const statusReady = status !== '' && hasSelection;

  return <section className="bulk-actions" aria-label="Bulk application actions">
    <div>
      <strong>{selectedApplicationIds.length} applications selected</strong>
      <p>Statuses are manual reports. Document regeneration keeps earlier revisions and history; nothing is submitted.</p>
    </div>
    <div className="bulk-action-buttons">
      <button type="button" disabled={!hasSelection} onClick={() => onGenerateDocuments(ids)}>Generate documents for selected applications</button>
      <label className="bulk-status-select">
        Change selected status
        <select
          aria-label="Bulk application status"
          value={status}
          disabled={!hasSelection}
          onChange={event => onStatusChange(event.target.value as BulkApplicationStatus)}
        >
          <option value="">Choose a status</option>
          <option value="__CLEAR__">Not tracked</option>
          {applicationStatusOptions.map(option => <option value={option.value} key={option.value}>{option.label}</option>)}
        </select>
      </label>
      <button
        type="button"
        disabled={!statusReady}
        onClick={() => { if (status) onChangeStatus(ids, status); }}
      >Change status for selected applications</button>
    </div>
  </section>;
}

export async function runBulkAction(
  ids: readonly string[],
  perform: (id: string) => Promise<void>,
): Promise<BulkActionOutcome[]> {
  const outcomes: BulkActionOutcome[] = [];
  for (const id of new Set(ids)) {
    try {
      await perform(id);
      outcomes.push({ id, ok: true });
    } catch (error) {
      outcomes.push({
        id,
        ok: false,
        error: error instanceof Error ? error.message : String(error),
      });
    }
  }
  return outcomes;
}
