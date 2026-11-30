# Hybrid HDR PNG: 4× less memory for HDRI lighting, decoded in the shader

**TL;DR:** An 8-bit RGBA PNG can carry an HDRI at 4 bytes per pixel instead of 16 (float) or 8 (half). Plain 8-bit pixels stay exactly as they are; the alpha channel stores only the light that goes above 1.0, on a log scale. A small node setup decodes it at render time, so Cycles keeps the probe as an 8-bit texture. In my tests, the renders differ from the float originals by less than Cycles' own sampling noise. The add-on, a comparison script and a web tool for building these files are linked below.

## The problem

An HDRI is one texture, but it's a big one. An 8K equirect costs 512 MB as float RGBA in Cycles, and a 16K one costs 2 GB. That's before any scene textures, and it adds up fast when you switch between several probes in look-dev. Most of those pixels never exceed 1.0; only the sun, lamps and windows need the range.

## The format

- **Alpha = 255:** an ordinary 8-bit sRGB pixel, untouched. Most of the image.
- **Alpha < 255:** the RGB holds the light's colour, normalised so its brightest channel is 1.0. Brightness = `range ^ ((255 − alpha) / 255)`.
- `range` is stored in a PNG `tEXt` chunk (`HybridHDR`, default 65536). That gives about 4.4% brightness steps from 1× to 65,536×.

The file is a normal PNG: any viewer opens it, and lights just appear see-through there.

**Prior art:** this sits in the same family as RGBM and RGBE (Radiance .hdr), which also put a brightness multiplier in a fourth channel. The differences here:

1. Alpha 255 means a pixel is exactly its 8-bit value. There's no shared exponent and no precision loss in the LDR range, which is most of the image.
2. Decoding is designed to be correct under texture filtering (next section).
3. It's built around an authoring tool that rebuilds lights from 8-bit photos, film frames and plates.

## Decoding in Cycles and EEVEE

- The PNG loads as an ordinary 8-bit sRGB image with alpha mode **Channel Packed**, so there's no premultiplication and Cycles keeps it at 4 bytes per pixel.
- **Filtering:** letting the Image Texture node filter the encoded values is wrong. It blends log-brightness, which loses energy around small, very bright sources: about 13% of a sun-and-sky probe's total light in my tests.
- So the world setup samples the four nearest texels, decodes each, then blends them bilinearly. That costs four lookups instead of one; filtering after decoding is exact to within 1%.
- An equirect UV node group stands in for the Environment Texture node, which has no Alpha output.

## Results

*Glossy product scene (mirror, gloss and brushed-metal spheres, plastic torus, matte cylinder on a floor). Cycles, same seed, adaptive sampling and denoising off. "Noise floor" is the same float HDRI rendered twice with different seeds.*

**Real HDRIs:** [fill in from `report.txt`]

| HDRI | Resolution | VRAM float → hybrid | Disk EXR/HDR → PNG | Mean diff (of 255) | PSNR | Linear median / 99% |
|---|---|---|---|---|---|---|
| [name] | [ ] | [ ] → [ ] MB | [ ] → [ ] MB | [ ] | [ ] dB | [ ] / [ ] |
| [name] | | | | | | |
| [name] | | | | | | |

[GPU, Blender version, samples, resolution]

**Synthetic, preliminary (CPU, 64 samples, 480×270):**

| HDRI | Mean diff | PSNR | Noise floor (mean diff) |
|---|---|---|---|
| Studio softboxes | 0.80 | 49.0 dB | 3.6 |
| Sun and sky, 40,000× sun | 0.67 | 52.1 dB | 4.7 |

[Attach 1–2 `_compare.png` images: original, hybrid, difference ×8]

## How it relates to the 5.2 texture cache

The Cycles texture cache in 5.2 LTS solves a different part of the problem: it loads only the tiles and mip levels a render needs. Some things to test and discuss:

- The two could stack. Whatever the cache does load would be 4× smaller as hybrid. [fill in: memory with the cache on, float vs hybrid]
- A world probe is seen from every direction and drives importance sampling, so it may need most of its full-resolution tiles anyway. [fill in, if measured]
- The hybrid file is a single portable PNG with no generated .tx sidecars.

## Limits

- Overrange pixels carry 8-bit hue and about 4.4% brightness steps. That's fine for lighting, but coarser than EXR if you need exact values off the sun disc. A smaller `range` gives finer steps.
- Other apps treat alpha as transparency, so the file must not be re-saved by an editor that premultiplies alpha.
- I haven't yet measured the cost of four lookups on GPU, or tested EEVEE. [fill in]

## Questions for developers

1. Would native support make sense? For example, an image alpha mode or colour space "Hybrid HDR" that decodes when the image loads to the GPU, with filtering-correct lookups, so the node setup isn't needed.
2. Is there interest in a 4-byte HDR world texture path alongside the texture cache, or does the cache make this unnecessary for world probes in practice?
3. Is there a better-established encoding you'd prefer to standardise on?

## Links

- Extension (Blender 4.2+): [link]. Import/export, batch conversion of HDRI folders, in-shader or float decoding.
- Comparison script, `hybrid_compare.py`: [link]. Run `blender -b -P hybrid_compare.py -- a.exr b.hdr --out compare --gpu`
- Web tool for building hybrid probes from 8-bit images: [link]. It detects clipped lights, estimates their colour from the surrounding glow, measures strength from a lit/shadow pair, and estimates lens FOV, tilt and depth of field for film frames.
