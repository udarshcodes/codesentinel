# Hero scene fallback assets

These assets are rendered from the **same published Spline scene** that
`HeroScene.jsx` uses, rather than an artist's approximation.

Source: https://prod.spline.design/Slk6b8kz3LRlKiyk/scene.splinecode

Source SHA-256 at capture:
`903fe02053814287b9f479fecdef715eb2ef87edfccbec684698307bca46e5ea`.

Captured offline with the repository's Spline runtime (`2.0.66`), using its
WebGL renderer in an isolated graphics-enabled browser. The original scene
contains a tiled wall with an animation of its cloner and a green
cursor-following light behind the tiles.

- `wall.mp4` and `wall.webm`: interchangeable 3-second silent, seamlessly
  reversing loops, rendered at 20 fps. Each 1920×540 frame packs a 960×540
  real unlit wall render on the left and the corresponding grayscale
  light-occlusion matte on the right. Both passes use the same animation
  state. The matte was derived by expanding the scene's existing green
  ellipse behind the tiles and isolating the exposed green gaps.
- `base.webp` and `matte.webp`: the first frame's two passes, used if media
  playback fails.
- `poster.webp`: an original wall frame with the green light composited in
  place, for reduced motion, loading, or Canvas 2D failure.

The Canvas 2D renderer applies the green radial light to the synchronized
matte in response to pointer and touch input. This preserves the actual
rendered wall and its moving tile gaps without requiring WebGL or WebGPU.
It is not a full software implementation of Spline: the looping capture,
camera crop, and point-light reflection approximation may differ from the
live 3D renderer. Graphics-capable browsers still use the unmodified
original scene.

If the Spline scene changes, regenerate the assets as a matched set; see
`frontend/scripts/render_hero_fallback.py`. The capture script uses internal
runtime render controls offline, so check those controls against the
installed runtime version before regenerating.
