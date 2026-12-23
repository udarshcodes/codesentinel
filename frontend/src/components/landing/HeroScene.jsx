import React, { Suspense, useEffect, useRef, useState } from 'react'
import SceneFallback from './SceneFallback'

const Spline = React.lazy(() => import('@splinetool/react-spline'))
const SCENE_URL = 'https://prod.spline.design/Slk6b8kz3LRlKiyk/scene.splinecode'

// Try WebGL2 first (the Spline runtime can use it as a fallback). If it
// isn't available, check WebGPU too before deciding to skip Spline.
async function supportsScene() {
  try {
    const gl = document.createElement('canvas').getContext('webgl2')
    if (gl) {
      // Release the temporary context before the real renderer starts.
      gl.getExtension('WEBGL_lose_context')?.loseContext()
      return true
    }
  } catch {
    // WebGL can fail even when the browser exposes the API.
  }
  if (!navigator.gpu?.requestAdapter) return false

  let timeout
  try {
    const adapter = await Promise.race([
      navigator.gpu.requestAdapter(),
      new Promise(resolve => { timeout = window.setTimeout(() => resolve(null), 2000) }),
    ])
    return Boolean(adapter)
  } catch {
    return false
  } finally {
    window.clearTimeout(timeout)
  }
}

// Scene initialization, download or rendering errors must never unmount the
// landing page. The independently mounted fallback remains available.
class SceneErrorBoundary extends React.Component {
  state = { failed: false }

  static getDerivedStateFromError() {
    return { failed: true }
  }

  componentDidCatch() {
    this.props.onFailure()
  }

  render() {
    return this.state.failed ? null : this.props.children
  }
}

export default function HeroScene() {
  const wrapperRef = useRef(null)
  const [status, setStatus] = useState('checking')
  const [reducedMotion, setReducedMotion] = useState(
    () => window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches ?? false,
  )

  useEffect(() => {
    const query = window.matchMedia?.('(prefers-reduced-motion: reduce)')
    if (!query) return
    const onChange = event => {
      setStatus('checking')
      setReducedMotion(event.matches)
    }
    query.addEventListener?.('change', onChange)
    return () => query.removeEventListener?.('change', onChange)
  }, [])

  useEffect(() => {
    if (reducedMotion) return
    let active = true
    supportsScene().then(supported => {
      if (active) setStatus(supported ? 'loading' : 'fallback')
    })
    return () => { active = false }
  }, [reducedMotion])

  useEffect(() => {
    if (status !== 'loading' || reducedMotion) return
    // A stalled remote scene must not keep a renderer alive indefinitely.
    const timer = window.setTimeout(() => setStatus('fallback'), 30000)
    return () => window.clearTimeout(timer)
  }, [status, reducedMotion])

  useEffect(() => {
    const wrapper = wrapperRef.current
    if (!wrapper) return
    const stopPropagation = event => event.stopPropagation()
    const onContextLost = () => setStatus('fallback')
    // Keep the landing page scrollable (Spline's scene intercepts scroll).
    wrapper.addEventListener('wheel', stopPropagation, { capture: true })
    wrapper.addEventListener('touchmove', stopPropagation, { capture: true })
    // Context loss is not a bubbling event; listen in capture phase.
    wrapper.addEventListener('webglcontextlost', onContextLost, { capture: true })
    return () => {
      wrapper.removeEventListener('wheel', stopPropagation, { capture: true })
      wrapper.removeEventListener('touchmove', stopPropagation, { capture: true })
      wrapper.removeEventListener('webglcontextlost', onContextLost, { capture: true })
    }
  }, [])

  const showSpline = !reducedMotion && (status === 'loading' || status === 'ready')
  const ready = showSpline && status === 'ready'

  return (
    <div className="absolute inset-0" aria-hidden="true">
      {!ready && <SceneFallback animated={!reducedMotion && status === 'fallback'} />}
      <div
        ref={wrapperRef}
        className="absolute inset-0"
        style={{ visibility: ready ? 'visible' : 'hidden', pointerEvents: ready ? 'auto' : 'none' }}
      >
        {showSpline && (
          <SceneErrorBoundary onFailure={() => setStatus('fallback')}>
            <Suspense fallback={null}>
              <Spline
                scene={SCENE_URL}
                className="w-full h-full"
                onLoad={() => setStatus(current => current === 'loading' ? 'ready' : current)}
              />
            </Suspense>
          </SceneErrorBoundary>
        )}
      </div>
    </div>
  )
}
