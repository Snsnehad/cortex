import { render, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { useAuthStore } from '@/stores/auth'

import App from './App'

const restore = vi.fn(async () => undefined)
vi.mock('@/lib/api', () => ({ session: { restore: () => restore(), logout: vi.fn() } }))

describe('App', () => {
  beforeEach(() => {
    useAuthStore.setState(useAuthStore.getInitialState(), true)
    restore.mockClear()
  })

  it('restores the session once on load and waits for it before showing a page', () => {
    render(<App />)

    expect(restore).toHaveBeenCalledOnce()
    expect(screen.getByRole('status')).toHaveTextContent('Signing you in')
  })
})
