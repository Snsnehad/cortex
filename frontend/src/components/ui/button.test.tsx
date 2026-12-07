import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'

import { Button } from './button'

describe('Button (shadcn/ui)', () => {
  it('renders its label and reports clicks', async () => {
    const onClick = vi.fn()
    render(<Button onClick={onClick}>Ask</Button>)

    await userEvent.click(screen.getByRole('button', { name: 'Ask' }))

    expect(onClick).toHaveBeenCalledOnce()
  })

  it('does not report clicks while disabled', async () => {
    const onClick = vi.fn()
    render(
      <Button disabled onClick={onClick}>
        Ask
      </Button>,
    )

    await userEvent.click(screen.getByRole('button', { name: 'Ask' }))

    expect(onClick).not.toHaveBeenCalled()
  })
})
