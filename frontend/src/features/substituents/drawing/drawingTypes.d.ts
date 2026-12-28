// Only fields used by the drawing decision model. The server validates the
// wire format, membership of IDs, and compatibility of the selected cuts.
export type Choices = Map<string, string>
export type Example = { option: string; previous?: boolean; demonstrate?: boolean }
export type Family = {
  key: string
  ids: string[]
  options: { key: string; suggested_ids?: string[]; assignments: Record<string, string[]> }[]
}
export type Plan = { id: string; options_by_id: Record<string, string> }
export type Batch = { strategy: string; ids: string[] }
export type FragmentPick = { fragment: string; cut: string; ids: string[]; replace_previous?: true }
export type DrawingChoice = { family: string; option: string; ids: string[] }

type SharedChoices = {
  excluded_ids: string[]
  undo_ids: string[]
  manual_ids?: string[]
  learned_ids?: string[]
  batches?: Batch[]
  fragment_picks?: FragmentPick[]
}

// The empty option in an individual pair is an explicit deferral.
// It survives a restore, but is never a selection in a preview.
export type DraftChoices = SharedChoices & {
  individual: [string, string][]
  position: string
  suspended_manual_ids?: string[]
  fragment_redo?: FragmentPick[]
}
export type DecisionDraft = DraftChoices & {
  expected_head: string | null
  job_id: string
  instruction: string
}

// useDrawingSave adds the job, expected head and scope option.
export type PreviewSelection = SharedChoices & {
  selections: DrawingChoice[]
  position_pick?: Batch
  lock: boolean
  instruction: string
}

export type DecisionState = {
  initial: Choices
  individual: Choices
  examples: Map<string, Example>
  position: string
  batches: Batch[]
  redo: Batch[]
  learned: Set<string>
  excluded: Set<string>
  undo: Set<string>
  lock: boolean
  fragments: { picks: FragmentPick[]; redo: FragmentPick[] }
}

export type SelectionInput = Pick<
  DecisionState,
  'excluded' | 'undo' | 'individual' | 'batches' | 'learned' | 'lock'
> & {
  fragments: {
    reserved: Set<string>
    options: Choices
    active: boolean
    picks: FragmentPick[]
    redo?: FragmentPick[]
  }
  plans: Map<string, Plan>
  examples?: DecisionState['examples']
  restored?: boolean
  families: Family[]
  auto: string[]
  instruction: string
}

export type Suggestion =
  | { type: 'position'; value: string; ids: string[] }
  | { type: 'comparison'; entries: [string, string][] }

export type DrawingAction =
  | Suggestion
  | { type: 'choose'; ids: string[]; option: string | null }
  | { type: 'exclude' | 'withdraw'; id: string }
  | { type: 'demonstrate'; id: string; checked: boolean }
  | { type: 'lock'; checked: boolean }
  | { type: 'resetIndividual'; taught: Choices }
  | { type: 'releaseHeld'; ids: string[]; taught: Choices }
  | { type: 'batch'; batch: Batch; redo?: Batch[] }
  | { type: 'applyFragment'; pick: FragmentPick; book: FragmentBook }
  | { type: 'reviseFragment'; pick: FragmentPick }
  | { type: 'replayFragment'; book: FragmentBook; held: Held }
  | { type: 'undoLesson' }
  | { type: 'undoBatch' }
  | { type: 'undoFragment' }
  | { type: 'resetFragments' }

export type Held = (id: string) => '' | 'undo' | 'excluded' | 'adopted' | 'held' | 'manual' | 'previous'
export type SourceRow = {
  id: string
  line: number
  state: 'available' | 'protected' | 'excluded' | 'previous' | 'adopted' | 'review' | 'mapping' | 'rebuild'
  previous_cut?: string
  reselectable?: boolean
  saved?: string
}
export type Cut = { id: string; options_by_id: Record<string, string[]> }
export type Fragment = { id: string; sites: string[]; rows: SourceRow[]; cuts: Cut[] }
export type FragmentBook = { fragments: Fragment[] }
export type GalleryItem = Omit<Fragment, 'cuts'> & { kind: string; saved?: Record<string, { id: string }> }
export type FragmentModel = {
  possible: Map<string, string[]>
  chosen: Map<string, FragmentPick>
  options: Choices
}
