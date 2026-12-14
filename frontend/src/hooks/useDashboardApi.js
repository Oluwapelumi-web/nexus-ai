import { useCallback, useEffect, useRef, useState } from 'react'
import {
  DASHBOARD_ENDPOINTS,
  failedResource,
  requestDashboardEndpoint,
  successfulResource,
} from '../api/dashboardApi'

export const DASHBOARD_POLL_INTERVAL_MS = 30_000
export const DASHBOARD_REQUEST_TIMEOUT_MS = 8_000

const initialResource = () => ({
  status: 'loading',
  payload: null,
  data: null,
  reason: null,
  error: null,
  updatedAt: null,
  failedAt: null,
  refreshing: false,
  stale: false,
})

function initialResources() {
  return Object.fromEntries(
    Object.keys(DASHBOARD_ENDPOINTS).map((key) => [key, initialResource()]),
  )
}

export default function useDashboardApi() {
  const [resources, setResources] = useState(initialResources)
  const inFlight = useRef(null)
  const mounted = useRef(false)
  const lifecycle = useRef(0)
  const controllers = useRef(new Set())

  const refreshAll = useCallback(async (requestedGeneration) => {
    const generation = typeof requestedGeneration === 'number'
      ? requestedGeneration
      : lifecycle.current
    if (inFlight.current === generation) return
    inFlight.current = generation

    setResources((current) => Object.fromEntries(
      Object.entries(current).map(([key, resource]) => [key, {
        ...resource,
        status: resource.payload ? resource.status : 'loading',
        refreshing: true,
      }]),
    ))

    await Promise.all(Object.entries(DASHBOARD_ENDPOINTS).map(async ([key, path]) => {
      const controller = new AbortController()
      controllers.current.add(controller)
      const timeout = setTimeout(() => controller.abort(), DASHBOARD_REQUEST_TIMEOUT_MS)
      try {
        const payload = await requestDashboardEndpoint(path, { signal: controller.signal })
        if (mounted.current && lifecycle.current === generation) {
          setResources((current) => ({
            ...current,
            [key]: successfulResource(payload),
          }))
        }
      } catch (error) {
        if (!mounted.current || lifecycle.current !== generation) return
        const failure = error?.name === 'AbortError'
          ? new Error('NEXUS API request timed out.')
          : error
        setResources((current) => ({
          ...current,
          [key]: failedResource(current[key], failure),
        }))
      } finally {
        clearTimeout(timeout)
        controllers.current.delete(controller)
      }
    }))

    if (inFlight.current === generation) inFlight.current = null
  }, [])

  useEffect(() => {
    mounted.current = true
    const generation = ++lifecycle.current
    const activeControllers = controllers.current
    refreshAll(generation)
    const interval = setInterval(() => refreshAll(generation), DASHBOARD_POLL_INTERVAL_MS)
    return () => {
      mounted.current = false
      lifecycle.current += 1
      clearInterval(interval)
      for (const controller of activeControllers) controller.abort()
      activeControllers.clear()
    }
  }, [refreshAll])

  return { resources, refreshAll }
}
