import { useEffect, useMemo, useReducer, useState } from 'react'
import { api } from '../../../services/api'
import { initialChoices } from './drawingSelection'
import { activeIndividuals, decisionDraft, drawingReducer, initialDecisions } from './drawingDecisions'
import { resolveFragments } from './previewTasks'

function useFragmentBook(path, jobId, expectedHead, instruction, requested) {
  const [book, setBook] = useState(null)
  const [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    if (!requested || book) return
    const controller = new AbortController()
    setError('')
    api(path + '/fragment-choices', {
      method: 'POST', signal: controller.signal,
      body: {job_id: jobId, expected_head: expectedHead, instruction: instruction || ''},
    }).then(value => {
      if (!controller.signal.aborted) setBook(value)
    }).catch(reason => {
      if (!controller.signal.aborted) setError(reason.message)
    })
    return () => controller.abort()
  }, [path, jobId, expectedHead, instruction, requested, book, attempt])
  return {book, error, retry: () => setAttempt(previous => previous + 1)}
}

export function useDrawingDecisions(path, expectedHead, trial, startOpen) {
  const {jobId, instruction, result} = trial
  const taught = useMemo(() => initialChoices(result.families), [result.families])
  const [decisions, dispatch] = useReducer(drawingReducer, {trial, taught}, initialDecisions)
  const {picks, redo} = decisions.fragments
  const [open, setOpen] = useState(!!(startOpen || picks.length || redo.length))
  const requested = open || !!picks.length || !!redo.length
  const catalog = useFragmentBook(path, jobId, expectedHead, instruction, requested)
  const {book} = catalog
  const current = useMemo(() => resolveFragments(book, picks), [book, picks])
  const reserved = useMemo(() => new Set(picks.flatMap(pick => pick.ids)), [picks])
  const draft = useMemo(() => decisionDraft(decisions, expectedHead, jobId, instruction),
    [decisions, expectedHead, jobId, instruction])
  const fragments = {
    ...catalog, open, setOpen, picks, redo, reserved,
    active: !!picks.length, invalid: !current,
    options: current?.options || new Map(),
    possible: current?.possible || new Map(),
    chosen: current?.chosen || new Map(),
    apply: pick => dispatch({type: 'applyFragment', pick, book}),
    revise: pick => dispatch({type: 'reviseFragment', pick}),
    undo: () => dispatch({type: 'undoFragment'}),
    replay: held => dispatch({type: 'replayFragment', book, held}),
    reset: () => dispatch({type: 'resetFragments'}),
  }
  const individual = useMemo(
    () => activeIndividuals(decisions.individual, picks),
    [decisions.individual, picks],
  )
  return { decisions: { ...decisions, individual }, dispatch, draft, taught, fragments }
}
