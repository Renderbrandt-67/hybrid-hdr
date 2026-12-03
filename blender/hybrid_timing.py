# Time renders lit by each HDRI as the original float image and as a hybrid PNG decoded in the shader.
#
#   blender -b --factory-startup -P hybrid_timing.py -- studio.exr sky.hdr --out timing
#           [--samples 256] [--res 1920x1080] [--repeats 3] [--map auto|2048] [--range 65536] [--gpu]
#
# --map sets the world's light-sampling map. "auto" (default) is what Blender does out of the box,
# and Blender may then pick different map sizes for the two versions. A number, such as 2048, gives
# both the same map size, which is the like-for-like comparison.
#
# Each HDRI is rendered several times per version, alternating which version goes first so neither
# one always benefits from a warm cache. Every render starts from a fresh scene, so the image is
# loaded and uploaded again each time.
#
#   setup    = a 1-sample render: load the image, upload it, build the light-sampling map, 1 sample
#   total    = a full render at --samples
#   sampling = total - setup (the cost of the samples themselves)
#
# Medians over the repeats go to the console and to timing_report.txt, all raw times to timing.csv.
# Keep this script next to the hybrid_hdr_png folder (or install the Hybrid HDR PNG extension).

import math
import os
import statistics
import sys
import time

import bpy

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
    opts = {"out": "timing", "samples": 256, "res": "960x540", "repeats": 3, "map": "auto", "range": H.DEFAULT_RANGE, "gpu": False}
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
    opts["samples"], opts["repeats"], opts["range"] = int(opts["samples"]), int(opts["repeats"]), float(opts["range"])
    opts["w"], opts["h"] = (int(v) for v in opts["res"].lower().split("x"))
    opts["out"] = os.path.abspath(opts["out"])
    return files, opts


def material(name, color, metallic=0.0, roughness=0.5, coat=0.0):
    m = bpy.data.materials.new(name)
    if bpy.app.version < (5, 0, 0):
        m.use_nodes = True
    b = m.node_tree.nodes.get("Principled BSDF")
    b.inputs["Base Color"].default_value = (*color, 1)
    b.inputs["Metallic"].default_value = metallic
    b.inputs["Roughness"].default_value = roughness
    for key in ("Coat Weight", "Clearcoat"):
        if key in b.inputs:
            b.inputs[key].default_value = coat
            break
    return m


def build_scene(opts, samples):
    """The same glossy product scene as hybrid_compare.py, from an empty file."""
    bpy.ops.wm.read_factory_settings(use_empty=True)
    sc = bpy.context.scene
    sc.render.engine = "CYCLES"
    c = sc.cycles
    c.samples, c.use_adaptive_sampling, c.use_denoising, c.seed = samples, False, False, 7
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
    img = bpy.data.images.load(path, check_existing=False)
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


def hybrid_world(sc, png):
    nt = sc.world.node_tree
    for n in list(nt.nodes):
        nt.nodes.remove(n)
    img, rng = H.load_hybrid_texture(png)
    H.set_world_shader_decode(bpy.context, img, rng, 1.0)


def timed_render(opts, kind, src, samples):
    """Fresh scene, set the world, render once; return wall-clock seconds for the whole step."""
    sc = build_scene(opts, samples)  # identical for both versions, so not timed
    t0 = time.perf_counter()
    (float_world if kind == "float" else hybrid_world)(sc, src)
    if str(opts["map"]).lower() != "auto":
        sc.world.cycles.sampling_method = "MANUAL"
        sc.world.cycles.sample_map_resolution = int(opts["map"])
    bpy.ops.render.render(write_still=False)
    return time.perf_counter() - t0


def fmt(s):
    return "%6.2f s" % s


def main():
    files, o = parse_args()
    os.makedirs(o["out"], exist_ok=True)
    head = "Hybrid HDR render timing, %d samples, %dx%d, %d repeats, sampling map %s, %s" % (
        o["samples"], o["w"], o["h"], o["repeats"], o["map"], "GPU" if o["gpu"] else "CPU")
    lines, csv = [head, ""], ["hdri,version,repeat,setup_s,total_s,sampling_s"]
    print(head)

    # Warm-up so GPU kernel loading/compiling doesn't land on whichever render happens to go first
    print("Warm-up render...")
    timed_render(o, "float", files[0], 4)

    for path in files:
        name = os.path.splitext(os.path.basename(path))[0]
        png = os.path.join(o["out"], name + "_hybrid.png")
        build_scene(o, 1)
        H.convert_file(path, png, o["range"])
        srcs = {"float": path, "hybrid": png}
        res = {"float": [], "hybrid": []}
        for r in range(o["repeats"]):
            order = ("float", "hybrid") if r % 2 == 0 else ("hybrid", "float")
            for kind in order:
                setup = timed_render(o, kind, srcs[kind], 1)
                total = timed_render(o, kind, srcs[kind], o["samples"])
                res[kind].append((setup, total, total - setup))
                csv.append("%s,%s,%d,%.3f,%.3f,%.3f" % (name, kind, r + 1, setup, total, total - setup))
                print("  %s  %-6s  run %d:  setup %s  total %s" % (name, kind, r + 1, fmt(setup), fmt(total)))

        med = {k: [statistics.median(x[i] for x in v) for i in range(3)] for k, v in res.items()}
        f, h = med["float"], med["hybrid"]
        pct = (h[1] / f[1] - 1) * 100 if f[1] > 0 else 0.0
        line = ("%s  |  float: setup %s, sampling %s, total %s  |  hybrid: setup %s, sampling %s, total %s  |  "
                "hybrid total %+.1f%%") % (name, fmt(f[0]), fmt(f[2]), fmt(f[1]), fmt(h[0]), fmt(h[2]), fmt(h[1]), pct)
        print(line)
        lines.append(line)

    lines += ["", "setup = 1-sample render (image load + upload + light-sampling map); "
              "sampling = total - setup. Medians of the repeats."]
    with open(os.path.join(o["out"], "timing_report.txt"), "w") as fh:
        fh.write("\n".join(lines) + "\n")
    with open(os.path.join(o["out"], "timing.csv"), "w") as fh:
        fh.write("\n".join(csv) + "\n")
    print("Report: " + os.path.join(o["out"], "timing_report.txt"))


main()
