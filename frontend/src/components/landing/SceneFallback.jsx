import { useEffect, useRef } from 'react'
import posterUrl from '../../assets/scene-fallback/poster.webp'
import baseUrl from '../../assets/scene-fallback/base.webp'
import matteUrl from '../../assets/scene-fallback/matte.webp'
import mp4Url from '../../assets/scene-fallback/wall.mp4'
import webmUrl from '../../assets/scene-fallback/wall.webm'
import './SceneFallback.css'

// The video is two synchronized renders from the original scene:
// left = unlit animated wall, right = grayscale light-occlusion matte.
// Canvas 2D reveals the original gaps with a moving green light. No WebGL,
// WebGPU, heavyweight 3D runtime or remote request is required.
const FRAME_WIDTH = 960
const FRAME_HEIGHT = 540
const SCENE_WIDTH = 1920
const SCENE_HEIGHT = 1080
const MAX_PIXELS = 1_500_000

export default function SceneFallback({ animated = true }) {
  const canvasRef = useRef(null)
  const videoRef = useRef(null)

  useEffect(() => {
    if (!animated) return
    const canvas = canvasRef.current
    const video = videoRef.current
    if (!canvas || !video) return

    let ctx, lightCtx
    const lightCanvas = document.createElement('canvas')
    try {
      ctx = canvas.getContext('2d', { alpha: false })
      lightCtx = lightCanvas.getContext('2d')
    } catch {
      return
    }
    // The underlying poster is still visible if Canvas 2D cannot start.
    if (!ctx || !lightCtx) return

    const base = new Image()
    const matte = new Image()
    base.src = baseUrl
    matte.src = matteUrl
    const pointer = { x: 0.74, y: 0.44 }
    const target = { ...pointer }

    let frameId = 0
    let visible = true
    let lastDraw = 0
    let lastInput = performance.now()
    let stopped = false
    let width = 0, height = 0, pixels = 1

    const resize = () => {
      const rect = canvas.getBoundingClientRect()
      width = rect.width
      height = rect.height
      if (!width || !height) return
      pixels = Math.min(window.devicePixelRatio || 1, 1.5, Math.sqrt(MAX_PIXELS / (width * height)))
      canvas.width = Math.max(1, Math.round(width * pixels))
      canvas.height = Math.max(1, Math.round(height * pixels))
      // Resizing clears the canvas; reveal it again after a successful draw.
      canvas.style.visibility = 'hidden'
    }

    const onPointer = event => {
      const rect = canvas.getBoundingClientRect()
      if (rect.width && rect.height && event.clientX >= rect.left && event.clientX <= rect.right &&
          event.clientY >= rect.top && event.clientY <= rect.bottom) {
        lastInput = performance.now()
        target.x = (event.clientX - rect.left) / rect.width
        target.y = (event.clientY - rect.top) / rect.height
      }
    }

    function draw(now) {
      if (stopped || !visible || document.hidden) return
      frameId = requestAnimationFrame(draw)
      if (now - lastDraw < 32 || !width || !height) return

      const videoReady = video.readyState >= 2 && video.videoWidth === FRAME_WIDTH * 2 &&
        video.videoHeight === FRAME_HEIGHT
      if (!videoReady && !(base.complete && base.naturalWidth && matte.complete && matte.naturalWidth)) return

      // Damped pointer motion matches the original's cursor-follow event.
      const elapsed = lastDraw ? Math.min(now - lastDraw, 100) : 32
      const blend = 1 - Math.exp(-elapsed / 180)
      // If the browser blocks video playback, the real still's light can
      // still move on its own between pointer interactions.
      const idle = (!videoReady || video.paused) && now - lastInput > 2500
      const targetX = idle ? 0.5 + 0.27 * Math.sin(now / 2400) : target.x
      const targetY = idle ? 0.5 + 0.2 * Math.cos(now / 1800) : target.y
      pointer.x += (targetX - pointer.x) * blend
      pointer.y += (targetY - pointer.y) * blend
      lastDraw = now

      const zoom = Math.max(1, width / SCENE_WIDTH, height / SCENE_HEIGHT)
      const wallWidth = SCENE_WIDTH * zoom
      const wallHeight = SCENE_HEIGHT * zoom
      const left = (width - wallWidth) / 2
      const top = (height - wallHeight) / 2

      try {
        // Draw the original wall frame, centered and cropped, not stretched.
        ctx.setTransform(pixels, 0, 0, pixels, 0, 0)
        ctx.globalCompositeOperation = 'source-over'
        if (videoReady) ctx.drawImage(video, 0, 0, FRAME_WIDTH, FRAME_HEIGHT, left, top, wallWidth, wallHeight)
        else ctx.drawImage(base, left, top, wallWidth, wallHeight)

        // Use only a small offscreen canvas around the light to keep CPU and
        // memory usage bounded, including on older mobile devices.
        const radius = 155 * zoom
        const lightSize = Math.ceil(radius * 2 * pixels)
        if (lightCanvas.width !== lightSize || lightCanvas.height !== lightSize) {
          lightCanvas.width = lightSize
          lightCanvas.height = lightSize
        }
        const x = pointer.x * width - radius
        const y = pointer.y * height - radius

        lightCtx.setTransform(pixels, 0, 0, pixels, 0, 0)
        lightCtx.globalCompositeOperation = 'source-over'
        lightCtx.fillStyle = '#000'
        lightCtx.fillRect(0, 0, lightSize / pixels, lightSize / pixels)
        if (videoReady) {
          lightCtx.drawImage(video, FRAME_WIDTH, 0, FRAME_WIDTH, FRAME_HEIGHT, left - x, top - y, wallWidth, wallHeight)
        } else {
          lightCtx.drawImage(matte, left - x, top - y, wallWidth, wallHeight)
        }

        const glow = lightCtx.createRadialGradient(radius, radius, 0, radius, radius, radius)
        glow.addColorStop(0, '#00f104')
        glow.addColorStop(0.22, '#00f104')
        glow.addColorStop(0.72, '#004600')
        glow.addColorStop(1, '#000')
        lightCtx.globalCompositeOperation = 'multiply'
        lightCtx.fillStyle = glow
        lightCtx.fillRect(0, 0, lightSize / pixels, lightSize / pixels)

        ctx.globalCompositeOperation = 'screen'
        ctx.drawImage(lightCanvas, x, y, lightSize / pixels, lightSize / pixels)
        ctx.globalCompositeOperation = 'source-over'
        canvas.style.visibility = 'visible'
      } catch {
        // If a browser loses its Canvas 2D context or a decoded frame
        // becomes unusable, the actual scene poster stays visible.
        canvas.style.visibility = 'hidden'
        cancelAnimationFrame(frameId)
        video.pause()
      }
    }

    function syncPlayback() {
      cancelAnimationFrame(frameId)
      if (!visible || document.hidden || stopped) {
        video.pause()
        return
      }
      // Both autoplay rejection and decoding failure fall back to the actual
      // still and matte; the pointer light remains interactive.
      try {
        video.play()?.catch(() => {})
      } catch {
        // Some embedded browsers reject playback synchronously.
      }
      frameId = requestAnimationFrame(draw)
    }

    resize()
    const resizeObserver = typeof ResizeObserver === 'function' ? new ResizeObserver(resize) : null
    resizeObserver?.observe(canvas)
    window.addEventListener('resize', resize)
    window.addEventListener('pointermove', onPointer, { passive: true })
    window.addEventListener('pointerdown', onPointer, { passive: true })
    document.addEventListener('visibilitychange', syncPlayback)
    const intersectionObserver = typeof IntersectionObserver === 'function'
      ? new IntersectionObserver(entries => {
        visible = entries[0]?.isIntersecting ?? true
        syncPlayback()
      }) : null
    intersectionObserver?.observe(canvas)
    syncPlayback()

    return () => {
      stopped = true
      cancelAnimationFrame(frameId)
      video.pause()
      resizeObserver?.disconnect()
      intersectionObserver?.disconnect()
      window.removeEventListener('resize', resize)
      window.removeEventListener('pointermove', onPointer)
      window.removeEventListener('pointerdown', onPointer)
      document.removeEventListener('visibilitychange', syncPlayback)
    }
  }, [animated])

  return (
    <div className="scene-fallback" aria-hidden="true" data-testid="scene-fallback">
      <img className="scene-fallback__poster" src={posterUrl} alt="" draggable="false" />
      {animated && (
        <>
          <video
            ref={videoRef}
            className="scene-fallback__source"
            muted
            playsInline
            loop
            preload="auto"
            disablePictureInPicture
            tabIndex={-1}
          >
            <source src={mp4Url} type="video/mp4" />
            <source src={webmUrl} type="video/webm" />
          </video>
          <canvas ref={canvasRef} className="scene-fallback__canvas" style={{ visibility: 'hidden' }} data-testid="scene-fallback-canvas" />
        </>
      )}
    </div>
  )
}
