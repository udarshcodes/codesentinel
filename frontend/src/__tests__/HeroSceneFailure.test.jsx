import { cleanup, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import Hero from '../components/landing/Hero'

vi.mock('@splinetool/react-spline', () => ({
  default: () => { throw new Error('WebGL context unavailable') },
}))

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

it('keeps the landing page usable when the 3D scene fails', async () => {
  const errorLog = vi.spyOn(console, 'error').mockImplementation(() => {})
  render(<Hero />)

  await waitFor(() => expect(errorLog).toHaveBeenCalled())
  expect(screen.getByTestId('scene-fallback').children).toHaveLength(196)
  expect(await screen.findByRole('button', { name: /analyze repository/i })).toBeTruthy()
  expect(screen.getByRole('heading', { name: /find potential risks/i })).toBeTruthy()
  expect(screen.getByRole('link', { name: /view on github/i })).toBeTruthy()
})
