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
        background: { color: '#101925' },
        textColor: '#9aabc0',
      },
      grid: {
        vertLines: { color: '#1b2937' },
        horzLines: { color: '#1b2937' },
      },
      rightPriceScale: {
        borderColor: '#263346',
      },
      timeScale: {
        borderColor: '#263346',
        timeVisible: true,
      },
    })

    const series = chart.addSeries(CandlestickSeries, {
      upColor: '#26a69a',
      downColor: '#ef5350',
      borderVisible: false,
      wickUpColor: '#26a69a',
      wickDownColor: '#ef5350',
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
    if (!seriesRef.current || candles.length === 0) return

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
          Waiting for live Binance candles...
        </div>
      )}
    </div>
  )
}

export default MarketChart
