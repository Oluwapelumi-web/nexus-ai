import { useCallback, useEffect, useRef, useState } from 'react'
import {
  getOwnerAgents,
  getOwnerCycle,
  getOwnerPerformance,
  getOwnerPortfolio,
  getOwnerPaperCycle,
  getOwnerCycleHistory,
  getOwnerSession,
  enrollOwnerDevice,
  revokeOwnerDevice,
  OwnerApiError,
  requestOwnerCycle,
  requestOwnerPaperCycle,
  requestOwnerBaselineAdjustment,
} from '../api/ownerApi'

const emptyPrivateData = {
  portfolio: null,
  performance: null,
  agents: null,
  cycle: null,
  paperCycle: null,
  cycleHistory: null,
  error: null,
  refreshing: false,
}

export default function useOwnerDashboard() {
  const [session, setSession] = useState({ status: 'checking', csrfToken: null, expiresAt: null })
  const [privateData, setPrivateData] = useState(emptyPrivateData)
  const [loginError, setLoginError] = useState(null)
  const [cycleSubmitting, setCycleSubmitting] = useState(false)
  const [paperCycleSubmitting, setPaperCycleSubmitting] = useState(false)
  const [baselineAdjustmentSubmitting, setBaselineAdjustmentSubmitting] = useState(false)
  const refreshInFlight = useRef(false)
  const mounted = useRef(false)
  const controllers = useRef(new Set())

  const clearSession = useCallback(() => {
    setSession({ status: 'signed_out', csrfToken: null, expiresAt: null })
    setPrivateData(emptyPrivateData)
  }, [])

  const refreshPrivateData = useCallback(async () => {
    if (session.status !== 'authenticated' || refreshInFlight.current) return
    refreshInFlight.current = true
    const controller = new AbortController()
    controllers.current.add(controller)
    setPrivateData((current) => ({ ...current, refreshing: true, error: null }))
    const results = await Promise.allSettled([
      getOwnerPortfolio({ signal: controller.signal }),
      getOwnerPerformance({ signal: controller.signal }),
      getOwnerAgents({ signal: controller.signal }),
      getOwnerCycle({ signal: controller.signal }),
      getOwnerPaperCycle({ signal: controller.signal }),
      getOwnerCycleHistory({ signal: controller.signal }),
    ])
    controllers.current.delete(controller)
    refreshInFlight.current = false
    if (!mounted.current || controller.signal.aborted) return

    const unauthorized = results.some((result) => (
      result.status === 'rejected' && result.reason instanceof OwnerApiError
      && result.reason.statusCode === 401
    ))
    if (unauthorized) {
      clearSession()
      setLoginError('This owner device is no longer registered. Pair it again to continue.')
      return
    }

    const keys = ['portfolio', 'performance', 'agents', 'cycle', 'paperCycle', 'cycleHistory']
    setPrivateData((current) => {
      const next = { ...current, refreshing: false, error: null }
      results.forEach((result, index) => {
        if (result.status === 'fulfilled') next[keys[index]] = result.value
        else next.error = 'Some private owner data could not be refreshed.'
      })
      return next
    })
  }, [clearSession, session.status])

  useEffect(() => {
    mounted.current = true
    const activeControllers = controllers.current
    const controller = new AbortController()
    activeControllers.add(controller)
    getOwnerSession({ signal: controller.signal })
      .then((result) => {
        if (!mounted.current || controller.signal.aborted) return
        setSession({
          status: result.authenticated ? 'authenticated' : 'signed_out',
          csrfToken: result.csrf_token ?? null,
          expiresAt: result.expires_at ?? null,
        })
      })
      .catch(() => {
        if (mounted.current && !controller.signal.aborted) {
          setSession({ status: 'unavailable', csrfToken: null, expiresAt: null })
        }
      })
      .finally(() => activeControllers.delete(controller))
    return () => {
      mounted.current = false
      for (const active of activeControllers) active.abort()
      activeControllers.clear()
    }
  }, [])

  useEffect(() => {
    if (session.status !== 'authenticated') return undefined
    const initialRefresh = setTimeout(refreshPrivateData, 0)
    const cycleStatus = privateData.cycle?.progress?.status
    const paperCycleStatus = privateData.paperCycle?.progress?.status
    const cycleRunning = ['RUNNING', 'QUEUED'].includes(cycleStatus)
      || ['RUNNING', 'QUEUED'].includes(paperCycleStatus)
    const interval = setInterval(refreshPrivateData, cycleRunning ? 2_000 : 30_000)
    return () => {
      clearTimeout(initialRefresh)
      clearInterval(interval)
    }
  }, [privateData.cycle?.progress?.status, privateData.paperCycle?.progress?.status, refreshPrivateData, session.status])

  const registerDevice = useCallback(async (code) => {
    setLoginError(null)
    try {
      const result = await enrollOwnerDevice(code)
      setSession({
        status: 'authenticated',
        csrfToken: result.csrf_token,
        expiresAt: result.expires_at,
      })
      return true
    } catch (error) {
      setLoginError(error.message || 'Owner device registration is unavailable.')
      return false
    }
  }, [])

  const signOut = useCallback(async () => {
    if (session.csrfToken) {
      try {
        await revokeOwnerDevice(session.csrfToken)
      } catch (error) {
        if (!(error instanceof OwnerApiError && error.statusCode === 401)) {
          setLoginError('Device revocation could not be confirmed. Please retry.')
          return false
        }
      }
    }
    clearSession()
    setLoginError(null)
    return true
  }, [clearSession, session.csrfToken])

  const runCycle = useCallback(async () => {
    if (!session.csrfToken || cycleSubmitting) return false
    setCycleSubmitting(true)
    setLoginError(null)
    try {
      await requestOwnerCycle(session.csrfToken)
      await refreshPrivateData()
      return true
    } catch (error) {
      if (error instanceof OwnerApiError && error.statusCode === 401) {
        clearSession()
        setLoginError('This owner device is no longer registered. Pair it again to continue.')
      } else {
        setLoginError(error.message || 'The intelligence cycle could not be started.')
      }
      return false
    } finally {
      setCycleSubmitting(false)
    }
  }, [clearSession, cycleSubmitting, refreshPrivateData, session.csrfToken])

  const runPaperCycle = useCallback(async () => {
    if (!session.csrfToken || paperCycleSubmitting) return false
    setPaperCycleSubmitting(true)
    setLoginError(null)
    try {
      await requestOwnerPaperCycle(session.csrfToken)
      await refreshPrivateData()
      return true
    } catch (error) {
      if (error instanceof OwnerApiError && error.statusCode === 401) {
        clearSession()
        setLoginError('This owner device is no longer registered. Pair it again to continue.')
      } else {
        setLoginError(error.message || 'The paper validation cycle could not be started.')
      }
      return false
    } finally {
      setPaperCycleSubmitting(false)
    }
  }, [clearSession, paperCycleSubmitting, refreshPrivateData, session.csrfToken])

  const adjustConfiguredBaseline = useCallback(async () => {
    if (!session.csrfToken || baselineAdjustmentSubmitting) return false
    setBaselineAdjustmentSubmitting(true)
    setLoginError(null)
    try {
      await requestOwnerBaselineAdjustment(session.csrfToken)
      await refreshPrivateData()
      return true
    } catch (error) {
      if (error instanceof OwnerApiError && error.statusCode === 401) {
        clearSession()
        setLoginError('This owner device is no longer registered. Pair it again to continue.')
      } else {
        setLoginError(error.message || 'The paper account baseline could not be adjusted.')
      }
      return false
    } finally {
      setBaselineAdjustmentSubmitting(false)
    }
  }, [baselineAdjustmentSubmitting, clearSession, refreshPrivateData, session.csrfToken])

  return {
    session,
    privateData,
    loginError,
    cycleSubmitting,
    paperCycleSubmitting,
    registerDevice,
    signOut,
    runCycle,
    runPaperCycle,
    adjustConfiguredBaseline,
    baselineAdjustmentSubmitting,
    refreshPrivateData,
  }
}
