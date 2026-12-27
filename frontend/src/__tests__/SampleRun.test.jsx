import { render, screen, fireEvent } from '@testing-library/react'
import { describe, it, expect, vi } from 'vitest'
import SampleRun from '../pages/SampleRun'

describe('saved sample run', () => {
  it('replays historical evidence without calling the live API', () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch')
    try {
      render(<SampleRun />)
      expect(screen.getByText('https://github.com/udarshcodes/codesentinel-benchmark')).toBeTruthy()
      fireEvent.click(screen.getByRole('button', { name: 'Findings' }))
      expect(screen.getByText('59')).toBeTruthy()
      fireEvent.click(screen.getByRole('button', { name: 'Approval' }))
      fireEvent.click(screen.getByRole('button', { name: 'Approve in demo only' }))
      expect(screen.getByText('Illustrative approval accepted locally.')).toBeTruthy()
      fireEvent.click(screen.getByRole('button', { name: 'Pull request' }))
      expect(screen.getByRole('link', { name: 'View actual GitHub PR #25' }).getAttribute('href')).toBe('https://github.com/udarshcodes/codesentinel-benchmark/pull/25')
      expect(fetchSpy).not.toHaveBeenCalled()
    } finally {
      fetchSpy.mockRestore()
    }
  })
})
