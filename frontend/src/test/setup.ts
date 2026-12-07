import '@testing-library/jest-dom/vitest'
import { cleanup } from '@testing-library/react'
import { afterEach } from 'vitest'

/**
 * jsdom has no matchMedia. Tests set `window.innerWidth` (default 1024, a desktop) and the
 * stub answers `max-width` queries from it, as a browser would.
 */
function matches(query: string): boolean {
  const max = /max-width:\s*(\d+)px/.exec(query)
  return max ? window.innerWidth <= Number(max[1]) : false
}

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: (query: string): MediaQueryList =>
    ({
      matches: matches(query),
      media: query,
      onchange: null,
      addEventListener: () => {},
      removeEventListener: () => {},
      addListener: () => {},
      removeListener: () => {},
      dispatchEvent: () => false,
    }) as MediaQueryList,
})

afterEach(() => {
  cleanup()
  window.innerWidth = 1024
})
