import copy
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import transfer_skin as ts


def fixture(rigged=False):
    doc = {"asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": [0]}], "nodes": [{"mesh": 0}],
           "buffers": [{"byteLength": 0}], "bufferViews": [], "accessors": [], "meshes": []}
    data = bytearray()

    def array(fmt, items, component, kind):
        raw = struct.pack("<" + fmt * len(items), *(x for row in items for x in row))
        data.extend(b"\0" * (-len(data) % 4))
        doc["bufferViews"].append({"buffer": 0, "byteOffset": len(data), "byteLength": len(raw)})
        data.extend(raw)
        doc["accessors"].append({"bufferView": len(doc["bufferViews"]) - 1, "count": len(items), "componentType": component, "type": kind})
        return len(doc["accessors"]) - 1

    positions = [(0, 0, 0), (1, 0, 0), (0, 1, 0)]
    attrs = {"POSITION": array("3f", positions, 5126, "VEC3")}
    doc["accessors"][attrs["POSITION"]].update(min=[0, 0, 0], max=[1, 1, 0])
    indices = array("I" if rigged else "H", [(0,), (2,), (1,)], 5125 if rigged else 5123, "SCALAR")
    prim = {"attributes": attrs, "indices": indices}
    doc["meshes"].append({"primitives": [prim]})
    if rigged:
        doc["nodes"] = [{"name": "hip", "children": [1]}, {"name": "toe", "translation": [0, 1, 0]}, {"mesh": 0, "skin": 0}]
        doc["scenes"] = [{"nodes": [0, 2]}]
        attrs["JOINTS_0"] = array("4H", [(0, 1, 0, 0)] * 3, 5123, "VEC4")
        attrs["WEIGHTS_0"] = array("4f", [(1, 0, 0, 0), (.5, .5, 0, 0), (0, 1, 0, 0)], 5126, "VEC4")
        identity = (1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)
        inv = array("16f", [identity, identity[:13] + (-1, 0, 1)], 5126, "MAT4")
        doc["skins"] = [{"joints": [0, 1], "skeleton": 0, "inverseBindMatrices": inv}]
    else:
        attrs["NORMAL"] = array("3f", [(0, 0, -1)] * 3, 5126, "VEC3")
        attrs["TEXCOORD_0"] = array("2f", [(0, 0), (1, 0), (0, 1)], 5126, "VEC2")
        prim["material"] = 0
        doc["materials"] = [{"name": "copper", "pbrMetallicRoughness": {"metallicFactor": 0.8}}]
    doc["buffers"][0]["byteLength"] = len(data)
    return doc, data


def glb_bytes(glb):
    doc, data = glb
    body = ts.chunk(b"JSON", json.dumps(doc).encode(), b" ") + ts.chunk(b"BIN\0", bytes(data), b"\0")
    return struct.pack("<4sII", b"glTF", 2, 12 + len(body)) + body


class TransferTest(unittest.TestCase):
    def setUp(self):
        self.source = fixture()
        self.donor = fixture(True)

    def test_only_adds_binding(self):
        original = copy.deepcopy(self.source)
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "output.glb"
            out.write_bytes(ts.transfer(self.source, self.donor))
            doc, buf = ts.load(out)
        n = len(original[0]["accessors"])
        self.assertEqual(buf[:len(original[1])], original[1])
        self.assertEqual(doc["materials"], original[0]["materials"])
        self.assertEqual(doc["accessors"][:n], original[0]["accessors"])
        self.assertEqual(doc["bufferViews"][:n], original[0]["bufferViews"])
        out_prim = ts.primitive(doc)
        attrs = out_prim["attributes"]
        for name, idx in ts.primitive(original[0])["attributes"].items():
            self.assertEqual(attrs[name], idx)
        self.assertEqual(out_prim["indices"], ts.primitive(original[0])["indices"])
        self.assertEqual(doc["scenes"][0]["nodes"], [0, 1])
        self.assertEqual(doc["skins"][0]["joints"], [1, 2])
        self.assertEqual(doc["nodes"][1]["children"], [2])
        self.assertNotIn("animations", doc)
        for key, ct in (("JOINTS_0", 5123), ("WEIGHTS_0", 5126)):
            self.assertEqual(ts.accessor((doc, buf), attrs[key], "VEC4", (ct,))[1],
                             ts.accessor(self.donor, ts.primitive(self.donor[0])["attributes"][key], "VEC4", (ct,))[1])

    def test_equal_width_indices_and_strided_vertices(self):
        doc, data = self.source
        index = ts.primitive(doc)["indices"]
        data.extend(b"\0" * (-len(data) % 4))
        view = {"buffer": 0, "byteOffset": len(data), "byteLength": 12}
        data.extend(struct.pack("<3I", 0, 2, 1))
        doc["accessors"][index].update(componentType=5125, bufferView=len(doc["bufferViews"]))
        doc["bufferViews"].append(view)
        xyz = [(0, 0, 0, 9), (1, 0, 0, 8), (0, 1, 0, 7)]
        doc["bufferViews"][0] = {"buffer": 0, "byteOffset": len(data), "byteLength": 48, "byteStride": 16}
        data.extend(b"".join(struct.pack("<4f", *row) for row in xyz))
        doc["buffers"][0]["byteLength"] = len(data)
        self.assertEqual(ts.check_surface(self.source, self.donor), 3)
        struct.pack_into("<3I", data, view["byteOffset"], 2, 0, 1)
        with self.assertRaisesRegex(ValueError, "triangle order"):
            ts.check_surface(self.source, self.donor)
        struct.pack_into("<3I", data, view["byteOffset"], 0, 2, 3)
        with self.assertRaisesRegex(ValueError, "invalid triangle indices"):
            ts.check_surface(self.source, self.donor)

    def test_binding_provenance_survives(self):
        for label in ("SkinTokens learned binding", "Geometric baseline binding", None):
            with self.subTest(label=label), tempfile.TemporaryDirectory() as directory:
                donor = copy.deepcopy(self.donor)
                if label is not None:
                    donor[0]["skins"][0]["name"] = label
                out = Path(directory) / "out.glb"
                out.write_bytes(ts.transfer(copy.deepcopy(self.source), donor))
                skin = ts.load(out)[0]["skins"][0]
                self.assertEqual(skin.get("name"), label)
                self.assertEqual("name" in skin, label is not None)

    def test_mismatches_rejected(self):
        edits = [
            lambda s, d: struct.pack_into("<f", s[1], 12, 100),
            lambda s, d: struct.pack_into("<HHH", s[1], 36, 0, 1, 2),
            lambda s, d: s[0]["nodes"][0].update(scale=[.01] * 3),
            lambda s, d: s[0]["meshes"][0]["primitives"].append({}),
            lambda s, d: s[0].update(images=[{"uri": "image.png"}]),
            lambda s, d: d[0]["nodes"][1].update(translation=[0, 2, 0]),
            lambda s, d: d[0]["nodes"][1].update(children=[0]),
            lambda s, d: d[0]["nodes"][-1].update(translation=[0, 2, 0]),
            lambda s, d: d[0]["bufferViews"][0].update(byteLength=35),
            lambda s, d: d[0]["accessors"][0].update(bufferView=-1),
            lambda s, d: struct.pack_into("<H", d[1], d[0]["bufferViews"][2]["byteOffset"], 2),
            lambda s, d: struct.pack_into("<f", d[1], d[0]["bufferViews"][3]["byteOffset"], float("nan")),
        ]
        for k, edit in enumerate(edits):
            with self.subTest(case=k):
                s, d = copy.deepcopy(self.source), copy.deepcopy(self.donor)
                edit(s, d)
                with self.assertRaises(ValueError):
                    ts.transfer(s, d)

    def native_clip(self):
        doc, data = self.donor
        def value(fmt, kind, rows):
            raw = b"".join(struct.pack("<" + fmt, *r) for r in rows)
            data.extend(b"\0" * (-len(data) % 4))
            doc["accessors"].append({"componentType": 5126, "count": len(rows), "type": kind, "bufferView": len(doc["bufferViews"])})
            doc["bufferViews"].append({"buffer": 0, "byteOffset": len(data), "byteLength": len(raw)})
            data.extend(raw)
            return len(doc["accessors"]) - 1
        grid = value("f", "SCALAR", [(0,), (.25,)])
        move = value("3f", "VEC3", [(0, 0, 0), (.25, 0, 0)])
        turn = value("4f", "VEC4", [(0, 0, 0, 1), (0, 0, 1, 0)])
        samplers = [{"input": grid, "output": i} for i in [move, turn, turn]]
        targets = [{"node": 1, "path": "rotation"}, {"node": 0, "path": "translation"}, {"node": 0, "path": "rotation"}]
        channels = [{"target": t, "sampler": i} for t, i in zip(targets, [2, 0, 1])]
        clip = {"name": "test", "channels": channels, "samplers": samplers}
        doc["animations"] = [clip]
        doc["buffers"][0]["byteLength"] = len(data)
        return clip

    def test_motion_opt_in_preserves_samples_and_targets(self):
        clip = self.native_clip()
        without = ts.transfer(copy.deepcopy(self.source), self.donor)
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "clip.glb"
            out.write_bytes(without)
            self.assertNotIn("animations", ts.load(out)[0])
            out.write_bytes(ts.transfer(self.source, self.donor, True))
            result = ts.load(out)
        mapped = ts.one(result[0]["animations"])
        self.assertEqual(mapped["name"], clip["name"])
        for old, new in zip(clip["channels"], mapped["channels"]):
            self.assertEqual(new["target"], dict(old["target"], node=1 + old["target"]["node"]))
            a, b = clip["samplers"][old["sampler"]], mapped["samplers"][new["sampler"]]
            for key, kind in (("input", "SCALAR"), ("output", "VEC3" if new["target"]["path"] == "translation" else "VEC4")):
                self.assertEqual(ts.accessor(self.donor, a[key], kind, (5126,))[1], ts.accessor(result, b[key], kind, (5126,))[1])
                idx = result[0]["accessors"][b[key]]["bufferView"]
                self.assertNotIn("target", result[0]["bufferViews"][idx])

    def test_motion_rejects_unsupported_tracks(self):
        self.native_clip()
        edits = [
            lambda d, c: c["channels"][0]["target"].update(node=2),
            lambda d, c: c["channels"][0]["target"].update(node=0),
            lambda d, c: c["samplers"][0].update(interpolation="CUBICSPLINE"),
            lambda d, c: c["samplers"][1].update(input=0),
            lambda d, c: d[0]["accessors"][-1].update(count=1),
            lambda d, c: struct.pack_into("<f", d[1], d[0]["bufferViews"][-3]["byteOffset"] + 4, 0.0),
            lambda d, c: struct.pack_into("<f", d[1], d[0]["bufferViews"][-1]["byteOffset"], 1.0),
            lambda d, c: struct.pack_into("<f", d[1], d[0]["bufferViews"][-2]["byteOffset"], float("nan")),
            lambda d, c: d[0]["animations"].append(c.copy()),
        ]
        for k, edit in enumerate(edits):
            with self.subTest(case=k):
                donor = copy.deepcopy(self.donor)
                edit(donor, donor[0]["animations"][0])
                with self.assertRaises(ValueError):
                    ts.transfer(copy.deepcopy(self.source), donor, True)

    @unittest.skipUnless(os.name == "posix", "POSIX output size limit")
    def test_write_failure_leaves_no_partial_output(self):
        import resource
        import signal

        def small_output_budget():
            signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
            resource.setrlimit(resource.RLIMIT_FSIZE, (256, 256))

        with tempfile.TemporaryDirectory() as d:
            source, donor, out = [Path(d) / n for n in ("source.glb", "rig.glb", "out.glb")]
            source.write_bytes(glb_bytes(self.source))
            donor.write_bytes(glb_bytes(self.donor))
            cmd = [sys.executable, ts.__file__, source, donor, out]
            failed = subprocess.run(cmd, capture_output=True, preexec_fn=small_output_budget)
            self.assertNotEqual(failed.returncode, 0)
            self.assertEqual(set(Path(d).iterdir()), {source, donor})
            subprocess.run(cmd, check=True, capture_output=True)

    def test_cli_never_replaces_output_on_success_or_failure(self):
        with tempfile.TemporaryDirectory() as d:
            source, donor, out = [Path(d) / n for n in ("source.glb", "rig.glb", "out.glb")]
            source.write_bytes(glb_bytes(self.source))
            donor.write_bytes(glb_bytes(self.donor))
            cmd = [sys.executable, ts.__file__, source, donor, out]
            subprocess.run(cmd, check=True, capture_output=True)
            out.write_bytes(b"existing")
            self.assertNotEqual(subprocess.run(cmd, capture_output=True).returncode, 0)
            self.assertEqual(out.read_bytes(), b"existing")
            out.unlink()
            donor.write_bytes(b"bad")
            self.assertNotEqual(subprocess.run(cmd, capture_output=True).returncode, 0)
            self.assertFalse(out.exists())


if __name__ == "__main__":
    unittest.main()
