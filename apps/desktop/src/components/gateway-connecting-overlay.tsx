import './gateway-connecting-overlay.css'

import type { ConnectionState } from '@hermes/shared'
import { useStore } from '@nanostores/react'
import { useEffect, useRef, useState } from 'react'

import { useIsCloudPrimary } from '@/app/gateway/hooks/cloud-primary'
import brandArtwork from '@/assets/dechnic-artwork.png'
import { Button } from '@/components/ui/button'
import { prefersReducedMotion } from '@/hooks/use-media-query'
import { useI18n } from '@/i18n'
import { bootLoadingHeadline } from '@/lib/boot-copy'
import { wakingMessage } from '@/lib/cloud-waking'
import { cn } from '@/lib/utils'
import { $desktopBoot, type DesktopBootState } from '@/store/boot'
import { $gatewaySwitching } from '@/store/gateway-switch'
import { $notifications } from '@/store/notifications'
import { $decideExit, $introStartExit, $introView } from '@/store/onboarding-intro'
import { $onboardingDecided } from '@/store/onboarding-presence'
import { $gatewayState } from '@/store/session'
import { $decideExit as $guideDecideExit } from '@/store/setup-guide'
import { $setupGuideOnboarding } from '@/store/shell-policy'
import { isMainWindow } from '@/store/windows'

// Exit choreography (ms): the brand mark fades out while the copy fades, then the screen.
const DISSOLVE_OUT_MS = 1000
const DISSOLVE_DONE_MS = DISSOLVE_OUT_MS + 50
const OVERLAY_OUT_MS = 450
// Preview-only: how long to "connect" for, and the pause before replaying.
const PREVIEW_CONNECT_MS = 2600
const PREVIEW_REPLAY_MS = 1100

type Phase = 'live' | 'art-out' | 'overlay-out' | 'gone'
/** Dev affordance: `?connecting=1` loops the exit; `?connecting=still` holds the wing for a look. */
type Preview = 'loop' | 'still'

// Dev affordance: a warm Cmd+R reconnects almost instantly, so the screen would only flash. Load with
// `?connecting=1` to force a looping preview, or `?connecting=still` to keep it up and inspect it.
function forcedPreview(): Preview | null {
  if (!import.meta.env.DEV || typeof window === 'undefined') {
    return null
  }

  try {
    const value = new URLSearchParams(window.location.search).get('connecting')
    if (value === '1') {return 'loop'}
    if (value === 'still') {return 'still'}

    return null
  } catch {
    return null
  }
}

// The full-screen connecting overlay is for initial boot only. After a
// healthy boot, flaky networks / sleep-wake can drop the socket and flip the
// gateway state back to closed/error while the app reconnects. Do not cover
// the chat then — users should still be able to type drafts, open settings,
// and recover instead of staring at a modal loading screen.
function isInitialConnect(
  boot: DesktopBootState,
  gatewaySwitching: boolean,
  gatewayState: ConnectionState,
  coldBootDone: boolean
): boolean {
  const initialBootActive = boot.visible || boot.running || boot.progress < 100

  return !coldBootDone && !gatewaySwitching && gatewayState !== 'open' && !boot.error && initialBootActive
}

interface ConnectingOverlayViewProps {
  headline: string
  onExit: (() => void) | null
  phase: Phase
  subtitle: string
}

/** The first-run start outlasted the boot budget: it keeps waiting, and the person may go on without setup. */
function SlowSetupStart({ onExit }: { onExit: () => void }) {
  const { t } = useI18n()

  return (
    <div className="grid max-w-xs justify-items-center gap-3 text-center" role="status">
      <div className="text-sm font-medium text-foreground">{t.onboarding.setupSlowTitle}</div>
      <div className="text-xs text-muted-foreground">{t.onboarding.setupSlowBody}</div>
      <Button onClick={onExit} size="sm" type="button" variant="secondary">
        {t.onboarding.continueWithoutSetup}
      </Button>
    </div>
  )
}

function ConnectingOverlayView({ headline, onExit, phase, subtitle }: ConnectingOverlayViewProps) {
  // Any phase past `live` is leaving: the copy fades out while the brand mark leaves under it.
  const leaving = phase !== 'live'
  const overlayHidden = phase === 'overlay-out' || phase === 'gone'
  const waking = wakingMessage(useStore($notifications))
  return (
    <div
      className={cn(
        'fixed inset-0 z-(--z-connecting) grid place-items-center bg-(--ui-chat-surface-background) transition-opacity duration-[450ms] ease-out',
        overlayHidden ? 'pointer-events-none opacity-0' : 'opacity-100'
      )}
      // Masks the whole app while booting — must stay filled under window
      // glass or the shell shows through. Contract: `[data-glass-opaque]`
      // in styles.css.
      data-glass-opaque=""
    >
      {onExit ? (
        <SlowSetupStart onExit={onExit} />
      ) : (
        <div className="portal-connecting-stack">
          <div className="portal-connecting-wing" data-leaving={leaving ? 'true' : undefined}>
            <img alt="" aria-hidden className="portal-connecting-canvas" draggable={false} src={brandArtwork} />
          </div>
          <div
            className={cn(
              'portal-connecting-copy transition duration-300 ease-out',
              leaving ? 'translate-y-1 opacity-0' : 'translate-y-0 opacity-100'
            )}
            role="status"
          >
            <h1 className="portal-connecting-headline">{headline}</h1>
            <p className="portal-connecting-subtitle">{subtitle}</p>
            {waking && <p className="text-xs text-muted-foreground">{waking}</p>}
          </div>
        </div>
      )}
    </div>
  )
}

/**
 * Held until the app knows whether onboarding runs, so the chat never flashes before it. The due check
 * has no deadline: past its budget (`decideOnboarding`) this overlay offers Continue, which releases the
 * app for this launch. Once onboarding runs, the first-run intro's `starting` screen is this overlay and
 * stays up until its chat is open, offering a way out when the start is slow. A rerun from Settings
 * brings that screen back after boot.
 */
function useOnboardingHold(preview: Preview | null) {
  const setupGuide = useStore($setupGuideOnboarding)
  const onboardingDecided = useStore($onboardingDecided)
  const introView = useStore($introView)
  const introStartExit = useStore($introStartExit)
  const decideExit = useStore($decideExit)
  const guideDecideExit = useStore($guideDecideExit)

  const watching = !preview && isMainWindow()
  const introStarting = watching && !setupGuide && introView === 'starting'
  const deciding = watching && !onboardingDecided

  return {
    holds: introStarting || deciding,
    introStarting,
    onExit: introStarting ? introStartExit : deciding ? (setupGuide ? guideDecideExit : decideExit) : null
  }
}

export function GatewayConnectingOverlay() {
  const gatewayState = useStore($gatewayState)
  const boot = useStore($desktopBoot)
  const gatewaySwitching = useStore($gatewaySwitching)
  const [preview] = useState(forcedPreview)
  const { holds: onboardingHolds, introStarting, onExit } = useOnboardingHold(preview)
  const reduce = prefersReducedMotion()
  const { t } = useI18n()
  // Under reduced motion the exit is skipped outright — no dissolve, no fade — so the screen unmounts
  // the instant the gateway opens. E2E screenshots rely on that to avoid catching it mid-fade.
  const [phase, setPhase] = useState<Phase>('live')
  // Once cold boot has completed once, never resurrect the fullscreen overlay
  // — soft gateway switches keep the shell and reskeleton the sidebar instead.
  const coldBootDoneRef = useRef(false)

  const bootDone = !boot.running && boot.progress >= 100 && !boot.error

  if (bootDone) {
    coldBootDoneRef.current = true
  }

  // A Cloud primary is available asleep or waking: the app start renders the shell at once.
  const cloudPrimary = useIsCloudPrimary()
  const connecting = !cloudPrimary && isInitialConnect(boot, gatewaySwitching, gatewayState, coldBootDoneRef.current)

  // Latches once we've actually shown the overlay, so the brief frame where
  // gatewayState flips to "open" (connecting -> false) before the exit phase
  // kicks in doesn't unmount us and cause a flash.
  const shownRef = useRef(false)

  // Run onboarding again (Settings) brings the starting screen back over an app that already booted.
  if (preview || connecting || introStarting) {
    shownRef.current = true
  }

  useEffect(() => {
    if (introStarting && phase !== 'live') {
      setPhase('live')
    }
  }, [introStarting, phase])

  // Kick off the exit when connected: a real connect (or a booted window whose primary waits on the
  // user), or a faked timer in preview. `?connecting=still` never leaves.
  useEffect(() => {
    if (phase !== 'live' || preview === 'still') {
      return
    }

    if (preview) {
      const id = window.setTimeout(() => setPhase('art-out'), PREVIEW_CONNECT_MS)

      return () => window.clearTimeout(id)
    }

    // A booted window whose primary waits on the user (a Cloud machine's refused Nous login, parked
    // on its Sign in again prompt) leaves too: boot is done, and the prompt must not sit behind this.
    // A Cloud primary is available while its first dial is still out (asleep or cold-starting): the
    // screen shown before the saved rows named it leaves without waiting on that dial.
    const ready = gatewayState === 'open' || bootDone || cloudPrimary

    if (ready && shownRef.current && !onboardingHolds) {
      setPhase(reduce ? 'gone' : 'art-out')
    }
  }, [phase, preview, gatewayState, bootDone, cloudPrimary, onboardingHolds, reduce])

  // The mark fades out while the copy fades, then the screen itself goes. The phase advances on the
  // clock rather than on the animation, so a background tab still finishes the exit on time.
  useEffect(() => {
    if (phase !== 'art-out') {
      return
    }

    const id = window.setTimeout(() => setPhase('overlay-out'), DISSOLVE_DONE_MS)

    return () => window.clearTimeout(id)
  }, [phase])

  useEffect(() => {
    if (phase === 'overlay-out') {
      const id = window.setTimeout(() => setPhase('gone'), OVERLAY_OUT_MS)

      return () => window.clearTimeout(id)
    }

    // Preview replays so we can keep watching the transition, from the whole mark again.
    if (phase === 'gone' && preview === 'loop') {
      const id = window.setTimeout(() => setPhase('live'), PREVIEW_REPLAY_MS)

      return () => window.clearTimeout(id)
    }
  }, [phase, preview])

  // Boot failed — BootFailureOverlay owns the screen; don't linger behind it.
  if (boot.error && !preview) {
    return null
  }

  // Real connect: once the fade finishes, get out of the way for good.
  if (phase === 'gone' && !preview) {
    return null
  }

  // Never showed (e.g. gateway already up on a warm reload) — stay out.
  if (!preview && !connecting && !shownRef.current) {
    return null
  }

  return (
    <ConnectingOverlayView
      headline={bootLoadingHeadline(t)}
      onExit={onExit}
      phase={phase}
      subtitle={t.boot.loadingSubtitle}
    />
  )
}
