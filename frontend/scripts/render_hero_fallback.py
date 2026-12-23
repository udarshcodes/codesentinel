"""Optional offline asset generator; not a dependency of the application.

Install Pillow, numpy, playwright and FFmpeg, then install a Playwright
Chromium browser (or pass --chromium with a compatible executable).
Download the published .splinecode file locally and pass its path.

Example (from frontend/):
    python scripts/render_hero_fallback.py /path/to/scene.splinecode

The render environment serves only local trusted scene/runtime files.
The capture uses internal Spline 2.0.66 controls, not production APIs.
"""
import argparse
import base64
import io
import mimetypes
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from urllib.parse import urlparse

import numpy as np
from PIL import Image
from playwright.sync_api import sync_playwright

FRONTEND = Path(__file__).resolve().parents[1]
RUNTIME = FRONTEND / "node_modules/@splinetool/runtime/build"
OUTPUT = FRONTEND / "src/assets/scene-fallback"
WIDTH, HEIGHT = 960, 540
FRAMES, FPS = 31, 20

PAGE = """<!doctype html>
<html><body style="margin:0;background:black">
<canvas id="scene" style="display:block;width:100vw;height:100vh"></canvas>
<script type="module">
import { Application } from './runtime/runtime.standalone.webgl.js'
try {
  const app = new Application(document.getElementById('scene'), {
    htmlContentMode: 'none', renderer: 'webgl', renderMode: 'manual', wasmPath: '/runtime/'
  })
  window.app = app
  await app.load('/scene.splinecode')
  app._renderer.setAnimationLoop(null)
  // Halve the orthographic zoom to capture the 1920×1080 view in 960×540.
  app._camera.zoom *= 0.5
  app._camera.updateProjectionMatrix()
  const cursor = app.findObjectByName('Cursor')
  const ellipse = app.findObjectByName('Ellipse')
  const light = app.findObjectByName('Point Light')
  if (!cursor || !ellipse || !light) throw Error('Unexpected Spline scene objects')
  light.hide()
  ellipse.hide()
  cursor.position.x = app._camera.position.x
  cursor.position.y = app._camera.position.y
  ellipse.scale.x = ellipse.scale.y = 24
  const start = app.time
  window.renderPair = t => {
    ellipse.hide()
    app.requestRender()
    app.render(start + t)
    const base = app.canvas.toDataURL('image/png')
    ellipse.show()
    app._renderer.renderSplineScene(app._scene, app._camera)
    const matte = app.canvas.toDataURL('image/png')
    ellipse.hide()
    return [base, matte]
  }
  window.loaded = true
} catch (error) { window.failure = String(error) }
</script></body></html>"""


def capture(scene, chromium, software, frames):
    with sync_playwright() as p:
        # Software rendering is only for this isolated, local capture of
        # trusted scene data. Do not ask site visitors to change GPU flags.
        args = (["--use-gl=angle", "--use-angle=swiftshader",
                 "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"]
                if software else [])
        browser = p.chromium.launch(executable_path=chromium, args=args, headless=True)
        try:
            page = browser.new_page(viewport={"width": WIDTH, "height": HEIGHT},
                                    device_scale_factor=1)

            def route(request):
                url = urlparse(request.request.url)
                if url.netloc != "scene.test":
                    request.abort()
                    return
                if url.path == "/":
                    request.fulfill(body=PAGE, content_type="text/html")
                    return
                if url.path == "/scene.splinecode":
                    path = scene
                elif url.path.startswith("/runtime/"):
                    path = (RUNTIME / url.path.removeprefix("/runtime/")).resolve()
                    if not path.is_relative_to(RUNTIME.resolve()):
                        request.abort()
                        return
                else:
                    request.abort()
                    return
                if path.is_file():
                    request.fulfill(path=str(path), content_type=(
                        mimetypes.guess_type(str(path))[0] or "application/octet-stream"))
                else:
                    request.abort()

            page.route("**/*", route)
            page.goto("https://scene.test/")
            page.wait_for_function("window.loaded || window.failure", timeout=60000)
            if not page.evaluate("!!window.loaded"):
                raise RuntimeError(page.evaluate("window.failure"))
            for i in range(FRAMES):
                data = page.evaluate("t => renderPair(t)", i * 1000 / FPS)
                a, b = [
                    np.array(Image.open(io.BytesIO(base64.b64decode(s.split(",")[1])))
                             .convert("RGB"), dtype=np.int16) for s in data
                ]
                assert a.shape == b.shape == (HEIGHT, WIDTH, 3)
                green = lambda arr: np.maximum(0, arr[:, :, 1] - np.maximum(arr[:, :, 0], arr[:, :, 2]))
                strength = np.uint8(np.clip((green(b) - green(a) - 3) * 255.0 / 236, 0, 255))
                # Remove minor green temporal antialiasing remnants from the
                # base pass; green light comes exclusively from the matte.
                a[:, :, 1] = np.minimum(a[:, :, 1], np.maximum(a[:, :, 0], a[:, :, 2]) + 2)
                base = Image.fromarray(a.astype(np.uint8))
                matte = Image.fromarray(strength)
                combined = Image.new("RGB", (WIDTH * 2, HEIGHT))
                combined.paste(base, (0, 0))
                combined.paste(matte.convert("RGB"), (WIDTH, 0))
                combined.save(frames / f"{i:03d}.png")
                print(f"Captured {i + 1}/{FRAMES}", flush=True)
        finally:
            browser.close()


def encode(frames, output):
    output.mkdir(parents=True, exist_ok=True)
    first = Image.open(frames / "000.png")
    base = first.crop((0, 0, WIDTH, HEIGHT))
    matte = first.crop((WIDTH, 0, WIDTH * 2, HEIGHT)).convert("L")
    base.save(output / "base.webp", quality=94, method=6)
    matte.save(output / "matte.webp", lossless=True, method=6)
    xx, yy = np.meshgrid(np.arange(WIDTH), np.arange(HEIGHT))
    radius = np.hypot(xx - WIDTH * .74, yy - HEIGHT * .44) / 77.5
    green = np.interp(radius, [0, .22, .72, 1], [241, 241, 70, 0]) * np.asarray(matte) / 255
    poster = np.array(base, dtype=float)
    poster[:, :, 1] = 255 - (255 - poster[:, :, 1]) * (255 - green) / 255
    Image.fromarray(poster.astype(np.uint8)).save(output / "poster.webp", quality=94, method=6)

    sequence = list(range(FRAMES)) + list(range(FRAMES - 2, 0, -1))
    for i, src in enumerate(sequence):
        (frames / f"loop{i:03d}.png").write_bytes((frames / f"{src:03d}.png").read_bytes())
    common = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-framerate",
              str(FPS), "-i", str(frames / "loop%03d.png"), "-an", "-pix_fmt", "yuv420p"]
    subprocess.run(common + ["-c:v", "libx264", "-preset", "slow", "-crf", "20",
                             "-profile:v", "baseline", "-movflags", "+faststart",
                             str(output / "wall.mp4")], check=True)
    subprocess.run(common + ["-c:v", "libvpx-vp9", "-deadline", "good", "-cpu-used", "3",
                             "-row-mt", "1", "-crf", "23", "-b:v", "0",
                             str(output / "wall.webm")], check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scene", type=Path)
    parser.add_argument("--chromium", help="Optional browser executable")
    parser.add_argument("--software", action="store_true",
                        help="Opt in to isolated local CPU rendering of trusted scene data")
    parser.add_argument("--output", type=Path, default=OUTPUT)
    options = parser.parse_args()
    if not options.scene.is_file() or not (RUNTIME / "runtime.standalone.webgl.js").is_file():
        parser.error("The local scene file and installed Spline runtime are required")
    with TemporaryDirectory() as tmp:
        frames = Path(tmp)
        capture(options.scene.resolve(), options.chromium, options.software, frames)
        encode(frames, options.output)
