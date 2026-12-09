# Hybrid HDR

An HDR light probe that fits in an 8-bit PNG. The RGB channels are the image as usual; the alpha channel stores only the light above 1.0, on a log scale. In Blender, the probe stays an 8-bit texture and uses a quarter of the VRAM of a float EXR.

**New here? Read the [step-by-step guide](docs/guide.md)** from photo to lit Blender scene.

## Tools

**Hybrid HDR Light Probe** (web app): [open it](https://Renderbrandt-67.github.io/hybrid-hdr/)
Turns an ordinary 8-bit photo, panorama or film frame into an HDR light probe. It finds the clipped light sources and rebuilds them above white, using the glow around each light to estimate its colour. A starburst marks the sun or a bare bulb as the brightest light; large blown-out areas are treated as sky; and you can mark the key light yourself with ☀, or tap "Point out the sun" to build the sun at its true 0.53° size for sharp shadows. Neon signs and coloured LEDs, which the finder skips as coloured surfaces, can be added with "Mark a light". You set the strengths, or measure them from a shadow in the scene. For non-panoramic frames, it estimates the lens (FOV, tilt, roll and depth of field) and places the frame in a 360° probe at its true angular size. The rest of the sphere can be filled with AI: it exports the probe and a mask for an outpainting tool (ChatGPT, Skybox AI, Photoshop Generative Fill), suggests a prompt with the sun's exact direction, and puts your real pixels back over the result. If the sun isn't visible, it can find it from the shadows of upright objects. For indoor scenes it measures the room: camera height (typed, or from a door or other object of known height), the floor outline and the ceiling height, saved inside the hybrid PNG for the Blender light rig. It exports a hybrid PNG, OpenEXR or Radiance .hdr. It runs in any browser with no install, and also works offline: download `index.html` and open it.

**Hybrid HDR PNG for Blender** (extension, [`blender/hybrid_hdr_png`](blender/hybrid_hdr_png))
Brings the hybrid format into Blender 4.2+. It imports hybrid PNGs as a world environment and decodes them in the shader, so the probe uses 4 bytes per pixel instead of 16. It also exports any HDRI to the format, one at a time or a whole folder at once.

It also turns HDRIs into real lights (World properties > Hybrid HDR PNG > Lights from HDRI), for any HDRI, hybrid or not:
- **Add Sun from HDRI**: a Sun lamp with the sun's direction, colour, strength and angular size, and the sun removed from the HDRI so it isn't counted twice.
- **Build Light Rig**: each bright area (lamps, windows, softboxes) becomes an area light with matching colour and power. With the scene scale from the web tool, lights are mounted on the measured ceiling and walls; otherwise on a box room or a sphere you set.

Light units were measured in Cycles: a Sun lamp's strength equals the irradiance of the sun disc (radiance × solid angle), and an area light's radiance is power / (π × area).
Install it by downloading [`hybrid_hdr_png-1.2.0.zip`](https://github.com/Renderbrandt-67/hybrid-hdr/raw/main/dist/hybrid_hdr_png-1.2.0.zip) (also on [Releases](../../releases)) and dragging it into Blender, or use Preferences > Get Extensions > Install from Disk.
It adds File > Import / Export > Hybrid HDR PNG, and a panel in World properties.
To batch-convert from the command line: `blender -b -P blender/hybrid_hdr_png/__init__.py -- HDRI_FOLDER OUT_FOLDER --recursive`

**Hybrid HDR Compare** (script, [`blender/hybrid_compare.py`](blender/hybrid_compare.py))
Checks whether the format holds up on your HDRIs. It renders a glossy product scene lit by each HDRI twice, once from the original float file and once from the hybrid PNG. For each HDRI it saves a side-by-side image with a difference map, and a report of render error, VRAM and disk size.

```
blender -b -P hybrid_compare.py -- studio.exr sky.hdr --out compare --samples 256 --res 1920x1080 --gpu
```

**Hybrid HDR Timing** (script, [`blender/hybrid_timing.py`](blender/hybrid_timing.py))
Measures render time with each HDRI as the original float file and as the hybrid PNG. Every render starts from a fresh scene, and the order alternates between repeats so neither version gets a warm cache. It reports the median setup time (image load, upload and the world's light-sampling map), sampling time and total, plus raw times in a CSV. `--map auto` uses Blender's default light-sampling map; `--map 2048` gives both versions the same map size for a like-for-like comparison.

```
blender -b --factory-startup -P hybrid_timing.py -- studio.exr sky.hdr --out timing --samples 256 --map 2048 --gpu
```

Measured on an RTX 4090 (Blender 5.2, 4K HDRIs, 256 samples, 960×540, 3 repeats): setup time is the same for both versions; sampling is about 7–14% slower with the hybrid because of the decode in the world shader; total render time is within 2–10% of the float version, with a quarter of the VRAM.

## The format

| Alpha | Meaning |
|---|---|
| 255 | An ordinary 8-bit sRGB pixel, untouched |
| < 255 | RGB = the light's colour (brightest channel = 1.0); brightness = `range ^ ((255 − alpha) / 255)` |

Optional `tEXt` chunk `HybridHDRScene`: JSON with `camera_height` (m), `ceiling` (m above the camera) and `walls` (the floor outline, metres, in the probe's own directions).

`range` is stored in a PNG `tEXt` chunk: `HybridHDR` = `v1;range=65536;encoding=log;alpha255=ldr`. The default 65536 gives about 4.4% brightness steps from 1× to 65,536×. The web tool raises it in powers of two when a light is brighter (a true-size sun can reach several hundred thousand), so decoders must read `range` from the file.

Decoders should decode each texel and then filter. Filtering the encoded values blends log-brightness and loses energy around small bright sources. The Blender extension does this with four nearest-texel lookups and a bilinear blend.

The file is a normal PNG, so any viewer opens it, but lights appear see-through there. Don't re-save it in an editor that premultiplies alpha.

More background and test results: [docs/writeup.md](docs/writeup.md).

## How it compares

Hybrid HDR is not the most compact HDR format. Its aim is narrower: an HDR light probe that is still an ordinary PNG, works in renderers with node shaders and no special GPU support, and covers sun-level brightness in 8 bits per channel.

| Format | GPU memory per pixel | Range | Ordinary pixels | Encoding | Notes |
|---|---|---|---|---|---|
| Float EXR / .hdr as Blender loads them | 16 bytes (RGBA float) | Full float | Stored as float | None | What Cycles uses today |
| Half-float | 8 bytes | Up to 65,504 | Stored as float | Instant: a simple conversion | Halves float memory |
| **Hybrid HDR** | **4 bytes** (8-bit RGBA) | 1× to `range` (65,536× by default, adjustable) on a log scale, ~4.4% steps | **Untouched 8-bit sRGB** | **Fast: one simple formula per pixel, no search, no quality settings** | Decoded in the shader; opens in any image viewer |
| RGBM | 4 bytes | Small, typically 6–8× white, linear | Every pixel rescaled | Fast: one formula per pixel | Made for game lightmaps; too little range for a sun |
| RGBE (Radiance .hdr) | 16 bytes once loaded | Huge, ~1% precision | Every pixel encoded | Fast: one formula per pixel | A disk format: its shared exponent can't be filtered, so renderers convert it to float |
| BC6H | 1 byte | Half-float range | Every pixel compressed | Slow at high quality: searches each 4×4 block for the best fit; needs an encoder such as NVIDIA Texture Tools or AMD Compressonator | Hardware HDR texture compression (DirectX, Vulkan, Metal); needs renderer support |

**BC6H is the better choice where your renderer supports it.** It is a quarter of Hybrid HDR's size and decoded in hardware. Cycles doesn't use it, and neither do many tools, so Hybrid HDR fills that gap with nothing more than a PNG and a few shader nodes. Encoding is also quick and needs no special tools, so a whole folder of HDRIs can be converted in one batch, or an HDRI converted at load time.

**It can start without an HDR capture.** RGBM, RGBE and BC6H only store HDR data, so they need a real HDR source. Hybrid HDR comes with a way to build a light probe from an ordinary 8-bit photo, panorama or film frame: the web tool finds the clipped lights, takes their colour from the glow around them and rebuilds them above white. The brightness of each light is an estimate, set by you or measured from a shadow in the scene, because the clipped pixels never recorded it. The result is plausible, art-directable lighting rather than measured lighting. Rebuilding HDR from a single image is an active research area; this is a practical, free version of it with control over each light.

What Hybrid HDR gives up: bright pixels are stored less precisely than in RGBE (about 4.4% brightness steps, which tested invisible in lighting), and image editors that treat alpha as transparency can damage the data.

## License

GPL-3.0-or-later. See [LICENSE](LICENSE).
