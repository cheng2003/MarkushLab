import { useCallback, useLayoutEffect, useMemo, useRef } from 'react'
import { captureWorkspaceSession } from '../services/api'

// Recheck before starting the next request in a multi-step operation. A late
// result must not resume work after the panel, its scope or the login changed.
export function useWorkspaceGuard(scope) {
  const owner = useMemo(() => ({ scope, sameSession: captureWorkspaceSession() }), [scope])
  const active = useRef(null)
  useLayoutEffect(() => {
    active.current = owner
    return () => {
      active.current = null
    }
  }, [owner])
  return useCallback(() => active.current === owner && owner.sameSession(), [owner])
}
