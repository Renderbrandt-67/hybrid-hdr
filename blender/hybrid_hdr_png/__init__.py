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


# ---------------------------------------------------------------- lights from an HDRI (pure numpy)
# Measured in Cycles: a Sun lamp's strength equals the irradiance of a world disc (radiance x solid angle),
# and an area light's radiance is power / (pi x area). So the HDRI's own numbers convert directly.

def equirect_dirs(w, h):
    """Unit directions (h, w, 3), top row first, Blender's equirect layout (centre faces +X, z up)."""
    u = (np.arange(w) + 0.5) / w
    v = (np.arange(h) + 0.5) / h
    ph = 2 * np.pi * (0.5 - u)
    lat = np.pi / 2 - np.pi * v
    cl = np.cos(lat)[:, None]
    return np.stack([cl * np.cos(ph)[None, :], cl * np.sin(ph)[None, :], np.repeat(np.sin(lat)[:, None], w, 1)], -1).astype(np.float32)


def row_solid_angle(w, h):
    lat = np.pi / 2 - np.pi * (np.arange(h) + 0.5) / h
    return (2 * np.pi / w) * (np.pi / h) * np.cos(lat)


def downsample(lin, max_w=2048):
    h, w, _ = lin.shape
    f = max(1, int(np.ceil(w / max_w)))
    while (w % f) or (h % f):
        f += 1
        if f > w:
            return lin, 1
    return lin.reshape(h // f, f, w // f, f, 3).mean(axis=(1, 3)), f


def find_lights(lin, thr, max_w=2048, max_lights=64):
    """Connected areas brighter than thr (max channel), with energy E (rgb, = sum L dw), solid angle, direction.
    Works on a box-downsampled copy (energy preserving); returns lights sorted by energy and the scale factor."""
    sm, f = downsample(lin, max_w)
    h, w, _ = sm.shape
    mask = sm.max(2) > thr
    lab = np.zeros((h, w), np.int32)
    dirs = equirect_dirs(w, h)
    dw = row_solid_angle(w, h)
    lights, n = [], 0
    ys, xs = np.nonzero(mask)
    for y0, x0 in zip(ys, xs):
        if lab[y0, x0]:
            continue
        n += 1
        lab[y0, x0] = n
        stack, pix = [(y0, x0)], []
        while stack:
            y, x = stack.pop()
            pix.append((y, x))
            for yy, xx in ((y - 1, x), (y + 1, x), (y, (x - 1) % w), (y, (x + 1) % w)):
                if 0 <= yy < h and mask[yy, xx] and not lab[yy, xx]:
                    lab[yy, xx] = n
                    stack.append((yy, xx))
        P = np.array(pix)
        L = sm[P[:, 0], P[:, 1]]
        W = dw[P[:, 0]][:, None]
        E = (L * W).sum(0)
        lum = (L * W) @ np.array([0.2126, 0.7152, 0.0722])
        d = (dirs[P[:, 0], P[:, 1]] * lum[:, None]).sum(0)
        d /= np.linalg.norm(d) + 1e-12
        lights.append({"id": n, "pix": P, "E": E, "omega": float(W.sum()), "dir": d,
                       "peak": float(L.max()), "radiance": E / max(W.sum(), 1e-12)})
    lights.sort(key=lambda l: -float(l["E"] @ np.array([0.2126, 0.7152, 0.0722])))
    return lights[:max_lights], lab, f


def fill_lights(lin, lights, lab, f, thr):
    """Replace each light's pixels (at full resolution) with the mean of a ring around it (capped at 1.0).
    Returns the edited copy and a boolean mask of the pixels changed."""
    out = lin.copy()
    H, W, _ = lin.shape
    h, w = lab.shape
    changed = np.zeros((H, W), bool)
    for L in lights:
        P = L["pix"]
        ring = []
        for r in (2, 3, 4):
            for dy, dx in ((-r, 0), (r, 0), (0, -r), (0, r), (-r, -r), (r, r), (-r, r), (r, -r)):
                yy = np.clip(P[:, 0] + dy, 0, h - 1)
                xx = (P[:, 1] + dx) % w
                ok = lab[yy, xx] == 0
                if ok.any():
                    ring.append(lin[(yy[ok] * f + f // 2).clip(0, H - 1), (xx[ok] * f + f // 2).clip(0, W - 1)])
        fill = np.median(np.concatenate(ring), 0) if ring else np.ones(3)
        fill = np.minimum(fill, 1.0).astype(np.float32)
        for y, x in P:
            blk = (slice(y * f, (y + 1) * f), slice(x * f, (x + 1) * f))
            m = lin[blk].max(2) > min(thr, 1.0)
            out[blk][m] = fill
            changed[blk] |= m
    return out, changed


def wall_distance(poly, dx, dy):
    """Distance from the origin along the horizontal unit direction (dx, dy) to a convex room outline."""
    best = math.inf
    n = len(poly)
    for i in range(n):
        ax, ay = poly[i]
        bx, by = poly[(i + 1) % n]
        ex, ey = bx - ax, by - ay
        den = dx * ey - dy * ex
        if abs(den) < 1e-12:
            continue
        t = (ax * ey - ay * ex) / den
        u = (ax * dy - ay * dx) / den
        if t > 0 and -1e-9 <= u <= 1 + 1e-9:
            best = min(best, t)
    return best


def scene_distance(d, scene):
    """Distance along d (probe directions) to the measured ceiling, floor or walls; None if they don't bound it."""
    t = []
    cam_h, ceil, walls = scene.get("camera_height"), scene.get("ceiling"), scene.get("walls")
    if d[2] > 1e-6 and ceil:
        t.append(ceil / d[2])
    if d[2] < -1e-6 and cam_h:
        t.append(cam_h / -d[2])
    hz = math.hypot(d[0], d[1])
    if walls and len(walls) >= 3 and hz > 1e-6:
        s = wall_distance(walls, d[0] / hz, d[1] / hz)
        if math.isfinite(s):
            t.append(s / hz)
    return max(0.2, min(t)) if t else None


def scene_planes(scene=None, room=6.0, ceiling=1.2, floor=1.6):
    """Planes of the room as (n_in, c): points x on the plane satisfy n_in . x = c, with n_in pointing into the room."""
    if scene:
        P = []
        if scene.get("ceiling"):
            P.append((np.array([0, 0, -1.0]), -float(scene["ceiling"])))
        if scene.get("camera_height"):
            P.append((np.array([0, 0, 1.0]), -float(scene["camera_height"])))
        walls = scene.get("walls") or []
        for i in range(len(walls) if len(walls) >= 3 else 0):
            a, b = np.array(walls[i], float), np.array(walls[(i + 1) % len(walls)], float)
            e = b - a
            n = np.array([e[1], -e[0], 0.0])
            n /= np.linalg.norm(n) + 1e-12
            if n[:2] @ (-a) < 0:
                n = -n
            P.append((n, float(n[:2] @ a)))
        return P
    h = room / 2
    return [(np.array([0, 0, -1.0]), -ceiling), (np.array([0, 0, 1.0]), -floor),
            (np.array([-1.0, 0, 0]), -h), (np.array([1.0, 0, 0]), -h), (np.array([0, -1.0, 0]), -h), (np.array([0, 1.0, 0]), -h)]


def plane_hit(d, planes):
    """First plane hit along the unit direction d: (t, n_in, c) or None."""
    best = None
    for n, c in planes:
        den = n @ d
        if den < -1e-6:
            t = c / den
            if t > 0 and (best is None or t < best[0]):
                best = (t, n, c)
    return best


def drop_ceiling_hit(d, hit, drop):
    """A light that lands on the ceiling, moved down to hang `drop` below it along the same direction.
    Kept at least 5 cm above the camera; other planes pass through unchanged."""
    t, n, c = hit
    if n[2] > -0.5:
        return hit
    ceil = -c
    z = max(0.05, ceil - drop)
    if d[2] <= 1e-6:
        return hit
    return (z / d[2], n, -z)


def room_distance(d, room, ceiling, floor):
    """Distance along d from the camera to the walls, ceiling or floor of a box room around it."""
    t = []
    for i, half in ((0, room / 2), (1, room / 2)):
        if abs(d[i]) > 1e-6:
            t.append(half / abs(d[i]))
    if d[2] > 1e-6:
        t.append(ceiling / d[2])
    elif d[2] < -1e-6:
        t.append(floor / -d[2])
    return max(0.3, min(t))


# ---------------------------------------------------------------- Blender side

try:
    import bpy
    from bpy.props import BoolProperty, EnumProperty, FloatProperty, StringProperty
    from bpy_extras.io_utils import ImportHelper, ExportHelper
    from mathutils import Euler, Matrix, Vector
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
        if text.get("HybridHDRScene"):
            img["hybrid_scene"] = text["HybridHDRScene"]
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
        if text.get("HybridHDRScene"):
            img["hybrid_scene"] = text["HybridHDRScene"]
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


    # ---------------- lights from the world HDRI ----------------
    def world_source(context):
        """Find the world's HDRI: the hybrid shader setup or a plain Environment Texture. Includes the probe rotation."""
        world = context.scene.world
        if not world or not world.node_tree:
            return None
        nt = world.node_tree
        hyb = [n for n in nt.nodes if n.type == "TEX_IMAGE" and n.get("hybrid_hdr") and n.image]
        rot = None
        for n in nt.nodes:
            if n.type == "MAPPING" and (n.get("hybrid_hdr") or any(l.to_node.type == "TEX_ENVIRONMENT" for l in n.outputs[0].links)):
                rot = n.inputs["Rotation"].default_value
        R = Euler(rot).to_matrix() if rot is not None else Matrix.Identity(3)
        if hyb:
            dec = next((n for n in nt.nodes if n.type == "GROUP" and n.node_tree and n.node_tree.name == DECODE_GROUP), None)
            rng = dec.inputs["Range"].default_value if dec else DEFAULT_RANGE
            return {"kind": "hybrid", "image": hyb[0].image, "range": rng, "R": R}
        env = next((n for n in nt.nodes if n.type == "TEX_ENVIRONMENT" and n.image), None)
        if env:
            return {"kind": "float" if env.image.is_float else "byte", "image": env.image, "R": R}
        return None

    def read_world_hdr(src):
        img = src["image"]
        w, h = img.size
        px = np.empty(w * h * 4, np.float32)
        img.pixels.foreach_get(px)
        px = px.reshape(h, w, 4)[::-1]
        if src["kind"] == "hybrid":
            lut = _srgb_to_linear_lut()
            b = np.rint(px * 255).astype(np.uint8)
            return decode_hybrid(b, src["range"]).astype(np.float32)
        if src["kind"] == "byte":
            return _srgb_to_linear_lut()[np.rint(px[..., :3] * 255).astype(np.uint8)]
        return np.ascontiguousarray(px[..., :3])

    def write_world_hdr(src, lin, changed):
        img = src["image"]
        w, h = img.size
        px = np.empty(w * h * 4, np.float32)
        img.pixels.foreach_get(px)
        px = px.reshape(h, w, 4)
        ch = changed[::-1]
        new = lin[::-1]
        if src["kind"] == "float":
            px[..., :3][ch] = new[ch]
        else:
            px[..., :3][ch] = _linear_to_srgb8(np.minimum(new[ch], 1.0)) / 255.0
            if src["kind"] == "hybrid":
                px[..., 3][ch] = 1.0               # back to a plain 8-bit pixel
        img.pixels.foreach_set(px.ravel())
        img.update()
        if img.packed_file or img.source == "GENERATED" or src["kind"] == "hybrid":
            img.pack()

    def to_world(src, d):
        """Image direction -> world direction, undoing the probe's rotation (Mapping node)."""
        return (src["R"].transposed() @ Vector(d)).normalized()

    def _rig_collection(context, name):
        col = bpy.data.collections.get(name)
        if col:
            for o in list(col.objects):
                bpy.data.objects.remove(o, do_unlink=True)
        else:
            col = bpy.data.collections.new(name)
            context.scene.collection.children.link(col)
        return col

    class WORLD_OT_hybrid_add_sun(bpy.types.Operator):
        """Find the sun in the world HDRI and add a matching Sun lamp"""
        bl_idname = "world.hybrid_hdr_add_sun"
        bl_label = "Add Sun from HDRI"
        bl_options = {"REGISTER", "UNDO"}
        cutoff: FloatProperty(name="Cut-off", default=0.001, min=1e-6, max=0.5, precision=4,
                              description="Pixels brighter than this fraction of the sun's peak count as the sun")
        remove: BoolProperty(name="Remove sun from HDRI", default=True,
                             description="Replace the sun's pixels in the world image with the sky around it, so it is not counted twice")

        def execute(self, context):
            src = world_source(context)
            if not src:
                self.report({"ERROR"}, "The world has no HDRI (Environment Texture or Hybrid HDR setup)")
                return {"CANCELLED"}
            lin = read_world_hdr(src)
            peak = float(lin.max())
            if peak <= 1.0:
                self.report({"ERROR"}, "Nothing in this HDRI is brighter than white, so there is no sun to find")
                return {"CANCELLED"}
            thr = max(1.0, peak * self.cutoff)
            lights, lab, f = find_lights(lin, thr, max_lights=8)
            # the sun: the area with the highest mean radiance
            sun = max(lights, key=lambda l: float(l["radiance"].max()))
            E = sun["E"]
            strength = float(E.max())
            d = to_world(src, sun["dir"])
            ld = bpy.data.lights.get("HDRI Sun") or bpy.data.lights.new("HDRI Sun", "SUN")
            ld.energy = strength
            ld.color = tuple(float(c) for c in E / E.max())
            ld.angle = max(math.radians(0.53), 2 * math.sqrt(sun["omega"] / math.pi))
            ob = bpy.data.objects.get("HDRI Sun")
            if not ob:
                ob = bpy.data.objects.new("HDRI Sun", ld)
                context.scene.collection.objects.link(ob)
            ob.data = ld
            ob.rotation_mode = "QUATERNION"
            ob.rotation_quaternion = d.to_track_quat("Z", "Y")      # a Sun shines along its -Z, so +Z points at the sun
            if self.remove:
                new, changed = fill_lights(lin, [sun], lab, f, thr)
                write_world_hdr(src, new, changed)
            el = math.degrees(math.asin(max(-1, min(1, d.z))))
            self.report({"INFO"}, "Sun: strength %.1f W/m², %.1f° above the horizon, angle %.2f°%s" % (
                strength, el, math.degrees(ld.angle), ", removed from the HDRI" if self.remove else ""))
            return {"FINISHED"}

    class WORLD_OT_hybrid_light_rig(bpy.types.Operator):
        """Turn the bright areas of the world HDRI into area lights (lamps, windows, softboxes)"""
        bl_idname = "world.hybrid_hdr_light_rig"
        bl_label = "Build Light Rig from HDRI"
        bl_options = {"REGISTER", "UNDO"}
        threshold: FloatProperty(name="Brighter than", default=2.0, min=1.0, soft_max=100,
                                 description="Areas brighter than this multiple of white become lights")
        max_lights: bpy.props.IntProperty(name="Max lights", default=12, min=1, max=64)
        placement: EnumProperty(name="Placement", default="AUTO", items=[
            ("AUTO", "Auto", "Use the scene scale saved in the hybrid PNG (camera height, ceiling, room outline); otherwise a box room"),
            ("ROOM", "Room", "Lights on the walls, ceiling and floor of a box room around the camera"),
            ("SPHERE", "Sphere", "Lights on a sphere around the camera (far away = closest match to the HDRI)")])
        room_size: FloatProperty(name="Room width", default=6.0, min=0.5, unit="LENGTH")
        ceiling: FloatProperty(name="Ceiling above camera", default=1.2, min=0.1, unit="LENGTH")
        floor: FloatProperty(name="Camera height", default=1.6, min=0.1, unit="LENGTH")
        radius: FloatProperty(name="Sphere radius", default=10.0, min=0.5, unit="LENGTH")
        drop: FloatProperty(name="Ceiling lights hang", default=0.0, min=0.0, unit="LENGTH",
                            description="Pendants: place lights that land on the ceiling this far below it, "
                                        "along the same view direction (closer, smaller, same light at the camera)")
        remove: BoolProperty(name="Remove lights from HDRI", default=True)

        def draw(self, context):
            l = self.layout
            for p in ("threshold", "max_lights", "placement"):
                l.prop(self, p)
            if self.placement in ("ROOM", "AUTO"):
                if self.placement == "AUTO":
                    l.label(text="Box room below is used only where the file has no scene scale")
                for p in ("room_size", "ceiling", "floor"):
                    l.prop(self, p)
                l.prop(self, "drop")
            else:
                l.prop(self, "radius")
            l.prop(self, "remove")

        def execute(self, context):
            src = world_source(context)
            if not src:
                self.report({"ERROR"}, "The world has no HDRI (Environment Texture or Hybrid HDR setup)")
                return {"CANCELLED"}
            lin = read_world_hdr(src)
            lights, lab, f = find_lights(lin, self.threshold, max_lights=self.max_lights)
            if not lights:
                self.report({"WARNING"}, "Nothing brighter than %.1f× white in this HDRI" % self.threshold)
                return {"CANCELLED"}
            scene = None
            if self.placement == "AUTO":
                try:
                    import json
                    raw = src["image"].get("hybrid_scene")
                    scene = json.loads(raw) if raw else None
                except Exception:
                    scene = None
            col = _rig_collection(context, "HDRI Light Rig")
            h, w = lab.shape
            used_scene = dropped = 0
            dirs = equirect_dirs(w, h)
            for i, L in enumerate(lights, 1):
                d_img = L["dir"]
                d = to_world(src, d_img)
                P = L["pix"]
                pd = dirs[P[:, 0], P[:, 1]]
                rad = L["radiance"]
                ld = bpy.data.lights.new("HDRI Light %d" % i, "AREA")
                ld.shape = "RECTANGLE"
                ld.color = tuple(float(c) for c in rad / rad.max())
                hit = None
                if self.placement != "SPHERE":
                    planes = scene_planes(scene) if scene else scene_planes(None, self.room_size, self.ceiling, self.floor)
                    hit = plane_hit(np.asarray(d_img, float), planes)
                    used_scene += bool(scene and hit)
                    if hit and self.drop > 0:
                        hit = drop_ceiling_hit(np.asarray(d_img, float), hit, self.drop)
                        dropped += hit[1][2] < -0.5 and self.drop > 0
                if hit:
                    # mounted flat on the surface: the footprint of the light's pixels on that plane
                    t0, n_in, c = hit
                    den = pd @ n_in
                    ok = den < -1e-6
                    tk = c / den[ok]
                    hits = pd[ok] * tk[:, None]
                    dwk = row_solid_angle(w, h)[P[ok, 0]]
                    area_true = float((dwk * tk ** 2 / np.abs(den[ok])).sum())
                    e1 = np.cross(n_in, [0, 0, 1.0]) if abs(n_in[2]) < 0.9 else np.array([1.0, 0, 0])
                    e1 /= np.linalg.norm(e1)
                    e2 = np.cross(n_in, e1)
                    uv = np.stack([hits @ e1, hits @ e2], 1)
                    m = uv.mean(0)
                    ev, evec = np.linalg.eigh(np.cov((uv - m).T) + 1e-12 * np.eye(2))
                    ax = evec[:, ::-1]
                    q = (uv - m) @ ax
                    ext = np.maximum(q.max(0) - q.min(0), 1e-3)
                    k = math.sqrt(area_true / (ext[0] * ext[1]))
                    sx, sy = ext * k
                    ctr2 = m + ax @ ((q.max(0) + q.min(0)) / 2)
                    centre = e1 * ctr2[0] + e2 * ctr2[1] + n_in * c       # back onto the plane
                    xa = e1 * ax[0, 0] + e2 * ax[1, 0]
                    za = -n_in                                             # emits along -Z = into the room
                    ya = np.cross(za, xa)
                    Rm = Matrix((tuple(xa), tuple(ya), tuple(za))).transposed()
                    rotq = (src["R"].transposed() @ Rm).to_quaternion()
                    loc = src["R"].transposed() @ Vector(tuple(centre))
                    area = float(sx * sy)
                    ld.size, ld.size_y = float(sx), float(sy)
                else:
                    t = self.radius if self.placement == "SPHERE" else room_distance(d_img, self.room_size, self.ceiling, self.floor)
                    up = np.array([0, 0, 1.0])
                    ex = np.cross(up, d_img); ex = ex / (np.linalg.norm(ex) + 1e-9) if np.linalg.norm(ex) > 1e-6 else np.array([1.0, 0, 0])
                    ey = np.cross(d_img, ex)
                    px_ang = math.pi / h
                    a = pd @ ex; b = pd @ ey
                    wa = max(px_ang, float(a.max() - a.min()) + px_ang)
                    ha = max(px_ang, float(b.max() - b.min()) + px_ang)
                    k = math.sqrt(L["omega"] / (wa * ha))
                    ld.size, ld.size_y = t * wa * k, t * ha * k
                    area = ld.size * ld.size_y
                    loc = d * t
                    rotq = d.to_track_quat("Z", "Y")                      # facing the camera
                ld.energy = float(math.pi * area * rad.max())             # radiance = power / (pi x area)
                ob = bpy.data.objects.new(ld.name, ld)
                col.objects.link(ob)
                ob.location = loc
                ob.rotation_mode = "QUATERNION"
                ob.rotation_quaternion = rotq
            if self.remove:
                new, changed = fill_lights(lin, lights, lab, f, self.threshold)
                write_world_hdr(src, new, changed)
            how = ("scene scale from the file for %d of them" % used_scene) if scene else ("box room" if self.placement != "SPHERE" else "sphere")
            if self.placement == "AUTO" and not scene:
                how = "box room; no scene scale in this file"
            if dropped:
                how += "; %d hung %.2f below the ceiling" % (dropped, self.drop)
            self.report({"INFO"}, "Built %d area lights (%s)%s" % (len(lights), how,
                                                                    ", removed from the HDRI" if self.remove else ""))
            return {"FINISHED"}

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
            col = self.layout.column(align=True)
            col.label(text="Lights from HDRI")
            col.operator(WORLD_OT_hybrid_add_sun.bl_idname, text="Add Sun from HDRI", icon="LIGHT_SUN")
            col.operator(WORLD_OT_hybrid_light_rig.bl_idname, text="Build Light Rig", icon="LIGHT_AREA")

    def _menu_import(self, context):
        self.layout.operator(IMPORT_OT_hybrid_hdr.bl_idname, text="Hybrid HDR PNG (.png)")

    def _menu_export(self, context):
        self.layout.operator(EXPORT_OT_hybrid_hdr.bl_idname, text="Hybrid HDR PNG (.png)")
        self.layout.operator(EXPORT_OT_hybrid_hdr_batch.bl_idname, text="Hybrid HDR PNG, batch convert folder")

    _classes = (IMPORT_OT_hybrid_hdr, EXPORT_OT_hybrid_hdr, EXPORT_OT_hybrid_hdr_batch,
                WORLD_OT_hybrid_add_sun, WORLD_OT_hybrid_light_rig, WORLD_PT_hybrid_hdr)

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
