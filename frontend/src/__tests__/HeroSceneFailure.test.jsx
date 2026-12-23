import { useEffect } from 'react'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import Hero from '../components/landing/Hero'

const { splineLoaded, splineMode } = vi.hoisted(() => ({
  splineLoaded: vi.fn(),
  splineMode: { fail: false },
}))

vi.mock('@splinetool/react-spline', () => ({
  default: function MockSpline({ onLoad, scene }) {
    useEffect(() => {
      if (!splineMode.fail) onLoad()
    }, [onLoad])
    splineLoaded(scene)
    if (splineMode.fail) throw new Error('WebGL context unavailable')
    return <canvas data-testid="original-spline" />
  },
}))

const createContext = (type) => type === 'webgl2'
  ? { getExtension: () => ({ loseContext: vi.fn() }) }
  : null

beforeEach(() => {
  splineLoaded.mockClear()
  splineMode.fail = false
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(createContext)
  vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => {})
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue(undefined)
  vi.stubGlobal('matchMedia', vi.fn(() => ({
    matches: false,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  })))
  vi.stubGlobal('navigator', { ...navigator, gpu: undefined })
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('hero graphics compatibility', () => {
  it('skips Spline if both GPU APIs are unavailable and shows a real scene poster', async () => {
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null)
    await act(async () => { render(<Hero />) })

    expect(splineLoaded).not.toHaveBeenCalled()
    const fallback = screen.getByTestId('scene-fallback')
    expect(fallback.querySelector('img').getAttribute('src')).toContain('poster.webp')
    expect(fallback.querySelector('video')).not.toBeNull()
    expect(screen.getByRole('button', { name: /analyze repository/i })).toBeTruthy()
    expect(screen.getByRole('heading', { name: /find potential risks/i })).toBeTruthy()
    expect(screen.getByRole('link', { name: /view on github/i })).toBeTruthy()
  })

  it('keeps the original Spline scene when WebGL2 is available', async () => {
    render(<Hero />)
    expect(await screen.findByTestId('original-spline')).toBeTruthy()
    await waitFor(() => expect(screen.queryByTestId('scene-fallback')).toBeNull())
    expect(splineLoaded).toHaveBeenCalledWith('https://prod.spline.design/Slk6b8kz3LRlKiyk/scene.splinecode')
  })

  it('still tries the original scene when only WebGPU is available', async () => {
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null)
    vi.stubGlobal('navigator', { ...navigator, gpu: { requestAdapter: vi.fn().mockResolvedValue({}) } })
    render(<Hero />)
    expect(await screen.findByTestId('original-spline')).toBeTruthy()
    await waitFor(() => expect(screen.queryByTestId('scene-fallback')).toBeNull())
  })

  it('keeps the page and rendered scene fallback when the original runtime throws', async () => {
    splineMode.fail = true
    const errorLog = vi.spyOn(console, 'error').mockImplementation(() => {})
    render(<Hero />)
    await waitFor(() => expect(errorLog).toHaveBeenCalled())
    expect(screen.getByTestId('scene-fallback')).toBeTruthy()
    expect(screen.getByRole('button', { name: /analyze repository/i })).toBeTruthy()
  })

  it('restores the fallback if an already loaded WebGL context is lost', async () => {
    render(<Hero />)
    const original = await screen.findByTestId('original-spline')
    await waitFor(() => expect(screen.queryByTestId('scene-fallback')).toBeNull())
    fireEvent(original, new Event('webglcontextlost'))
    expect(await screen.findByTestId('scene-fallback')).toBeTruthy()
    expect(screen.queryByTestId('original-spline')).toBeNull()
  })

  it('does not animate or initialize Spline when reduced motion is requested', async () => {
    window.matchMedia.mockReturnValue({
      matches: true,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    })
    await act(async () => { render(<Hero />) })
    expect(splineLoaded).not.toHaveBeenCalled()
    const fallback = screen.getByTestId('scene-fallback')
    expect(fallback.querySelector('img')).not.toBeNull()
    expect(fallback.querySelector('video')).toBeNull()
    expect(fallback.querySelector('canvas')).toBeNull()
  })
})
