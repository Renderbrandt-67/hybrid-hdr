# Hybrid HDR PNG import/export for Blender (extension package).
#
# Format: 8-bit RGBA PNG. Alpha 255 = plain 8-bit sRGB pixel. Alpha < 255 = the pixel's RGB is the
# light's colour (sRGB, normalised so the brightest channel is 1.0) and its peak brightness is
# range ** ((255 - alpha) / 255), with range read from the PNG's "HybridHDR" tEXt chunk (default 65536).


import math
import os
import re
import struct
import zlib

import numpy as np

DEFAULT_RANGE = 65536.0
PNG_SIG = b"\x89PNG\r\n\x1a\n"


# ---------------------------------------------------------------- pure decode / encode (no bpy)

def _srgb_to_linear_lut():
    c = np.arange(256, dtype=np.float64) / 255.0
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4).astype(np.float32)


def _linear_to_srgb8(v):
    v = np.clip(v, 0.0, 1.0)
    s = np.where(v <= 0.0031308, v * 12.92, 1.055 * np.power(v, 1.0 / 2.4) - 0.055)
    return np.rint(s * 255.0).astype(np.uint8)


def read_png_rgba(path):
    """Return (rgba uint8 array of shape (h, w, 4), top row first, text dict). 8-bit RGBA only."""
    with open(path, "rb") as f:
        buf = f.read()
    if buf[:8] != PNG_SIG:
        raise ValueError("Not a PNG file")
    pos, idat, text, ihdr = 8, [], {}, None
    while pos + 8 <= len(buf):
        length, ctype = struct.unpack(">I4s", buf[pos:pos + 8])
        body = buf[pos + 8:pos + 8 + length]
        if ctype == b"IHDR":
            ihdr = struct.unpack(">IIBBBBB", body)
        elif ctype == b"IDAT":
            idat.append(body)
        elif ctype == b"tEXt":
            k, _, v = body.partition(b"\0")
            text[k.decode("latin-1")] = v.decode("latin-1")
        elif ctype == b"IEND":
            break
        pos += 12 + length
    if ihdr is None:
        raise ValueError("PNG has no IHDR chunk")
    w, h, depth, color_type, _, _, interlace = ihdr
    if depth != 8 or color_type != 6 or interlace != 0:
        raise ValueError("Hybrid HDR needs an 8-bit RGBA, non-interlaced PNG "
                         "(this file is depth %d, colour type %d, interlace %d)" % (depth, color_type, interlace))
    stride = w * 4
    raw = np.frombuffer(zlib.decompress(b"".join(idat)), dtype=np.uint8).reshape(h, stride + 1)
    out = np.empty((h, stride), dtype=np.uint8)
    prev = np.zeros(stride, dtype=np.uint8)
    for y in range(h):
        ft, line = raw[y, 0], raw[y, 1:]
        if ft == 0:
            cur = line.copy()
        elif ft == 1:  # Sub: running sum per channel, wrapping at 256
            cur = np.cumsum(line.reshape(w, 4), axis=0, dtype=np.uint8).reshape(-1)
        elif ft == 2:  # Up
            cur = line + prev
        else:  # Average / Paeth: sequential, slower path
            cur = bytearray(line.tobytes())
            p = prev.tobytes()
            for x in range(stride):
                a = cur[x - 4] if x >= 4 else 0
                b = p[x]
                if ft == 3:
                    cur[x] = (cur[x] + ((a + b) >> 1)) & 255
                else:
                    c = p[x - 4] if x >= 4 else 0
                    pp = a + b - c
                    pa, pb, pc = abs(pp - a), abs(pp - b), abs(pp - c)
                    cur[x] = (cur[x] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
            cur = np.frombuffer(bytes(cur), dtype=np.uint8)
        out[y] = cur
        prev = out[y]
    return out.reshape(h, w, 4), text


def read_png_text(path):
    """Return (width, height, text dict) without decoding pixels."""
    with open(path, "rb") as f:
        buf = f.read()
    if buf[:8] != PNG_SIG:
        raise ValueError("Not a PNG file")
    pos, text, size = 8, {}, (0, 0)
    while pos + 8 <= len(buf):
        length, ctype = struct.unpack(">I4s", buf[pos:pos + 8])
        body = buf[pos + 8:pos + 8 + length]
        if ctype == b"IHDR":
            size = struct.unpack(">II", body[:8])
        elif ctype == b"tEXt":
            k, _, v = body.partition(b"\0")
            text[k.decode("latin-1")] = v.decode("latin-1")
        elif ctype in (b"IDAT", b"IEND"):
            break
        pos += 12 + length
    return size[0], size[1], text


def parse_range(text):
    tag = text.get("HybridHDR")
    if tag is None:
        return None
    m = re.search(r"range=([0-9.eE+]+)", tag)
    return float(m.group(1)) if m else DEFAULT_RANGE


def decode_hybrid(rgba, rng):
    """rgba uint8 (h, w, 4) -> linear float32 (h, w, 3)."""
    lut = _srgb_to_linear_lut()
    lin = lut[rgba[..., :3]]
    a = rgba[..., 3].astype(np.float32)
    scale = np.where(a < 255, np.exp((255.0 - a) / 255.0 * math.log(rng)), 1.0).astype(np.float32)
    return lin * scale[..., None]


def encode_hybrid(lin, rng=DEFAULT_RANGE):
    """linear float (h, w, 3), top row first -> rgba uint8 (h, w, 4)."""
    lin = np.maximum(np.nan_to_num(lin.astype(np.float32), nan=0.0, posinf=rng), 0.0)
    m = lin.max(axis=2)
    hot = m > 1.0
    out = np.empty(lin.shape[:2] + (4,), dtype=np.uint8)
    out[..., :3] = _linear_to_srgb8(lin)
    out[..., 3] = 255
    if hot.any():
        mh = m[hot]
        q = np.clip(np.rint(255.0 * np.log(mh) / math.log(rng)), 1, 255).astype(np.uint8)
        out[hot, :3] = _linear_to_srgb8(lin[hot] / mh[:, None])
        out[hot, 3] = 255 - q
    return out


def encode_blender_pixels(px, w, h, rng=DEFAULT_RANGE, band=512):
    """Blender pixel buffer (bottom row first, RGBA float) -> rgba uint8 top row first, in row bands to cap memory."""
    src = px.reshape(h, w, 4)
    out = np.empty((h, w, 4), dtype=np.uint8)
    for y0 in range(0, h, band):
        y1 = min(h, y0 + band)
        # output rows y0..y1 (top-down) come from source rows h-1-y0 .. h-y1 (bottom-up)
        out[y0:y1] = encode_hybrid(src[h - y1:h - y0][::-1, :, :3], rng)
    return out


def write_png_rgba(path, rgba, text=None):
    h, w, _ = rgba.shape
    flat = rgba.reshape(h, w * 4)
    filt = flat.copy()
    filt[:, 4:] = flat[:, 4:] - flat[:, :-4]  # Sub filter, uint8 wraps
    raw = np.concatenate([np.ones((h, 1), dtype=np.uint8), filt], axis=1).tobytes()

    def chunk(t, body):
        return struct.pack(">I", len(body)) + t + body + struct.pack(">I", zlib.crc32(t + body) & 0xFFFFFFFF)

    parts = [PNG_SIG, chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))]
    for k, v in (text or {}).items():
        parts.append(chunk(b"tEXt", k.encode("latin-1") + b"\0" + v.encode("latin-1")))
    parts += [chunk(b"IDAT", zlib.compress(raw, 6)), chunk(b"IEND", b"")]
    with open(path, "wb") as f:
        f.write(b"".join(parts))


# ---------------------------------------------------------------- Blender side

try:
    import bpy
    from bpy.props import BoolProperty, EnumProperty, FloatProperty, StringProperty
    from bpy_extras.io_utils import ImportHelper, ExportHelper
except ImportError:  # allows the pure functions above to be used outside Blender
    bpy = None


if bpy is not None:

    def _set_linear(img):
        names = [i.identifier for i in img.colorspace_settings.bl_rna.properties["name"].enum_items]
        for n in ("Linear Rec.709", "Linear", "scene_linear"):
            if n in names:
                img.colorspace_settings.name = n
                return
        for n in names:
            if "linear" in n.lower() and "709" in n:
                img.colorspace_settings.name = n
                return

    def load_hybrid_image(path, force=False):
        rgba, text = read_png_rgba(path)
        rng = parse_range(text)
        if rng is None:
            if not force:
                raise ValueError("No HybridHDR tag in this PNG. Turn on 'Decode untagged PNGs' to read it anyway.")
            rng = DEFAULT_RANGE
        lin = decode_hybrid(rgba, rng)
        h, w, _ = lin.shape
        px = np.empty((h, w, 4), dtype=np.float32)
        px[..., :3] = lin[::-1]  # Blender stores the bottom row first
        px[..., 3] = 1.0
        name = os.path.splitext(os.path.basename(path))[0]
        img = bpy.data.images.new(name, w, h, alpha=False, float_buffer=True)
        _set_linear(img)
        img.pixels.foreach_set(px.ravel())
        img.update()
        img.pack()
        return img, rng, float(lin.max()), int((rgba[..., 3] < 255).sum())

    def set_world_environment(context, img, strength):
        world = context.scene.world
        if world is None:
            world = bpy.data.worlds.new("World")
            context.scene.world = world
        try:
            world.use_nodes = True
        except AttributeError:
            pass
        nt = world.node_tree
        out = next((n for n in nt.nodes if n.type == "OUTPUT_WORLD"), None) or nt.nodes.new("ShaderNodeOutputWorld")
        bg = next((n for n in nt.nodes if n.type == "BACKGROUND"), None) or nt.nodes.new("ShaderNodeBackground")
        env = next((n for n in nt.nodes if n.type == "TEX_ENVIRONMENT"), None) or nt.nodes.new("ShaderNodeTexEnvironment")
        env.image = img
        bg.inputs["Strength"].default_value = strength
        env.location, bg.location, out.location = (-420, 300), (-120, 300), (120, 300)
        nt.links.new(env.outputs["Color"], bg.inputs["Color"])
        nt.links.new(bg.outputs["Background"], out.inputs["Surface"])

    DECODE_GROUP = "Hybrid HDR Decode"
    UV_GROUP = "Hybrid HDR Equirect UV"

    def _group_socket(ng, name, in_out, kind, default=None):
        sock = ng.interface.new_socket(name, in_out=in_out, socket_type=kind)
        if default is not None:
            sock.default_value = default
        return sock

    def _math(nt, op, loc, a=None, b=None):
        n = nt.nodes.new("ShaderNodeMath")
        n.operation = op
        n.location = loc
        if a is not None:
            n.inputs[0].default_value = a
        if b is not None:
            n.inputs[1].default_value = b
        return n

    def get_decode_group():
        """Color (linear, from an sRGB channel-packed texture) * range ** (1 - alpha)."""
        ng = bpy.data.node_groups.get(DECODE_GROUP)
        if ng:
            return ng
        ng = bpy.data.node_groups.new(DECODE_GROUP, "ShaderNodeTree")
        _group_socket(ng, "Color", "INPUT", "NodeSocketColor", (1, 1, 1, 1))
        _group_socket(ng, "Alpha", "INPUT", "NodeSocketFloat", 1.0)
        _group_socket(ng, "Range", "INPUT", "NodeSocketFloat", DEFAULT_RANGE)
        _group_socket(ng, "Color", "OUTPUT", "NodeSocketColor")
        nt, L = ng.nodes, ng.links
        gi, go = nt.new("NodeGroupInput"), nt.new("NodeGroupOutput")
        gi.location, go.location = (-700, 0), (500, 0)
        inv = _math(ng, "SUBTRACT", (-450, -120), a=1.0)           # 1 - alpha
        ln = _math(ng, "LOGARITHM", (-450, -300), b=math.e)        # ln(range)
        mul = _math(ng, "MULTIPLY", (-220, -180))
        exp = _math(ng, "EXPONENT", (0, -180))                     # range ** (1 - alpha)
        scale = nt.new("ShaderNodeVectorMath")
        scale.operation, scale.location = "SCALE", (250, 0)
        L.new(gi.outputs["Alpha"], inv.inputs[1])
        L.new(gi.outputs["Range"], ln.inputs[0])
        L.new(inv.outputs[0], mul.inputs[0])
        L.new(ln.outputs[0], mul.inputs[1])
        L.new(mul.outputs[0], exp.inputs[0])
        L.new(gi.outputs["Color"], scale.inputs[0])
        L.new(exp.outputs[0], scale.inputs["Scale"])
        L.new(scale.outputs[0], go.inputs["Color"])
        return ng

    def get_uv_group():
        """World direction -> equirectangular UV, matching Blender's Environment Texture."""
        ng = bpy.data.node_groups.get(UV_GROUP)
        if ng:
            return ng
        ng = bpy.data.node_groups.new(UV_GROUP, "ShaderNodeTree")
        _group_socket(ng, "Vector", "INPUT", "NodeSocketVector")
        _group_socket(ng, "Vector", "OUTPUT", "NodeSocketVector")
        nt, L = ng.nodes, ng.links
        gi, go = nt.new("NodeGroupInput"), nt.new("NodeGroupOutput")
        gi.location, go.location = (-800, 0), (600, 0)
        sep = nt.new("ShaderNodeSeparateXYZ"); sep.location = (-600, 0)
        az = _math(ng, "ARCTAN2", (-350, 150))                       # atan2(y, x)
        u = _math(ng, "MULTIPLY_ADD", (-120, 150), b=-1 / (2 * math.pi))
        u.inputs[2].default_value = 0.5                              # u = 0.5 - atan2(y,x) / 2pi
        xy = nt.new("ShaderNodeCombineXYZ"); xy.location = (-350, -100)
        hyp = nt.new("ShaderNodeVectorMath"); hyp.operation = "LENGTH"; hyp.location = (-150, -100)
        el = _math(ng, "ARCTAN2", (50, -60))                         # atan2(z, hypot(x, y))
        v = _math(ng, "MULTIPLY_ADD", (250, -60), b=1 / math.pi)
        v.inputs[2].default_value = 0.5
        uv = nt.new("ShaderNodeCombineXYZ"); uv.location = (420, 40)
        L.new(gi.outputs["Vector"], sep.inputs[0])
        L.new(sep.outputs["Y"], az.inputs[0]); L.new(sep.outputs["X"], az.inputs[1])
        L.new(az.outputs[0], u.inputs[0])
        L.new(sep.outputs["X"], xy.inputs["X"]); L.new(sep.outputs["Y"], xy.inputs["Y"])
        L.new(xy.outputs[0], hyp.inputs[0])
        L.new(sep.outputs["Z"], el.inputs[0]); L.new(hyp.outputs["Value"], el.inputs[1])
        L.new(el.outputs[0], v.inputs[0])
        L.new(u.outputs[0], uv.inputs["X"]); L.new(v.outputs[0], uv.inputs["Y"])
        L.new(uv.outputs[0], go.inputs["Vector"])
        return ng

    def load_hybrid_texture(path, force=False):
        """Keep the PNG as an 8-bit texture; return (image, range)."""
        w, h, text = read_png_text(path)
        rng = parse_range(text)
        if rng is None:
            if not force:
                raise ValueError("No HybridHDR tag in this PNG. Turn on 'Decode untagged PNGs' to read it anyway.")
            rng = DEFAULT_RANGE
        img = bpy.data.images.load(path, check_existing=False)
        img.colorspace_settings.name = "sRGB"
        img.alpha_mode = "CHANNEL_PACKED"   # keep RGB and alpha independent: no premultiply
        img.pack()
        return img, rng

    def set_world_shader_decode(context, img, rng, strength):
        world = context.scene.world
        if world is None:
            world = bpy.data.worlds.new("World")
            context.scene.world = world
        try:
            world.use_nodes = True
        except AttributeError:
            pass
        nt = world.node_tree
        for n in list(nt.nodes):
            if n.type in {"TEX_ENVIRONMENT"} or n.get("hybrid_hdr"):
                nt.nodes.remove(n)
        out = next((n for n in nt.nodes if n.type == "OUTPUT_WORLD"), None) or nt.nodes.new("ShaderNodeOutputWorld")
        bg = next((n for n in nt.nodes if n.type == "BACKGROUND"), None) or nt.nodes.new("ShaderNodeBackground")
        def add(kind, loc):
            n = nt.nodes.new(kind); n.location = loc; n["hybrid_hdr"] = True; return n
        L = nt.links
        tc = add("ShaderNodeTexCoord", (-2300, 300))
        mp = add("ShaderNodeMapping", (-2100, 300)); mp.label = "Rotate probe"
        uvg = add("ShaderNodeGroup", (-1900, 300)); uvg.node_tree = get_uv_group()
        L.new(tc.outputs["Generated"], mp.inputs["Vector"])
        L.new(mp.outputs["Vector"], uvg.inputs["Vector"])
        # Bilinear filtering done on decoded values: four nearest-texel lookups, decoded, then blended.
        # Filtering the encoded texture would average log-brightness and lose energy around small lights.
        w, h = img.size
        def vmath(op, loc, b=None):
            n = add("ShaderNodeVectorMath", loc); n.operation = op
            if b is not None:
                n.inputs[1].default_value = b
            return n
        t = vmath("MULTIPLY", (-1700, 300), (w, h, 1.0))
        t2 = vmath("SUBTRACT", (-1520, 300), (0.5, 0.5, 0.0))
        fl = vmath("FLOOR", (-1340, 400))
        fr = vmath("FRACTION", (-1340, 160))
        L.new(uvg.outputs["Vector"], t.inputs[0]); L.new(t.outputs[0], t2.inputs[0])
        L.new(t2.outputs[0], fl.inputs[0]); L.new(t2.outputs[0], fr.inputs[0])
        sep = add("ShaderNodeSeparateXYZ", (-1160, 160)); L.new(fr.outputs[0], sep.inputs[0])
        dec_tree = get_decode_group()
        corners = []
        for k, (i, j) in enumerate(((0, 0), (1, 0), (0, 1), (1, 1))):
            y = 700 - k * 260
            off = vmath("ADD", (-1160, y), (i + 0.5, j + 0.5, 0.0)); L.new(fl.outputs[0], off.inputs[0])
            uv = vmath("DIVIDE", (-980, y), (w, h, 1.0)); L.new(off.outputs[0], uv.inputs[0])
            tex = add("ShaderNodeTexImage", (-800, y)); tex.image = img
            tex.interpolation, tex.extension = "Closest", "REPEAT"
            tex.hide = True
            L.new(uv.outputs[0], tex.inputs["Vector"])
            dec = add("ShaderNodeGroup", (-560, y)); dec.node_tree = dec_tree
            dec.inputs["Range"].default_value = rng
            L.new(tex.outputs["Color"], dec.inputs["Color"]); L.new(tex.outputs["Alpha"], dec.inputs["Alpha"])
            corners.append(dec)
        def mix(a, b, fac, loc):
            m = add("ShaderNodeMix", loc); m.data_type = "VECTOR"; m.clamp_factor = True
            ins = {s.identifier: s for s in m.inputs}
            L.new(fac, ins["Factor_Float"]); L.new(a, ins["A_Vector"]); L.new(b, ins["B_Vector"])
            return next(s for s in m.outputs if s.identifier == "Result_Vector")
        row0 = mix(corners[0].outputs["Color"], corners[1].outputs["Color"], sep.outputs["X"], (-340, 560))
        row1 = mix(corners[2].outputs["Color"], corners[3].outputs["Color"], sep.outputs["X"], (-340, 40))
        col = mix(row0, row1, sep.outputs["Y"], (-160, 300))
        bg.location, out.location = (40, 300), (240, 300)
        bg.inputs["Strength"].default_value = strength
        L.new(col, bg.inputs["Color"])
        L.new(bg.outputs["Background"], out.inputs["Surface"])

    class IMPORT_OT_hybrid_hdr(bpy.types.Operator, ImportHelper):
        """Load a Hybrid HDR PNG as a 32-bit float image"""
        bl_idname = "import_image.hybrid_hdr_png"
        bl_label = "Import Hybrid HDR PNG"
        bl_options = {"REGISTER", "UNDO"}
        filename_ext = ".png"
        filter_glob: StringProperty(default="*.png", options={"HIDDEN"})
        mode: EnumProperty(name="Decode", default="SHADER", items=[
            ("SHADER", "In shader (8-bit, 4 B/px)", "Keep the PNG as an 8-bit texture and rebuild the light in a node group at render time"),
            ("FLOAT", "To float image (16 B/px)", "Decode once into a 32-bit float image, like an EXR"),
        ])
        as_world: BoolProperty(name="Set as World environment", default=True)
        strength: FloatProperty(name="Strength", default=1.0, min=0.0, soft_max=10.0)
        force: BoolProperty(name="Decode untagged PNGs", default=False,
                            description="Treat any RGBA PNG as hybrid, even without the HybridHDR tag")

        def execute(self, context):
            try:
                if self.mode == "SHADER":
                    img, rng = load_hybrid_texture(self.filepath, self.force)
                    if self.as_world:
                        set_world_shader_decode(context, img, rng, self.strength)
                    else:
                        get_decode_group()
                    w, h = img.size
                    self.report({"INFO"}, "%s: %dx%d kept 8-bit (%.0f MB), decoded by the '%s' node group" % (img.name, w, h, w * h * 4 / 2**20, DECODE_GROUP))
                    return {"FINISHED"}
                img, rng, peak, hot = load_hybrid_image(self.filepath, self.force)
            except Exception as e:
                self.report({"ERROR"}, str(e))
                return {"CANCELLED"}
            if self.as_world:
                set_world_environment(context, img, self.strength)
            self.report({"INFO"}, "%s: %dx%d, %d overrange pixels, peak x%.0f" % (img.name, img.size[0], img.size[1], hot, peak))
            return {"FINISHED"}

    class EXPORT_OT_hybrid_hdr(bpy.types.Operator, ExportHelper):
        """Save a float image (an HDR or EXR) as a Hybrid HDR PNG"""
        bl_idname = "export_image.hybrid_hdr_png"
        bl_label = "Export Hybrid HDR PNG"
        filename_ext = ".png"
        filter_glob: StringProperty(default="*.png", options={"HIDDEN"})
        image_name: StringProperty(name="Image", description="Float image to save; empty uses the World environment image")
        range: FloatProperty(name="Range", default=DEFAULT_RANGE, min=2.0, soft_max=1e6,
                             description="Brightest value alpha can encode. 65536 gives about 4.4% steps")

        def invoke(self, context, event):
            img = _pick_image(context, self.image_name)
            if img is not None:
                self.image_name = img.name
                self.filepath = bpy.path.ensure_ext(os.path.splitext(img.name)[0] + "_hybrid", ".png")
            return ExportHelper.invoke(self, context, event)

        def draw(self, context):
            self.layout.prop_search(self, "image_name", bpy.data, "images")
            self.layout.prop(self, "range")

        def execute(self, context):
            img = _pick_image(context, self.image_name)
            if img is None:
                self.report({"ERROR"}, "No image chosen and the World has no environment image")
                return {"CANCELLED"}
            if not img.is_float:
                self.report({"WARNING"}, "%s is an 8-bit image, so nothing in it is above 1.0" % img.name)
            rgba = image_to_hybrid_png(img, self.filepath, self.range)
            self.report({"INFO"}, "Saved %s (%d overrange pixels)" % (os.path.basename(self.filepath), int((rgba[..., 3] < 255).sum())))
            return {"FINISHED"}

    HDR_EXTS = (".exr", ".hdr")

    def image_to_hybrid_png(img, path, rng=DEFAULT_RANGE):
        w, h = img.size
        px = np.empty(w * h * 4, dtype=np.float32)
        img.pixels.foreach_get(px)
        rgba = encode_blender_pixels(px, w, h, rng)
        del px
        write_png_rgba(path, rgba, {"HybridHDR": "v1;range=%g;encoding=log;alpha255=ldr" % rng})
        return rgba

    def convert_file(src, dst, rng=DEFAULT_RANGE):
        """Convert one .exr/.hdr to a hybrid PNG. Returns a result dict."""
        img = bpy.data.images.load(src, check_existing=False)
        try:
            w, h = img.size
            if not img.is_float:
                raise ValueError("not a float image")
            rgba = image_to_hybrid_png(img, dst, rng)
            hot = int((rgba[..., 3] < 255).sum())
            clipped = int((rgba[..., 3] == 0).sum())
        finally:
            bpy.data.images.remove(img)
        return {"src": src, "dst": dst, "w": w, "h": h, "hot": hot, "clipped_at_range": clipped,
                "src_bytes": os.path.getsize(src), "dst_bytes": os.path.getsize(dst),
                "vram_float": w * h * 16, "vram_hybrid": w * h * 4}

    def find_hdris(folder, recursive):
        found = []
        for root, dirs, files in os.walk(folder):
            found += [os.path.join(root, f) for f in sorted(files) if f.lower().endswith(HDR_EXTS)]
            if not recursive:
                break
        return found

    def convert_folder(src_dir, dst_dir, rng=DEFAULT_RANGE, recursive=False, overwrite=False, log=print):
        files = find_hdris(src_dir, recursive)
        results = []
        for i, f in enumerate(files, 1):
            rel = os.path.relpath(f, src_dir)
            dst = os.path.join(dst_dir, os.path.splitext(rel)[0] + "_hybrid.png")
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if os.path.exists(dst) and not overwrite:
                log("[%d/%d] skip (exists) %s" % (i, len(files), rel))
                continue
            try:
                r = convert_file(f, dst, rng)
                results.append(r)
                log("[%d/%d] %s  %dx%d  disk %.1f -> %.1f MB  VRAM %.0f -> %.0f MB%s" % (
                    i, len(files), rel, r["w"], r["h"], r["src_bytes"] / 2**20, r["dst_bytes"] / 2**20,
                    r["vram_float"] / 2**20, r["vram_hybrid"] / 2**20,
                    "  (%d px hit the range ceiling)" % r["clipped_at_range"] if r["clipped_at_range"] else ""))
            except Exception as e:
                log("[%d/%d] FAILED %s: %s" % (i, len(files), rel, e))
        if results:
            log("Done: %d files, disk %.1f -> %.1f MB, VRAM %.0f -> %.0f MB" % (
                len(results), sum(r["src_bytes"] for r in results) / 2**20, sum(r["dst_bytes"] for r in results) / 2**20,
                sum(r["vram_float"] for r in results) / 2**20, sum(r["vram_hybrid"] for r in results) / 2**20))
        return results

    class EXPORT_OT_hybrid_hdr_batch(bpy.types.Operator):
        """Convert every .exr and .hdr in a folder to Hybrid HDR PNGs"""
        bl_idname = "export_image.hybrid_hdr_batch"
        bl_label = "Batch Convert HDRIs to Hybrid PNG"
        directory: StringProperty(name="HDRI folder", subtype="DIR_PATH")
        out_dir: StringProperty(name="Output folder", subtype="DIR_PATH",
                                description="Empty writes next to the source files")
        range: FloatProperty(name="Range", default=DEFAULT_RANGE, min=2.0, soft_max=1e6)
        recursive: BoolProperty(name="Include subfolders", default=False)
        overwrite: BoolProperty(name="Overwrite existing", default=False)

        def invoke(self, context, event):
            context.window_manager.fileselect_add(self)
            return {"RUNNING_MODAL"}

        def execute(self, context):
            src = bpy.path.abspath(self.directory)
            dst = bpy.path.abspath(self.out_dir) if self.out_dir else src
            if not os.path.isdir(src):
                self.report({"ERROR"}, "Folder not found: %s" % src)
                return {"CANCELLED"}
            res = convert_folder(src, dst, self.range, self.recursive, self.overwrite)
            if not res:
                self.report({"WARNING"}, "No HDRIs converted (see the system console)")
                return {"CANCELLED"}
            self.report({"INFO"}, "Converted %d HDRIs: VRAM %.0f -> %.0f MB" % (
                len(res), sum(r["vram_float"] for r in res) / 2**20, sum(r["vram_hybrid"] for r in res) / 2**20))
            return {"FINISHED"}

    def _pick_image(context, name):
        if name and name in bpy.data.images:
            return bpy.data.images[name]
        world = context.scene.world
        if world and world.node_tree:
            for n in world.node_tree.nodes:
                if n.type in {"TEX_ENVIRONMENT", "TEX_IMAGE"} and n.image:
                    return n.image
        return None

    class WORLD_PT_hybrid_hdr(bpy.types.Panel):
        bl_label = "Hybrid HDR PNG"
        bl_space_type = "PROPERTIES"
        bl_region_type = "WINDOW"
        bl_context = "world"
        bl_options = {"DEFAULT_CLOSED"}

        def draw(self, context):
            col = self.layout.column(align=True)
            col.operator(IMPORT_OT_hybrid_hdr.bl_idname, text="Load Hybrid PNG as Environment", icon="WORLD")
            col.operator(EXPORT_OT_hybrid_hdr.bl_idname, text="Save Environment as Hybrid PNG", icon="EXPORT")
            col.operator(EXPORT_OT_hybrid_hdr_batch.bl_idname, text="Batch Convert Folder", icon="FILE_FOLDER")

    def _menu_import(self, context):
        self.layout.operator(IMPORT_OT_hybrid_hdr.bl_idname, text="Hybrid HDR PNG (.png)")

    def _menu_export(self, context):
        self.layout.operator(EXPORT_OT_hybrid_hdr.bl_idname, text="Hybrid HDR PNG (.png)")
        self.layout.operator(EXPORT_OT_hybrid_hdr_batch.bl_idname, text="Hybrid HDR PNG, batch convert folder")

    _classes = (IMPORT_OT_hybrid_hdr, EXPORT_OT_hybrid_hdr, EXPORT_OT_hybrid_hdr_batch, WORLD_PT_hybrid_hdr)

    def register():
        for c in _classes:
            bpy.utils.register_class(c)
        bpy.types.TOPBAR_MT_file_import.append(_menu_import)
        bpy.types.TOPBAR_MT_file_export.append(_menu_export)

    def unregister():
        bpy.types.TOPBAR_MT_file_import.remove(_menu_import)
        bpy.types.TOPBAR_MT_file_export.remove(_menu_export)
        for c in reversed(_classes):
            bpy.utils.unregister_class(c)


# ---------------------------------------------------------------- command line
# blender -b -P hybrid_hdr_io.py -- IN_FOLDER [OUT_FOLDER] [--range 65536] [--recursive] [--overwrite]
if __name__ == "__main__" and bpy is not None:
    import sys
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    if argv:
        rng = float(argv[argv.index("--range") + 1]) if "--range" in argv else DEFAULT_RANGE
        flags = {"--recursive", "--overwrite"}
        pos = [a for i, a in enumerate(argv) if a not in flags and a != "--range" and (i == 0 or argv[i - 1] != "--range")]
        src = os.path.abspath(pos[0])
        dst = os.path.abspath(pos[1]) if len(pos) > 1 else src
        convert_folder(src, dst, rng, "--recursive" in argv, "--overwrite" in argv)
