#!/usr/bin/env python3
"""Add a SkinTokens rest rig to the exact static mesh used to predict it."""
import argparse
import json
import math
import os
import struct
from pathlib import Path
from tempfile import TemporaryDirectory


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def at(items, index):
    require(type(index) is int and 0 <= index < len(items), "invalid glTF index")
    return items[index]


def one(items):
    require(isinstance(items, list) and len(items) == 1, "expected exactly one entry")
    return items[0]


def chunk(tag, data, pad):
    data += pad * (-len(data) % 4)
    return struct.pack("<I4s", len(data), tag) + data


def load(path):
    data = path.read_bytes()
    require(len(data) >= 28 and data[:12] == struct.pack("<4sII", b"glTF", 2, len(data)), "invalid GLB header")
    size, tag = struct.unpack_from("<I4s", data, 12)
    end = 20 + size
    require(tag == b"JSON" and size % 4 == 0 and end + 8 <= len(data), "invalid JSON chunk")
    doc = json.loads(data[20:end])
    size, tag = struct.unpack_from("<I4s", data, end)
    require(tag == b"BIN\0" and size % 4 == 0 and end + 8 + size == len(data), "expected one embedded BIN chunk")
    buffer = one(doc["buffers"])
    length = buffer["byteLength"]
    require(doc["asset"]["version"] == "2.0" and doc.get("scene", 0) == 0
            and not doc.get("extensionsUsed") and not doc.get("extensionsRequired"),
            "only core glTF 2.0 is supported")
    require("uri" not in buffer and type(length) is int and 0 <= length <= size <= length + 3,
            "invalid embedded buffer length")
    return doc, data[end + 8:end + 8 + length]


COMPONENT = {5121: "B", 5123: "H", 5125: "I", 5126: "f"}
WIDTH = {"SCALAR": 1, "VEC3": 3, "VEC4": 4, "MAT4": 16}


def accessor(glb, index, kind, components):
    """Read packed or interleaved elements within their declared bufferView."""
    doc, data = glb
    acc = at(doc["accessors"], index)
    ct = acc["componentType"]
    require(acc["type"] == kind and ct in components and not acc.get("normalized") and "sparse" not in acc,
            "unsupported accessor representation")
    view = at(doc["bufferViews"], acc["bufferView"])
    row = struct.Struct("<" + COMPONENT[ct] * WIDTH[kind])
    base, length = view.get("byteOffset", 0), view["byteLength"]
    offset, count, step = acc.get("byteOffset", 0), acc["count"], view.get("byteStride", row.size)
    require(all(type(x) is int for x in (base, length, offset, count, step)) and view["buffer"] == 0
            and min(base, offset) >= 0 and base + length <= len(data) and count > 0
            and step >= row.size and offset + (count - 1) * step + row.size <= length, "accessor outside bufferView")
    packed = memoryview(data)[base + offset:base + offset + count * step] if step == row.size else b"".join(
        data[i:i + row.size] for i in range(base + offset, base + offset + count * step, step))
    return row, packed


def primitive(doc):
    mesh = one(doc["meshes"])
    prim = one(mesh["primitives"])
    require(prim.get("mode", 4) == 4 and "indices" in prim and "targets" not in prim, "expected indexed triangles without morphs")
    return prim


def check_surface(source, donor):
    def geometry(glb):
        prim = primitive(glb[0])
        xyz = accessor(glb, prim["attributes"]["POSITION"], "VEC3", (5126,))
        indices = accessor(glb, prim["indices"], "SCALAR", (5121, 5123, 5125))
        return xyz, indices

    (point, positions), (index, faces) = geometry(source)
    (_, donor_positions), (donor_index, donor_faces) = geometry(donor)
    require(positions == donor_positions, "indexed positions differ; no nearest-neighbor transfer")
    require(all(math.isfinite(x) for pt in point.iter_unpack(positions) for x in pt), "invalid vertex positions")
    vertices = len(positions) // point.size
    count = len(faces) // index.size
    require(count % 3 == 0 and count == len(donor_faces) // donor_index.size, "different triangle index counts")
    require(all(i < vertices for (i,) in index.iter_unpack(faces)), "invalid triangle indices")
    if index.size == donor_index.size:
        same_faces = faces == donor_faces
    else:
        same_faces = all(a == b for a, b in zip(index.iter_unpack(faces), donor_index.iter_unpack(donor_faces)))
    require(same_faces, "oriented triangle order differs; no nearest-neighbor transfer")
    return vertices


def check_rig(donor):
    """SkinTokens writes a translation-only rest tree and inverse world translations."""
    doc, _ = donor
    skin = one(doc["skins"])
    joints, root = skin["joints"], skin["skeleton"]
    n = len(joints)
    require(n > 0 and joints == list(range(n)) and type(root) is int and len(doc["nodes"]) == n + 1,
            "expected native SkinTokens joint ordering")
    mesh_node = doc["nodes"][n]
    require(set(mesh_node) <= {"name", "mesh", "skin"} and mesh_node["mesh"] == 0 and mesh_node["skin"] == 0
            and sorted(one(doc["scenes"])["nodes"]) == sorted([root, n]), "transformed or unexpected donor mesh instance")
    row, binary = accessor(donor, skin["inverseBindMatrices"], "MAT4", (5126,))
    matrices = list(row.iter_unpack(binary))
    require(len(matrices) == n, "inverse bind count differs from joint count")
    visited = set()
    pending = [(root, (0, 0, 0))]
    while pending:
        i, parent = pending.pop()
        at(joints, i)
        node = doc["nodes"][i]
        require(i not in visited and set(node) <= {"name", "children", "translation"}, "unsupported joint transform or graph")
        visited.add(i)
        t = node.get("translation", [0, 0, 0])
        require(len(t) == 3 and all(type(x) in (float, int) and math.isfinite(x) for x in t), "invalid joint translation")
        x, y, z = world = tuple(a + b for a, b in zip(parent, t))
        expected = (1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, -x, -y, -z, 1)
        require(all(abs(a - b) <= 1e-5 for a, b in zip(matrices[i], expected)), "nonidentity rest skinning transform")
        pending.extend((child, world) for child in node.get("children", []))
    require(len(visited) == n, "disconnected joint tree")
    return skin, binary


def native_animation(donor, rig, doc, append):
    clip = one(donor[0]["animations"])
    channels, samplers = clip["channels"], clip["samplers"]
    joints, root = rig["joints"], rig["skeleton"]
    required = {(joint, "rotation") for joint in joints} | {(root, "translation")}
    require(len(channels) == len(samplers) == len(required), "expected one native motion track per joint plus root translation")
    time_index = samplers[0]["input"]
    row, binary = accessor(donor, time_index, "SCALAR", (5126,))
    times = [t for t, in row.iter_unpack(binary)]
    require(times[0] == 0 and all(math.isfinite(t) for t in times)
            and all(a < b for a, b in zip(times, times[1:])), "expected strictly increasing native sample times from zero")
    time = append(binary, len(times), 5126, "SCALAR")
    doc["accessors"][time].update(min=[times[0]], max=[times[-1]])
    mapped = {"channels": [], "samplers": []}
    if "name" in clip:
        mapped["name"] = clip["name"]
    seen = set()
    for channel in channels:
        target = channel["target"]
        node, path = target["node"], target["path"]
        require(type(node) is int and (node, path) in required, "unexpected or duplicate motion target")
        required.remove((node, path))
        index = channel["sampler"]
        sampler = at(samplers, index)
        require(index not in seen and sampler["input"] == time_index and sampler.get("interpolation", "LINEAR") == "LINEAR",
                "expected native LINEAR channels on a shared time grid")
        seen.add(index)
        kind = "VEC3" if path == "translation" else "VEC4"
        row, binary = accessor(donor, sampler["output"], kind, (5126,))
        require(len(binary) == row.size * len(times) and all(math.isfinite(x) for v in row.iter_unpack(binary) for x in v),
                "invalid motion sample count or non-finite transform")
        if path == "rotation":
            require(all(abs(sum(x*x for x in q) - 1) < 2e-4 for q in row.iter_unpack(binary)), "invalid motion quaternion")
        values = append(binary, len(times), 5126, kind)
        mapped["channels"].append({"sampler": len(mapped["samplers"]), "target": {"node": 1 + node, "path": path}})
        mapped["samplers"].append({"input": time, "output": values, "interpolation": "LINEAR"})
    return mapped


def transfer(source, donor, with_donor_animation=False):
    doc, original = source
    node = one(doc["nodes"])
    attrs = primitive(doc)["attributes"]
    require(set(node) <= {"name", "mesh", "extras"} and node["mesh"] == 0 and one(doc["scenes"])["nodes"] == [0]
            and "skins" not in doc and "animations" not in doc, "source must be one untransformed static mesh root")
    require(not any(k.startswith(("JOINTS_", "WEIGHTS_")) for k in attrs), "source already has influences")
    require(all("uri" not in image and "bufferView" in image for image in doc.get("images", [])), "external images are unsupported")
    vertices = check_surface(source, donor)
    rig, inverse = check_rig(donor)
    learned = primitive(donor[0])["attributes"]
    require(not any(k.startswith(("JOINTS_", "WEIGHTS_")) and k not in ("JOINTS_0", "WEIGHTS_0")
                    for k in learned), "additional influence sets are unsupported")
    jr, jbytes = accessor(donor, learned["JOINTS_0"], "VEC4", (5123,))
    wr, wbytes = accessor(donor, learned["WEIGHTS_0"], "VEC4", (5126,))
    require(len(jbytes) == vertices * jr.size and len(wbytes) == vertices * wr.size, "influence count differs from vertex count")
    require(all(max(j) < len(rig["joints"]) for j in jr.iter_unpack(jbytes)), "joint index out of range")
    require(all(min(w) >= 0 and abs(sum(w) - 1) < 2e-4 for w in wr.iter_unpack(wbytes)), "invalid vertex weights")
    data = bytearray(original)

    def append(blob, count, ct, kind, vertex=False):
        data.extend(b"\0" * (-len(data) % 4))
        view = {"buffer": 0, "byteOffset": len(data), "byteLength": len(blob)}
        if vertex:
            view["target"] = 34962
        doc["accessors"].append({"bufferView": len(doc["bufferViews"]), "type": kind, "componentType": ct, "count": count})
        doc["bufferViews"].append(view)
        data.extend(blob)
        return len(doc["accessors"]) - 1

    attrs["JOINTS_0"] = append(jbytes, vertices, 5123, "VEC4", vertex=True)
    attrs["WEIGHTS_0"] = append(wbytes, vertices, 5126, "VEC4", vertex=True)
    joints = rig["joints"]
    doc["skins"] = [{"joints": [1 + i for i in joints], "skeleton": 1 + rig["skeleton"],
                     "inverseBindMatrices": append(inverse, len(joints), 5126, "MAT4")}]
    if "name" in rig:
        require(isinstance(rig["name"], str), "invalid skin name")
        doc["skins"][0]["name"] = rig["name"]
    for i in joints:
        joint = donor[0]["nodes"][i].copy()
        if "children" in joint:
            joint["children"] = [1 + j for j in joint["children"]]
        doc["nodes"].append(joint)
    node["skin"] = 0
    doc["scenes"][0]["nodes"].append(1 + rig["skeleton"])
    if with_donor_animation:
        doc["animations"] = [native_animation(donor, rig, doc, append)]
    doc["buffers"][0]["byteLength"] = len(data)
    j = chunk(b"JSON", json.dumps(doc, separators=(",", ":"), allow_nan=False).encode(), b" ")
    b = chunk(b"BIN\0", data, b"\0")
    return struct.pack("<4sII", b"glTF", 2, 12 + len(j) + len(b)) + j + b


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("source", "skinned", "output"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--with-donor-animation", action="store_true", help="copy one native SkinTokens motion clip")
    args = parser.parse_args()
    try:
        blob = transfer(load(args.source), load(args.skinned), args.with_donor_animation)
        with TemporaryDirectory(prefix=".skintokens-", dir=args.output.parent) as directory:
            staged = Path(directory) / "complete.glb"
            if staged.write_bytes(blob) != len(blob):
                raise OSError("short GLB write")
            os.link(staged, args.output)  # atomic no-replace, after the staged file closes
    except (KeyError, IndexError, TypeError, ValueError, OverflowError, struct.error, OSError) as exc:
        parser.exit(1, f"transfer failed: {exc}\n")


if __name__ == "__main__":
    main()
