import { act, type ReactNode } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { installWindowStateBridge, type WindowStateBridge } from '../../test/window-state'

import { DiffusionCanvas } from './image-generation-placeholder'

let root: Root | null = null
let container: HTMLDivElement | null = null
let windowState: WindowStateBridge

function render(ui: ReactNode = <DiffusionCanvas />) {
  container = document.createElement('div')
  document.body.append(container)
  root = createRoot(container)

  act(() => {
    root!.render(ui)
  })
}

function cleanup() {
  if (root) {
    act(() => {
      root!.unmount()
    })
  }

  container?.remove()
  root = null
  container = null
}

/** A 2D context with every call the placeholder makes; `fillRect` reports each paint. */
function context2d(onPaint: () => void = () => {}) {
  const gradient = { addColorStop: vi.fn() }

  return {
    clearRect: vi.fn(),
    createLinearGradient: () => gradient,
    createRadialGradient: () => gradient,
    fillRect: onPaint,
    fillText: vi.fn(),
    setTransform: vi.fn()
  } as unknown as CanvasRenderingContext2D
}

function installRaf() {
  let nextId = 1
  const frames = new Map<number, FrameRequestCallback>()

  const request = vi.fn((callback: FrameRequestCallback) => {
    const id = nextId++
    frames.set(id, callback)

    return id
  })

  const cancel = vi.fn((id: number) => {
    frames.delete(id)
  })

  Object.defineProperty(window, 'requestAnimationFrame', { configurable: true, value: request })
  Object.defineProperty(window, 'cancelAnimationFrame', { configurable: true, value: cancel })

  return {
    pending: () => frames.size,
    request,
    runNext: (now: number) => {
      const next = frames.entries().next().value

      if (!next) {
        throw new Error('No pending RAF')
      }

      const [id, callback] = next
      frames.delete(id)
      callback(now)
    }
  }
}

describe('DiffusionCanvas scheduling', () => {
  beforeEach(() => {
    ;(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true
    vi.spyOn(document, 'hasFocus').mockReturnValue(true)
    windowState = installWindowStateBridge()
    // pixi v8 augments HTMLCanvasElement.getContext with a webgpu overload
    // (returns GPUCanvasContext), so the mock must be widened via `never`.
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(context2d() as never)
  })

  afterEach(() => {
    cleanup()
    vi.useRealTimers()
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
    delete (window as unknown as { hermesDesktop?: unknown }).hermesDesktop
  })

  it('keeps animating while unfocused but cancels its loop while minimized', () => {
    const raf = installRaf()

    render()
    expect(raf.request).toHaveBeenCalledTimes(1)
    expect(raf.pending()).toBe(1)

    act(() => {
      window.dispatchEvent(new Event('blur'))
    })
    expect(raf.pending()).toBe(1)

    act(() => {
      window.dispatchEvent(new Event('focus'))
    })
    expect(raf.pending()).toBe(1)

    act(() => {
      windowState.emit({ isMinimized: true, isVisible: false })
    })
    expect(raf.pending()).toBe(0)

    cleanup()
    act(() => {
      window.dispatchEvent(new Event('focus'))
    })
    expect(raf.pending()).toBe(0)
  })

  it('leaves no placeholder blank when a resize erases it, animated or still', async () => {
    installRaf()

    // Like Chromium: assigning a canvas's width erases it, and the observer
    // delivers its first size after the mount effects have already drawn.
    const painted = new Set<HTMLCanvasElement>()
    const setWidth = Object.getOwnPropertyDescriptor(HTMLCanvasElement.prototype, 'width')!
    vi.spyOn(HTMLCanvasElement.prototype, 'width', 'set').mockImplementation(function (this: HTMLCanvasElement, value) {
      setWidth.set!.call(this, value)
      painted.delete(this)
    })
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(function (this: HTMLCanvasElement) {
      return context2d(() => painted.add(this)) as never
    })

    const observed: Element[] = []
    let deliver: ResizeObserverCallback = () => {}
    vi.stubGlobal(
      'ResizeObserver',
      class {
        constructor(callback: ResizeObserverCallback) {
          deliver = callback
        }
        disconnect() {}
        observe(target: Element) {
          observed.push(target)
        }
        unobserve() {}
      }
    )
    // The shared observer is a module singleton: load it under this stub.
    vi.resetModules()
    const { DiffusionCanvas: Placeholder } = await import('./image-generation-placeholder')

    render([1, 2, 3, 4].map(n => <Placeholder key={n} />))
    const resize = () => deliver(observed.map(target => ({ target }) as ResizeObserverEntry), {} as ResizeObserver)
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })

    // First delivery: the size the mount already drew.
    resize()
    vi.runAllTimers()
    const canvases = [...container!.querySelectorAll('canvas')]
    expect(canvases).toHaveLength(4)
    expect(canvases.map(canvas => painted.has(canvas))).toEqual([true, true, true, true])

    // A real size change refits every canvas and still leaves it drawn.
    vi.spyOn(HTMLCanvasElement.prototype, 'getBoundingClientRect').mockReturnValue({ height: 300, width: 300 } as DOMRect)
    resize()
    vi.runAllTimers()
    expect(canvases.every(canvas => canvas.width >= 300)).toBe(true)
    expect(canvases.map(canvas => painted.has(canvas))).toEqual([true, true, true, true])
  })
})

/** 2D-context stand-in whose every method is a lazily-created spy — the draw
 *  path touches gradients, transforms, and fills, and this keeps the mock
 *  honest without enumerating the full CanvasRenderingContext2D surface. */
function installDrawableContext() {
  const clearRect = vi.fn()
  const gradient = { addColorStop: vi.fn() }
  const fns = new Map<PropertyKey, ReturnType<typeof vi.fn>>()

  const ctx = new Proxy(
    {},
    {
      get(_target, prop) {
        if (prop === 'clearRect') {
          return clearRect
        }

        if (prop === 'createLinearGradient' || prop === 'createRadialGradient') {
          return () => gradient
        }

        if (!fns.has(prop)) {
          fns.set(prop, vi.fn())
        }

        return fns.get(prop)
      },
      set() {
        return true
      }
    }
  )

  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(ctx as never)

  return { clearRect }
}

describe('DiffusionCanvas frame budget', () => {
  beforeEach(() => {
    ;(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true
    vi.spyOn(document, 'hasFocus').mockReturnValue(true)
    windowState = installWindowStateBridge()
  })

  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
    delete (window as unknown as { hermesDesktop?: unknown }).hermesDesktop
  })

  it('paints at most ~15fps: frames inside the interval reschedule without redrawing', () => {
    const raf = installRaf()
    const { clearRect } = installDrawableContext()

    render()
    expect(raf.pending()).toBe(1)

    act(() => {
      raf.runNext(1000) // first paint
    })
    const paintsAfterFirst = clearRect.mock.calls.length
    expect(paintsAfterFirst).toBeGreaterThan(0)

    act(() => {
      raf.runNext(1010) // 10ms later — inside the 1000/15 ≈ 66.7ms budget
    })
    expect(clearRect.mock.calls.length).toBe(paintsAfterFirst)
    expect(raf.pending()).toBe(1) // loop kept alive, just no repaint

    act(() => {
      raf.runNext(1080) // past the budget — repaints
    })
    expect(clearRect.mock.calls.length).toBeGreaterThan(paintsAfterFirst)
  })

  it('caps concurrent animated instances: extras draw one static frame and skip the loop', () => {
    const raf = installRaf()
    installDrawableContext()

    const containers: HTMLDivElement[] = []
    const roots: Root[] = []

    act(() => {
      for (let i = 0; i < 3; i++) {
        const el = document.createElement('div')
        document.body.append(el)
        containers.push(el)
        const r = createRoot(el)
        roots.push(r)
        r.render(<DiffusionCanvas />)
      }
    })

    // Two animated loops pending; the third instance drew statically and
    // scheduled nothing.
    expect(raf.pending()).toBe(2)

    act(() => {
      for (const r of roots) {
        r.unmount()
      }
    })

    for (const el of containers) {
      el.remove()
    }

    // Counter released on unmount — a fresh mount animates again.
    const el = document.createElement('div')
    document.body.append(el)
    const r = createRoot(el)

    act(() => {
      r.render(<DiffusionCanvas />)
    })
    expect(raf.pending()).toBe(1)

    act(() => {
      r.unmount()
    })
    el.remove()
  })
})
