import { useEffect, useState } from 'react'

export default function useMarketStream() {
  const [marketData, setMarketData] = useState({})
  const [candles, setCandles] = useState([])
  const [connectionStatus, setConnectionStatus] = useState('connecting')

  useEffect(() => {
    let socket
    let retryTimer
    let retryDelay = 1000
    let stopped = false

    function connect() {
      if (stopped) return

      setConnectionStatus('connecting')

      const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
      socket = new WebSocket(`${protocol}//${window.location.host}/ws/market`)

      socket.onopen = () => {
        retryDelay = 1000
        setConnectionStatus('connected')
      }

      socket.onmessage = (message) => {
        try {
          const event = JSON.parse(message.data)

          if (event.type === 'ticker') {
            setMarketData((current) => ({
              ...current,
              [event.symbol]: event,
            }))
            setConnectionStatus('live')
          }

          if (
            event.type === 'kline' &&
            event.symbol === 'BTCUSDT' &&
            event.interval === '1m'
          ) {
            setCandles((current) => {
              const updated = [
                ...current.filter((item) => item.time !== event.candle.time),
                event.candle,
              ]

              return updated
                .sort((a, b) => a.time - b.time)
                .slice(-300)
            })
            setConnectionStatus('live')
          }
        } catch {
          console.error('Rejected invalid NEXUS market event')
        }
      }

      socket.onclose = () => {
        if (stopped) return

        setConnectionStatus('disconnected')
        retryTimer = setTimeout(connect, retryDelay)
        retryDelay = Math.min(retryDelay * 2, 30000)
      }

      socket.onerror = () => {
        socket.close()
      }
    }

    connect()

    return () => {
      stopped = true
      clearTimeout(retryTimer)
      socket?.close()
    }
  }, [])

  return { marketData, candles, connectionStatus }
}
