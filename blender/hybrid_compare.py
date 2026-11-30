# Render a glossy product scene lit by each HDRI twice, as the original float image and as a hybrid PNG
# decoded in the shader, then report the difference and the VRAM each one needs.
#
#   blender -b -P hybrid_compare.py -- studio.exr sky.hdr --out compare [--samples 128] [--res 960x540]
#                                      [--range 65536] [--gpu]
#
# For each HDRI it writes <name>_compare.png (original | hybrid | difference x8) and adds a line to report.txt.

import math
import os
import sys

import bpy
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:  # the extension folder next to this script (repo layout)
    import hybrid_hdr_png as H  # noqa: E402
except ImportError:
  try:  # or the single-file add-on next to it
    import hybrid_hdr_io as H  # noqa: E402
  except ImportError:  # or the installed extension
    import importlib, addon_utils  # noqa: E402
    mod = next((m.__name__ for m in addon_utils.modules() if m.__name__.endswith("hybrid_hdr_png")), None)
    if mod is None:
        sys.exit("Install the Hybrid HDR PNG extension, or keep this script next to the hybrid_hdr_png folder.")
    H = importlib.import_module(mod)


def parse_args():
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    opts = {"out": "compare", "samples": 128, "res": "960x540", "range": H.DEFAULT_RANGE, "gpu": False}
    files, i = [], 0
    while i < len(argv):
        a = argv[i]
        if a == "--gpu":
            opts["gpu"] = True
        elif a.startswith("--"):
            opts[a[2:]] = argv[i + 1]
            i += 1
        else:
            files.append(os.path.abspath(a))
        i += 1
    if not files:
        sys.exit("Give one or more .exr/.hdr files after --")
    opts["samples"], opts["range"] = int(opts["samples"]), float(opts["range"])
    opts["w"], opts["h"] = (int(v) for v in opts["res"].lower().split("x"))
    opts["out"] = os.path.abspath(opts["out"])
    return files, opts


def material(name, color, metallic=0.0, roughness=0.5, coat=0.0):
    m = bpy.data.materials.new(name)
    try:
        m.use_nodes = True
    except AttributeError:
        pass
    b = m.node_tree.nodes.get("Principled BSDF")
    b.inputs["Base Color"].default_value = (*color, 1)
    b.inputs["Metallic"].default_value = metallic
    b.inputs["Roughness"].default_value = roughness
    for key in ("Coat Weight", "Clearcoat"):
        if key in b.inputs:
            b.inputs[key].default_value = coat
            break
    return m


def build_scene(opts):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    sc = bpy.context.scene
    sc.render.engine = "CYCLES"
    c = sc.cycles
    c.samples, c.use_adaptive_sampling, c.use_denoising, c.seed = opts["samples"], False, False, 7
    if opts["gpu"]:
        prefs = bpy.context.preferences.addons["cycles"].preferences
        for kind in ("OPTIX", "CUDA", "HIP", "METAL", "ONEAPI"):
            try:
                prefs.compute_device_type = kind
                prefs.get_devices()
                if any(d.type == kind for d in prefs.devices):
                    for d in prefs.devices:
                        d.use = d.type == kind
                    c.device = "GPU"
                    break
            except TypeError:
                continue
    sc.render.resolution_x, sc.render.resolution_y, sc.render.resolution_percentage = opts["w"], opts["h"], 100
    sc.world = bpy.data.worlds.new("World")

    def add(obj_op, mat, **kw):
        obj_op(**kw)
        o = bpy.context.object
        o.data.materials.append(mat)
        for p in o.data.polygons:
            p.use_smooth = True
        return o

    add(bpy.ops.mesh.primitive_plane_add, material("Floor", (0.18, 0.18, 0.18), roughness=0.45), size=40)
    add(bpy.ops.mesh.primitive_uv_sphere_add, material("Mirror", (0.95, 0.95, 0.95), 1.0, 0.0),
        radius=0.6, location=(-1.45, 0.3, 0.6), segments=96, ring_count=48)
    add(bpy.ops.mesh.primitive_uv_sphere_add, material("Black gloss", (0.02, 0.02, 0.02), 0.0, 0.08, coat=1.0),
        radius=0.6, location=(0.0, 0.0, 0.6), segments=96, ring_count=48)
    add(bpy.ops.mesh.primitive_uv_sphere_add, material("Brushed metal", (0.8, 0.75, 0.7), 1.0, 0.3),
        radius=0.6, location=(1.45, 0.3, 0.6), segments=96, ring_count=48)
    add(bpy.ops.mesh.primitive_torus_add, material("Red plastic", (0.6, 0.04, 0.03), 0.0, 0.2),
        location=(0.75, -1.0, 0.25), major_radius=0.45, minor_radius=0.2)
    add(bpy.ops.mesh.primitive_cylinder_add, material("White matte", (0.8, 0.8, 0.8), 0.0, 0.7),
        radius=0.3, depth=0.9, location=(-0.75, -1.0, 0.45), vertices=96)

    cam = bpy.data.cameras.new("Camera")
    cam.lens = 50
    co = bpy.data.objects.new("Camera", cam)
    sc.collection.objects.link(co)
    co.location = (0, -7.2, 2.4)
    co.rotation_euler = (math.radians(75), 0, 0)
    sc.camera = co
    return sc


def float_world(sc, path):
    img = bpy.data.images.load(path, check_existing=True)
    nt = sc.world.node_tree
    for n in list(nt.nodes):
        nt.nodes.remove(n)
    tc = nt.nodes.new("ShaderNodeTexCoord")
    env = nt.nodes.new("ShaderNodeTexEnvironment")
    env.image = img
    bg = nt.nodes.new("ShaderNodeBackground")
    out = nt.nodes.new("ShaderNodeOutputWorld")
    nt.links.new(tc.outputs["Generated"], env.inputs["Vector"])
    nt.links.new(env.outputs["Color"], bg.inputs["Color"])
    nt.links.new(bg.outputs["Background"], out.inputs["Surface"])
    return img


def hybrid_world(sc, png):
    nt = sc.world.node_tree
    for n in list(nt.nodes):
        nt.nodes.remove(n)
    img, rng = H.load_hybrid_texture(png)
    H.set_world_shader_decode(bpy.context, img, rng, 1.0)
    return img


def render(sc, base):
    """Render once; return (linear float RGB, display uint8 RGB), both top row first."""
    sc.render.filepath = base
    s = sc.render.image_settings
    s.file_format, s.color_depth = "OPEN_EXR", "32"
    bpy.ops.render.render(write_still=True)
    lin = load_pixels(base + ".exr")
    # Save the same result through the scene's view transform, as you'd see it
    rr = bpy.data.images["Render Result"]
    s.file_format, s.color_mode, s.color_depth = "PNG", "RGB", "8"
    rr.save_render(base + ".png", scene=sc)
    disp = np.rint(load_pixels(base + ".png") * 255).astype(np.int16)
    return lin, disp


def load_pixels(path):
    img = bpy.data.images.load(path, check_existing=False)
    w, h = img.size
    px = np.empty(w * h * 4, dtype=np.float32)
    img.pixels.foreach_get(px)
    bpy.data.images.remove(img)
    return px.reshape(h, w, 4)[::-1, :, :3].copy()


def heat(d):
    t = np.clip(d, 0, 1)[..., None]
    lo, mid, hi = np.array([0, 0, 0]), np.array([255, 90, 54]), np.array([255, 255, 255])
    return np.where(t < 0.5, lo + (mid - lo) * (t * 2), mid + (hi - mid) * (t * 2 - 1))


def main():
    files, o = parse_args()
    os.makedirs(o["out"], exist_ok=True)
    lines = ["Hybrid HDR comparison, %d samples, %dx%d, range %g" % (o["samples"], o["w"], o["h"], o["range"]), ""]
    for path in files:
        name = os.path.splitext(os.path.basename(path))[0]
        tmp = os.path.join(o["out"], "_work")
        os.makedirs(tmp, exist_ok=True)
        sc = build_scene(o)
        conv = H.convert_file(path, os.path.join(o["out"], name + "_hybrid.png"), o["range"])

        sc = build_scene(o)
        float_world(sc, path)
        lin_a, disp_a = render(sc, os.path.join(tmp, name + "_float"))
        sc = build_scene(o)
        hybrid_world(sc, conv["dst"])
        lin_b, disp_b = render(sc, os.path.join(tmp, name + "_hybrid"))

        d = np.abs(disp_a - disp_b).max(axis=2).astype(np.float32)
        mse = float(np.mean((disp_a - disp_b).astype(np.float32) ** 2))
        psnr = 99.0 if mse == 0 else 10 * math.log10(255.0 ** 2 / mse)
        lum = lin_a.max(axis=2)
        rel = np.abs(lin_a - lin_b).max(axis=2)[lum > 0.01] / lum[lum > 0.01]

        h, w = d.shape
        sheet = np.zeros((h, w * 3 + 16, 4), dtype=np.uint8)
        sheet[..., 3] = 255
        sheet[:, :w, :3] = disp_a
        sheet[:, w + 8:2 * w + 8, :3] = disp_b
        sheet[:, 2 * w + 16:, :3] = heat(d * 8 / 255.0).astype(np.uint8)
        H.write_png_rgba(os.path.join(o["out"], name + "_compare.png"), sheet)

        line = ("%s  %dx%d  |  VRAM %.0f MB float -> %.0f MB hybrid  |  disk %.1f -> %.1f MB  |  "
                "display diff: mean %.2f, 99.9%% %.0f, max %.0f of 255 levels, PSNR %.1f dB  |  "
                "linear: median %.2f%%, 99%% %.1f%%%s") % (
            name, conv["w"], conv["h"], conv["vram_float"] / 2**20, conv["vram_hybrid"] / 2**20,
            conv["src_bytes"] / 2**20, conv["dst_bytes"] / 2**20,
            float(d.mean()), float(np.percentile(d, 99.9)), float(d.max()), psnr,
            float(np.median(rel)) * 100, float(np.percentile(rel, 99)) * 100,
            "  |  %d px above range clipped" % conv["clipped_at_range"] if conv["clipped_at_range"] else "")
        print(line)
        lines.append(line)
    with open(os.path.join(o["out"], "report.txt"), "w") as f:
        f.write("\n".join(lines) + "\n")
    print("Report: " + os.path.join(o["out"], "report.txt"))


main()
