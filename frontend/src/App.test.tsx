import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import App from './App'

describe('App', () => {
  it('shows the product name and what it does', () => {
    render(<App />)

    expect(screen.getByRole('heading', { level: 1, name: 'Cortex' })).toBeInTheDocument()
    expect(screen.getByText(/every answer cites its source/i)).toBeInTheDocument()
  })
})
