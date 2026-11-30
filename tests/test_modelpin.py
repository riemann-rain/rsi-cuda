"""Tests for rsi.modelpin on synthetic model directories under a temporary
folder: the pin file, the checks of a directory against its pin, the model
record and the comparison at the end of a session. The directories hold
made-up bytes, no model."""

import hashlib
import json
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path

from rsi import schema as S
from rsi.backend import UNAVAILABLE_CODES
from rsi.modelpin import (ALLOWED_NAMES, ALLOWED_SUFFIXES, REQUIRED_FILES, ModelPin,
                          ModelPinError,
                          changed_since, config_value, load_model_pin, make_pin, model_record,
                          pin_from_mapping, stat_snapshot, verify_model_dir, write_pin)

REPO = Path(__file__).resolve().parents[1]
MODEL_TYPE = "made_up_type"
TEMPLATE = {
    "_note": "Template.",
    "model_dir": "<absolute path of a local model directory outside the repository>",
    "expected_model_type": "<model_type of config.json>",
    "dtype": "float16",
    "prepend_token_ids": [],
    "files": {"config.json": {"sha256": "<sha256>", "size": 0},
              "tokenizer.json": {"sha256": "<sha256>", "size": 0},
              "model.safetensors": {"sha256": "<sha256>", "size": 0}},
    "stack": {"torch": "<optional exact version>", "transformers": "<optional exact version>"},
}


def weights_bytes(shapes=((4, 3), (5,))):
    """A file with the layout of a weights file: an 8-byte header length, a
    JSON header that gives a shape per tensor, then 16-bit data."""
    header, offset = {"__metadata__": {"format": "pt"}}, 0
    for index, shape in enumerate(shapes):
        count = 1
        for dim in shape:
            count *= dim
        header[f"t{index}"] = {"dtype": "F16", "shape": list(shape),
                               "data_offsets": [offset, offset + 2 * count]}
        offset += 2 * count
    raw = json.dumps(header).encode("utf-8")
    return struct.pack("<Q", len(raw)) + raw + bytes(offset)


def make_model_dir(root, name="model", *, extra=None, config=None):
    """Write a synthetic model directory and return its path."""
    path = Path(root) / name
    path.mkdir(parents=True)
    files = {"config.json": json.dumps(dict({"model_type": MODEL_TYPE, "vocab_size": 300,
                                             "max_position_embeddings": 128}, **(config or {}))
                                       ).encode("utf-8"),
             "tokenizer.json": b'{"version": "1.0"}\n',
             "model.safetensors": weights_bytes(),
             "README.md": b"made-up bytes\n",
             "merges.txt": b"a b\n"}
    files.update(extra or {})
    for file_name, data in files.items():
        (path / file_name).write_bytes(data)
    return path


def pinned(root, **kwargs):
    """(model directory, its pin) for a new synthetic directory."""
    path = make_model_dir(root, **kwargs)
    return path, pin_from_mapping(make_pin(path, repo_root=REPO))


def replaced(pin, **changes):
    values = {name: getattr(pin, name) for name in ("model_dir", "files", "expected_model_type",
                                                    "dtype", "prepend_token_ids", "stack")}
    values.update(changes)
    return ModelPin(**values)


class ModelPinTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def refused(self, code, call):
        with self.assertRaises(ModelPinError) as caught:
            call()
        self.assertEqual(caught.exception.code, code, str(caught.exception))
        self.assertIn(code, UNAVAILABLE_CODES)
        self.assertTrue(str(caught.exception).startswith(code))
        self.assertIsInstance(caught.exception, S.SchemaError)
        return str(caught.exception)

    def verify(self, pin):
        return verify_model_dir(pin, repo_root=REPO)

    def test_relative_or_missing_directory_is_refused(self):
        path, pin = pinned(self.tmp)
        self.assertEqual(self.verify(pin), model_record(pin))
        self.refused("model_refused",
                     lambda: self.verify(replaced(pin, model_dir=Path("models") / "model")))
        self.refused("model_missing",
                     lambda: self.verify(replaced(pin, model_dir=self.tmp / "absent")))
        self.refused("model_refused",        # a file is no directory
                     lambda: self.verify(replaced(pin, model_dir=path / "config.json")))
        self.refused("model_missing", lambda: make_pin(self.tmp / "absent", repo_root=REPO))

    def test_directory_inside_the_repository_is_refused(self):
        path, pin = pinned(self.tmp)
        for root in (self.tmp, path, path.parent):
            self.refused("model_refused", lambda: verify_model_dir(pin, repo_root=root))
            self.refused("model_refused", lambda: make_pin(path, repo_root=root))
        self.refused("model_refused",
                     lambda: self.verify(replaced(pin, model_dir=REPO / "fixtures")))
        self.refused("model_refused", lambda: make_pin(REPO / "configs", repo_root=REPO))
        self.assertEqual(verify_model_dir(pin, repo_root=self.tmp / "elsewhere"),
                         model_record(pin))

    def test_symbolic_link_is_refused(self):
        path, pin = pinned(self.tmp)
        try:
            os.symlink(str(path), str(self.tmp / "link"), target_is_directory=True)
            os.symlink(str(path / "README.md"), str(self.tmp / "probe.md"))
        except (OSError, NotImplementedError):
            self.skipTest("this platform or account cannot create symbolic links")
        self.refused("model_refused",
                     lambda: self.verify(replaced(pin, model_dir=self.tmp / "link")))
        self.refused("model_refused", lambda: make_pin(self.tmp / "link", repo_root=REPO))
        # a link inside the directory, even when it is pinned
        other, _ = pinned(self.tmp, name="other")
        os.symlink(str(path / "README.md"), str(other / "notes.md"))
        message = self.refused("model_refused", lambda: make_pin(other, repo_root=REPO))
        self.assertIn("notes.md", message)
        files = dict(pin.files, **{"notes.md": pin.files["README.md"]})
        self.refused("model_refused",
                     lambda: self.verify(replaced(pin, model_dir=other, files=files)))

    def test_unlisted_file_is_refused(self):
        path, pin = pinned(self.tmp)
        (path / "extra.json").write_bytes(b"{}")
        message = self.refused("model_unexpected_file", lambda: self.verify(pin))
        self.assertIn("extra.json", message)
        (path / "extra.json").unlink()
        (path / "sub").mkdir()
        self.refused("model_unexpected_file", lambda: self.verify(pin))
        self.refused("model_unexpected_file", lambda: make_pin(path, repo_root=REPO))
        (path / "sub").rmdir()
        self.assertEqual(self.verify(pin)["kind"], "causal_lm")

    def test_missing_file_is_refused(self):
        path, pin = pinned(self.tmp)
        (path / "merges.txt").unlink()
        message = self.refused("model_missing", lambda: self.verify(pin))
        self.assertIn("merges.txt", message)

    def test_other_suffix_is_refused_even_if_pinned(self):
        for name in ("weights.bin", "hook.py", "model.pt", "LICENSE.txt.bin", "notes.JSON",
                     ".gitattributes", "archive.safetensors.zip", "license", "NOTICE.bin",
                     "LICENSE.py"):
            label = "dir_" + hashlib.sha256(name.encode("utf-8")).hexdigest()[:8]
            path = make_model_dir(self.tmp, name=label, extra={name: b"made-up bytes\n"})
            message = self.refused("model_refused", lambda: make_pin(path, repo_root=REPO))
            self.assertIn(name, message)
            # the same directory with the file pinned by hand
            (path / name).unlink()
            data = make_pin(path, repo_root=REPO)
            (path / name).write_bytes(b"made-up bytes\n")
            data["files"][name] = {"sha256": hashlib.sha256(b"made-up bytes\n").hexdigest(),
                                   "size": 14}
            self.refused("model_refused", lambda: self.verify(pin_from_mapping(data)))
        self.assertEqual(ALLOWED_SUFFIXES, (".json", ".safetensors", ".txt", ".md"))

    def test_license_and_notice_are_pinned_and_hashed(self):
        self.assertEqual(ALLOWED_NAMES, ("LICENSE", "NOTICE"))
        terms = b"made-up terms\n"
        path = make_model_dir(self.tmp, name="with_notices",
                              extra={"LICENSE": terms, "NOTICE": b"made-up\n"})
        data = make_pin(path, repo_root=REPO)
        self.assertEqual(data["files"]["LICENSE"],
                         {"sha256": hashlib.sha256(terms).hexdigest(), "size": len(terms)})
        self.assertIn("NOTICE", data["files"])
        pin = pin_from_mapping(data)
        self.verify(pin)
        (path / "LICENSE").write_bytes(terms + terms)
        self.refused("model_changed", lambda: self.verify(pin))
        (path / "LICENSE").unlink()
        self.refused("model_missing", lambda: self.verify(pin))

    def test_required_files(self):
        self.assertEqual(REQUIRED_FILES, ("config.json", "tokenizer.json"))
        for index, name in enumerate(("config.json", "tokenizer.json", "model.safetensors")):
            path, pin = pinned(self.tmp, name=f"dir{index}")
            (path / name).unlink()
            files = {n: e for n, e in pin.files.items() if n != name}
            self.refused("model_refused", lambda: self.verify(replaced(pin, files=files)))
            self.refused("model_refused", lambda: make_pin(path, repo_root=REPO))
            self.refused("model_refused", lambda: model_record(replaced(pin, files=files)))
        # two weights files are accepted and both enter the record
        path, pin = pinned(self.tmp, name="two",
                           extra={"model-b.safetensors": weights_bytes(((2, 2),))})
        record = self.verify(pin)
        self.assertEqual(record["param_count"], 4 * 3 + 5 + 2 * 2)
        self.assertNotIn(record["weights_sha256"], [e["sha256"] for e in pin.files.values()])

    def test_digest_or_size_mismatch_is_refused_before_any_optional_import(self):
        optional = ("torch", "transformers", "tokenizers", "safetensors", "huggingface_hub")
        before = {name: name in sys.modules for name in optional}
        path, pin = pinned(self.tmp)
        target = path / "model.safetensors"
        original = target.read_bytes()
        flipped = bytearray(original)
        flipped[-1] ^= 1
        target.write_bytes(bytes(flipped))                      # same size, other content
        message = self.refused("model_changed", lambda: self.verify(pin))
        self.assertEqual(message, "model_changed: model.safetensors (sha256)")
        target.write_bytes(original + b"\0")                     # other size
        message = self.refused("model_changed", lambda: self.verify(pin))
        self.assertEqual(message, "model_changed: model.safetensors (size)")
        target.write_bytes(original)
        self.assertEqual(self.verify(pin), model_record(pin))
        (path / "config.json").write_bytes((path / "config.json").read_bytes() + b" ")
        self.refused("model_changed", lambda: self.verify(pin))
        # the checks are standard library only: nothing optional was imported by them
        self.assertEqual({name: name in sys.modules for name in optional}, before)
        source = (REPO / "rsi" / "modelpin.py").read_text(encoding="utf-8")
        for name in optional:
            self.assertNotIn("import " + name, source)

    def test_model_type_mismatch_is_refused(self):
        path, pin = pinned(self.tmp)
        self.assertEqual(pin.expected_model_type, MODEL_TYPE)
        self.refused("model_refused",
                     lambda: self.verify(replaced(pin, expected_model_type="another_type")))
        for index, content in enumerate((b"[1, 2]", b"not json", b'{"vocab_size": 3}')):
            other = make_model_dir(self.tmp, name=f"bad{index}")
            (other / "config.json").write_bytes(content)
            self.refused("model_refused", lambda: make_pin(other, repo_root=REPO))
        self.assertEqual(config_value(pin, "max_position_embeddings"), 128)
        self.assertIsNone(config_value(pin, "absent_key"))

    def test_remote_code_hook_is_refused(self):
        for index, config in enumerate(({"auto_map": {"AutoConfig": "hook.Config"}},
                                        {"nested": {"auto_map": {}}},
                                        {"list": [{"auto_map": None}]})):
            path = make_model_dir(self.tmp, name=f"hook{index}", config=config)
            self.refused("model_remote_code", lambda: make_pin(path, repo_root=REPO))
            clean = make_model_dir(self.tmp, name=f"clean{index}")
            data = make_pin(clean, repo_root=REPO)
            raw = (path / "config.json").read_bytes()
            (clean / "config.json").write_bytes(raw)
            data["files"]["config.json"] = {"sha256": hashlib.sha256(raw).hexdigest(),
                                            "size": len(raw)}
            self.refused("model_remote_code", lambda: self.verify(pin_from_mapping(data)))

    def test_placeholders_are_refused(self):
        self.refused("model_placeholder", lambda: pin_from_mapping(TEMPLATE))
        template = self.tmp / "model.local.json"
        template.write_text(json.dumps(TEMPLATE) + "\n", encoding="utf-8")
        self.refused("model_placeholder", lambda: load_model_pin(template))
        path, pin = pinned(self.tmp)
        data = make_pin(path, repo_root=REPO)
        for change in ({"model_dir": "<absolute path>"}, {"expected_model_type": "<model_type>"},
                       {"stack": {"torch": "<optional exact version>"}},
                       {"files": dict(data["files"], **{"config.json": {"sha256": "<sha256>",
                                                                        "size": 0}})}):
            self.refused("model_placeholder", lambda: pin_from_mapping(dict(data, **change)))
        # a pin object that was built by hand is checked again before the directory is read
        self.refused("model_placeholder",
                     lambda: self.verify(replaced(pin, expected_model_type="<model_type>")))
        self.refused("model_placeholder",
                     lambda: self.verify(replaced(pin, stack={"torch": "<version>"})))
        # malformed content that is no placeholder
        for change in ({"dtype": "float32"}, {"prepend_token_ids": [-1]},
                       {"prepend_token_ids": [True]}, {"prepend_token_ids": [1.5]},
                       {"files": {}}, {"files": {"a/b.json": data["files"]["config.json"]}},
                       {"files": {"config.json": {"sha256": "abc", "size": 1}}},
                       {"files": {"config.json": {"sha256": "0" * 64, "size": 1.0}}},
                       {"stack": {"numpy": "1"}}, {"stack": {"torch": 2}}, {"unknown": 1},
                       {"expected_model_type": ""}, {"model_dir": 3}):
            self.refused("model_refused", lambda: pin_from_mapping(dict(data, **change)))
        self.refused("model_refused", lambda: pin_from_mapping([data]))
        self.refused("model_refused",
                     lambda: pin_from_mapping({k: v for k, v in data.items() if k != "dtype"}))
        self.refused("model_config_missing", lambda: load_model_pin(self.tmp / "absent.json"))
        broken = self.tmp / "broken.json"
        broken.write_bytes(b"\xff{")
        self.refused("model_refused", lambda: load_model_pin(broken))
        with self.assertRaises(ValueError):
            ModelPinError("device_error")                       # not a refusal code

    def test_model_record_holds_digests_only(self):
        path, pin = pinned(self.tmp, name="A-Directory-Name")
        record = self.verify(pin)
        self.assertEqual(sorted(record), sorted(
            ("kind", "sampling", "decoding", "format", "trust_remote_code", "files_digest",
             "weights_sha256", "tokenizer_sha256", "config_sha256", "dtype", "param_count")))
        self.assertEqual((record["kind"], record["sampling"], record["format"],
                          record["trust_remote_code"], record["dtype"], record["param_count"]),
                         ("causal_lm", None, "safetensors", False, "float16", 4 * 3 + 5))
        self.assertEqual(record["weights_sha256"], pin.files["model.safetensors"]["sha256"])
        self.assertEqual(record["tokenizer_sha256"], pin.files["tokenizer.json"]["sha256"])
        self.assertEqual(record["config_sha256"], pin.files["config.json"]["sha256"])
        text = S.canonical_json(record)
        for leak in ("/", "\\", "A-Directory-Name", self.tmp.name, MODEL_TYPE, "README"):
            self.assertNotIn(leak, text)
        for name in ("files_digest", "weights_sha256", "tokenizer_sha256", "config_sha256"):
            self.assertRegex(record[name], r"^[0-9a-f]{64}$")
        # the record does not depend on where the directory is
        other, other_pin = pinned(self.tmp / "moved")
        self.assertEqual(self.verify(other_pin), record)
        # a weights file without a readable header is refused
        (path / "model.safetensors").write_bytes(b"\x05\0\0\0\0\0\0\0{bad}")
        self.refused("model_refused",
                     lambda: model_record(pin_from_mapping(make_pin(path, repo_root=REPO))))

    def test_make_pin_round_trip(self):
        path = make_model_dir(self.tmp)
        data = make_pin(path, repo_root=REPO, prepend_token_ids=(7, 9))
        self.assertEqual(sorted(data), ["dtype", "expected_model_type", "files", "model_dir",
                                        "prepend_token_ids", "stack"])
        self.assertEqual((data["model_dir"], data["expected_model_type"], data["dtype"],
                          data["prepend_token_ids"], data["stack"]),
                         (str(path), MODEL_TYPE, "float16", [7, 9], {}))
        self.assertEqual(sorted(data["files"]), sorted(p.name for p in path.iterdir()))
        for name, entry in data["files"].items():
            raw = (path / name).read_bytes()
            self.assertEqual(entry, {"sha256": hashlib.sha256(raw).hexdigest(), "size": len(raw)})
        out = self.tmp / "pins" / "model.local.json"
        out.parent.mkdir()
        write_pin(out, data)
        raw = out.read_bytes()
        self.assertTrue(raw.endswith(b"\n") and b"\r" not in raw and not raw.startswith(b"\xef"))
        self.assertEqual(json.loads(raw), data)
        self.assertEqual([p.name for p in out.parent.iterdir()], ["model.local.json"])
        pin = load_model_pin(out)
        self.assertEqual((pin.model_dir, pin.prepend_token_ids, pin.stack), (path, (7, 9), {}))
        self.assertEqual(self.verify(pin), model_record(pin))
        write_pin(out, data)                                      # writing again replaces the file
        self.assertEqual(json.loads(out.read_bytes()), data)
        self.refused("model_placeholder", lambda: write_pin(out, TEMPLATE))
        self.assertEqual(json.loads(out.read_bytes()), data)
        self.refused("model_refused", lambda: make_pin(path, repo_root=REPO, dtype="float32"))
        # a relative directory is pinned by its absolute path
        cwd = os.getcwd()
        try:
            os.chdir(str(path.parent))
            found = Path(make_pin(Path(path.name), repo_root=REPO)["model_dir"])
            self.assertTrue(found.is_absolute())
            self.assertTrue(os.path.samefile(str(found), str(path)))
        finally:
            os.chdir(cwd)

    def test_changed_since_sees_size_time_and_content(self):
        path, pin = pinned(self.tmp)
        snapshot = stat_snapshot(pin)
        self.assertEqual(sorted(snapshot), sorted(pin.files))
        self.assertEqual(changed_since(pin, snapshot), [])
        self.assertEqual(changed_since(pin, snapshot, rehash=False), [])
        target = path / "merges.txt"
        original = target.read_bytes()
        stamp = os.stat(str(target))
        # other content, same size and the same modification time: only hashing sees it
        target.write_bytes(original[::-1])
        os.utime(str(target), ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        self.assertEqual(changed_since(pin, snapshot, rehash=False), [])
        self.assertEqual(changed_since(pin, snapshot), ["merges.txt"])
        # the pinned content again, with another modification time
        target.write_bytes(original)
        os.utime(str(target), ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 2_000_000_000))
        self.assertEqual(changed_since(pin, snapshot, rehash=False), ["merges.txt"])
        os.utime(str(target), ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        self.assertEqual(changed_since(pin, snapshot), [])
        target.write_bytes(original + b"x")                       # another size
        self.assertEqual(changed_since(pin, snapshot, rehash=False), ["merges.txt"])
        target.unlink()                                           # gone
        self.assertEqual(changed_since(pin, snapshot), ["merges.txt"])
        self.assertEqual(stat_snapshot(pin)["merges.txt"], (-1, -1))
        target.write_bytes(original)
        os.utime(str(target), ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        (path / "added.json").write_bytes(b"{}")                  # a new entry
        self.assertEqual(changed_since(pin, snapshot, rehash=False), ["added.json"])

    def test_messages_name_files_by_base_name(self):
        path, pin = pinned(self.tmp, name="A-Directory-Name")
        (path / "merges.txt").write_bytes(b"other bytes\n")
        calls = [lambda: self.verify(pin),
                 lambda: self.verify(replaced(pin, model_dir=self.tmp / "absent")),
                 lambda: self.verify(replaced(pin, expected_model_type="another_type")),
                 lambda: verify_model_dir(pin, repo_root=self.tmp),
                 lambda: make_pin(self.tmp / "absent", repo_root=REPO),
                 lambda: load_model_pin(self.tmp / "sub" / "absent.json")]
        (path / "hook.py").write_bytes(b"x = 1\n")
        calls.append(lambda: make_pin(path, repo_root=REPO))
        calls.append(lambda: self.verify(pin))
        for call in calls:
            with self.assertRaises(ModelPinError) as caught:
                call()
            message = str(caught.exception)
            for leak in (str(self.tmp), self.tmp.name, "A-Directory-Name", os.sep + "absent",
                         str(REPO)):
                self.assertNotIn(leak, message)
            self.assertNotRegex(message, r"[\\/]")
            self.assertIsNone(caught.exception.__cause__)
            self.assertTrue(caught.exception.__suppress_context__
                            or caught.exception.__context__ is None)


if __name__ == "__main__":
    unittest.main()
