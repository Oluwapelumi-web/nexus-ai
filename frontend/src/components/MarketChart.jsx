import { useEffect, useRef } from 'react'
import { createChart, CandlestickSeries } from 'lightweight-charts'

function MarketChart({ candles = [] }) {
  const containerRef = useRef(null)
  const chartRef = useRef(null)
  const seriesRef = useRef(null)

  useEffect(() => {
    const container = containerRef.current
    if (!container) return

    const chart = createChart(container, {
      width: container.clientWidth,
      height: 320,
      layout: {
        background: { color: '#111613' },
        textColor: '#9aabc0',
      },
      grid: {
        vertLines: { color: '#202a23' },
        horzLines: { color: '#202a23' },
      },
      rightPriceScale: {
        borderColor: '#29332d',
      },
      timeScale: {
        borderColor: '#29332d',
        timeVisible: true,
      },
    })

    const series = chart.addSeries(CandlestickSeries, {
      upColor: '#48d7c0',
      downColor: '#f0787e',
      borderVisible: false,
      wickUpColor: '#48d7c0',
      wickDownColor: '#f0787e',
    })

    chartRef.current = chart
    seriesRef.current = series

    const observer = new ResizeObserver((entries) => {
      chart.applyOptions({
        width: entries[0].contentRect.width,
      })
    })

    observer.observe(container)

    return () => {
      observer.disconnect()
      chart.remove()
      chartRef.current = null
      seriesRef.current = null
    }
  }, [])

  useEffect(() => {
    if (!seriesRef.current) return
    if (candles.length === 0) {
      seriesRef.current.setData([])
      return
    }

    seriesRef.current.setData(candles)
    chartRef.current?.timeScale().fitContent()
  }, [candles])

  return (
    <div className="market-chart" style={{ position: 'relative' }}>
      <div ref={containerRef} />
      {candles.length === 0 && (
        <div
          style={{
            position: 'absolute',
            inset: 0,
            display: 'grid',
            placeItems: 'center',
            color: '#9aabc0',
            fontSize: '12px',
            pointerEvents: 'none',
          }}
        >
          No candle history is available for this interval.
        </div>
      )}
    </div>
  )
}

export default MarketChart
