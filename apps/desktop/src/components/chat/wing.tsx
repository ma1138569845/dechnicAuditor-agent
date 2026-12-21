import { type RefObject, useEffect, useRef } from 'react'

import brandArtwork from '@/assets/dechnic-artwork.png'
import { useI18n } from '@/i18n'
import { brandName } from '@/i18n/brand'
import { cn } from '@/lib/utils'

// How far the pointer can pull the mark, as a share of its width.
const PULL = 0.006

/** Leans the mark toward the pointer: its offset from the mark's centre, over half the window,
 *  sets `--wing-pull-x/-y` for `.brand-wing` to apply. The mark sits in
 *  click-through chrome, so this listens on the window. */
function usePointerPull(ref: RefObject<HTMLElement | null>) {
  useEffect(() => {
    const wing = ref.current

    if (!wing) {
      return
    }

    const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)')
    let frame = 0

    const rest = () => {
      cancelAnimationFrame(frame)
      delete wing.dataset.pulled
      wing.style.removeProperty('--wing-pull-x')
      wing.style.removeProperty('--wing-pull-y')
    }

    const move = ({ clientX, clientY }: PointerEvent) => {
      cancelAnimationFrame(frame)
      frame = requestAnimationFrame(() => {
        const box = wing.getBoundingClientRect()
        const reach = box.width * PULL
        const lean = (offset: number, span: number) => Math.max(-1, Math.min(1, offset / (span / 2))) * reach

        wing.dataset.pulled = ''
        wing.style.setProperty(
          '--wing-pull-x',
          `${lean(clientX - box.left - box.width / 2, window.innerWidth).toFixed(2)}px`
        )
        wing.style.setProperty(
          '--wing-pull-y',
          `${lean(clientY - box.top - box.height / 2, window.innerHeight).toFixed(2)}px`
        )
      })
    }

    // The preference can change while the wing is up, so follow it instead of reading it once.
    const follow = () => {
      if (reduced?.matches) {
        window.removeEventListener('pointermove', move)
        rest()
      } else {
        window.addEventListener('pointermove', move, { passive: true })
      }
    }

    follow()
    reduced?.addEventListener('change', follow)
    document.documentElement.addEventListener('pointerleave', rest)

    return () => {
      reduced?.removeEventListener('change', follow)
      window.removeEventListener('pointermove', move)
      document.documentElement.removeEventListener('pointerleave', rest)
      rest()
    }
  }, [ref])
}

/** The custom DechnicAuditor mark the intro and an empty chat are headed with, in full colour on
 *  every theme. Its geometry lives in `.brand-wing` (styles.css). */
export function Wing({ className }: { className?: string }) {
  const ref = useRef<HTMLDivElement>(null)
  const { locale } = useI18n()
  usePointerPull(ref)

  return (
    <div aria-label={brandName(locale)} className={cn('brand-wing', className)} ref={ref} role="img">
      <img alt="" aria-hidden draggable={false} src={brandArtwork} />
    </div>
  )
}
