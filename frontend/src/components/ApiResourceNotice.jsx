function formatUpdatedAt(value) {
  if (!Number.isFinite(value)) return null
  return new Date(value).toLocaleTimeString()
}

export default function ApiResourceNotice({ resource }) {
  if (!resource) {
    return <p className="api-resource-note api-resource-unavailable">API resource is not configured.</p>
  }

  const payload = resource.payload
  const apiStatus = payload?.status ?? resource.status
  if (resource.stale) {
    return (
      <p className="api-resource-note api-resource-stale" role="status">
        Refresh failed. Showing the last response{formatUpdatedAt(resource.updatedAt) ? ` from ${formatUpdatedAt(resource.updatedAt)}` : ''}.
        {resource.error ? ` ${resource.error}` : ''}
      </p>
    )
  }

  if (resource.status === 'loading' && !payload) {
    return <p className="api-resource-note" role="status">Loading from NEXUS API…</p>
  }

  if (resource.error && !payload) {
    return <p className="api-resource-note api-resource-unavailable" role="alert">{resource.error}</p>
  }

  if (apiStatus === 'not_yet_run') {
    return <p className="api-resource-note" role="status">{payload?.reason ?? 'Not yet run.'}</p>
  }

  if (apiStatus === 'unavailable' || apiStatus === 'unavailable_not_retained') {
    const reason = payload?.reason ?? resource.reason ?? 'This data is unavailable.'
    return <p className="api-resource-note api-resource-unavailable" role="status">{reason}</p>
  }

  if (apiStatus === 'degraded') {
    return <p className="api-resource-note api-resource-stale" role="status">Backend reports degraded or disconnected market data; timestamps remain visible.</p>
  }

  if (apiStatus === 'not_yet_received') {
    return <p className="api-resource-note" role="status">Market stream is connected or configured, but no cached event has arrived yet.</p>
  }

  if (resource.refreshing && payload) {
    return <p className="api-resource-note" role="status">Refreshing · last response {formatUpdatedAt(resource.updatedAt) ?? 'time unavailable'}.</p>
  }

  return null
}
