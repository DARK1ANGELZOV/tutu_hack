import { useLayoutEffect, useRef } from 'react'

/**
 * FLIP reordering.
 *
 * The whole demo turns on one thing: when you change your trip context, the
 * hotels must be *seen* to move. A list that silently re-sorts reads as a
 * page refresh; a list whose rows visibly slide past each other reads as
 * "the ranking is different for me". Same data, completely different claim.
 *
 * First / Last / Invert / Play: record each row's box before the commit,
 * measure again after, then transform it back to where it was and let it
 * animate to its real position.
 */
export function useFlip(keys: string[], enabled = true) {
  const refs = useRef(new Map<string, HTMLElement>())
  const prev = useRef(new Map<string, DOMRect>())

  useLayoutEffect(() => {
    if (!enabled) {
      prev.current.clear()
      refs.current.forEach((el, k) => prev.current.set(k, el.getBoundingClientRect()))
      return
    }

    refs.current.forEach((el, key) => {
      const before = prev.current.get(key)
      const after = el.getBoundingClientRect()
      if (before) {
        const dy = before.top - after.top
        if (Math.abs(dy) > 1) {
          el.animate(
            [
              { transform: `translateY(${dy}px)` },
              { transform: 'translateY(0)' },
            ],
            { duration: 520, easing: 'cubic-bezier(0.22, 0.61, 0.36, 1)' },
          )
        }
      }
      prev.current.set(key, after)
    })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [keys.join('|'), enabled])

  return (key: string) => (el: HTMLElement | null) => {
    if (el) refs.current.set(key, el)
    else refs.current.delete(key)
  }
}
