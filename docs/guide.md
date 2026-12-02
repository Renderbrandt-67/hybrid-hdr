# Hybrid HDR pipeline: from photo to lit Blender scene

Updated December 1, 2026

## Overview

The pipeline turns an ordinary 8-bit photo, film frame or panorama into an HDR light probe in the web app, then into a lit world, a Sun lamp and area lights in Blender. Everything travels in one file: a **hybrid PNG**, an 8-bit image whose alpha channel stores the light above white.

![One hybrid PNG carries the light from the web app into Blender](pipeline.png)

Everything flows left to right through the web app, then into Blender through one file; dashed steps apply only to some images.

Three tools make it up:

| Tool | Where | What it does |
| --- | --- | --- |
| Hybrid HDR Light Probe | [web app](https://renderbrandt-67.github.io/hybrid-hdr/) | Finds and rebuilds the lights, fixes the lens and framing, measures the scene, exports the hybrid PNG |
| Hybrid HDR PNG extension | Blender 4.2+ | Imports the hybrid PNG as a world at a quarter of the VRAM, adds a Sun lamp or a light rig from it |
| Hybrid HDR Compare | Blender, command line | Renders a test scene both ways, to check the format against your own HDRIs |

Which steps you need depends on what you start from:

- **A 360° panorama** (2:1): skip Lens & framing and AI fill.
- **A normal photo or film frame**: do Lens & framing, and optionally AI fill to complete the sphere.
- **An indoor scene** you want as real lights: add Scene scale before exporting.
- **Existing EXR or HDR files**: skip the web app; convert them in Blender (Recipes).

## Before you start

- **Web app:** open [renderbrandt-67.github.io/hybrid-hdr](https://renderbrandt-67.github.io/hybrid-hdr/) in a desktop browser. It runs fully in the browser; nothing is uploaded. To work offline, download `index.html` from the [repository](https://github.com/Renderbrandt-67/hybrid-hdr) and open it.
- **Blender:** 4.2 or newer, Cycles or EEVEE.
- **Extension:** download [hybrid_hdr_png-1.2.0.zip](https://github.com/Renderbrandt-67/hybrid-hdr/raw/main/dist/hybrid_hdr_png-1.2.0.zip) and drag it into Blender, or use **Edit > Preferences > Get Extensions > Install from Disk**. If an older version is installed, uninstall it first and restart Blender.
- **A source image:** a JPG or PNG. Wide, well-exposed images with the light sources in view give the best results; blown-out lights are fine, that is what the app rebuilds.

## Step 1 · Load the image (web app, card 1 Source)

1. Click **Open image**, or drop a file onto the viewer. **Sample scene** loads a test probe with a sun, a window, two lamps and a cast shadow.
2. The app finds the blown-out light sources at once and numbers them on the image. Right after loading, a card under Source asks **How strong are the lights?** Fill it in now or press **Not now**; the same values live in card 4.
3. Read the status line under the viewer: image size, number of lights, peak value.

The viewer has three views and an exposure slider: **Result** (the rebuilt probe), **Original** (the 8-bit input) and **Over 1.0** (a heat map of everything above white). Pull the exposure down to check the lights: rebuilt lights stay bright and keep their colour, while the original's clipped whites go grey.

To zoom, use the mouse wheel, **− / +** or a two-finger pinch, and drag to move around; **Fit** shows the whole image. Zoomed in, the view is drawn from the full-resolution image, and every tap tool still lands on the exact pixel.

Opening a hybrid PNG that the app exported earlier decodes it directly; there is nothing to detect, and you can export it again as EXR or HDR.

## Step 2 · Lens and framing (card 2, normal photos only)

A normal photo covers only part of the sphere, so the app needs its lens to place it at the right angles. A 2:1 panorama skips this card.

1. **Field of view.** If the JPEG has lens data (EXIF), the app fills it in. Otherwise trace two lines along one direction (**Lines along A**) and two along a direction at right angles (**Lines along B**): floor tiles, table edges, building sides. Tap each line's two ends. Tick **B lines are vertical** for walls and poles. Or type **Horizontal FOV**, **Pitch** and **Roll**.
2. **Check the result line:** focal length, field of view, 35 mm equivalent, and the matching Blender camera (focal length on a 36 mm sensor, tilt, roll).
3. **Depth of field (optional).** Set **Camera height**, then **Add blur sample** and tap edges at different distances, some sharp, some blurred. It suggests a focus distance and f-stop for the Blender camera. Four or more samples spread through the depth work best.
4. Choose **Outside the frame**: *Spread the frame's colours* for lighting, *Black* if you will fill it with AI.
5. Click **Place in 360° probe**. The frame lands at its true size and angle with the horizon level. **Back to the original frame** undoes it.

Set the pitch before placing: the sun's height above the horizon and every later measurement depend on it.

## Step 3 · AI fill (optional, card 2 after placing)

AI outpainting invents the rest of the sphere, which gives believable reflections and colour bleed around your frame. It appears under **AI fill** once the frame is placed.

1. Click **Export for AI fill**. You get `…_ai_guide.png` (the 2:1 probe with your frame) and `…_ai_mask.png` (white = fill, black = keep).
2. Type a few words in **What's in the photo** (e.g. "gravel yard, brick warehouse, pine trees"). The app only measures colours and brightness, so it can't name objects; your words replace its guess. Then pick the tool under **Suggest prompt** (*Skybox AI, Krea, HunyuanWorld*, *ChatGPT* or *Photoshop Generative Fill*) and click it. The prompt describes the scene and gives the sun's exact direction if you have pointed it out (step 4). Edit it, then **Copy prompt**.
3. Fill the panorama in the AI tool. Keep it 2:1 equirectangular; scale the guide down to about 2048 × 1024 first if the tool wants a smaller image.
4. Back in the app, click **Load AI panorama**. With **Put my real pixels back** on, your frame is restored at full resolution and the seam is blended. Turn it off for tools that take your photo and place it themselves, such as HunyuanWorld.

The AI image is 8-bit and usually has no sun disc. Rebuild the sun in step 4. Check the seam behind the camera: ChatGPT often fails to join buildings across the left and right edges.

## Step 4 · Lights and strengths (cards 3, 4 and 5)

The 8-bit image shows where the lights are but not how bright, so this step sets their strength. Values are multiples of 8-bit white (1.0).

**Card 3, Find lights.** Defaults suit most images. **Clip threshold** decides what counts as blown out; **Smallest light** ignores specks; **Tint from fringe** colours each light from the glow around it; tick **360° panorama** for 2:1 images so the left and right edges join.

**Card 4, Light strength.**

1. Set **Dimmest light** and **Brightest light**, or pick a preset (Indoor lamps, Overcast sky, Studio softboxes, Sun and sky). The rest fall between on a log scale, ordered by glare size.
2. Keep **A starburst marks the brightest light** and **Big clipped areas are sky, not lights** ticked. Blown-out sky then stays dim instead of outshining the sun.
3. Mark the key light. Tap **☀** on its row (the sun, a bare bulb). It gets the brightest value and every other light stays within 10× the dimmest.
4. Type a value on any light to override it. Identical fixtures should get the same value; alternatively set **Order lights by** to *All the same*.

Three ways to place the sun:

| Situation | Use | How |
| --- | --- | --- |
| Sun visible, faint or merged with sky | **Point out the sun** | Tap it; a true 0.53° disc becomes the key light |
| Sun out of frame or hidden, clear shadows | **Find the sun from shadows** | For upright objects tap base, top, then the top's shadow tip; then **Place the sun there** |
| Lit and shaded patch of one surface | **Measure from a shadow** (card 5) | Select the sun, tap a lit spot and a shadow spot, **Apply to light** |

Shadows and the shadow measurement need a 360° image: place a normal photo first. The shadow measurement also needs a lit spot that is not blown out. A true-size sun usually lands between ×50,000 and ×200,000 against a sky near 1–2.

Check the result with the exposure slider at about −12 EV: only the sun and the strongest lamps should remain.

## Step 5 · Scene scale (card 6, indoor scenes)

Scene scale tells the Blender light rig how far away each lamp is, so lamps land on the real ceiling and walls. Outdoors you can skip it: the sun is effectively infinitely far away. It needs a 360° image.

1. **Camera height.** Type it, or measure it: pick a **Known object** (door 2.03 m, kitchen counter 0.91 m, table 0.75 m, chair seat 0.45 m, person 1.75 m, or *Other*), click **Measure camera height from the object**, then tap where it meets the floor and its top.
2. **Trace floor edges.** Tap where the floor meets the walls, three or more spots spread around the room. Click the button again to stop.
3. **Trace ceiling edges.** Tap where the ceiling meets a wall, a few spots.
4. Read the summary: camera height, ceiling height, room size. It is saved into the hybrid PNG on export.

Every distance scales with the camera height, so measuring it from a door is worth the two taps. The outline is treated as convex: an L-shaped room becomes its outer box.

## Step 6 · Export (card 7)

Export a **hybrid PNG** for this pipeline; it is the only format that carries the scene scale and decodes in Blender's shader at a quarter of the memory.

| Format | Size in VRAM | Carries scene scale | Use it for |
| --- | --- | --- | --- |
| Hybrid PNG | 4 bytes per pixel | Yes | Blender with the extension (recommended) |
| OpenEXR (32-bit) | 16 bytes per pixel | No | Any 3D app, compositing |
| Radiance .hdr | 16 bytes per pixel | No | Older apps |

In the hybrid PNG, alpha 255 means a plain 8-bit pixel; lower alpha holds a brighter light on a log scale. The scale reaches ×65,536 by default and grows automatically when a light is brighter, such as a true-size sun. Ordinary image viewers show those lights as see-through spots; that is expected. Do not re-save the file in an editor that premultiplies alpha.

On the claude.ai copy of the app, EXR and HDR downloads arrive inside a .zip; on the GitHub site they download directly.

## Step 7 · Import into Blender

1. **File > Import > Hybrid HDR PNG (.png)** and pick the exported file.
2. In the import options choose **Decode**:
    - **In shader (8-bit, 4 B/px)**, the default: the probe stays an 8-bit texture and a node group rebuilds the light at render time. An 8K probe takes about 128 MB of VRAM instead of 512 MB.
    - **To float image (16 B/px)**: decoded once into a 32-bit image, like an EXR. Use it if another tool needs a normal float image.
3. Leave **Set as World environment** on and set **Strength** (1.0 = as captured).
4. Import. The world gets the node setup; the scene scale from the file is kept with the image.

To turn the probe, use the Mapping node labelled **Rotate probe** in the World node tree (Z rotation). Lights added in step 8 follow that rotation, so rotate first.

The same importer works for PNGs made by the extension's own exporter (**File > Export > Hybrid HDR PNG**) and its batch converter.

## Step 8 · Lights from the HDRI (Blender)

Both tools sit in **World Properties > Hybrid HDR PNG > Lights from HDRI**. They work on a hybrid PNG world or any Environment Texture HDRI. After running one, change its settings in the **Adjust Last Operation** panel (bottom left of the viewport, or F9); it re-runs immediately.

**Add Sun from HDRI** finds the sun and adds an "HDRI Sun" lamp with the HDRI's direction, colour, strength (irradiance in W/m²) and angular size, so shadow softness matches. With **Remove sun from HDRI** on (the default), the sun's pixels are replaced with the surrounding sky so the light is not counted twice. **Cut-off** sets how much of the glare around the sun counts as sun.

**Build Light Rig** turns each bright area into a rectangular area light with matching colour and power, collected in "HDRI Light Rig". Running it again replaces the rig.

| Setting | Default | What it does |
| --- | --- | --- |
| Brighter than | 2× white | Areas above this become lights |
| Max lights | 12 | Keeps the strongest ones |
| Placement: Auto | on | Uses the file's scene scale: lights flat on the measured ceiling and walls, facing into the room |
| Placement: Room | 6 m room, ceiling 1.2 m above camera, camera 1.6 m | A box room you set; used by Auto when the file has no scene scale |
| Ceiling lights hang | 0 m | Pendants: lights that land on the ceiling are moved this far down along the same view direction (closer and smaller, the same light at the camera) |
| Placement: Sphere | 10 m radius | Lights at one distance, facing the camera; far away is the closest match to the HDRI |
| Remove lights from HDRI | on | Avoids counting the lights twice |

**Order:** outdoors, run **Add Sun** first; skip the rig or raise **Brighter than** so bright sky does not turn into area lights. Indoors, run **Build Light Rig** with Auto after exporting with scene scale. To undo, Ctrl+Z restores both the lights and the world image.

In tests, the Sun lamp matched the HDRI's direction exactly and its strength within 0.2%, and the rig delivered 100.2% of the HDRI's light at the probe point of a measured room.

## Recipes

**Product shot on a film frame or photo (outdoor)**

1. Web app: open the frame, set the lens (EXIF or traced lines), **Place in 360° probe**.
2. Optional: **Export for AI fill**, fill in ChatGPT or Skybox AI with the suggested prompt, **Load AI panorama**.
3. **Point out the sun**, or **Find the sun from shadows**; dimmest about 1.5, brightest 50,000–200,000.
4. Export the hybrid PNG.
5. Blender: import in shader mode, **Rotate probe** to match your camera, **Add Sun from HDRI**.
6. Set the Blender camera to the lens values from card 2, including the suggested focus distance and f-stop if you measured depth of field.

**Interior panorama with practical lights**

1. Web app: open the 2:1 panorama; set the strengths, typing the same value for identical fixtures.
2. Card 6: measure the camera height from a door, trace floor and ceiling edges.
3. Export the hybrid PNG.
4. Blender: import, **Build Light Rig** with Auto placement.

**Existing EXR or HDR library**

1. Blender: **File > Export > Hybrid HDR PNG, batch convert folder**, or from the command line `blender -b -P blender/hybrid_hdr_png/__init__.py -- HDRI_FOLDER OUT_FOLDER --recursive`.
2. Check a few with `hybrid_compare.py` (in the repository's `blender` folder): `blender -b -P hybrid_compare.py -- a.exr b.hdr --out compare --gpu`. It renders a glossy scene both ways and writes a report.
3. Import the PNGs as needed; **Add Sun from HDRI** works on these too.

## Troubleshooting and limits

| Symptom | Cause | Fix |
| --- | --- | --- |
| Lighting looks flat, light from everywhere | A normal photo used as a 360° world, or blown-out sky ranked as a strong light | Place the frame in a 360° probe; keep *Big clipped areas are sky* on; mark the sun with ☀ |
| No sun shadows | Nothing blown out at the sun (common with AI panoramas) | **Point out the sun** or **Find the sun from shadows** |
| A coloured surface turned pink or white | It was treated as a light | Raise **Clip threshold**; saturated colours are normally left alone |
| Neon sign or coloured LEDs not found | Strongly coloured lights look like coloured surfaces to the finder | **Mark a light (neon, coloured)** in card 4, then tap the brightest part; give it about ×5–20 |
| Pendants placed flat on the ceiling | The rig mounts lights on the surface behind them | Set **Ceiling lights hang** to the drop (e.g. 0.6 m), or move them in Blender |
| Import menu entry missing in Blender | Extension not enabled, or the file was renamed when downloaded | Enable it in Preferences; keep the zip's name; uninstall the old version and restart |
| Light rig used a box room | The PNG has no scene scale, or it was imported before updating | Fill in card 6, export again, re-import |
| Hard line behind the camera | The AI panorama's left and right edges don't match | In Photoshop: Offset by half the width, Generative Fill the seam, Offset back |
| Two identical lamps at very different power | Automatic strength ranking | Type the same value on both, or *Order lights by: All the same* |

**Limits.** Brightness above white is reconstructed, not captured: the colour is measured from the glow, but the strength comes from your values, a shadow or the starburst rule. Overrange pixels store 8-bit colour and about 4.4% brightness steps, plenty for lighting but coarser than EXR. Everything outside the frame is either a colour spread or an AI invention. Room placement is only as accurate as the camera height.
